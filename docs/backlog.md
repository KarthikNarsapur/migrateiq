# MigrateIQ backlog (status: todo / doing / done / blocked-human)
## T1 (app)
A1 Autopilot (ship.sh, settings, policy)                          doing
A2 Pricing provider + snapshot script (human runs the script)     todo
A3 Frontend: sign-in with MFA, upload, start, results, strict CSP, static build   todo
A4 FTR evidence docs: architecture, security controls mapped to FTR items          todo
A5 RVTools alias check against a real sample export (human supplies a sanitised export)  blocked-human
## T2 (infra)
I1 Scan module (GuardDuty plan, alarms)                           doing
I2 API module: three Lambdas, REST API with Cognito ID-token authorizer, WAF, throttling, log groups; needs boundary widening via bootstrap (human runs infra/bootstrap/apply.sh)   todo
I3 Packaging + deploy workflow (hash-pinned runtime zip, Lambda code from S3); protected path, human merges   todo
I4 Web hosting: CloudFront + OAC + WAF (us-east-1 provider alias; check apply-role permissions first)   todo
I5 SNS topic + alarms: scan failures, 5xx, throttles, tenant_isolation_violation metric filter; human confirms the email subscription  todo
I6 End-to-end checklist run (clean file, EICAR, cross-tenant attempt)  todo (human signs in)
## Human only
H1 Run infra/bootstrap/apply.sh when told   H2 Run the price snapshot script  H3 Supply a sanitised RVTools export  H4 Confirm the SNS email  H5 CloudThat decisions: retention, quotas, connecting company accounts
