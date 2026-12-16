# Storage module

KMS key, access log bucket, and the uploads and reports buckets for one
environment. Names derive from `name_prefix` (for example `migrateiq-dev`).

## Uploads bucket and malware scan results

GuardDuty Malware Protection for S3 scans objects under `incoming/` and tags
each one `GuardDutyMalwareScanStatus`. The scan role is created by hand in
`infra/bootstrap` and is referred to here only by name (`scan_role_name`, which
must equal the `scan_role_name` local in `infra/bootstrap/scan_role.tf`). The
uploads bucket policy then:

- exempts the scan role and its `GuardDutyMalwareProtection` session from the
  two encryption denies, because GuardDuty's validation object carries no
  encryption header;
- `NoReadUnlessClean`: denies `s3:GetObject` and `s3:GetObjectVersion` on every
  object in the bucket unless the object is tagged `NO_THREATS_FOUND`. This
  includes objects outside `incoming/`, which are never scanned and so never
  readable;
- `OnlyGuardDutyCanTagScanStatus`: denies setting the scan status tag with
  `PutObjectTagging` or `PutObjectVersionTagging`;
- `DenyScanTagOnUpload`: denies uploading an object that already carries the
  scan status tag.

All of these exempt the scan role and its session. The reports bucket policy is
unchanged. The data key policy has no statement for the scan role: the existing
`UseKeyThroughS3InThisAccount` statement already covers it, and KMS would
reject a key policy that names a role that does not exist yet.

Consequences for the backend:

- `HeadObject` needs `s3:GetObject`, so it is denied on an unscanned object.
  `assessment_start` must read the scan status with `get_object_tagging`, never
  with a HEAD request.
- The bucket is versioned and the tag belongs to an object version. The parser
  must read the tag and the object with the same `VersionId`.

Apply order: bootstrap (by hand, so the role exists), then this module, then the
scan module that creates the GuardDuty protection plan.

## Tests

`terraform test` in this directory runs plan-only checks that need no AWS
credentials. They cover `scan_role_name` validation and the key policy. They do
not cover the uploads bucket policy, because Terraform defers reading that
policy document at plan time. Review the rendered plan, and run the checklist
below after the first apply.

## Post-apply checklist (dev)

Run these after the storage change is applied and after the protection plan
exists. Use a normal principal such as an administrator role, not the scan role,
unless a step says otherwise.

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
  the scan role and confirm the name equals `scan_role_name` here and the trust
  policy names `malware-protection-plan.guardduty.amazonaws.com`.

## Verification status

Supported by AWS documentation:

- An object with no scan tag is unreadable under `NoReadUnlessClean`. This
  follows the tag-based access control example on the GuardDuty page.
- The scan status tag key is matched with `ForAnyValue:StringEquals` on
  `s3:RequestObjectTagKeys`, the form used in the same AWS example. The
  `ArnNotEquals` exemption on `aws:PrincipalArn` is this module's own addition,
  in place of `NotPrincipal`.

Not verified:

- Whether `aws:PrincipalArn` holds the role ARN or the session ARN for the scan
  role. Both are listed in the exemption.
- Whether GuardDuty's validation `PutObject` carries no encryption header. This
  is the reason for the exemption on the two encryption denies.
- That objects outside `incoming/` are never scanned and so stay unreadable. It
  depends on how `upload-url` builds keys.
- Whether the boundary's `kms:ResourceAliases` condition is evaluated for KMS
  calls that S3 makes on a role's behalf, and how long alias or tag changes take
  to propagate on the first scan.
- The KMS encryption-context values in the next section.

## Before production

- Bind key use to the buckets with a KMS encryption-context condition, for
  example `kms:EncryptionContext:aws:s3:arn` on the key policy statement. S3 puts
  the bucket ARN (with bucket keys, which are on here) or the object ARN in the
  encryption context. This would stop the key being used for anything but these
  buckets. It is not implemented, and the exact context value S3 sends in each
  case has not been verified.
