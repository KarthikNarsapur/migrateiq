
printf '\nMigrateIQ gets a role that can only read, in the subscriptions that you choose.\n'
ask 'Type their numbers with spaces between them, or the word all: ' 'Nothing was changed.'
[ "$ANSWER" = all ] && ANSWER=$(seq -s ' ' "${#IDS[@]}")
PICKED=() CHOSEN=''
read -r -a NUMBERS <<< "${ANSWER//,/ }"
for NUMBER in "${NUMBERS[@]}"; do
  [[ "$NUMBER" =~ ^[1-9][0-9]{0,3}$ ]] && [ "$NUMBER" -le "${#IDS[@]}" ] || stop 'That is not a number in the list. Nothing was changed.'
  PICKED+=("${IDS[NUMBER - 1]}")
  CHOSEN="$CHOSEN  ${IDS[NUMBER - 1]}  ${TITLES[NUMBER - 1]}"$'\n'
done
[ "${#PICKED[@]}" -gt 0 ] || stop 'You chose no subscription. Nothing was changed.'
printf '\nYou chose %s:\n%s' "${#PICKED[@]}" "$CHOSEN"
ask 'Type yes to give MigrateIQ the role there: ' 'Nothing was changed.'
[ "$ANSWER" = yes ] || stop 'Nothing was changed.'

# Azure can need some time before it knows everywhere what was just made. A missing right does not come with time.
again() {
  for TRY in 1 2 3 4 5 6; do
    OUT=$(az "$@" 2>&1) && return 0
    case "$OUT" in *AuthorizationFailed* | *'nsufficient privileges'*) break ;; esac
    [ "$TRY" = 6 ] || sleep 10
  done
  printf '%s\n' "$OUT" >&2
  return 1
}

printf '\n1. The application %s\n' "$APP_NAME"
APP=$(az ad app list --filter "displayName eq '$APP_NAME'" --query '[].[appId, length(passwordCredentials), length(keyCredentials)]' -o tsv) ||
  stop "The applications could not be read. $AGAIN"
if [ -z "$APP" ]; then
  APP_ID=$(az ad app create --display-name "$APP_NAME" --sign-in-audience AzureADMyOrg --query appId -o tsv) ||
    stop 'The application could not be made. You need the right to register applications in this directory.'
else
  CLEAN=$'^[0-9a-f-]{36}\t0\t0$'
  [[ "$APP" =~ $CLEAN ]] ||
    stop 'There is more than one application with this name, or it has a password or a certificate, which we never make. Delete it in Microsoft Entra ID, App registrations. Then add a new connection in MigrateIQ and run its commands.'
  APP_ID=${APP%%$'\t'*}
fi
[[ "$APP_ID" =~ $UUID ]] || stop 'Azure gave no application ID.'

printf '2. Its identity in this directory\n'
SP_ID=$(az ad sp list --filter "appId eq '$APP_ID'" --query '[].id' -o tsv) || stop "The identity could not be read. $AGAIN"
if [ -z "$SP_ID" ]; then
  again ad sp create --id "$APP_ID" --query id -o tsv || stop "The identity could not be made. $AGAIN"
  SP_ID=$OUT
fi
[[ "$SP_ID" =~ $UUID ]] || stop "Azure gave no ID for the identity. $AGAIN"

printf '3. Whom the application trusts: only MigrateIQ, only for this connection\n'
TRUST=$(az ad app federated-credential list --id "$APP_ID" --query "[].[issuer, subject, join(' ', audiences)]" -o tsv) ||
  stop "The trust could not be read. $AGAIN"
if [ -z "$TRUST" ]; then
  again ad app federated-credential create --id "$APP_ID" --parameters "$CREDENTIAL" || stop "The trust could not be made. $AGAIN"
elif [ "$TRUST" = "$ISSUER"$'\t'"$SUBJECT"$'\t'"$AUDIENCE" ]; then
  :
else
  stop 'The application trusts something else. Delete it in Microsoft Entra ID, App registrations. Then add a new connection in MigrateIQ and run its commands.'
fi

printf '4. The role %s\n' "$ROLE_NAME"
# What is in ROLE decides: nothing to do, or make the role, or give an older one the same permissions and the missing subscriptions.
save_role() {
  local ACTIONS_NOW SCOPES_NOW DATA EXCEPT SCOPES CHANGED ID SCOPE JSON
  ROLE_ID='' DATA=0 EXCEPT=0 SCOPES_NOW='' ACTIONS_NOW='' CHANGED='' SCOPES=() JSON=''
  if [ -n "$ROLE" ]; then
    IFS=$'\t' read -r ROLE_ID DATA EXCEPT SCOPES_NOW ACTIONS_NOW <<< "$ROLE"
    [[ "$ROLE_ID" =~ $UUID ]] || stop 'Azure gave no ID for the role.'
    read -r -a SCOPES <<< "$SCOPES_NOW"
  fi
  if [ "$DATA$EXCEPT" = 00 ] && [ "$ACTIONS_NOW" = "$ACTIONS" ]; then
    :
  else
    CHANGED=yes
    if [ -n "$ROLE_ID" ]; then
      printf '   This role exists with other permissions than ours:\n'
      printf '     %s\n' "${ACTIONS_NOW//[[:cntrl:]]/}"
      [ "$DATA$EXCEPT" = 00 ] || printf '     and permissions for data, or exceptions\n'
      printf '   It is set back to our %s permissions, for every connection that uses it.\n' "$(wc -w <<< "$ACTIONS")"
      ask '   Type yes to change it: ' "The role was not changed. $AGAIN"
      [ "$ANSWER" = yes ] || stop "The role was not changed, and no subscription got it now. $AGAIN"
    fi
  fi
  for ID in "${PICKED[@]}"; do
    case " ${SCOPES[*]} " in
      *" /subscriptions/$ID "*) ;;
      *) SCOPES+=("/subscriptions/$ID") CHANGED=yes ;;
    esac
  done
  [ -n "$CHANGED" ] || return 0
  for SCOPE in "${SCOPES[@]}"; do
    [[ "$SCOPE" =~ ^/[A-Za-z0-9/._()-]+$ ]] || stop 'The role is used in a place that these commands cannot write. Add the subscriptions to its assignable scopes yourself, then run the commands again.'
    JSON="$JSON,\"$SCOPE\""
  done
  JSON="$ROLE_JSON,\"AssignableScopes\":[${JSON#,}]"
  if [ -n "$ROLE_ID" ]; then
    printf '   It exists. It gets our permissions and the missing subscriptions.\n'
    az role definition update -o none --role-definition "{\"id\":\"/subscriptions/${PICKED[0]}/providers/Microsoft.Authorization/roleDefinitions/$ROLE_ID\",\"roleName\":\"$ROLE_NAME\",$JSON}"
  else
    ROLE_ID=$(az role definition create --query name -o tsv --role-definition "{\"Name\":\"$ROLE_NAME\",$JSON}")
  fi
}
find_role "${PICKED[0]}" || stop "The roles in subscription ${PICKED[0]} could not be read. $AGAIN"
if [ -n "$ROLE" ]; then
  save_role || stop "The role could not be changed. You must be Owner or User Access Administrator of every subscription that already uses it. $AGAIN"
elif save_role; then
  :
else
  # Its name can exist only once in a directory. It may be there for other subscriptions only.
  for ID in "${IDS[@]}"; do
    find_role "$ID" || continue
    [ -z "$ROLE" ] || break
  done
  [ -n "$ROLE" ] || stop "The role could not be made. You must be Owner or User Access Administrator of each subscription that you chose. If Azure says that the name exists, the role belongs to a subscription that you cannot see: ask its owner. $AGAIN"
  save_role || stop "The role could not be changed. You must be Owner or User Access Administrator of every subscription that already uses it. $AGAIN"
fi
[[ "$ROLE_ID" =~ $UUID ]] || stop "Azure gave no ID for the role. $AGAIN"

printf '5. The role for this application, in each subscription\n'
for ID in "${PICKED[@]}"; do
  THERE=$(az role assignment list --scope "/subscriptions/$ID" --assignee-object-id "$SP_ID" --fill-principal-name false \
    --query "[?ends_with(roleDefinitionId, '/$ROLE_ID')].id" -o tsv) || stop "The rights in subscription $ID could not be read. $AGAIN"
  if [ -z "$THERE" ]; then
    again role assignment create -o none --scope "/subscriptions/$ID" --assignee-object-id "$SP_ID" --assignee-principal-type ServicePrincipal \
      --role "/subscriptions/$ID/providers/Microsoft.Authorization/roleDefinitions/$ROLE_ID" ||
      stop "The role could not be given in subscription $ID. You must be Owner or User Access Administrator there. $AGAIN"
  fi
  printf '   %s\n' "$ID"
done

printf '\nDone. Paste these two IDs into the MigrateIQ page:\n\n  Directory ID:    %s\n  Application ID:  %s\n\n' "$TENANT" "$APP_ID"
