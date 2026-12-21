# Self sign-up

Customers create their own account. Each sign-up becomes its own tenant.

## Design

- The Cognito user pool allows sign-up when `enable_self_signup` is true (module `infra/modules/auth`;
  the dev stack sets it true once the Lambda package exists). Email is the user name, the email is
  auto-verified with a confirmation code, and MFA stays ON: the user enrols an authenticator app at
  first sign-in. Password policy and `prevent_user_existence_errors` are unchanged.
- The tenant is never chosen by the client. A Cognito Pre Token Generation trigger (event V2_0, Plus
  tier) runs `migrateiq.handlers.pre_token_generation`, which calls
  `common.cognito_trigger.add_tenant_claim`:
  - if the user already has a non-empty `custom:tenant_id` attribute (an administrator created the
    user), it is kept, after the same validation `common.auth` applies;
  - otherwise the claim is `t-<sub>`, where `sub` is the UUID Cognito generated for the user.
  Nothing else is read (not the email, user name or client metadata). A malformed event raises, so
  Cognito issues no token; the logs carry only a fixed reason slug.
- The web client's `write_attributes` is only `email` and the attribute is immutable, so a user cannot
  write `custom:tenant_id` (a sign-up that tries is rejected by Cognito). The attribute schema is not
  touched, so the pool is not replaced.
- The claim is added to the ID token on every sign-in and refresh, so `common.auth` and the API
  Gateway authorizer work unchanged. The stored attribute stays empty for self sign-up users.
- Terraform refuses to plan `enable_self_signup = true` without the trigger inputs (a precondition on
  the pool), and the trigger is attached by the same switch, so self sign-up cannot exist without it.
- The trigger's role carries the permissions boundary and can only write its own log group.

## Web client

- The landing page's Signup, Get Started and footer Sign up buttons open the managed login sign-up page
  directly (`<managed login origin>/signup`) with the same query as sign-in: `client_id`,
  `response_type=code`, `scope`, `redirect_uri`, `state`, `code_challenge`, `code_challenge_method=S256`
  and `nonce`. The pool uses managed login version 1 (classic hosted UI), where `/signup` takes the
  same parameters as `/oauth2/authorize`. Login and Sign in still open `/oauth2/authorize`. After
  confirming, the user continues through the same authorization code flow, so the ID token and
  `custom:tenant_id` handling is unchanged.
- Optional `selfSignUpEnabled` in the frontend runtime `config.json` (default `true` when absent) hides
  the Signup/Sign up buttons when `false`; Get Started then opens sign-in. Set it to `false` whenever the
  pool has `enable_self_signup = false`, otherwise the buttons lead to a page without a sign-up form.
  It is a UI switch only, not a control: Cognito enforces sign-up.

## Verify before public launch

Not verified yet: the sign-up button path has been tested only with unit tests, not against a real
Cognito pool.

- [ ] In dev, run one sign-up end to end: click Signup, create the account, confirm the email code and
  land signed in (then enrol MFA and check the ID token claim as in the acceptance steps below).
- [ ] Know the limit: the PKCE verifier, state and nonce live in `sessionStorage` of the tab that started
  the flow. Opening the confirmation link from the email in a different tab or browser loses them, and the
  app ends in the generic sign-in error (`no_pending_sign_in` in the logs), as it does for sign-in. This
  is likelier at sign-up because the user leaves for their mailbox. Entering the emailed code on the
  managed login page in the same tab avoids it.

## Known gaps (not closed by this change)

- No CAPTCHA or bot protection on sign-up. Advanced security (ENFORCED) gives risk scoring only.
- Cognito's default email sender sends about 50 emails a day, which caps sign-ups and password
  resets. Move to SES before real customers.
- No email-domain allowlist or invitation step: anyone with an email address can sign up.
- One user is one tenant. There are no multi-user tenants or invitations yet; a colleague who signs
  up gets a separate, empty tenant.
- Abandoned, unconfirmed sign-ups are kept by Cognito for a limited time and then removed; there is no
  clean-up of confirmed but unused accounts.
- Managed login shows the "Sign up" link only after the pool update is applied.
- Pre-existing users keep the tenant they have. Admin-created users are unaffected.
- The `t-` tenant prefix is reserved for derived tenants. The trigger refuses a stored tenant that starts
  with `t-` unless it equals `t-` plus that user's own sub. Admins must never assign `t-` ids.
- Cost scales with the number of accounts: there are no per-account or global caps on uploads,
  assessments or storage, and the API usage plan is off (WAF rate limit and stage throttle only). Set an
  AWS budget alarm before opening sign-up to real customers.
- Email abuse: an attacker can exhaust the default sender's daily quota (SignUp, ResendConfirmationCode,
  ForgotPassword), which also blocks password resets for admin-created users, and can send confirmation
  mail to third parties. SES plus a CAPTCHA or WAF in front of Cognito is required before production.
- A deleted and re-created user gets a new sub, so a new tenant; the old tenant's data is orphaned until
  retention removes it.
- With the dev switch `enable_self_signup && lambda_artifact_bucket != ""`, a plan run without the
  artifact values turns self sign-up off (safe direction).

## Rollout order and acceptance

1. Merge and apply the bootstrap PR (Lambda permission for the Cognito principal) first. Applying the
   pool update without the invoke permission makes every sign-in fail closed until it exists.
2. Run the dev deploy. Expect an in-place update of the user pool plus five creates (function, role,
   role policy, log group, permission), and no replacement of the pool.
3. Acceptance: sign up, confirm the email, enrol MFA, sign in, decode the ID token and check that
   `custom:tenant_id` equals `t-` plus the `sub`. If the claim is absent the API rejects the request
   (`missing_tenant_claim`), so this fails closed.
