# Bootstrap

Creates the pieces every other Terraform stack depends on:

- S3 bucket for Terraform state: Block Public Access, versioning, SSE-KMS with a
  customer-managed key, TLS 1.2+ only, `prevent_destroy`, and server access
  logging to a separate log bucket.
- KMS key for state with rotation enabled and a restrictive key policy: account
  root may only administer the key; data use is limited to the plan role, the
  apply role and the principals in `state_admin_principal_arns`, and only
  through S3 in this account.
- GitHub OIDC identity provider.
- `migrateiq-gha-plan`: assumed by pull request jobs. Read only. Trust is limited
  to `<github_oidc_sub_prefix>:pull_request`.
- `migrateiq-gha-apply`: assumed by jobs on `main`. Trust is limited to
  `<github_oidc_sub_prefix>:ref:refs/heads/main`.
- `migrateiq-permissions-boundary`: required on every IAM role the apply role
  creates. It denies those roles all access to the state and log buckets and to
  keys aliased `alias/migrateiq-tfstate`.
- `migrateiq-apigw-cloudwatch`: the role API Gateway assumes to write stage access
  logs, set as the account-level API Gateway CloudWatch role for the region
  (`aws_api_gateway_account`). It does not carry the boundary, which exists for
  roles the pipeline creates; the pipeline cannot touch this role (see
  `apigateway_account.tf`). It has seven CloudWatch Logs actions on every log group
  in this account and region, taken from a community answer on re:Post; the
  documented fallback is the AWS managed policy
  `AmazonAPIGatewayPushToCloudWatchLogs`. It is applied by a person; the
  GitHub roles have no access to it. Check the region's current setting first,
  because this resource replaces it. The trust policy's `aws:SourceAccount`
  condition is unverified; if API Gateway cannot assume the role, remove it.
- `migrateiq-guardduty-scan-dev`: the role GuardDuty Malware Protection for S3
  assumes to scan the dev uploads bucket (`incoming/` prefix) and write the
  scan-result tag. It is created here, not by the pipeline, because whoever can
  change it can forge the tag the backend relies on. Its name does not match
  `migrateiq-dev-*`, so the apply role cannot modify it or pass it to Lambda or
  API Gateway. It carries the boundary, which allows the tagging, bucket
  notification and GuardDuty EventBridge rule actions for this role only
  (`aws:PrincipalArn`, matching the role ARN or its `GuardDutyMalwareProtection`
  session ARN). Its trust policy is AWS's template (no conditions) and its
  permissions are AWS's eight statements, with object-level actions limited to
  `incoming/*` and KMS limited to the one data key, which you pass as
  `-var uploads_kms_key_arn=...` (the `kms_key_arn` output of `infra/envs/dev`).
  Terraform must not manage `aws_guardduty_detector` or
  `aws_s3_bucket_notification` for the uploads bucket: GuardDuty enables bucket
  notifications itself and Terraform would overwrite them.
  The bucket is versioned and the tag belongs to an object version. The parser
  handler must therefore read the scan tag and the object with the same
  `VersionId` and refuse to proceed if the tag is not clean. No Lambda role has
  `s3:GetObjectVersion` or `s3:GetObjectVersionTagging` under the boundary yet;
  adding them is part of the parser module's change.
- `migrateiq-account-reader-dev`: the role of the two functions that sign in to connected
  customer accounts (`docs/aws-connect-design.md`, `account_reader_role.tf`). It is created
  here, not by the pipeline, because customers' roles trust exactly this role. **Never delete
  or replace it:** a new role with the same name is not trusted, and every connection stops
  working. Its name does not match `migrateiq-dev-*`, so the apply role cannot modify it; it can
  only pass it, and only to Lambda. Only the two functions `migrateiq-dev-account-reader` and
  `migrateiq-dev-connection-test` can sign in to customers with it (`lambda:SourceFunctionArn`).
  Whoever controls the pipeline can still replace the code of these two and read connected
  accounts; the controls are main-branch protection and review. Only Lambda in this account can assume it. It can:
  - assume `MigrateIQReadOnly` in any account except our own, which is denied;
  - `GetItem` and `UpdateItem` on `TENANT#` keys of the dev table;
  - receive and delete messages and read the attributes of the queues
    `migrateiq-dev-account-reads` and `migrateiq-dev-connection-tests`;
  - `PutObject` on `incoming/*` of the dev uploads bucket (it cannot read uploads);
  - use the table, uploads and queue keys, each found by its alias and only through its service;
  - write the logs of `migrateiq-dev-account-reader` and `migrateiq-dev-connection-test`, and
    X-Ray traces.
- The boundary allows `sts:AssumeRole` only for that role (`aws:PrincipalArn`) and only on
  `MigrateIQReadOnly`. It denies it on every role of our own account, for every role.
- The boundary allows `s3:DeleteObject` only on `incoming/*` of the dev uploads
  bucket and `results/*` of the dev reports bucket (`DeleteAssessmentObjects`),
  for customer-initiated deletion of one assessment. No `s3:DeleteObjectVersion`:
  a delete adds a delete marker and the lifecycle expires noncurrent versions.
- A state bucket policy statement denies every principal except
  `state_admin_principal_arns` access to objects under `bootstrap/`. It matches
  on `aws:PrincipalArn`, which for assumed roles is the role ARN. For
  identity-center roles include the full path in the ARN.

Names and prefixes derive from `project_prefix` (default `migrateiq`).

## What the roles can do

Plan role:

- Read `envs/*` state objects and decrypt with the state key. It has no write
  access to the state bucket, so plans must run with `-lock=false`.
- Read IAM configuration for `migrateiq-*` roles and policies, and S3
  configuration (including `s3:ListBucket`, which `HeadBucket` needs) for
  `migrateiq-dev-*` buckets only. The state and log buckets never match that
  pattern, so the only way the plan role can list the state bucket is under the
  `envs/` prefix.
- Read Cognito user pools and KMS keys tagged `Project=<prefix>` and
  `Environment=dev` through the managed policy `migrateiq-gha-plan-dev-read`.
  There is no broad `ReadOnlyAccess`. Add read actions for each service together
  with its module.
- Read DynamoDB table configuration for `migrateiq-dev-*` tables through the
  managed policy `migrateiq-gha-plan-data-read`. No item actions.
- Read Lambda functions, REST APIs, WAF web ACLs, log groups and alarms for the
  api module through the managed policy `migrateiq-gha-plan-api-read`, and
  GuardDuty protection plans and EventBridge rules through
  `migrateiq-gha-plan-scan-read`.
- State can contain sensitive values. Anyone who can open a pull request in the
  repository can cause the plan role to read it. Keep repository write access
  tight and require review for workflow changes (see CODEOWNERS).

Apply role:

- Read, write and delete `envs/*` state objects. It cannot delete object
  versions and cannot reach the `bootstrap/` state.
- Create and manage IAM roles named `migrateiq-dev-*` only when the role carries
  the permissions boundary. It cannot remove a boundary from any role, and it
  cannot touch roles outside that pattern (the pipeline roles, the API Gateway
  account role).
- Explicitly denied: any change to the OIDC provider, to its own role, to the
  plan role, to the boundary policy and to the module policies above; management
  of the state KMS key and its alias (key policy, grants, aliases, tags,
  rotation, disable, deletion); and management of the
  state and log buckets (policy, encryption, logging, public access block,
  versioning, lifecycle, deletion).
- It can attach only customer managed policies named `migrateiq-dev-*` to roles
  that carry the boundary, and can manage only policies with that name pattern.
  AWS managed policies cannot be attached by the pipeline.
- Service permissions are added one module at a time in `apply_modules.tf`, as
  one customer managed policy per module attached to the apply role. Currently:
  - `migrateiq-gha-apply-auth`: Cognito user pools, scoped by the `Project` and
    `Environment=dev` tags because pool IDs are random. `CreateUserPool` needs
    `*` (AWS has no resource-level permission for it) and is constrained by
    request tags.
  - `migrateiq-gha-apply-storage`: KMS keys (scoped by tag; `kms:CreateKey` needs
    `*` and is constrained by request tags, key spec and key usage), the alias
    `alias/migrateiq-dev-*`, and bucket configuration for `migrateiq-dev-*`. No
    object actions. See the api module below for how that changes.
  - Tag-on-create permissions (`cognito-idp:TagResource`, `kms:TagResource`) are
    a best reading of the AWS documentation and are unverified. If the first
    apply fails with AccessDenied, the message names the missing action.
  - `migrateiq-gha-apply-data`: DynamoDB table configuration for `migrateiq-dev-*`
    tables (no item actions), and the KMS use and `kms:CreateGrant` that DynamoDB
    needs on tagged dev keys, only when DynamoDB makes the request in this region
    (`kms:ViaService`, plus `kms:GrantIsForAWSResource` for the grant). The
    encrypt and decrypt actions are further limited to the key aliased
    `alias/migrateiq-dev-db`; the grant is not. Key creation reuses the storage policy.
    `dynamodb:TagResource`, the `kms:GrantIsForAWSResource` condition and the
    `kms:ResourceAliases` condition are unverified, as above.
  - `migrateiq-gha-apply-api`: `iam:PassRole` for `migrateiq-dev-*` roles, only to
    Lambda, API Gateway and Step Functions (`iam:PassedToService`), and for
    `migrateiq-account-reader-dev`, only to Lambda; Lambda functions
    named `migrateiq-dev-*`; REST APIs; regional WAF web ACLs named
    `migrateiq-dev-*`, and `wafv2:CreateWebACL`/`UpdateWebACL` on
    `arn:<partition>:wafv2:<region>:<account>:regional/managedruleset/*/*` so a
    web ACL can reference AWS managed rule groups. AWS evaluates a managed rule
    group reference against that ARN form in the caller's own account, with the
    name and id both literally `*` (the first dev deploy was denied on
    `arn:aws:wafv2:ap-south-1:<ACCOUNT>:regional/managedruleset/*/*`).
    `wafv2:AssociateWebACL`/`DisassociateWebACL` are granted on the dev web ACL
    and on the REST API stage ARN (`/restapis/*/stages/*`, the same as
    `apigateway:SetWebACL`), because it is unverified whether WAF also
    evaluates the protected resource. If WAF ignores the stage ARN, that entry
    is inert. If WAF checks it, `AssociateWebACL` can attach only a
    `migrateiq-dev-*` web ACL, but to any REST API stage in the account and
    region, replacing that stage's existing web ACL; `DisassociateWebACL`
    takes only the stage, so it could remove WAF from any REST API stage in
    the region. Accepted risk for dev: the account holds only dev, and the
    role already has `apigateway:SetWebACL` on every stage and DELETE/PATCH on
    `/restapis/*`. Production must be a separate AWS account, or this must be
    scoped by API ID. REST APIs are scoped by ARN only, which covers every
    REST API in the account and region, because API Gateway tag conditions
    are unverified. That is acceptable only while the account is dev only:
    production must be a separate AWS account.
  - `migrateiq-gha-apply-observability`: log groups for `migrateiq-dev-*`
    functions and the API, metric filters, and alarms named `migrateiq-dev-*`.
  - With pass-role and function creation, the pipeline can create a function
    that runs as a boundary-capped dev role and reach it through an API route it
    also creates. The pipeline therefore can reach whatever the boundary allows,
    including dev table items, indirectly. With the account reader role that includes
    reading the AWS accounts of connected customers. Main-branch protection, CODEOWNERS
    review and the boundary are the controls.
  - `migrateiq-gha-apply-scan`: GuardDuty malware protection plans (create with
    `Project` and `Environment=dev` request tags, manage by resource tag),
    `iam:PassRole` for the scan role only and only to
    `malware-protection-plan.guardduty.amazonaws.com`, and EventBridge rules
    named `migrateiq-dev-*`. No target actions yet.
  - `migrateiq-gha-apply-workflow`: SQS queues, Step Functions state machines and
    SNS topics named `migrateiq-dev-*` (create with `Project` and `Environment=dev`
    request tags). No message, execution or publish actions. SNS subscriptions are
    limited to the email protocol. `ValidateStateMachineDefinition` needs `*`
    (no resource type) and changes nothing.
  - `migrateiq-gha-apply-edge`: CloudFront distributions (scoped by tag; IDs are
    random), origin access controls, response headers and cache policies (cannot
    be tagged, so account scoped), CloudFront-scope WAF web ACLs named
    `migrateiq-dev-*` in us-east-1 (plus `wafv2:CreateWebACL`/`UpdateWebACL` on
    `arn:<partition>:wafv2:us-east-1:<account>:global/managedruleset/*/*`, the
    same managed rule group reference form as the regional one), and ACM
    certificates in us-east-1 (plain `StringEquals` tag conditions, so an
    untagged certificate is out of scope). No Route 53 permission: a person
    adds DNS validation records.
  - `migrateiq-gha-apply-deploy` (the deploy workflow, `.github/workflows/deploy-dev.yml`):
    `s3:PutObject` and `s3:GetObject`/`s3:GetObjectVersion` on `lambda/*` of the
    `migrateiq-dev-artifacts-*` bucket (no delete there; reading is what lets
    `CreateFunction` take code from S3), `s3:PutObject`/`DeleteObject`/
    `AbortMultipartUpload` on objects of `migrateiq-dev-web-*` buckets, `kms:Decrypt`/
    `GenerateDataKey`/`DescribeKey` on tagged dev keys only through S3,
    `cloudfront:CreateInvalidation` on tagged distributions, Lambda event source
    mappings (created only for `migrateiq-dev-*` functions, managed by tag),
    reserved concurrency on `migrateiq-dev-*` functions, API Gateway on
    `/usageplans` and `/usageplans/*`, `logs:AssociateKmsKey`/`DisassociateKmsKey` on dev
    log groups, WAF logging configuration of dev web ACLs, and `wafv2:GetWebACLForResource`
    (`*`, read only). `s3:ListBucket` for `aws s3 sync` was already in the storage policy.
    For the frontend (T1-5): `cognito-idp:CreateUserPoolDomain`, `UpdateUserPoolDomain` and
    `DeleteUserPoolDomain` on pools tagged `Project`/`Environment=dev` (whether Cognito evaluates the
    pool tags for the domain actions is unverified), `cognito-idp:DescribeUserPoolDomain` on `*`
    (it is addressed by domain name; read only), and `s3:PutBucketCORS` on the dev uploads bucket
    only (`s3:GetBucketCORS` was already allowed on dev buckets; CORS is removed through
    `PutBucketCORS`). The plan role gets `DescribeUserPoolDomain`. The boundary is unaffected: runtime
    roles use neither action.
    For the styled login pages: `CreateManagedLoginBranding`, `UpdateManagedLoginBranding`,
    `DeleteManagedLoginBranding`, `DescribeManagedLoginBranding` and
    `DescribeManagedLoginBrandingByClient` are in `migrateiq-gha-apply-auth`, on pools tagged
    `Project`/`Environment=dev`; the plan role gets the two Describe actions on the same pools.
    Both get `ListUserPoolClients` there, because the provider lists the clients to read a style.
    Metric filters and alarms for T2-6 were already covered (`logs:PutMetricFilter`,
    `DeleteMetricFilter`, `DescribeMetricFilters` on dev log groups; `cloudwatch:DescribeAlarms`
    on dev alarms). Not granted, on purpose: `logs:CreateLogDelivery` and
    `logs:PutResourcePolicy` (account-wide), which a CloudWatch Logs destination for WAF
    logging needs. The permissions boundary is unchanged.
  - The plan role gains `migrateiq-gha-plan-deploy-read`: Get and List of event source
    mappings, function concurrency, usage plans, WAF logging configuration and
    `GetWebACLForResource`. No object access. The apply role now has 9 of 10 managed
    policies and the plan role 7 of 10; one more apply policy needs the next change to merge
    two of them.
  - CORS origin: the API's `allowed_origin` must equal the web app origin, but wiring it in Terraform is a
    cycle (the web CSP needs the API origin). `deploy-dev.yml` and `terraform-plan.yml` read
    `web_app_origin` from the dev state, check that it is `https://<host>` with no path, and pass it as
    `-var allowed_origin=...`. The first deploy has no web output yet, so it applies without it (CORS off);
    the second deploy applies it. The runtime frontend config also carries `userPoolId`.
  - Accepted risk, usage plans: `apigateway` on `/usageplans` and `/usageplans/*` covers every usage
    plan in the account and region, because plan IDs are random and tag conditions on API Gateway
    are unverified. That is acceptable only while the account is dev only. Before production or any
    shared account, scope it by tag or by plan ID (the same trigger applies to the REST API statements).
  - Trust: the apply role trusts only the `main` branch subject, with no GitHub environment. Dev
    deploys from main without an approval step. Production must use its own role trusting
    `...:environment:prod`, with required reviewers on that environment.
  - `iam:PassRole` now also allows `states.amazonaws.com`, still only for
    `migrateiq-dev-*` roles. The apply role has no iam action, apigateway action
    on the account setting, or other path to `migrateiq-apigw-cloudwatch`;
    `backend/tests/test_bootstrap_policies.py` checks this on every build.
  - Unverified: `iam:PermissionsBoundary` on `CreateRole`, `PutRolePolicy` and
    the other role actions (it fails closed: role creation is denied); the
    API Gateway and CloudWatch details marked in the policy comments. The WAF
    managed rule set ARN form is now taken from the deploy error, not guessed.
  Every module policy is in the apply role's explicit deny for policy changes,
  so the apply role cannot rewrite its own permissions. Widen `boundary.tf` in the
  same change when a module creates roles that need it. The boundary gains
  `s3:GetObjectVersion` and `s3:GetObjectVersionTagging` on `incoming/*` of the dev
  uploads bucket and runtime queue access (`sqs:SendMessage`, `ReceiveMessage`,
  `DeleteMessage`, `ChangeMessageVisibility`, `GetQueueAttributes`, `GetQueueUrl`)
  on `migrateiq-dev-*` queues; it is otherwise unchanged by the auth, storage, data and
  api modules. The scan role adds two
  boundary statements that apply to that role only.
- It can pass `migrateiq-dev-*` roles, only to `lambda.amazonaws.com`,
  `apigateway.amazonaws.com` and `states.amazonaws.com`. Outside that pattern it can pass two
  roles: `migrateiq-account-reader-dev`, only to `lambda.amazonaws.com`, and
  `migrateiq-guardduty-scan-dev`, only to `malware-protection-plan.guardduty.amazonaws.com`.

## Accepted for dev, revisit before prod

These permissions are wider than the rest of the apply role's policies. They are
accepted because this account is dev only. Production must be a separate account,
and each item must be narrowed or re-justified before it is reused there.

- **All REST APIs in the account and region.** `ManageRestApisInDevAccount` and
  `TagApiGatewayResources` are scoped by ARN only, because REST API IDs are random
  and API Gateway tag conditions are unverified.
- **`"*"` on read-only list actions.** `ListWebAcls`,
  `DescribeLogGroups` and `ListMalwareProtectionPlans` use
  `"*"` because the AWS reference lists no resource type for them, or their
  resource-level support is unverified. They change nothing.
- **CloudWatch Logs on every log group.** `migrateiq-apigw-cloudwatch` can create,
  read and write every log group in the account and region, because API Gateway
  generates the stage log group names and the role carries no boundary. Only API
  Gateway can assume it.
- **Policy content cannot be constrained by IAM.** `sns:SetTopicAttributes` and
  `sqs:SetQueueAttributes` can rewrite the topic or queue resource policy, and IAM
  cannot limit what that policy says. Modules must set the policy explicitly, and
  Checkov covers public policies. `sns:Subscribe` is limited to the email
  protocol, but that does not limit the endpoint; the subscription stays pending
  until a person confirms it.
- **CloudFront tag-on-create can adopt an untagged distribution.**
  `TagNewDistribution` allows `cloudfront:TagResource` with the Project and
  Environment request tags and requires the distribution to have no Project tag
  (`Null`), so a distribution tagged for another project cannot be re-tagged into
  scope. IAM cannot tell creation from tagging, so an existing distribution with no
  Project tag at all could be tagged and then managed. Dev account only; whether
  CloudFront evaluates the condition for `TagResource` is unverified.
- **Account-wide, untaggable CloudFront resources.** Origin access controls,
  response headers policies and cache policies cannot be tagged, so
  `ManageAccessControlsAndPolicies` covers every one in the account. The apply role
  can therefore modify another project's policies in the same account. Dev only.
- **`"*"` on `CreateMalwareProtectionPlan`.** AWS lists no resource type for it.
  `CreateTaggedMalwareProtectionPlan` limits it with `aws:RequestTag/Project` and
  `aws:RequestTag/Environment`.

## Variables

| Variable | Notes |
|----------|-------|
| `github_oidc_sub_prefix` | Immutable OIDC subject prefix of the repository, in the form `repo:<owner>@<owner id>/<repo>@<repo id>`. No default. Wildcards are rejected by validation. Get it with `gh api repos/<owner>/<repo>/actions/oidc/customization/sub` and read `sub_claim_prefix`. Both role trust policies are built from it. Required. |
| `github_owner` | GitHub user or organisation. Used in role descriptions only. Required. |
| `github_repo` | Repository name. Used in role descriptions only. Required. |
| `state_admin_principal_arns` | IAM role or user ARNs allowed to use the state key, for example your administrator role. Use the role ARN, not an assumed-role session ARN. Required. |
| `uploads_kms_key_arn` | Full ARN of the dev data KMS key that encrypts the uploads bucket. The scan role may use only this key. Required. |
| `aws_region` | Default `ap-south-1`. |
| `project_prefix` | Default `migrateiq`. |
| `tags` | Extra tags. |

`*.tfvars` is git-ignored. Pass values with `-var` flags or a local
`terraform.tfvars` that you never commit. Do not commit account IDs.

## One-time apply (a person, not CI)

Prerequisites: AWS credentials for the target account with permission to create
the resources above, and Terraform 1.11 or later.

1. Check whether the account already has a GitHub OIDC provider
   (`token.actions.githubusercontent.com`). An account can have only one. If it
   exists, import it into this stack before applying instead of creating a
   second one.
2. Initialise and review:

   ```
   cd infra/bootstrap
   terraform init
   terraform plan \
     -var 'github_oidc_sub_prefix=<sub_claim_prefix>' \
     -var 'github_owner=<owner>' \
     -var 'github_repo=<repo>' \
     -var 'state_admin_principal_arns=["<admin role arn>"]'
   ```

3. Review the plan, then apply it with the same variables.
4. Record the outputs. Put the role ARNs in GitHub Actions repository variables,
   not in the repository.

## Applying a later change: apply.sh

After the first apply, a change to this stack is applied by a person running `./apply.sh` from any
checkout or worktree of the repository. Nothing else applies it: not a pipeline, not an assistant.
The script is a protected path; read it before you merge a change to it.

It sets `AWS_PROFILE=migrateiq-sandbox` for its own process only and drops any ambient AWS access
keys, looks up the ARN of `alias/migrateiq-dev-data`, and plans with that ARN and the `terraform.tfvars`
from the **main checkout** (the file is git-ignored). It prints the plan summary and the resources
that change, refuses a plan that destroys or replaces anything, and then waits for you to type
exactly `apply`. It applies the saved plan and nothing else, plans again, and requires `No changes`.
It refuses to run with uncommitted changes in this directory, so what is applied is what was
reviewed. It never prints the tfvars or the key ARN, and the saved plan is removed however it ends.

A change that has to destroy or replace something is not applied by this script; plan it by hand,
read it, and apply it deliberately.

### The account reader change (stage 4)

1. Review the pull request. The files that matter are `account_reader_role.tf`, `boundary.tf`
   (two new statements) and `apply_modules.tf` (`PassAccountReaderRoleToLambda`).
2. Merge it by hand, update your checkout to that `main`, and run `./apply.sh`.
3. Before you type `apply`, the script must show exactly this, in any order:

   ```
   Plan: 2 to add, 2 to change, 0 to destroy.
   Resources this plan changes:
     create   aws_iam_role.account_reader
     create   aws_iam_role_policy.account_reader
     update   aws_iam_policy.apply_api
     update   aws_iam_policy.boundary
   ```

   **If it shows anything else, type nothing but Enter.** That stops the script and applies
   nothing. The script refuses a destroy or a replace by itself, but not an extra create or update.
4. The script ends with `Second plan: No changes.` The new output `account_reader_role_arn` holds
   the role's ARN. It contains the account ID, so do not commit it.

Apply this before merging the change that creates the two functions; otherwise that deploy fails
on `iam:PassRole`. No connected customer is affected by this change, because there are none yet.

### The sign-in limit (only the two reader functions)

Any dev function that the pipeline gave the account reader role could sign in to connected customer
accounts. Now only the code of the two reader functions can.

1. Review the pull request. The one change with an effect is the `condition` in
   `SignInToCustomerRole` (`account_reader_role.tf`). Check that the two names are those of the
   functions in the Lambda console.
2. Merge it by hand, update your checkout to that `main`, and run `./apply.sh`.
3. Before you type `apply`, the script must show exactly this. If it shows anything else, type
   nothing but Enter:

   ```
   Plan: 0 to add, 1 to change, 0 to destroy.
   Resources this plan changes:
     update   aws_iam_role_policy.account_reader
   ```

4. Wait a minute. In the app, test a connected AWS account, and then start a reading of it. Each
   uses a different function, so do both.

**If it is wrong**, the connection test and the reading of AWS accounts fail for every customer, as
if the customer's role refused. Uploads, other assessments and deployments are not affected, and
nothing is lost. To go back, revert the commit, merge and run `./apply.sh` again.

### A dev role that trusts an outside account: no limit in this stack

The pipeline may create `migrateiq-dev-*` roles and change who may assume them. We found no IAM
condition key for the content of a trust policy, so its permissions cannot forbid an outside
account there. Removing `iam:UpdateAssumeRolePolicy` would not help: the pipeline could still
create a new role with any trust. The permissions boundary limits what an outsider could do with
such a role, but that includes reading the dev tables and buckets. Proposed, for the owner to decide:

- **Find it (free, works in any account).** In the IAM console, **Access Analyzer**, create an
  analyzer for **external access** in `ap-south-1`, with this account as the zone of trust. It
  reports a role that an outside account can assume, usually within 30 minutes. The two GitHub
  roles of this stack are expected findings: archive them. Look at the findings after every
  deployment, or have an EventBridge rule send them by email.
- **Forbid it (only with AWS Organizations).** A resource control policy can deny `sts:AssumeRole`
  to callers outside the organization (`aws:PrincipalOrgID`, with an exception for AWS services). It
  does not cover sign-in with an outside identity provider (`sts:AssumeRoleWithWebIdentity`), which
  needs its own statement with an exception for GitHub. Check in the AWS documentation that it
  applies to this account; we believe it does not apply to an organization's management account.

This section and the use of `lambda:SourceFunctionArn` rest on search results of the AWS
documentation from 2027-01-01, not on the pages themselves.

## Move bootstrap state into the bucket

The first apply uses local state. After it succeeds:

1. Create `backend.tf` with the bucket name from the outputs:

   ```hcl
   terraform {
     backend "s3" {
       bucket       = "<state_bucket_name>"
       key          = "bootstrap/terraform.tfstate"
       region       = "ap-south-1"
       encrypt      = true
       kms_key_id   = "<state_kms_key_arn>"
       use_lockfile = true
     }
   }
   ```

2. Run `terraform init -migrate-state` and answer yes.
3. Confirm the remote copy is complete: `terraform state list` and
   `terraform plan` (expect no changes).
4. Delete the local state so no unencrypted copy remains:

   ```
   rm -f terraform.tfstate terraform.tfstate.backup
   rm -rf .terraform
   ```

   Both state files are git-ignored. Also delete any copy you made elsewhere.
5. Commit `backend.tf`. It contains no secrets. If you prefer not to commit
   the bucket name, use `terraform init -backend-config=...` instead.

From now on, bootstrap changes are applied by a person from a workstation using
the same procedure. The GitHub roles cannot modify this stack.

## Environment stacks

Environment stacks use the same bucket with their own key, for example
`envs/dev/terraform.tfstate`. The key must start with `envs/` or the GitHub roles
cannot reach it.

Workflows that assume these roles must:

- request `permissions: id-token: write` only on the job that assumes a role
- run PR plans with `terraform plan -lock=false`
- not use `pull_request_target`
- not set `environment:` on jobs that assume the apply role (the token subject
  would change). Production uses its own environment-scoped role in
  `infra/envs/prod`.

## Moving the repository to another owner

1. Transfer the repository to the new owner.
2. Get the new prefix after the transfer:
   `gh api repos/<owner>/<repo>/actions/oidc/customization/sub`, and read
   `sub_claim_prefix`. The owner ID changes with the owner. The repository ID
   stays the same on a transfer but changes if the repository is recreated.
3. Run a plan with the new `github_oidc_sub_prefix`, `github_owner` and, if
   renamed, `github_repo`. The only expected changes are the two role trust
   policies and the role descriptions.
4. Apply it as described above. Until then, workflows cannot assume the roles,
   because their tokens already carry the new prefix.

## Lock file

`.terraform.lock.hcl` is committed. It records provider hashes for Linux, macOS
and Windows so CI and workstations verify the same provider build. Update it
with `terraform init -upgrade` followed by `terraform providers lock` for the
same platforms.
