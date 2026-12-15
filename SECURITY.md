# Security Policy

MigrateIQ processes customer server inventories and is built to meet the AWS
Foundational Technical Review. We take vulnerability reports seriously.

## Reporting a vulnerability

Do not open a public issue for a security problem.

Preferred: use GitHub private vulnerability reporting on this repository
(Security tab, "Report a vulnerability").

Alternative: email the security mailbox at `TODO: security mailbox address`.
This address has not been set up yet. Until it is, use private vulnerability
reporting.

Please include:

- A description of the issue and its impact.
- Steps to reproduce, or a proof of concept.
- The affected component, endpoint or commit, if known.
- Whether the issue involves cross-tenant data access.

Do not include real customer data, credentials or tokens in a report.

## What to expect

These are the targets we aim for. They are not contractual.

- Acknowledgement within 3 business days.
- Initial assessment and severity within 10 business days.
- Fix or mitigation plan communicated after triage, prioritised by severity.
- Coordinated disclosure: we ask that you do not publish details until a fix
  is available or 90 days have passed, whichever comes first.

## Supported versions

Only the latest commit on `main` and the versions deployed from it are
supported. There are no long-term-support branches.

## Scope

In scope:

- Backend APIs, Lambda functions, Step Functions workflows.
- The web frontend and its CloudFront distribution.
- Infrastructure code and CI/CD workflows in this repository.
- Tenant isolation, authentication and authorisation, and file upload handling.

Out of scope:

- Denial-of-service and volumetric testing.
- Social engineering of maintainers or customers.
- Findings that require physical access or a compromised user device.
- Vulnerabilities in third-party services that are not caused by our configuration.

## Testing rules

- Test only against accounts and tenants you own.
- Do not access, modify or exfiltrate data belonging to other tenants.
- Stop and report as soon as you confirm access to data that is not yours.
