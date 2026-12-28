
APP_ID=$(az ad app list --filter "displayName eq '$APP_NAME'" --query '[].appId' -o tsv) || stop "The applications could not be read. $AGAIN"
SP_ID=''
if [ -n "$APP_ID" ]; then
  [[ "$APP_ID" =~ $UUID ]] || stop 'There is more than one application with this name. Delete them in Microsoft Entra ID, App registrations.'
  SP_ID=$(az ad sp list --filter "appId eq '$APP_ID'" --query '[].id' -o tsv) || stop "The identity could not be read. $AGAIN"
  printf '\nThis removes the application %s and its rights in the subscriptions above.\n' "$APP_NAME"
else
  printf '\nThis directory has no application %s. Only the role %s is removed, if nothing uses it.\n' "$APP_NAME" "$ROLE_NAME"
fi
ask 'Type yes to go on: ' 'Nothing was changed.'
[ "$ANSWER" = yes ] || stop 'Nothing was changed.'

# One subscription that cannot be read or changed must not keep the application alive.
printf '\n1. The rights in the subscriptions\n'
LEFT=()
if [ -n "$SP_ID" ]; then
  for ID in "${IDS[@]}"; do
    FAILED=''
    RIGHTS=$(az role assignment list --all --subscription "$ID" --assignee-object-id "$SP_ID" --fill-principal-name false --query '[].id' -o tsv) || FAILED=yes
    while read -r RIGHT; do
      [ -n "$RIGHT" ] || continue
      if az role assignment delete --ids "$RIGHT"; then printf '   %s\n' "$ID"; else FAILED=yes; fi
    done <<< "$RIGHTS"
    [ -z "$FAILED" ] || LEFT+=("$ID")
  done
fi

printf '2. The application\n'
if [ -n "$APP_ID" ]; then
  az ad app delete --id "$APP_ID" || stop "The application could not be deleted, so MigrateIQ can still sign in. You must be its owner or an administrator of the directory. $AGAIN"
fi

printf '3. The role %s\n' "$ROLE_NAME"
ROLE_LEFT=''
for ID in "${IDS[@]}"; do
  find_role "$ID" || { ROLE_LEFT=yes; continue; }
  [ -n "$ROLE" ] || continue
  ROLE_LEFT=''
  az role definition delete --name "${ROLE%%$'\t'*}" --custom-role-only true --scope "/subscriptions/$ID" || ROLE_LEFT=yes
  break
done

if [ -n "$APP_ID" ]; then
  printf '\nThe application is deleted: MigrateIQ can no longer sign in through this connection.\n'
else
  printf '\nThere was no application of this connection in this directory. If you expected it, check that this is the right directory.\n'
fi
if [ "${#LEFT[@]}" -gt 0 ]; then
  printf '\nThe rights in these subscriptions could not be read or removed:\n'
  printf '  %s\n' "${LEFT[@]}"
  printf 'If this connection had the role there, our last access can still work there for up to 90 minutes. An Owner or User Access Administrator can remove what is left: in the Azure portal, open the subscription, Access control (IAM), Role assignments, and delete the entry "Identity not found" with the role %s. Nobody can use that entry any more.\n' "$ROLE_NAME"
fi
if [ -n "$ROLE_LEFT" ]; then
  printf '\nThe role %s is still there, or could not be checked. Another connection can be using it, you may lack the right to delete it (Owner or User Access Administrator in every subscription that it is for), or Azure needs some minutes. By itself it gives access to nobody. To delete it, run the commands again later.\n' "$ROLE_NAME"
fi
[ "${#LEFT[@]}" = 0 ] && [ -z "$ROLE_LEFT" ] || exit 1
printf '\nDone. Nothing of this connection is left in the subscriptions above.\n'
