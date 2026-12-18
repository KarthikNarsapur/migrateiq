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
