# End-to-end runbook notes

Scratch notes that the T2-8 runbook will absorb. Items marked "verify" were not
checked against provider or AWS documentation.

## Scan module (T2-1)

Apply order: bootstrap (by hand, creates `migrateiq-guardduty-scan-dev`), then
the storage module, then the scan module (`infra/modules/scan`), all through the
dev pipeline except bootstrap.

Post-apply checklist (from `infra/modules/storage/README.md`). Use a normal
principal such as an administrator role, not the scan role, unless a step says
otherwise.

- (a) Upload to `incoming/` without the encryption header: denied.
- (b) The protection plan reaches status ACTIVE. The scan role's write of
  GuardDuty's validation object must be allowed. If the plan is in ERROR, check
  the encryption denies and the exemption first.
- (c) Upload an object that carries a `GuardDutyMalwareScanStatus` tag: denied.
- (d) Set `GuardDutyMalwareScanStatus` on an existing object with
  `PutObjectTagging`: denied for a normal principal.
- (e) Read an object that has no scan tag: denied.
- (f) Read an object tagged `NO_THREATS_FOUND`: allowed.
- (g) Read an object tagged `THREATS_FOUND`: denied.
- (h) `HeadObject` and `GetObject` on an untagged object are denied for the
  Lambda role. This is expected: `assessment_start` must read tags with
  `get_object_tagging`, not HEAD.
- (i) For `THREATS_FOUND`, upload the standard EICAR test file through the real
  upload flow. Do not commit that file or its text to the repository. Your
  laptop's antivirus may flag or delete it when you create or download it; use
  an environment where that is acceptable or create it in memory.
- (j) After bootstrap is applied, run `aws iam get-role --role-name <name>` for
  the scan role and confirm the name equals `scan_role_name` in the storage
  module and the trust policy names
  `malware-protection-plan.guardduty.amazonaws.com`.

Also check after the first apply of the scan module:

- The scan module declares no `aws_guardduty_detector` and no
  `aws_s3_bucket_notification`. A static test enforces this. After apply, confirm
  the uploads bucket has EventBridge notifications on (GuardDuty sets this).
- The two alarms `migrateiq-dev-scan-failed` and `migrateiq-dev-scan-threats`
  exist and have no action until the SNS topic lands (T2-6, set
  `alarm_topic_arn`).

Verify (not checked against documentation):

- verify: the protection plan ARN format
  (`arn:<partition>:guardduty:<region>:<account>:malware-protection-plan/<id>`)
  used by the bootstrap apply and plan policies.
- verify: the maximum object size GuardDuty scans, and what status an object
  over the limit gets (likely `UNSUPPORTED`, which the failed alarm covers).
  Compare with the upload size limit in `upload-url`.
- verify: the scan result event shape (`detail-type`, `s3ObjectDetails.bucketName`,
  `scanResultDetails.scanResultStatus` and its values) used in the event rules.
- verify (pass/fail step): `AWS/Events` `TriggeredRules` is emitted for a rule
  with no target, which the alarms rely on. Send a test event matching the
  failed rule and confirm `migrateiq-dev-scan-failed` reaches ALARM. If it does
  not, add a target (needs `events:PutTargets` and `events:ListTargetsByRule` in
  bootstrap) or alarm on a different metric. The alarms treat missing data as
  not breaching, so a silent alarm is NOT evidence of a clean bucket.
- first check after apply: item (b), the plan status is ACTIVE. If the first
  apply fails with AccessDenied on tagging, suspect the `aws:ResourceTag`
  condition of `TagMalwareProtectionPlan` on a plan that does not exist yet.
- note for T2-6: the SNS topic policy must allow `cloudwatch.amazonaws.com` to
  publish before `alarm_topic_arn` is set.
- bootstrap is not needed now for this module: `events:ListTargetsByRule`,
  `events:PutTargets` and `events:RemoveTargets` are needed only when a rule
  target is added.
- verify: tag-on-create of the plan with the `TagMalwareProtectionPlan`
  statement in `infra/bootstrap/apply_scan.tf` (see its comment).
- verify: the GuardDuty detector must already exist in the region for a plan to
  be created. Terraform does not manage it; the owner enables it by hand.
