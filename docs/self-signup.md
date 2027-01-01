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
  and `nonce`. The domain uses managed login version 2. The Amazon Cognito Developer Guide (managed
  login endpoints) lists `/signup` as a direct link with the same parameters as `/oauth2/authorize`,
  and `/logout` with `client_id` and `logout_uri`. Neither has been tried on version 2 in our pool
  yet (see the checklist below). Login and Sign in still open `/oauth2/authorize`. After
  confirming, the user continues through the same authorization code flow, so the ID token and
  `custom:tenant_id` handling is unchanged.
- Optional `selfSignUpEnabled` in the frontend runtime `config.json` (default `true` when absent) hides
  the Signup/Sign up buttons when `false`; Get Started then opens sign-in. Set it to `false` whenever the
  pool has `enable_self_signup = false`, otherwise the buttons lead to a page without a sign-up form.
  It is a UI switch only, not a control: Cognito enforces sign-up.

## Sign-in only on the managed login pages

The web client allows no direct sign-in through the Cognito API (`ALLOW_USER_SRP_AUTH` was removed on
2027-01-01): nothing in the site, the scripts or the runbooks used it, and a program could try passwords with it.
Users who are signed in notice nothing: no token is revoked, and the next sign-in is on the same pages.

We could not confirm in AWS's documentation that the password form of managed login works without that flow, and
have not tried it. So after the deploy, sign out and sign in once with password and authenticator app. If it is
refused, add `"ALLOW_USER_SRP_AUTH"` back to `explicit_auth_flows` in `infra/modules/auth/main.tf` and deploy; the
client is changed in place.

## Login page style

The sign-in and sign-up pages are Cognito managed login version 2, styled by
`aws_cognito_managed_login_branding.web` (`infra/modules/auth/branding.tf`). The colours are in
`infra/modules/auth/login_branding.json` and come from `frontend/src/landing/tokens.css`; light and dark
follow the browser. There is no logo, because no official file has been supplied.

Version 2 shows no page for a client without a style, so order matters:

- **Roll out.** The bootstrap change that lets the pipeline manage login branding must be applied by a
  person first. The deploy then creates the style and, only after that succeeds, switches the domain from
  version 1 to 2 in place. Someone halfway through signing in may have to start again.

If something goes wrong, first check which version the domain is on (Cognito console, Domain), then:

- **The style is refused; the domain is still on version 1.** Sign-in works on the classic pages, but the
  failed apply also skips the frontend publish, and every later deploy fails the same way until this is
  fixed. Correct the settings, or revert the whole commit. A revert is safe here because the domain never
  left version 1. Setting only the version back does not help: the style would be tried again.
- **The style exists; the domain update failed.** On version 1 the classic pages work: run the deploy
  again, or set `managed_login_version = 1` to unblock it.
- **The domain is on version 2 and the pages are bad.** Set `managed_login_version = 1` in
  `infra/modules/auth/main.tf`, change nothing else, and deploy. The classic pages need no style, and the
  unused style does no harm. **Do not revert the whole commit in this state**: that also removes the
  style, and Terraform destroys it before it switches the domain, so sign-in is down in between. To
  remove the style, do it in a later, separate deploy.
- **The deploy says the style already exists.** The provider saves a new style only after reading it back,
  so a failed read can leave one in AWS that Terraform does not know. A person deletes it in the Cognito
  console while the domain is on version 1, or it is adopted with an `import` block
  (`<pool id>,<style id>`).

Any change of version also updates `backend/tests/test_infra_login_branding_static.py`, which pins it.

- **Replacement of the web client** also replaces its style, and the pages are down while that runs.
  Switch to version 1 first.

## Verify before public launch

Sign-up has been run against the dev pool on the classic pages (version 1). The
results on version 2 are in the list; the items without a tick are still open.

- [ ] In dev, run one sign-up end to end: click Signup, create the account, confirm the email code and
  land signed in (then enrol MFA and check the ID token claim as in the acceptance steps below).
- On 2026-12-22 the owner saw these work on version 2: sign-in, sign-up, a wrong password ("Incorrect
  username or password", which does not say which), a password reset and sign-out. Open below: light mode
  of the login pages, keyboard focus, and the second plan.
- [ ] After the switch to version 2: sign in, sign up, reset a password and sign out, in light and dark
  mode, and check that each page loads with our colours and that sign-out returns to the landing page.
  Include a wrong password (error message) and a keyboard focus on the main button: those parts keep
  Cognito's own defaults or have low contrast against the button.
  Then run a second plan and check that it shows no change to the style.
- [x] On version 2, repeat a sign-up with an email address that has never been used, entering the code once.
  Done by the owner on 2026-12-22: the code was asked for once, no "CONFIRMED" error, signed in, and
  History was empty. The CloudTrail check below was not made.
  Check in the CloudTrail event history that there is a single `Confirm_POST` event (or the version 2
  equivalent; its event name has not been checked) and that the authenticator set-up page stays up. The
  reason is "Code entry error" below.
- [ ] Know the limit: the PKCE verifier, state and nonce live in `sessionStorage` of the tab that started
  the flow. Opening the confirmation link from the email in a different tab or browser loses them, and the
  app ends in the generic sign-in error (`no_pending_sign_in` in the logs), as it does for sign-in. This
  is likelier at sign-up because the user leaves for their mailbox. Entering the emailed code on the
  managed login page in the same tab avoids it.

### Code entry error seen on the classic pages

On 2026-12-22 a sign-up on the classic pages (version 1) ended on "User cannot be confirmed. Current status
is CONFIRMED". The CloudTrail event history (UTC) shows the confirm form submitted twice, about 3 seconds
apart:

| Time | Event |
|---|---|
| 02:04:48 | `Signup_POST` |
| 02:05:14 | `Confirm_POST`, accepted |
| 02:05:15 | `AssociateSoftwareToken` and `MfaRegister_GET`: the authenticator set-up page was served |
| 02:05:17 | A second `Confirm_POST` from the same browser, then `Confirm_GET`: the error page |
| 02:05:29, 02:06:12 | More `Confirm_POST` events, with a `ResendCode_POST` at 02:05:44 |
| 02:16:41, 02:16:44 | After a normal sign-in, MFA enrolled and a token issued |

The first submit succeeded; the second replaced the authenticator page with the error. What triggered the
second submit is not known (a double click, Enter plus a click, a resubmit by the browser or an extension,
or a slow page): the owner reports entering the code once. Sign-ups on 2026-12-18 and 2026-12-21 through the
same classic pages had a single `Confirm_POST` and worked. Whether version 2 behaves differently has not
been tested.

Recovery: go back to the site and choose Login. The account is confirmed and works.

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
- Cost scales with the number of accounts: a tenant gets 30 uploads a day, but there is no
  cap for all accounts together, and the API usage plan is off (WAF rate limit and stage throttle only).
  Set an AWS budget before opening sign-up to real customers (`docs/alarms.md`, Cost).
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
