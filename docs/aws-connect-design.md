# Stage 4 design: connecting an AWS account

Status: **approved by the owner on 2026-12-23**, including the four permission changes and the limits. The owner applies the
permission changes by hand.
It puts section 6 of `phase-1-plan.md` into detail and replaces it where the two differ (see "What changed
from the plan").

## What the customer does

1. Opens **AWS to AWS**, chooses **Connect an AWS account** and enters the 12-digit account ID and a label.
2. Downloads a small CloudFormation template from the page, or follows the steps to make the role by hand. Both
   already hold the right values.
3. Creates the stack in that account. It makes one read-only role, `MigrateIQReadOnly`, and nothing else. AWS asks
   them to confirm that the stack makes a role with a fixed name.
4. Checks that the root user has turned on **IAM user and role access to Billing information**. Without it a role
   cannot read costs, and the report has none.
5. Clicks **Test connection**. The page says "Connected" or what to check. The test does not make a cost request,
   because each one is charged, so the page repeats the point about Billing.
6. Clicks **Read my account**, sees the possible AWS charge (about 1 USD at most) and confirms.

From there the assessment is the same as with an uploaded file. To stop, the customer clicks **Disconnect** or
deletes the stack. Deleting the stack works without us. File upload stays, for companies that allow no role.

## What we can and cannot see

The role has one policy of our own, with two statements (owner's choice, 2026-12-23):

1. **Allow** the 18 read calls (13 until wave 2) that the public collector script makes today (`docs/aws-collector.md`): lists of
   Regions, servers, disks, databases, buckets and commitments, load balancers, NAT gateways, addresses, snapshots and file systems, CPU and traffic figures, and cost totals.
2. **Deny everything else** (`Deny` with `NotAction` and the same 18 calls).

AWS already refuses what no policy allows. The second statement adds one thing: if somebody later attaches a wider
policy to the role, such as `ReadOnlyAccess`, it still gives us nothing more.

- No call that writes, and no `*` in the allowed calls.
- It cannot read files in buckets, data in databases, secrets, environment variables or server user data.
- Resources are `*`, because most of these list calls have no narrower form in AWS.
- The answer of `ec2:DescribeInstances` holds more than we need, such as IP addresses and tags. The collector keeps
  only the fields of `docs/aws-inventory-format.md`, as in the script.
- Wave 2 made 13 calls into 18. A role from before still works: what it refuses is named in the result.

AWS-managed policies were compared and not chosen. In the copies of November 2026, `ReadOnlyAccess` can read S3
files, DynamoDB items and SSM parameters. `ViewOnlyAccess` lacks three of our calls and allows calls that can show
secrets in settings. AWS can also add permissions to both at any time.

There are two ways to make the same role: the template, or by hand in the IAM console by pasting two short texts from
the page (whom to trust, and the policy). The connection test is the same for both.

## How it works

```
page -> API: create, test, delete a connection; start a reading
          |  (tenant only from the ID token)
          v
      reading queue -> reader function -> customer's role (15 minutes, read-only)
                           |
                           v
      uploads bucket -> malware scan -> existing worker -> result and reports
```

- The reader runs the same collector code as the script, with the same list of allowed calls.
- It writes the same JSON file to the same place as an upload. The scan, the strict parser, the limits and the
  deletion after reading all stay. Names and tags in a customer's account are untrusted input.
- One reading runs in one function call. The collector stops itself after 12 minutes, the function ends at 14,
  and the session lasts 15. A larger account gets a clear message to use the script. That is simpler than
  reading in steps, and we add steps when a real account needs them.
- A reading is never repeated by itself, because the customer pays for each one. Before the first charged call the
  reader marks the reading as started, and only one message can do that. If the queue delivers the message again,
  nothing is read. The assessment is marked as failed only if the reading started more than 15 minutes ago, because
  a second copy can arrive while the first is still working. One message at a time, and the queue hides a message
  for longer than the function can run.
- A test must not wait behind a reading. Tests have their own queue and their own small function, which shares the
  reader's role and makes no inventory calls.

### States of a connected assessment

| State | Meaning | Ends when |
|-------|---------|-----------|
| `READING` (new) | Queued or being read | The file is written, the reading fails, or 60 minutes pass. The clock starts again when the reading starts |
| `UPLOAD_PENDING` | The file is written and waits for the scan and for the start call | The page or History starts it, or 24 hours pass **from the moment the file was written** |
| `QUEUED` and later | As today | As today |
| `FAILED` | The reading failed. A fixed code says why: access refused, external ID not required, connection gone, account too large, not read, or try again | - |

The start call only answers `READING` while that is the state, so nobody asks S3 for a file that does not exist. The new
state touches start, expiry, history and deletion. An assessment cannot be deleted while it is read. If it
expires during a reading, the reader sees that before it writes the file, and writes nothing.

### The collector inside a function

The script was written for one person and one run, and Lambda reuses a process for the next customer. So the reader
starts the unchanged script **in a process of its own** for every reading (`services/account_access.py`):

- **Only the customer's sign-in.** The process gets the temporary credentials and is passed none of our settings or rights,
  so it cannot read our own account by mistake. It is no wall against hostile code, because it runs as the same user;
  it runs only our own script.
- **No cache from another reading.** Its folder is new and is removed afterwards.
- **Nothing left over.** At the time limit the process is ended with all its threads, also when a call hangs.
- **No output in our logs.** The script prints costs, so what it prints is dropped.
- The script that the customer downloads is the same file.

## Security controls

| Risk | Control |
|------|---------|
| A customer points us at another customer's account | We make the external ID: random, 128 bits or more, one per connection, never taken from the customer and never changed. The role trusts us only with that ID |
| The customer's role is open to anybody through us | The test also tries the role **without** an external ID and with a **wrong** one. If either works, we refuse the connection. Both tests are repeated before every reading. Only a clear "access denied" counts as refused; any other error stops the reading |
| The customer enters a role that we did not design | They enter only the account ID. We build the role name ourselves. After signing in to the role we check that the account is the expected one |
| The role has more rights than we asked for | The role itself denies every other call, and every session carries our own policy with the same 18 calls |
| Someone uses the feature to read MigrateIQ's own account | Refused in code, and by an explicit deny in the permissions boundary |
| The reader falls back to its own rights by mistake | The collector must be given the customer's session and has no default. The reader's own role has none of the inventory rights |
| Another function of ours signs in to customers | The boundary allows it for the reader's role only. The two functions with that role are the reader and the test |
| One tenant uses another tenant's connection | Stored under `TENANT#<tenant>` through the tenant repository. The queue message holds only IDs that our API wrote, and the reader loads the connection again under that tenant. A foreign ID gives the same 404 as a missing one |
| Credentials leak | At most 15 minutes, in memory only, never stored, logged or queued. No customer ever gives us a key or password |
| Our logs show customer details | No account ID, role name, external ID or resource name in application logs. Errors from AWS are logged by type only. AWS's own audit log, CloudTrail, does record each sign-in with the role and probably the external ID; only the owner can read it |
| Somebody tries many account IDs | A limit of tests and readings per tenant, one common error message, and an alarm on repeated refusals |
| A disconnect during a reading | The connection is read again just before we sign in to the role. A session that already runs ends within 15 minutes |

The page and the template show the external ID to the customer. AWS does not treat it as a secret, and it is
useless without our reader's role.

### Risks that stay

- **A trick by email.** A dishonest MigrateIQ user could send their own template to somebody else and ask them
  to install it. That user would then see the other account's inventory. No external ID prevents this. The
  role is read-only, and the description in the template names MigrateIQ and says: only install it if you
  downloaded it yourself from your own MigrateIQ account. The same trick works with every product of this kind.
- **Our deployment pipeline.** Whoever controls it can replace the reader's code, and that code can sign in to
  connected accounts. The limits are main-branch protection, the owner's review, the read-only roles, and that
  only the two reader functions can use the one role for it. The external IDs are in our table, so they do not stop this.
- **The reader's code is trusted with every tenant.** Its role can read the whole table, as our other functions can,
  because AWS permissions here do not separate tenants. The tenant repository in our code does. A serious bug in the
  reader is therefore the worst case of this design, and it gets the most tests. No other function can sign in to a
  customer.
- **One customer can make others wait.** Two accounts are read at once, for all tenants together, so a tenant with
  several connections can hold the queue for a while. A reading that waits for 60 minutes expires and must be
  asked for again.
- **One role per AWS account.** The role has a fixed name and one external ID. If the same account is connected
  again, or by a second tenant, the customer must update or delete the old stack first.
- **The first connected accounts are on the dev system.** Real customers should wait for the production account.
  Its role is a different one, so they would have to connect again.

## Changes to our own AWS permissions

The owner applies these by hand from `infra/bootstrap`. The pipeline cannot change them.

1. **New role `migrateiq-account-reader-dev`**, with the boundary, `prevent_destroy` and a name outside
   `migrateiq-dev-*`, so the pipeline cannot change or delete it. Customers' roles name exactly this role.
   If it were ever deleted and made again, every connection would stop working, even with the same name.
   Its rights: sign in to `MigrateIQReadOnly`; `GetItem` and `UpdateItem` on the table; receive and delete messages
   and read the attributes of its two queues; `PutObject` on `incoming/*` of the uploads bucket; `Decrypt` and `GenerateDataKey` on the keys
   of the table, the uploads bucket and the queues, and no other key; write its own logs.
2. **Boundary, one allow:** `sts:AssumeRole` on `arn:aws:iam::*:role/MigrateIQReadOnly`, only when
   `aws:PrincipalArn` is the reader's role.
3. **Boundary, one deny:** `sts:AssumeRole` on every role of our own account.
4. **Pipeline role, one allow:** `iam:PassRole` for the reader's role, to Lambda only. The same pattern exists
   for the GuardDuty scan role. The pipeline can then also give this role to another function that it makes,
   which is part of the pipeline risk above.

The boundary has an AWS limit of 6,144 characters. It uses about 4,500 (estimate), and this adds about 400. The
exact size is checked before the owner applies it. `migrateiq-apigw-cloudwatch` is not touched, and that is
verified again as rule 3 of `CLAUDE.md` asks.

The other functions get no new right except: the API function for connections can send to the
two new queues, and to the existing work queue for the message that ends an assessment that waits too long.

## API

All routes take the tenant only from the ID token and refuse unknown fields.

| Route | Does |
|-------|------|
| `POST /connections` | Body `{account_id, label}`. Makes the external ID and returns what the template needs |
| `GET /connections` | The tenant's connections: label, last four digits, state, last test |
| `POST /connections/{id}/test` | Queues a test and returns 202 |
| `POST /connections/{id}/assessments` | Queues a reading and returns 202 with the assessment ID |
| `DELETE /connections/{id}` | Deletes the connection and tells the customer how to delete the stack |

Stored: account ID, external ID, label, state and dates, in the existing encrypted table. Deleted on disconnect.
The template is made in the browser from a fixed text. Our own account ID comes from the runtime
configuration, so it is not in the code. We do not host the template in a public bucket, because rule 8 blocks
public buckets. That is why there is no one-click link.

Customers who prefer the terminal get the same template with one CloudShell command.

## Proposed limits

| Limit | Value |
|-------|-------|
| Connections per tenant | 10 |
| Readings of the same connection at the same time | 1 |
| Tests per tenant | 10 an hour (fixed hours, UTC) |
| Readings per tenant | 5 a day (UTC days) |
| Readings at the same time, all tenants | 2 |

## Cost

- **For us:** about 0.02 USD for each reading of the full 14 minutes, and about 0.60 to 1 USD a month for
  alarms (two for each new function, and the queues). No new key, table or bucket. That is below the 2 USD limit for a stage.
- **For the customer:** 0.01 USD for each cost request and for each 1,000 metrics. The collector's caps keep it
  at about 1 USD. Metric requests that AWS makes us repeat are not counted, so it can be slightly more.

## What changed from the plan

| Plan | Now | Why |
|------|-----|-----|
| Reads one Region per step, with fresh credentials | One call of at most 14 minutes | Fewer parts and only one sign-in. The script stays for larger accounts |
| One function reads | A second small one tests the connection, with the same role | A test would otherwise wait up to 14 minutes behind a reading |

## Tests before anything goes live

Written before the code, as rule for security-critical parts:

- another tenant's connection cannot be seen, tested, read or deleted;
- an external ID or role name in the request is refused;
- a role that works without the external ID, or with a wrong one, is refused; so is an unclear error;
- our own account is refused in code, and the boundary holds the deny;
- the role's allow, the role's deny, our session policy and the collector's list hold the same calls (AWS names one
  of them differently);
- two tenants that connect the same account, one after the other in the same process, share nothing;
- a reading that hits its time limit ends with a clear message, and no thread is left;
- without the customer's session the collector stops, and never uses the function's own rights;
- no account ID, external ID or credential appears in any log line;
- a message that arrives twice causes one reading, also when the second copy comes during
  the reading, and a deleted assessment gets no file;
- an AWS call that hangs still ends in a clear message before the function is stopped.

Then one real run by the owner on a **second AWS account**, because our own account is refused on purpose.

## Order of work

1. The connection records, the template and the page, with all tests. The page stays switched off, because the
   template names a role that does not exist yet.
2. The bootstrap change: a pull request that the owner reviews, merges and applies.
3. The reader, the test function, their queues and alarms. Then the page is switched on.
4. The real run on a second account, then a security test of this part.

## What the owner decides

1. **Approve the four permission changes above** and the policy of the customer's role. They are not applied until the owner does it by hand.
2. **The limits** in the table above.
3. **A second AWS account for the real run**: personal, not a company account. An empty one is enough.

## Not checked yet

The AWS documentation site cannot be opened from the build environment. These come from search summaries or from
earlier work, and are checked before the code relies on them: the 2,048-character limit of a session policy, and
whether `iam:AssociatedResourceArn` can bind the reader's role to one function (that would reduce the
pipeline risk). The wording of the AWS review checks for access to customer accounts is also not confirmed.
