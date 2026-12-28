
APP_ID=$(az ad app list --filter "displayName eq '$APP_NAME'" --query '[].appId' -o tsv) || stop "The applications could not be read. $AGAIN"
SP_ID=''
if [ -n "$APP_ID" ]; then
  [[ "$APP_ID" =~ $UUID ]] || stop 'There is more than one application with this name. Delete them in Microsoft Entra ID, App registrations.'
  SP_ID=$(az ad sp list --filter "appId eq '$APP_ID'" --query '[].id' -o tsv) || stop "The identity could not be read. $AGAIN"
  printf '\nThis removes the application %s and its rights in the subscriptions above.\n' "$APP_NAME"
else
  printf '\nThis directory has no application %s. Only the role %s is removed, if nothing uses it.\n' "$APP_NAME" "$ROLE_NAME"
fi
read -r -p 'Type yes to go on: ' ANSWER || ANSWER=''
[ "$ANSWER" = yes ] || stop 'Nothing was changed.'

printf '\n1. The rights in the subscriptions\n'
if [ -n "$SP_ID" ]; then
  for ID in "${IDS[@]}"; do
    RIGHTS=$(az role assignment list --all --subscription "$ID" --assignee-object-id "$SP_ID" --fill-principal-name false --query '[].id' -o tsv) ||
      stop "The rights in subscription $ID could not be read. $AGAIN"
    while read -r RIGHT; do
      [ -n "$RIGHT" ] || continue
      az role assignment delete --ids "$RIGHT" || stop "A right in subscription $ID could not be removed. You must be Owner or User Access Administrator there. $AGAIN"
      printf '   %s\n' "$ID"
    done <<< "$RIGHTS"
  done
fi

printf '2. The application\n'
if [ -n "$APP_ID" ]; then
  az ad app delete --id "$APP_ID" || stop "The application could not be deleted. $AGAIN"
fi

printf '3. The role %s\n' "$ROLE_NAME"
for ID in "${IDS[@]}"; do
  find_role "$ID"
  [ -n "$ROLE" ] || continue
  az role definition delete --name "${ROLE%%$'\t'*}" --custom-role-only true --scope "/subscriptions/$ID" ||
    stop 'MigrateIQ has no access any more. Only the role is still there: another connection uses it, or Azure needs some minutes. By itself it gives access to nobody. To delete it, run the commands again later.'
  break
done
if [ -n "$APP_ID" ]; then
  printf '\nDone. MigrateIQ has no access through this connection any more.\n'
else
  printf '\nNothing of this connection is in this directory. If you expected it, check that this is the right directory.\n'
fi
