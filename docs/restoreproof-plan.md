# RestoreProof: full product plan

RestoreProof answers one question for an audited organisation: **can this application actually be
recovered, in what order, in how long, and can we prove it to an auditor?**

This is the plan Claude Code works from for RestoreProof. Read it with `CLAUDE.md` (the security rules
win over anything here) and `docs/product-plan.md`. RestoreProof is built after the shared platform from
the MigrateIQ plan exists (see section 9). Where this plan and the code disagree, trust the code and fix
the plan in the same PR.

## 1. Why this is not a copy of AWS's own tools

Checked on 2026-12-18 against AWS documentation. Re-check before any customer pitch.

| AWS capability | What it does | What it does not do (as far as the docs show) |
|---|---|---|
| AWS Backup restore testing | Scheduled restore tests across EBS, EC2, EFS, FSx, RDS, Aurora, DynamoDB, DocumentDB, Neptune and S3, with optional Lambda validation through EventBridge | Works one resource at a time, inside one account and Region. No application-level recovery order, no end-to-end measured recovery time |
| AWS Backup Audit Manager | Controls such as backup frequency and retention, daily compliance reports, import into AWS Audit Manager | Deployed per account and per Region. It audits whether backups follow policy, not whether the application can be rebuilt from them |
| AWS Resilience Hub | Estimates RTO and RPO per application component against a resiliency policy (including whether backups are copied to a fallback Region), and recommends changes | It estimates from configuration. It does not prove recovery, and I found no mention of failure-domain analysis, missing recovery dependencies, or tamper-evident evidence |

Sources: docs.aws.amazon.com/aws-backup/latest/devguide/restore-testing.html,
docs.aws.amazon.com/aws-backup/latest/devguide/aws-backup-audit-manager.html,
docs.aws.amazon.com/resilience-hub/latest/userguide/concepts-terms.html.

Rule for this product: **never rebuild what AWS Backup already does.** RestoreProof orchestrates and
verifies on top of AWS Backup restore jobs, and adds the four things below. If AWS ships one of them, we
drop our version and keep the rest.

### The four original ideas

1. **Failure-domain proof.** A backup that shares a failure domain with its source is not disaster
   recovery. We compute, per critical component, whether the recovery point survives loss of the account,
   the Region, the KMS key, or the principal that can delete it (ransomware or compromised admin).
2. **Recovery dependency coverage.** Backing up the database is not recovering the application. We find
   what the application needs in order to start (secrets, parameters, KMS key policies and grants, IAM
   roles, DNS and certificates, container images, network) and check each one is recoverable in the
   recovery location.
3. **Application-level restore order and measured RTO.** We build the dependency graph, derive the
   restore order, flag cycles and gaps, and run the restore in that order so the recovery time is
   measured end to end, not estimated per resource.
4. **Tamper-evident evidence.** Every finding and test result goes into a hash-chained ledger signed with
   a KMS key and anchored in write-once storage, with an offline verifier, so an auditor can check the
   evidence was not edited after the fact. A screenshot cannot do this.

## 2. Who buys it and why

- **Buyer:** head of infrastructure, CISO, or the compliance or internal-audit owner in BFSI, healthcare
  and other audited sectors.
- **Trigger:** an audit finding on DR testing, a regulator's request for evidence, a ransomware scare, or a
  contract that requires tested recovery.
- **Value:** fewer audit findings, shorter audit preparation, a defensible recovery-time number, and a
  list of what to fix in priority order.
- **CloudThat angle:** services follow the product (a DR assessment engagement, managed restore drills,
  remediation projects). Pricing is a CloudThat decision, not decided here.

## 3. Product scope across the whole roadmap

| Phase | Outcome | Customer access needed |
|---|---|---|
| P0 Platform | Shared platform extracted from MigrateIQ | none |
| P1 Recovery-path assessment | Model, rule engine, evidence ledger, report, from an uploaded export | none (customer uploads a file) |
| P2 Connected scanning | Read-only metadata scan of the customer's accounts, on a schedule, with drift alerts | a read-only role |
| P3 Restore proof | Application-level restore tests in a customer sandbox, with validation and measured RTO | a customer-owned test runner (section 6) |
| P4 Audit packs | Compliance mappings, auditor portal, evidence export | none |
| P5 More clouds | Azure and GCP backup providers behind the same model | per cloud |
| P6 Hardening and go-to-market | FTR, marketplace listing, partner motion, SOC 2 readiness | none |

Out of scope for every phase: backup execution itself (we do not take backups), data copying out of the
customer's account, billing and subscription mechanics until CloudThat decides pricing.

## 4. Domain model

- **Tenant** (customer organisation). Everything below is keyed `TENANT#<id>` (rule 2).
- **Application**: name, tier, owner, RPO and RTO targets, recovery location (Region and account).
- **Component**: one resource or group that belongs to an application (database, bucket, queue, secret,
  key, role, DNS record, image repository). Holds provider, type, identifier, account, Region, tags.
- **Edge**: `depends_on` between components, with a type (data, config, identity, network, secret).
  Sources: tags the customer sets, CloudFormation or Terraform state if provided, and inferred links
  such as an RDS instance's KMS key or a Lambda's environment references. Every edge records its source
  and confidence, and customers can confirm or remove it.
- **Recovery point**: what exists, where, when, encrypted with which key, copied where, lock status.
- **Control**: a rule from the catalog in section 5, with a version.
- **Finding**: a control evaluated on a component, with severity, evidence reference, and remediation text.
- **Test run**: a restore test, with plan, steps, timings, validation results, and outcome.
- **Ledger entry**: see section 7.

## 5. Rule catalog (each rule is a versioned, tested, pure function in `core/`)

Failure domain (FD): FD-1 backup vault in the source account with no copy elsewhere; FD-2 no
cross-Region copy for a tier that needs it; FD-3 recovery point encrypted with a key that shares the
source's failure domain or is pending deletion; FD-4 vault without a lock or immutability; FD-5 the
principals who can administer production can also delete the backups.

Dependency (DP): DP-1 a secret the application needs is not recoverable in the recovery location; DP-2 the
key policy or grants needed to restore are absent there; DP-3 roles or instance profiles are not
recreatable; DP-4 DNS records or certificates depend on a single Region; DP-5 parameters or config are not
backed up; DP-6 container images are not replicated.

Recovery point and time (RP, RT): RP-1 backup frequency is longer than the RPO; RP-2 the latest successful
recovery point is older than the RPO; RT-1 never restore-tested, or tested longer ago than policy; RT-2
measured or size-estimated restore time exceeds the RTO; RT-3 restore order undefined or cyclic; RT-4
restore succeeded but validation failed.

Compliance (CV): CV-1 retention below the framework minimum; CV-2 critical component with no owner or tier.

Every rule has a plain-language explanation, a remediation, positive and negative tests, and a mapping
row in `docs/restoreproof-controls.md` (section 8).

## 6. Security and trust model (the part auditors and FTR reviewers read first)

Principles: least access, customer-owned execution, data never leaves the customer, results are signed.

- **Phase P1:** no access to the customer's cloud. The customer runs a read-only collector script (open
  source, in this repository, readable in a few minutes) and uploads the JSON. Uploads follow MigrateIQ's
  rules: malware scan before processing, strict schema, size limits.
- **Phase P2, scanning role:** a CloudFormation template the customer deploys creates one read-only role
  that trusts our scanner account with a per-tenant ExternalId. Metadata `Describe*` and `List*` actions
  only. No data-plane reads (no `s3:GetObject`, no `dynamodb:Scan`, no `secretsmanager:GetSecretValue`).
  A test fails the build if the template contains any action outside a checked allow-list.
- **Phase P3, restore tests run in the customer's account:** the customer deploys a **test runner** stack
  into a designated sandbox account. It contains the Step Functions workflow, a validation Lambda, and
  roles limited by tag to resources the test creates, with a cost and time budget and automatic cleanup.
  The runner takes its schedule and plan from us, runs everything locally, and sends back only a signed
  result (timings, pass or fail, validation outputs). We hold no write access to production and no copy
  of customer data. This is also the answer to "who can delete my resources?".
- **Our own side:** rules 1 to 13 of `CLAUDE.md` apply unchanged. Cross-tenant tests are mandatory for every
  endpoint. Scanner credentials are short-lived STS sessions, never stored, with the tenant ExternalId read
  server-side from the tenant record. Assume-role calls are logged with the tenant and a correlation id.
- **Confused-deputy protection:** the ExternalId is generated by us, never chosen by the customer, and
  never accepted from a request body.

## 7. Evidence ledger (original idea 4)

- Each entry is canonical JSON (sorted keys, fixed encoding) with: tenant, application, component, rule or
  test id and version, result, timestamps, inputs hash, and the previous entry's hash.
- `hash = SHA-256(canonical entry)`. A KMS asymmetric key (ECC P-256, sign-only, separate from data keys)
  signs a checkpoint (latest hash and count) at a fixed interval.
- Each checkpoint is written to an S3 bucket with Object Lock in compliance mode in a separate logging
  account, so even an administrator of the product cannot rewrite history.
- A small offline verifier (Python script, standard library plus one signature dependency, published with
  its hash) takes an evidence bundle and the public key and says whether the chain is intact.
- Reports embed the chain head and signature. Changing a finding after the fact breaks verification.
- Open question: whether to add an RFC 3161 trusted timestamp. Decide with the compliance advisor.

## 8. Compliance mapping

Kept in `docs/restoreproof-controls.md` as a table: rule id, framework, clause, what evidence we produce.
Starting set: HIPAA Security Rule contingency plan (45 CFR 164.308(a)(7), including data backup, disaster
recovery and testing), ISO/IEC 27001:2022 (information backup and ICT readiness for business continuity),
SOC 2 availability criteria (recovery plan testing), and the Indian regulators' IT and business-continuity
requirements for banks and other regulated entities. **The clause numbers and the Indian references must
be confirmed with a compliance advisor before any claim is made to a customer.** A mapping the product
cannot support is shown as a gap, never as met.

## 9. Architecture

Reuse the MigrateIQ platform; do not fork it. Extract these into a shared layer first (P0): auth and
tenancy, scanned uploads, async job runner, report generation, API skeleton, web shell, alarms. RestoreProof
adds modules, not a second stack.

```
Collector script / scanner role -> inventory JSON -> uploads (scanned) -> parser (strict)
   -> model builder (applications, components, edges) -> rule engine (core/, pure) -> findings
   -> evidence ledger (hash chain, KMS-signed, Object Lock anchor) -> reports (PDF, CSV, evidence bundle)
Test runner (customer sandbox) -> signed results -> verifier -> ledger -> reports
Web app: applications, graph view, findings, test runs, reports, auditor view
```

Layout additions: `backend/src/migrateiq/restoreproof/{collector_schema,model,rules,ledger,reports}`
(pure logic in `core/restoreproof/`), `tools/collector/`, `tools/verifier/`, `infra/modules/restoreproof-*`,
`frontend/src/restoreproof/`. If P0 renames the package, follow the new name.

## 10. Work items

Every item is one branch and one PR, with tests first for security-critical code, negative and
cross-tenant tests, a fresh-context review, and an updated `docs/backlog.md`. "Acceptance" is the bar to ship.

### P0 Platform extraction
- **R-0.1** Extract shared platform modules behind stable interfaces, with MigrateIQ tests unchanged and green.
  Acceptance: MigrateIQ behaves identically; RestoreProof can add a module without touching tenancy code.
- **R-0.2** Product and module separation in the API (route prefixes, per-product authorisation, per-product alarms).
  Acceptance: a tenant entitled to one product gets 404 on the other's routes.

### P1 Recovery-path assessment
- **R-1.1** Collector script: read-only AWS calls (Backup, RDS, EBS, EFS, DynamoDB, S3 metadata, KMS metadata,
  Secrets Manager and SSM names only, Route 53, ACM, ECR). Output schema versioned. A test lists every API
  call it makes and fails on anything outside the allow-list.
- **R-1.2** Strict parser and schema for the inventory (standard library, size limits, unknown fields rejected).
- **R-1.3** Model builder: applications from tags or a customer-supplied mapping, edges with source and
  confidence, cycle detection, restore-order derivation. Acceptance: deterministic output on fixtures.
- **R-1.4** Rule engine and the full catalog in section 5, each with tests and remediation text.
- **R-1.5** Evidence ledger, signing, anchoring, and the offline verifier. Acceptance: tampering with any
  entry, or reordering entries, fails verification in a test.
- **R-1.6** Reports: PDF and CSV, an executive summary, findings ranked by risk, per-application recovery
  path, and the evidence bundle. Escape formula-like cells.
- **R-1.7** Web UI: upload, applications and graph view, findings, report download.
- **R-1.8** Synthetic fixtures only: a well-protected estate, a same-account-backups estate, a missing-secret
  estate, and a cyclic-dependency estate.

### P2 Connected scanning
- **R-2.1** Scanner role template and the allow-list test.
- **R-2.2** Connect flow: ExternalId generation, role verification, per-account status, revoke.
- **R-2.3** Scheduled scans with rate limits, backoff, partial-failure handling, and per-tenant quotas.
- **R-2.4** Drift detection and alerts (new gap, regression, fixed).
- **R-2.5** Multi-account and multi-Region support, including organisation-wide connection as an option.

### P3 Restore proof
- **R-3.1** Test-plan model: components, order, validation steps, budget, schedule, safety checks.
- **R-3.2** Test runner stack (customer sandbox): workflow, validation Lambda, tag-scoped roles, automatic
  cleanup, hard cost and time caps, and a kill switch. Built on AWS Backup restore jobs where they exist.
- **R-3.3** Validation framework: connectivity checks, customer-supplied queries or scripts, checksum and
  row-count comparisons. Customer code runs only inside the customer's account.
- **R-3.4** Signed result channel from the runner to us; verification before anything enters the ledger.
- **R-3.5** Measured RTO and RPO per application from real runs, with trend over time.
- **R-3.6** Failure-injection scenarios (key unavailable, secret missing, Region unavailable) as an option.

### P4 Audit packs
- **R-4.1** Controls mapping table and framework packs (section 8), with a visible "gap" state.
- **R-4.2** Auditor portal: read-only, time-limited, per-engagement links, full access logging.
- **R-4.3** Evidence export bundle with the verifier and instructions.
- **R-4.4** Scheduled report delivery.

### P5 More clouds
- **R-5.1** Provider interface (inventory, backup, restore) and a conformance test suite.
- **R-5.2** Azure Backup and Recovery Services provider. **R-5.3** GCP Backup and DR provider.

### P6 Hardening and go-to-market
- **R-6.1** FTR evidence pack for RestoreProof, including the cross-account access design.
- **R-6.2** Load, abuse and failure testing; a threat model per phase.
- **R-6.3** Prod account, separate permissions boundary, backup and DR for RestoreProof itself.
- **R-6.4** Marketplace listing and CloudThat delivery playbook.

## 11. Order and dependencies

```
R-0.x -> P1 (R-1.1 and R-1.2 first, then R-1.3, R-1.4, R-1.5, then R-1.6 and R-1.7)
P1 -> P2 -> P3        P4 can start after R-1.5 and R-1.6        P5 after P3
R-6.1 starts in P1 and is finalised last
```

## 12. Decisions only a person can take

1. Whether the product is positioned as a standalone offering or bundled with CloudThat services.
2. Pricing, quotas, data retention for inventory and evidence, and the support commitment.
3. Whether CloudThat will hold a logging account with Object Lock, and who administers it.
4. Which regulators and frameworks to claim; the compliance advisor confirms the mappings.
5. A design-partner customer willing to try the collector on a real estate.
6. Approval to connect any company account; ask Sana and IT first.

## 13. Risks

- **AWS ships a similar feature.** Mitigation: stay on the four original ideas, never rebuild Backup's own
  features, and keep the provider-neutral model for P5.
- **Dependency inference is wrong.** Mitigation: show source and confidence, let the customer confirm edges,
  never report a gap that rests on a low-confidence edge without saying so.
- **Customers will not deploy a test runner.** Mitigation: P1 and P2 are valuable alone; P3 is an upgrade.
- **Restore tests cost money or damage something.** Mitigation: sandbox account only, tag-scoped roles, hard
  caps, automatic cleanup, dry-run mode.
- **False sense of security from a good score.** Mitigation: the report states exactly what was and was
  not checked or tested, and when.

## 14. Definition of done for the MVP (through P1, then P3 for the full product)

- Every P1 item merged, CI green, Checkov clean, tests green in a clean clone.
- The verifier detects tampering in every tested case.
- A person has run the collector on a real estate and reviewed the report with an auditor-minded reader.
- The FTR evidence pack has no row pointing at something missing.
- No rule in `CLAUDE.md` is knowingly unmet; any exception is written down with a reason.
