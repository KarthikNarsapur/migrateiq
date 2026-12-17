#!/usr/bin/env bash
#
# Apply a change to the bootstrap stack.
#
# A person runs this, in a plain terminal. Nothing else should: the bootstrap stack holds the
# CI roles, the permission boundary and the state bucket, so changes to it are never applied by
# a pipeline or by an assistant. This is a protected path. Read it before you merge a change to
# it, and read it again before you run a version you did not write.
#
# In order, it:
#   0. requires that HEAD is exactly origin/main (fetched now), so that what you apply is what
#      was reviewed and merged; --allow-unmerged is the explicit, loudly warned exception
#   1. requires a clean infra/bootstrap, ignored files included, and removes every TF_* and
#      AWS_* variable from its environment, then sets AWS_PROFILE=migrateiq-sandbox for this
#      script only
#   2. looks up the ARN of the dev data key (alias/migrateiq-dev-data)
#   3. runs terraform plan -out, with the tfvars from the MAIN checkout and that ARN
#   4. refuses to continue if the plan destroys or replaces anything
#   5. prints the resources it touches and the full plan (Terraform masks sensitive values; the
#      key ARN is redacted), so that you read the change itself, not only its addresses
#   6. asks you to type "apply"
#   7. applies the saved plan, and nothing else
#   8. plans again and requires "No changes"
#
# The tfvars file is read by terraform only. This script never prints or parses it, and it never
# prints the key ARN. The saved plan can hold sensitive values, so it lives in a private
# temporary directory that is removed however the script ends.
#
# Usage:  infra/bootstrap/apply.sh [--allow-unmerged]
#         (from any checkout or worktree of this repository)

set -euo pipefail
umask 077

readonly PROFILE="migrateiq-sandbox"
readonly KEY_ALIAS="alias/migrateiq-dev-data"
readonly KEY_VARIABLE="uploads_kms_key_arn"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

say() {
  printf '%s\n' "$*"
}

WORKDIR=""
KEY_ARN=""

cleanup() {
  local status=$?
  unset AWS_PROFILE
  if [[ -n "$WORKDIR" && -d "$WORKDIR" ]]; then
    rm -rf "$WORKDIR"
  fi
  return "$status"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# Remove the key ARN from anything we print on a failure.
redact() {
  if [[ -n "$KEY_ARN" ]]; then
    sed "s|$KEY_ARN|<key arn>|g"
  else
    cat
  fi
}

ALLOW_UNMERGED=0
for argument in "$@"; do
  case "$argument" in
    --allow-unmerged) ALLOW_UNMERGED=1 ;;
    *) die "unknown argument: $argument (the only one is --allow-unmerged)" ;;
  esac
done

# --- 0. Preconditions -----------------------------------------------------------------------

[[ -t 0 && -t 1 ]] || die "run this in an interactive terminal; it asks you a question"

for tool in aws terraform git python3; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is not installed or not on PATH"
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$HERE"

git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "this is not inside a git checkout"

# What you apply must be what was reviewed: no edits, and no stray files, in this directory.
# (The tfvars file is git-ignored and lives in the main checkout, so it does not count.)
if [[ -n "$(git status --porcelain --untracked-files=all -- .)" ]]; then
  die "uncommitted changes under infra/bootstrap; commit or stash them first"
fi
BRANCH="$(git rev-parse --abbrev-ref HEAD)"
COMMIT="$(git rev-parse --short HEAD)"

# The main checkout is the first entry of the worktree list. The real tfvars live there.
MAIN_CHECKOUT="$(git worktree list --porcelain | awk 'NR == 1 && $1 == "worktree" { sub(/^worktree /, ""); print; exit }')"
[[ -n "$MAIN_CHECKOUT" && -d "$MAIN_CHECKOUT" ]] || die "could not find the main checkout"
TFVARS="$MAIN_CHECKOUT/infra/bootstrap/terraform.tfvars"
[[ -f "$TFVARS" && -r "$TFVARS" ]] ||
  die "no readable terraform.tfvars at: $TFVARS (it is not committed; it lives in the main checkout)"

# Git-ignored files are invisible to the check above, but terraform still reads some of them
# (*.auto.tfvars, *.tfvars.json). Nothing ignored may sit here, except .terraform/ (which init
# rewrites) and, when run from the main checkout, the one tfvars file this script names.
IGNORED="$(git status --porcelain --ignored --untracked-files=all -- . | grep '^!! ' || true)"
while IFS= read -r line; do
  [[ -n "$line" ]] || continue
  path="${line#!! }"
  [[ "$path" =~ (^|/)\.terraform/ ]] && continue
  if [[ "$(git rev-parse --show-toplevel)/$path" -ef "$TFVARS" ]]; then continue; fi
  die "an ignored file is in infra/bootstrap and terraform could read it: $path (move or delete it)"
done <<<"$IGNORED"

# What you apply must be what was merged. HEAD has to be exactly origin/main as of now: an older
# commit would undo later changes, a branch would apply code nobody has merged.
git fetch --quiet origin "+refs/heads/main:refs/remotes/origin/main" ||
  die "could not fetch origin/main to compare with"
if [[ "$(git rev-parse HEAD)" != "$(git rev-parse refs/remotes/origin/main)" ]]; then
  if [[ "$ALLOW_UNMERGED" -eq 1 ]]; then
    say "WARNING: HEAD ($COMMIT on $BRANCH) is NOT origin/main. You are about to apply code"
    say "         that has not been merged. Read the plan below as if you were the reviewer."
  else
    die "HEAD ($COMMIT on $BRANCH) is not origin/main. Merge first and run: git switch --detach origin/main (or pass --allow-unmerged for a one-off)"
  fi
fi

grep -Eq "^variable \"${KEY_VARIABLE}\"" "$HERE/variables.tf" ||
  die "this checkout's bootstrap stack has no \"${KEY_VARIABLE}\" variable; use a branch based on a newer main"

# --- 1. The profile, for this script only ----------------------------------------------------

# Every AWS_* and TF_* variable goes: keys and web-identity settings would override the profile,
# TF_VAR_*, TF_CLI_ARGS*, TF_CLI_CONFIG_FILE, TF_DATA_DIR and TF_WORKSPACE would change what
# terraform reads or where it keeps state, and TF_LOG would put plan values in the output.
while IFS= read -r name; do
  case "$name" in AWS_* | TF_*) unset "$name" ;; esac
done < <(compgen -e)
export AWS_PROFILE="$PROFILE"

aws sts get-caller-identity --query Arn --output text >/dev/null 2>&1 ||
  die "the AWS profile $PROFILE cannot authenticate (for example: aws sso login --profile $PROFILE)"

# --- 2. The dev data key ---------------------------------------------------------------------

KEY_INFO="$(aws kms describe-key --key-id "$KEY_ALIAS" --query 'KeyMetadata.[Arn,KeyState]' --output text)" ||
  die "could not look up $KEY_ALIAS"
KEY_STATE=""
read -r KEY_ARN KEY_STATE <<<"$KEY_INFO"
[[ "$KEY_ARN" =~ ^arn:aws[a-z-]*:kms:[a-z0-9-]+:[0-9]{12}:key/[0-9a-f-]{36}$ ]] ||
  die "$KEY_ALIAS did not resolve to a key ARN"
[[ "$KEY_STATE" == "Enabled" ]] || die "$KEY_ALIAS points at a key that is $KEY_STATE, not Enabled"

say "Branch $BRANCH, commit $COMMIT, profile $PROFILE."
say "Found the dev data key ($KEY_ALIAS), Enabled."

# --- 3. Plan ----------------------------------------------------------------------------------

WORKDIR="$(mktemp -d)"
PLAN="$WORKDIR/bootstrap.tfplan"

VARS=(-var-file="$TFVARS" -var "${KEY_VARIABLE}=${KEY_ARN}")

terraform init -input=false -no-color -lockfile=readonly >"$WORKDIR/init.log" 2>&1 || {
  redact <"$WORKDIR/init.log" | tail -n 25 >&2
  die "terraform init failed"
}

set +e
terraform plan -input=false -no-color -lock-timeout=120s -detailed-exitcode \
  "${VARS[@]}" -out="$PLAN" >"$WORKDIR/plan.log" 2>&1
PLAN_STATUS=$?
set -e
case "$PLAN_STATUS" in
  0 | 2) ;;
  *)
    redact <"$WORKDIR/plan.log" | tail -n 40 >&2
    die "terraform plan failed"
    ;;
esac

# --- 4. Summary and resources -----------------------------------------------------------------

say
if [[ "$PLAN_STATUS" -eq 0 ]]; then
  terraform show -no-color "$PLAN" | grep -E '^No changes\.' | head -n 1 || true
  say "Nothing to apply."
  exit 0
fi

# A short, separate program so that what counts as destructive is easy to read. It reads the
# plan as JSON, prints only the action and the address of each change (never a value), and
# exits 3 if anything is deleted: a plain destroy, or a replace (delete plus create).
readonly CHECKER='
import json, sys

plan = json.load(sys.stdin)
destructive = []
for change in plan.get("resource_changes", []):
    actions = change["change"]["actions"]
    if actions in (["no-op"], ["read"]):
        continue
    if "delete" in actions:
        label = "replace" if "create" in actions else "destroy"
        destructive.append(change["address"])
    else:
        label = "+".join(actions)
    print("  %-8s %s" % (label, change["address"]))
if destructive:
    print("", file=sys.stderr)
    print("REFUSING: this plan destroys or replaces: " + ", ".join(destructive), file=sys.stderr)
    sys.exit(3)
'

say "Resources this plan changes:"
set +e
terraform show -json "$PLAN" | python3 -c "$CHECKER"
CHECK_STATUS=("${PIPESTATUS[@]}")
set -e
[[ "${CHECK_STATUS[0]}" -eq 0 ]] || die "could not read the plan back"
# The only way past this point is a clean check: anything else, destroy and replace included, stops.
if [[ "${CHECK_STATUS[1]}" -ne 0 ]]; then
  if [[ "${CHECK_STATUS[1]}" -eq 3 ]]; then
    die "refusing to continue: a destroy or a replace is not applied by this script"
  fi
  die "could not check the plan"
fi

say
say "The full plan (sensitive values are masked by terraform; the key ARN is redacted):"
say
terraform show -no-color "$PLAN" | redact

# --- 5. Confirm -------------------------------------------------------------------------------

say
say "About to apply the saved plan above (commit $COMMIT on $BRANCH)."
ANSWER=""
# IFS= keeps read from trimming spaces, so only the exact word "apply" goes ahead.
IFS= read -r -p 'Type "apply" to apply it; anything else stops here: ' ANSWER || ANSWER=""
if [[ "$ANSWER" != "apply" ]]; then
  say "Stopped. Nothing was applied."
  exit 1
fi

# --- 6. Apply the saved plan, and only that ---------------------------------------------------

terraform apply -input=false -no-color -lock-timeout=120s "$PLAN" 2>&1 | redact

# --- 7. Converged? ----------------------------------------------------------------------------

say
say "Planning again to confirm nothing is left to do..."
set +e
SECOND_PLAN="$(terraform plan -input=false -no-color -lock-timeout=120s -detailed-exitcode "${VARS[@]}" 2>&1)"
SECOND_STATUS=$?
set -e
if [[ "$SECOND_STATUS" -eq 0 && "$SECOND_PLAN" == *"No changes."* ]]; then
  say "Second plan: No changes."
else
  printf '%s\n' "$SECOND_PLAN" | redact | grep -E '^(Plan: |  # )' >&2 || true
  die "the stack did not converge: the second plan still has changes"
fi

say "Done."
