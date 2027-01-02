# Stage 6 design: connecting Azure

Status: **approved by the owner on 2026-12-28**: option (b), the four permission changes of section 4, the custom role, and about 1 USD more a
month. The owner reviews and applies the permission changes by hand. Plan B, if step 0 fails, needs a new decision. It follows `aws-connect-design.md` (the AWS version of this feature) and says only what is different.

## Summary for the owner

**What the customer does.** On our page they choose **Connect Azure**, copy a block of commands into Azure Cloud Shell, and paste two IDs back. The commands make a read-only identity for us in *their* Azure. They click **Test connection**, then **Read my subscriptions**. The rest is as with an uploaded file. File upload stays.

**What we can see.** Only the subscriptions they choose: names, sizes and states of servers, disks, databases and storage accounts, use figures, and last month's costs.
**What we cannot do:** change anything, or read files, database contents, passwords or keys.

**No password exists.** The customer gives us none and we store none. For each reading AWS gives us a signed note that says "this is MigrateIQ's Azure reader, for connection X", valid for 5 minutes. Azure checks the note and lets us in for 60 to 90 minutes.

**What it costs us.** About 1 USD a month (estimate, section 4) and about 0.02 USD for each reading. This is below the 2 USD limit.

**What needs you.**
1. A 30-minute proof with your own Azure and AWS accounts, **before we build the sign-in** (section 5, step 0).
2. Later, one change in `infra/bootstrap` that you review and apply: a new role, one more statement in the boundary, one in the pipeline's rights.
3. Answers to the four questions in section 6.

**The one open point.** Microsoft documents that Azure accepts these notes from AWS. It does not clearly say that the "for connection X" part may be our own text. Others report that it works. Step 0 proves it, and there is a plan B that costs nothing.

## 1. Options

| Option | Secret stored? | What stops customer A from using customer B's Azure? | Verdict |
|---|---|---|---|
| (a) One application of ours for all customers, with admin consent | None if it uses the same AWS notes | Nothing in Azure: every customer trusts the same application, so our code alone must prove who owns what. Anyone can type a tenant ID into the consent answer | No. It also needs our own Entra tenant, and a verified publisher to look trustworthy. Fewest clicks for the customer |
| **(b) The customer makes an application that trusts our AWS role** | **None** | **Azure itself: the trust names one connection** | **Recommended** |
| (c) The customer gives us a client secret | Yes, one for each customer, for months | Knowing the secret | No. A leak of our database would open every customer |
| (d) Azure Lighthouse | None | Our code alone, as in (a) | No. Needs our own Azure tenant, allows no custom roles, and its cost view is documented for partners at retail prices |

A managed identity instead of an application is a variant of (b) for companies that forbid application registrations. Our side would be the same. We add it when a customer asks.

### What Azure must trust, and who signs our note

Azure compares three values with the note, exactly and with upper and lower case. Wildcards are not allowed.

| Value | Ours | Why |
|---|---|---|
| Issuer | The address that AWS gives our account | Azure fetches the public keys from there |
| Subject | The ARN of our new role `migrateiq-azure-reader-dev` | Only that role can get such a note. It is the same for all customers |
| Audience | `migrateiq-dev-azure-<random code of this connection>` | **This is our external ID** |

| Who could sign | Result |
|---|---|
| **AWS IAM outbound identity federation** (`sts:GetWebIdentityToken`) | **Chosen.** No key of ours. It signs with RS256, the only method that Microsoft supports, and lets us set the audience and a life of 60 seconds to 1 hour. Microsoft has a guide for AWS to Entra that uses it |
| Cognito identity pool | Possible according to blogs, but the audience is always the ID of the pool, and it is one more system |
| Our own issuer with a KMS key | Possible: 1 USD a month for the key, and two public files on our website. Whoever controls the website could then pretend to be us at every customer |

**Plan B, if Azure refuses our own audience text.** We use Microsoft's standard audience `api://AzureADTokenExchange`, and the commands write the code of the connection into the *description* of each role assignment. After signing in we read those first, and read a subscription only if the code is there. This is weaker, because our code checks it and not Azure. It needs one more read permission.

## 2. Azure permissions and steps

### The role

**Default: a custom role `MigrateIQ Inventory Reader`** with only these permissions, given on each chosen subscription. All are read permissions, there is no `*`, and `dataActions` is empty, so files and database contents are out of reach:

- `Microsoft.Resources/subscriptions/read`, `Microsoft.ResourceGraph/resources/read`, `Microsoft.Insights/metrics/read`, `Microsoft.CostManagement/query/read`
- `Microsoft.Compute/`: `virtualMachines/read`, `virtualMachineScaleSets/read`, `disks/read`, `skus/read`
- `Microsoft.Sql/`: `servers/read`, `servers/databases/read`, `servers/elasticPools/read`, `managedInstances/read`; `Microsoft.SqlVirtualMachine/sqlVirtualMachines/read`
- `flexibleServers/read` of `Microsoft.DBforPostgreSQL/` and `Microsoft.DBforMySQL/`; `storageAccounts/read` and `storageAccounts/blobServices/read` of `Microsoft.Storage/`

**Alternative: the built-in role Reader.** It is simpler and enough for everything, costs included. It can also read all other settings in the subscription, for example old deployments, where people sometimes leave passwords. Our code works with both roles. The names above are in Microsoft's lists. That together they are enough, above all for costs, must be shown in the real test.

Costs can still be hidden: in an Enterprise Agreement the administrator must allow **AO view charges**. The result then says so, as today.

### What the customer does

They need the right to register an application (all users have it unless the company switched it off) and the role **Owner** or **User Access Administrator** on the subscriptions.

1. On our page: enter a label. The page shows the commands, with our three values already in them.
2. Open Azure Cloud Shell (Bash) and paste. The commands list the subscriptions and ask which ones, show the choice and ask for `yes`, and then: `az ad app create`, `az ad sp create`, `az ad app federated-credential create`, `az role definition create` (if the role is there, they only add the missing subscriptions; if its permissions are not ours, they ask for `yes` before they set them back, for all connections that use it), and `az role assignment create` for each subscription. They end by showing two IDs.
3. Paste the **directory ID** and the **application ID** into our page and click **Test connection**. Azure can need up to 10 minutes. The page says so.
4. The page says how many subscriptions we can see. The customer compares the number and clicks **Read my subscriptions**.

To add or remove a subscription they add or remove the role assignment. There is nothing to change on our side. If they delete the application of a connection that has worked, they need a new connection: a new application has another ID.

**To remove us:** the page gives the commands. First the role assignments, which ends our access within about 10 minutes, then the application, then the custom role. A subscription that cannot be read or changed does not stop them: the application is always deleted, which ends our sign-in, and they list what is left. This works without us. **Disconnect** on our page deletes our record, but only the customer can delete what is in their Azure.

## 3. Threats and answers

| Threat | Answer |
|---|---|
| **Customer A enters the IDs of customer B** (these IDs are not secret) | Each connection gets a random code of 122 bits, made by us, never taken from a request and never changed. The note for A holds A's code, and B's application trusts only B's code, so Azure refuses. Whoever set up the trust had to hold rights in that Azure and had our commands for this very connection. We never ask for a note without a code, so the AWS test "does it also work without?" is not needed |
| Somebody else in our AWS account asks for such a note | Role policy and boundary allow it to the Azure reader role only, for `migrateiq-dev-azure-*`, RS256 and at most 300 seconds. The AWS reader cannot get one |
| A stolen Azure token | It works from anywhere until it ends, and we cannot cancel it. So: only in memory, handed to the reading process by a pipe and not by a setting, never stored, queued or logged. It can only read, and removing the role assignment stops it within about 10 minutes |
| We are tricked into calling another address (SSRF) | Two fixed hosts in code: `login.microsoftonline.com` and `management.azure.com`. Both IDs must have the exact form of a GUID, so `common` or a path cannot get in. Redirects are not followed. Links to a next page are already checked by the script |
| Another tenant's connection in MigrateIQ | Stored under `TENANT#<tenant>`, 404 for a foreign ID, and the reader loads the record again. As for AWS |
| Logs | No directory, application or subscription ID, code, token or answer of Azure. Only our own error codes and the correlation ID |
| Subscription IDs | **Not stored.** Azure gives the list at each reading. We keep the *number* found by the last test. In the file they are replaced, as today |
| Disconnect during a reading | The record is read again just before we sign in. A running reading ends within 14 minutes |
| Hammering | The limits of AWS, shared between both kinds: 10 connections, 10 tests an hour, 5 readings a day, 1 reading at a time for each connection. The alarm on repeated refusals counts Azure too |
| Azure's limit of 600 cost requests an hour for the whole tenant | The script stays below it. If it is used up, the reading fails with "try again in an hour" |

**Risks that stay**, as for AWS: somebody could send *their* commands to a victim by email (the commands say "only run this if you copied it yourself from your own MigrateIQ account"); whoever controls our deployment pipeline controls the reader; connections made on dev must be made again for production, because the role is a different one. New here: if the customer gives our identity more rights than we ask, we cannot give them up as we do in AWS. Our code can still send only the six kinds of request on its list.

## 4. What changes in our system

**API: no new route.** `POST /connections` also takes `{"kind": "azure", "label"}` and answers with the code. The first `POST /connections/{id}/test` of an Azure connection takes `{directory_id, application_id}`. They can be replaced until the connection works. The names avoid `tenant_id` on purpose: that word is reserved for our own tenants (rule 1). List, read and delete stay. Two request models of API Gateway change.

**Data: no new table, bucket or key.** The record holds kind, label, code, the two IDs, state, dates and the number of subscriptions.

**Functions: two new ones**, `azure-reader` (14 minutes, 1,769 MB) and `azure-connection-test` (1 minute), one handler, with a queue each, as for AWS. They have a role of their own, so that a mistake in one reader cannot reach the customers of the other. The file goes to `incoming/`, then through the malware scan and the existing worker. After the reading the page asks for the AWS Region, as after an upload.

**The script as a library.** `migrateiq_collect_azure.py` runs in a new process with an empty environment and an empty folder. A small starter of ours replaces only its sign-in (`Azure._sign_in`, today the Azure CLI) with the token from the pipe. It cannot renew it, and 14 minutes need no renewal.

**Time: 100 subscriptions and 5,000 servers fit, with little to spare.** The script reads 4 subscriptions at once (PR 1). Its own speed limits count for all of them together, and the limit on lists alone needs about 7 minutes. Measured with a simulated Azure: 7.3 minutes with answers in 0.2 seconds (8.5 when it read one subscription after the other), and 11.2 with slow answers: costs 4 seconds, sizes 5, metrics 0.8, lists 0.6 (37.9 before). The memory was 76 MiB, with full metrics and answers in 0.2 seconds. **Slow answers leave under one minute of our 12.** A real Azure has not been measured. If it is too slow, the reading ends with a clear text: connect fewer subscriptions, or use the script. We do not keep half-read data between functions, because it holds Azure's own IDs.

**Our AWS permissions** (bootstrap, applied by the owner):
1. Outbound identity federation for the account: switched on by hand in step 0 and left on, not in Terraform. It gives our issuer address. If that address ever changed, every connection would stop working.
2. Role `migrateiq-azure-reader-dev`: a copy of the AWS reader's role for its own two queues and logs, with `sts:GetWebIdentityToken` (conditions as in section 3) in place of `sts:AssumeRole`. With the boundary and `prevent_destroy`, and a name that the pipeline cannot change.
3. Boundary: one allow of `sts:GetWebIdentityToken` for this role only, with the same conditions. Resource `*`, as in Microsoft's example. The boundary has 4,592 of 6,144 characters, and this adds about 390 (measured with our own test).
4. Pipeline: `iam:PassRole` for this role, to Lambda only. The check of `migrateiq-apigw-cloudwatch` (rule 3) is repeated.

**Cost a month (estimates):** four alarms 0.40 USD; two more queues about 0.50 USD, because Lambda asks an empty queue all the time; in total about 1 USD. No price for the AWS notes is known to us (unverified). For the customer: nothing, or cents for metrics above one million requests.

### The contract

An AWS connection does not change in any way. An Azure one:

| Call | Body | Answer |
|---|---|---|
| `POST /connections` | `{"kind": "azure", "label"}` | 201, the connection. 400 `azure_not_available` where Azure is switched off. 409 `too_many_connections` |
| `POST /connections/{id}/test` | `{"directory_id", "application_id"}`, or `{}` to test again with the stored ones | 202, the connection, `TESTING`. 400 `ids_missing` for `{}` without stored ones, 400 `invalid_ids`, 409 `ids_fixed` for other IDs once it was `CONNECTED` |
| `GET`, `DELETE`, `POST .../assessments` | As for AWS | As for AWS |

Where Azure is switched off, `POST .../test` and `POST .../assessments` of an Azure connection answer 400 `azure_not_available` too. Listing and
deleting still work. If two calls change the same connection at once, one of them gets 409 `conflict` and changes nothing.

A connection in an answer: `connection_id`, `kind` (`"azure"`; an AWS connection has no such field), `external_id` (a random UUID made by us),
`label`, `status`, `created_at`, `tested_at`, `problem`, `directory_last4` and `application_last4` (null until the first test), and `subscriptions`
(the number found by the last good test, or null). There is no `account_last4`.

`problem` is null or one of: `azure_refused` (wrong IDs, or the trust is missing or different), `no_subscriptions` (signed in, but no role on
any subscription), `account_too_large` (more than 100 subscriptions), `try_again`. After `try_again` the status is `UNTESTED`, after the others
`REFUSED`, as for AWS. For now a missing or different trust gives `try_again` (section 5, "Settled in PR 4").

The page makes the commands from `external_id` and two public values in `/config.json`: `azureIssuer` (an `https://` address) and `azureReaderRoleArn`.
Without both, the page shows no Azure connection. The audience is `migrateiq-<environment>-azure-<external_id>`, and the environment is the end of
the role's name.

## 5. Work

**Step 0, the proof (owner, about 30 minutes, no code).** In AWS CloudShell, signed in with a role and not as root: switch on the federation and ask for a note with our own audience text. In a test Azure: an application that trusts it. Three checks: the right text gets in, another text is refused, and Microsoft's standard text is refused. The exact commands are in `azure-connect-proof.md`. If the first fails, plan B.

| PR | Content | Needs | Protected or owner |
|---|---|---|---|
| 1 | Script reads 4 subscriptions at once, measured with 100 subscriptions and 5,000 servers | - | No |
| 2 | Connection records and API for Azure, tests for other tenants first | - | No |
| 3 | Page: commands, two IDs, removal. Switched off | Fields of PR 2 | No |
| 4 | Sign-in, starter and reader service, against a fake Entra and a fake Azure | Step 0 | No |
| 5 | Bootstrap: role, boundary, pass-role, with policy tests | Step 0 | **Yes: owner reviews, merges, applies** |
| 6 | The two functions, queues, alarms, gateway models. Then switch on the page | 2, 4, 5 applied | No |

PRs 1, 2 and 3 can start at once, and 4 and 5 together after step 0. The issuer address reaches the deployment as a GitHub variable, not in the code.

**Tests without Azure:** another tenant's connection is a 404; a code in the request is refused; IDs that are no GUID are refused; only the two hosts are ever called, and a redirect is not followed; the token is in no log line, setting, file or queue; two customers one after the other share nothing; a time limit ends clearly; the permissions in the commands match the script's list of requests; the policies allow no other audience, role or life.

**Tests with a real Azure (owner, a small subscription):** connect with the custom role; compare the result with the script's file for the same subscriptions; connect a second MigrateIQ tenant with the IDs of the first, which must fail; remove the role and see the access end; then a security test.

### How PR 4 does it, and what PRs 5 and 6 need

PR 4 is switched off: no function runs `azure_handler`, and it refuses to run without `AZURE_AUDIENCE_PREFIX`. The proof of step 0 is still to be done by
the owner, and nothing may be switched on before it.

**Settled in PR 4:**
- The handler is `migrateiq.handlers.account_reader.azure_handler`. Everything around the sign-in is the code of the AWS reader
  (`services/account_reading.py`). Only `services/azure_reading.py` and `services/azure_access.py` are for Azure.
- The function itself exchanges the note for a token, only at `login.microsoftonline.com`. All requests to `management.azure.com`, the count of a
  test included, are made by the public script in its own process. So its `ALLOWED_CALLS` is the only list.
- The script now ends with a code of its own when there is no enabled subscription (3), when there is too much for the file (4) and when the cost
  requests of the hour are used up (5). They become `no_subscriptions`, `account_too_large` and `try_again`.
- A token with less than 15 minutes left is not used (`try_again`), because it cannot be renewed.
- The process of the script gets no setting of ours except `LD_LIBRARY_PATH`, `SSL_CERT_FILE` and `SSL_CERT_DIR`, if Lambda has them, and `HOME`,
  its empty folder.
- **Only Entra's `unauthorized_client` (no such application in the directory) counts as `azure_refused`.** `invalid_client` and the other codes can
  also come from a wrong audience or role in our own settings, and would then set every healthy connection to `REFUSED`. They give `try_again`, and
  `azure_sign_in_failed` is logged as an error with the HTTP status and the code. No access is given either way. The price: a customer who removed
  the trust sees `try_again`, and the connection stays `CONNECTED`. Before the page is switched on, `REFUSING` in `services/azure_access.py` must
  be checked against the real codes of step 0.
- The test counts at most 100 subscriptions, the limit of the script. More give `account_too_large`, so no reading is used up for nothing.
- `azure_refused` and `no_subscriptions` during a reading also set the connection to `REFUSED`. Only `azure_refused` is logged as
  `connection_refused`. `web_identity_token_failed` is logged when AWS gives no note: that is our fault, and the customer sees `try_again`.

**PR 5, bootstrap (protected; the owner reviews, merges and applies):**

| What | Exactly |
|---|---|
| Role `migrateiq-azure-reader-dev` | Trust, boundary, `prevent_destroy` and maximum session as `aws_iam_role.account_reader`. Its ARN as an output |
| Its policy: the note | Allow `sts:GetWebIdentityToken` on `*`. Conditions: every `sts:IdentityTokenAudience` is like `migrateiq-dev-azure-*` and the key is present, `sts:SigningAlgorithm` is `RS256`, `sts:DurationSeconds` is at most 300. Check the names of the keys in AWS's documentation first. No `sts:AssumeRole` |
| Its policy: the rest | As the AWS reader: `dynamodb:GetItem` and `UpdateItem` with the key prefix `TENANT#*`; `s3:PutObject` on `incoming/*`; the three KMS statements; X-Ray. `sqs:ReceiveMessage`, `DeleteMessage` and `GetQueueAttributes` only on `migrateiq-dev-azure-reads` and `migrateiq-dev-azure-tests`. `logs:CreateLogStream` and `PutLogEvents` only on `/aws/lambda/migrateiq-dev-azure-reader` and `/aws/lambda/migrateiq-dev-azure-connection-test` |
| Boundary | Allow `sts:GetWebIdentityToken` with the same conditions, and `aws:PrincipalArn` equal to this role |
| Apply role | `iam:PassRole` for this role, with `iam:PassedToService` equal to `lambda.amazonaws.com`. Repeat the check of `migrateiq-apigw-cloudwatch` (rule 3) |

**NOT VERIFIED:** the condition keys `sts:IdentityTokenAudience`, `sts:SigningAlgorithm` and `sts:DurationSeconds` are written from memory, and so is
which operators and value types they take. A wrong name in an allow either gives no notes or, with an operator ending in `IfExists`, does not limit
anything. So PR 5 first takes the names from AWS's service authorization reference, uses no `IfExists`, and shows with a real call that another audience
and a longer life are refused.

**PR 6, functions:**

| What | Exactly |
|---|---|
| Queues | `migrateiq-dev-azure-reads` (visibility 960 s) and `migrateiq-dev-azure-tests` (360 s). Key, TLS policy and dead-letter queue as for AWS |
| Functions | `migrateiq-dev-azure-reader` (840 s) and `migrateiq-dev-azure-connection-test` (60 s), 1,769 MB, handler `migrateiq.handlers.account_reader.azure_handler`, the role of PR 5, batch size 1, maximum concurrency 2, partial batch responses |
| Their settings | Those of the AWS reader, and `AZURE_AUDIENCE_PREFIX` = `migrateiq-dev-azure-`. The environment in it must be the end of the role's name |
| The function `connections` | `AZURE_READS_QUEUE_URL` and `AZURE_TESTS_QUEUE_URL`, both or neither. `sqs:SendMessage` on the two new queues in its own role |
| Library | `boto3` must have `get_web_identity_token`. Look in the Lambda runtime first. If it is too old, pin `boto3` and `botocore` in `requirements-runtime.txt` |
| Gateway | The request models of `POST /connections` and `POST /connections/{id}/test` |
| Alarms | Errors and throttles of both functions, and their log groups in the filters for `connection_refused` and `tenant_isolation_violation`. Add `web_identity_token_failed` and `azure_sign_in_failed` |
| Page | `azureIssuer` and `azureReaderRoleArn` in `/config.json`, last, after a real test |

## 6. Questions for the owner

| # | Question | Recommended |
|---|---|---|
| 1 | Do you approve option (b), and the four permission changes of section 4? You still review and apply them yourself later | Yes |
| 2 | Custom role with the short list, or Azure's own Reader? | Custom role, as you chose for AWS. Reader stays as the written alternative |
| 3 | Do you have an Azure subscription for step 0 and the real test, and when can you do step 0? | A small one of your own, not a customer's. As soon as possible, because PRs 4 to 6 wait for it |
| 4 | May about 1 USD a month be added for this stage? | Yes. It is below the 2 USD limit |

## 7. What was checked, 2026-12-28

- **learn.microsoft.com:** exact match of issuer, subject and audience, one audience, RS256 (*workload-identity-federation-considerations*); the AWS note accepted by Entra, with the role ARN as subject (*integrate-aws-agent*, written for agent identities, not for ordinary applications); 60 to 90 minutes (*access-tokens*); 10 minutes (*troubleshooting* of Azure RBAC); Lighthouse; the names of all permissions; Reader and costs; 12, 60 and 600 cost requests (*manage-automation*).
- **AWS's own API description (botocore 1.45.8):** `GetWebIdentityToken` with free audience text, RS256, 60 to 3,600 seconds, not on the global STS address.
- **Only from search results:** the AWS condition `sts:SigningAlgorithm` (the other two are in Microsoft's guide); that all commercial Regions have it; blogs in which Entra accepts the ID of a Cognito pool as audience.
- **Not verified:** our own audience text with AWS as issuer; an ordinary application with the AWS note; the price of the notes; what CloudTrail records of them; whether the AWS library that Lambda brings along is new enough for the call (if not, we package it); the custom role on a real bill; all times and memory with a real Azure.
- **Not verified in PR 4 either:** which error codes Entra really sends for wrong IDs, for a missing trust and for a policy of the customer that blocks
  the sign-in (step 0 writes down those of a wrong trust and a wrong application ID); whether an identity without any role gets an empty list of subscriptions, as we expect; where the Python of Lambda finds its
  certificates when the process has almost no settings; the names of the AWS condition keys in the table for PR 5.
