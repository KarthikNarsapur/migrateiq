set -u
export AZURE_CORE_ONLY_SHOW_ERRORS=true
AGAIN='You can run the commands again: nothing is made twice.'
UUID='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'

stop() {
  printf '\nStopped: %s\n' "$1" >&2
  exit 1
}

# The Enter after pasting can answer a question with nothing: ask again.
ask() {
  ANSWER=''
  while [ -z "$ANSWER" ]; do
    read -r -p "$1" ANSWER || stop "No answer. $2"
  done
}

# The role in one subscription: its ID, how many permissions for data and how many exceptions it has (we ask for none),
# where it can be used, what it allows.
find_role() {
  ROLE=''
  ROLE=$(az role definition list --name "$ROLE_NAME" --custom-role-only true --scope "/subscriptions/$1" \
    --query "[].[name, length(permissions[].dataActions[]), length(permissions[].notActions[]), join(' ', assignableScopes), join(' ', sort(permissions[].actions[]))]" -o tsv)
}

TENANT=$(az account show --query tenantId -o tsv) || stop 'Azure did not answer. Sign in with az login, then run the commands again.'
[[ "$TENANT" =~ $UUID ]] || stop 'Azure gave no directory ID.'
LIST=$(az account list --query "[?state=='Enabled' && tenantId=='$TENANT' && (homeTenantId || tenantId)=='$TENANT'].[id, name]" -o tsv) ||
  stop 'Your subscriptions could not be read.'
IDS=() TITLES=()
printf '\nDirectory %s\nYour subscriptions:\n' "$TENANT"
while IFS=$'\t' read -r ID TITLE; do
  [[ "$ID" =~ $UUID ]] || continue
  IDS+=("$ID") TITLES+=("${TITLE//[[:cntrl:]]/}")
  printf '%4s  %s  %s\n' "${#IDS[@]}" "$ID" "${TITLE//[[:cntrl:]]/}"
done <<< "$LIST"
[ "${#IDS[@]}" -gt 0 ] || stop 'You see no enabled subscription in this directory.'
