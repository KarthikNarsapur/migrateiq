# AWS collector

`collector/migrateiq_collect.py` is a script that a customer runs in their own AWS account. It writes one file,
`migrateiq-aws-inventory.json`, which they upload to MigrateIQ. The file format is in `docs/aws-inventory-format.md`.

## Run it

1. Sign in to the AWS console and open **CloudShell**.
2. Choose **Actions > Upload file** and select `migrateiq_collect.py`.
3. Run `python3 migrateiq_collect.py --label Production`. The label is a name for the account in the report.
4. Read the maximum cost and answer `y`. (`--yes` skips the question.)
5. Choose **Actions > Download file**, enter `migrateiq-aws-inventory.json`, and upload that file to MigrateIQ.

If CloudShell closes, run the same command again. Regions that were finished less than 24 hours ago are not read
again. They are kept in `.migrateiq-collector-cache`, which only you can open and which is deleted once the file is
written.

The script covers one account. Run it once in each account you want in the report. AWS GovCloud and AWS China are
not supported.

## What it reads

- Every enabled Region: servers, disks, RDS and Aurora databases, S3 buckets, Reserved Instances and Savings Plans.
  Also load balancers, NAT gateways, Elastic IP addresses, snapshots and EFS file systems.
  For disks and databases also the date they were created, to tell which of them last month's bill can have.
- CloudWatch, for the last 14 days: CPU use of running servers and of databases that are not stopped, and memory use of servers that send
  `mem_used_percent` with the CloudWatch agent (the agent on Windows uses another name, which is not read). Also the
  size of buckets and Aurora databases, and the bytes that load balancers and NAT gateways passed on.
- Cost Explorer, for the last full month: cost and usage by Region, service and usage type, for this account only. Credits, refunds,
  taxes and discounts are kept apart from the cost of the services. So is any kind of cost that the script does not
  know; it then names it on the screen.

If something cannot be read, the script says so, marks it in the file, and continues.

## What it does not do

- It changes nothing, and sends nothing anywhere. It can only make the calls in `ALLOWED_CALLS`, at the top of the
  script. A test checks that there is no other way to call AWS or the network.
- It does not write passwords, user data, environment variables, IP addresses, file contents, or tags other than
  `Name`. Names are written as you typed them. Account IDs are replaced with `ACCOUNT`.
- Of an Elastic IP it writes the AWS ID and whether it is used, never the address. Of snapshots it writes how many there are, and
  details only of old ones whose disk is gone.
- It does not list DocumentDB and Neptune. They appear in the costs only.

You can read the file before uploading it: `python3 -m json.tool migrateiq-aws-inventory.json | less`

## What AWS charges

About 1.00 USD at most for one run, and a few cents for most accounts:

| Service | Price | Limit for one run |
|---|---|---|
| Cost Explorer | 0.01 USD per request | 50 requests, counting retries |
| CloudWatch | 0.01 USD per 1,000 metrics | 50,000 metrics, without automatic repeats of failed requests |

The script shows the number of CloudWatch metrics before it reads them. If costs need more than 50 requests, the
file has no costs and says so. A run that is started again counts from zero.

## Permissions

An administrator needs nothing more. This is the smallest policy for anyone else, apart from access to CloudShell
itself. The script reads the whole account, so the resource is `*`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "ce:GetCostAndUsage",
        "cloudwatch:GetMetricData",
        "cloudwatch:ListMetrics",
        "ec2:DescribeAddresses",
        "ec2:DescribeInstances",
        "ec2:DescribeNatGateways",
        "ec2:DescribeRegions",
        "ec2:DescribeReservedInstances",
        "ec2:DescribeSnapshots",
        "ec2:DescribeVolumes",
        "elasticfilesystem:DescribeFileSystems",
        "elasticloadbalancing:DescribeLoadBalancers",
        "rds:DescribeDBClusters",
        "rds:DescribeDBInstances",
        "rds:DescribeReservedDBInstances",
        "s3:GetBucketLocation",
        "s3:ListAllMyBuckets",
        "savingsplans:DescribeSavingsPlans"
      ],
      "Resource": "*"
    }
  ]
}
```

IAM users and roles can read costs only if the account's root user has turned on **IAM user and role access to Billing
information**.
