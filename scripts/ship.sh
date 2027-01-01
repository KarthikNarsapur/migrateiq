#!/usr/bin/env bash
# Ship the current branch: push, open a PR, wait for CI, squash-merge if all green.
#
# Exit codes: 0 merged, 1 error or CI not green, 2 refused (bad local state),
#             3 PR opened but NOT merged: the diff touches a protected path.
#
# Only git and gh are called. Nothing is evaluated. Everything is quoted.
set -euo pipefail

readonly BASE_BRANCH="main"
readonly PROTECTED_RE='^(infra/bootstrap/|\.github/|\.claude/|CLAUDE\.md$|scripts/ship\.sh$)'
readonly APPEAR_TRIES=30   # x APPEAR_SLEEP seconds: wait for CI to register on a new PR
readonly APPEAR_SLEEP=10
readonly WATCH_INTERVAL=15

die() { printf 'ship: %s\n' "$1" >&2; exit "${2:-1}"; }

[ "$#" -eq 0 ] || die "takes no arguments" 2

git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "not inside a git repository" 2
cd "$(git rev-parse --show-toplevel)"

branch="$(git symbolic-ref --quiet --short HEAD || true)"
[ -n "$branch" ] || die "detached HEAD; switch to a branch first" 2
[ "$branch" != "$BASE_BRANCH" ] || die "refusing to run on $BASE_BRANCH" 2
[ -z "$(git status --porcelain)" ] || die "working tree is dirty; commit or stash first" 2

git fetch --quiet origin "$BASE_BRANCH"
base_ref="origin/$BASE_BRANCH"
[ "$(git rev-list --count "$base_ref..HEAD")" -gt 0 ] || die "no commits ahead of $base_ref" 2

# Protected-path rule, decided from the merge-base diff against origin/main.
# --no-renames lists both names of a moved file. -z turns off git's quoting of
# unusual names, which would hide the start of the path. If git fails, so does this.
changed="$(git diff --name-only --no-renames -z "$base_ref...HEAD" | tr '\0' '\n')"
# grep: 0 is a match, 1 is none, anything else is an error.
protected_hits="$(grep -a -E -e "$PROTECTED_RE" <<<"$changed")" || [ $? -eq 1 ] || die "cannot check the protected paths" 2
head_sha="$(git rev-parse HEAD)"

printf 'ship: pushing %s\n' "$branch"
git push --set-upstream origin "$branch"

pr_url="$(gh pr view "$branch" --json url --jq .url 2>/dev/null || true)"
if [ -z "$pr_url" ]; then
  printf 'ship: opening PR\n'
  gh pr create --base "$BASE_BRANCH" --head "$branch" --fill >/dev/null
  pr_url="$(gh pr view "$branch" --json url --jq .url)"
fi
printf 'ship: PR %s\n' "$pr_url"

if [ -n "$protected_hits" ]; then
  {
    printf 'ship: diff touches protected paths, not merging:\n'
    while IFS= read -r path; do printf '  %q\n' "$path"; done <<<"$protected_hits"
    printf 'ship: after review, merge by hand:\n'
    printf '  gh pr merge %s --squash --delete-branch --match-head-commit %s\n' "$pr_url" "$head_sha"
  } >&2
  exit 3
fi

# Wait for CI to register at least one check, then for every check to finish.
n=0
i=0
while [ "$i" -lt "$APPEAR_TRIES" ]; do
  n="$(gh pr checks "$pr_url" --json bucket --jq 'length' 2>/dev/null || echo 0)"
  [ "$n" -gt 0 ] && break
  i=$((i + 1))
  sleep "$APPEAR_SLEEP"
done
[ "$n" -gt 0 ] || die "no CI checks appeared on $pr_url; not merging" 1

printf 'ship: waiting for %s checks\n' "$n"
gh pr checks "$pr_url" --watch --interval "$WATCH_INTERVAL" || true

# Merge only if every check is pass (or skipping). Anything else blocks.
not_green="$(gh pr checks "$pr_url" --json name,bucket \
  --jq '.[] | select(.bucket != "pass" and .bucket != "skipping") | "\(.name): \(.bucket)"')"
if [ -n "$not_green" ]; then
  { printf 'ship: checks not green, not merging:\n'; printf '%s\n' "$not_green"; } >&2
  exit 1
fi

printf 'ship: all checks green, squash-merging\n'
gh pr merge "$pr_url" --squash --match-head-commit "$head_sha"

# Clean up: leave the branch, delete it locally and on the remote.
git fetch --quiet origin "$BASE_BRANCH"
git switch --detach "$base_ref"
git branch -D "$branch"
git push origin --delete "$branch"
printf 'ship: merged and cleaned up %s\n' "$branch"
