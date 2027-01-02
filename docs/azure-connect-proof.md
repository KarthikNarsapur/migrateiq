# Proof: does Azure accept a note from AWS with our own audience?

Step 0 of `azure-connect-design.md`. The owner does it once, in about 30 minutes, with an own AWS account and an own Azure account. It costs
nothing. It changes two things: one setting in the AWS account, which stays on because the feature needs it, and one test application in Azure,
which the last step deletes. The application gets no right on any subscription.

The notes and the Azure token stay inside AWS CloudShell. No step shows them. Never paste one anywhere.

## 1. In AWS CloudShell

Sign in to the AWS console, not as the root user. Choose the Region Mumbai, open CloudShell and paste:

```bash
aws iam enable-outbound-web-identity-federation || aws iam get-outbound-web-identity-federation-info
cat > ~/note.sh <<'END'
# note AUDIENCE: a signed note from AWS for five minutes
note() {
  aws sts get-web-identity-token --region ap-south-1 --audience "$1" --signing-algorithm RS256 --duration-seconds 300 --query WebIdentityToken --output text
}
END
. ~/note.sh
note migrateiq-proof-right | python3 -c '
import base64, json, sys
part = sys.stdin.read().split(".")[1]
claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
print("ISSUER=%s\nSUBJECT=%s\nAUDIENCE=%s" % (claims["iss"], claims["sub"], "".join(claims["aud"])))'
```

The first command says that it is already on when you run it a second time. The end shows three lines: `ISSUER=`, `SUBJECT=` and `AUDIENCE=`. Copy
these three lines for step 2. They hold your AWS account ID, so do not post them in public.

## 2. In Azure Cloud Shell (Bash)

Paste the three lines from step 1 and press Enter. Then paste:

```bash
APP=$(az ad app create --display-name migrateiq-proof --sign-in-audience AzureADMyOrg --query appId -o tsv)
az ad sp create --id "$APP" -o none
az ad app federated-credential create --id "$APP" -o none --parameters "{\"name\":\"proof\",\"issuer\":\"$ISSUER\",\"subject\":\"$SUBJECT\",\"audiences\":[\"$AUDIENCE\"]}"
printf 'DIRECTORY=%s\nAPPLICATION=%s\n' "$(az account show --query tenantId -o tsv)" "$APP"
```

Copy the two lines at the end, `DIRECTORY=` and `APPLICATION=`.

## 3. In AWS CloudShell again

Wait two minutes. Paste the two lines from step 2 and press Enter. Then paste:

```bash
. ~/note.sh
try() {
  note "$1" | python3 -c '
import json, sys, urllib.error, urllib.parse, urllib.request
directory, application = sys.argv[1:]
form = {"client_id": application, "grant_type": "client_credentials", "scope": "https://management.azure.com/.default",
        "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer", "client_assertion": sys.stdin.read().strip()}
url = "https://login.microsoftonline.com/%s/oauth2/v2.0/token" % directory
try:
    answer = json.load(urllib.request.urlopen(url, urllib.parse.urlencode(form).encode(), timeout=30))
    print("ACCEPTED" if answer.get("access_token") else "no token")
except urllib.error.HTTPError as error:
    answer = json.load(error)
    print("REFUSED", error.code, answer.get("error"), answer.get("error_codes"))' "$DIRECTORY" "${2:-$APPLICATION}"
}
for A in migrateiq-proof-right migrateiq-proof-wrong api://AzureADTokenExchange; do printf '%s: ' "$A"; try "$A"; done
printf 'unknown application: '; try migrateiq-proof-right "$(python3 -c 'import uuid; print(uuid.uuid4())')"
```

| Line | Must be | Meaning |
|---|---|---|
| `migrateiq-proof-right` | `ACCEPTED` | Azure accepts our own audience, so option (b) works |
| `migrateiq-proof-wrong` | `REFUSED` | The code of another connection does not get in |
| `api://AzureADTokenExchange` | `REFUSED` | A note without a code does not get in |
| `unknown application` | `REFUSED` | An application ID that the directory does not have |

If the first line is `REFUSED`, wait five minutes and paste the line that begins with `for` again. Azure needs time to know a new application. If it
stays `REFUSED`, the number behind it says why, and we look at plan B.

**Write down everything behind each `REFUSED`:** the HTTP status, the word (for example `invalid_client`) and the numbers. They are the real codes
for a wrong trust and for a wrong application ID, which we do not know yet. With them, the set `REFUSING` in
`backend/src/migrateiq/services/azure_access.py` must be checked before anything is switched on: a code may be in it only if a mistake in our own
settings (audience or role) can never cause it. The second line is such a mistake, so its word must not be in the set.

## 4. Clean up, in Azure Cloud Shell

```bash
az ad app delete --id "$(az ad app list --filter "displayName eq 'migrateiq-proof'" --query '[].appId' -o tsv)"
```

Send Claude the four result lines, and from step 1 only whether the issuer looks like `https://` with a host name and nothing after it.
