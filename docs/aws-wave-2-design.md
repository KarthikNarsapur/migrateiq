# Stage 5, wave 2: load balancers, NAT gateways, addresses, snapshots, EFS and data transfer

Status: **approved by the owner on 2026-12-24: the six services, the five new read permissions and the design
below.** Phase-1 plan: `phase-1-plan.md`.

## What the customer gets

Today these services are in the total, but marked "cost shown, savings not analysed". After this change:

| Service | Savings advice (stay) | In the main total | Move price |
|---|---|---|---|
| Load balancers | No traffic for 14 days: delete | Yes, medium confidence. Only the hourly price | Yes |
| NAT gateways | No traffic for 14 days: delete | Yes, medium confidence. Only the hourly price | Yes |
| Public IPv4 addresses | Elastic IP attached to nothing: release | Yes, high confidence | Yes |
| | Elastic IP on a stopped server | No, option: we do not know why it is stopped | |
| Snapshots | The disk no longer exists and the snapshot is older than 90 days: check, then delete | **No**, an "at most" figure beside it | Yes |
| EFS | Files in Standard only: move those not used to Infrequent Access | No, option: we do not know how often files are read | Yes |
| Data transfer | None. The cost is split into internet, other Regions, between zones | - | Yes |

"No traffic" means zero bytes in 14 days on something older than that. For a NAT gateway CloudWatch must also have data for at least 168 hours;
a load balancer without traffic has no data at all (corrected while building). A
load balancer with little traffic gets none, because it may be needed.

**Why snapshots are not in the total.** AWS stores only the changes since the last snapshot, and the list gives the size of the
disk, not of the snapshot. So the cost of one snapshot is not known. We show the real cost of all snapshots from the bill, and
which ones look unused, but claim no exact saving. A snapshot that belongs to a machine image is not suggested.

## New read permissions of the customer's role (13 becomes 18)

| Permission | What we keep of the answer |
|---|---|
| `elasticloadbalancing:DescribeLoadBalancers` | Name, type, scheme, state, creation time |
| `ec2:DescribeNatGateways` | ID, state, public or private, creation time |
| `ec2:DescribeAddresses` | ID, whether it is attached, and to which server. **Never the IP address** |
| `ec2:DescribeSnapshots` (own ones only) | How many there are. Of the 200 oldest that look unused: ID, disk size, size, tier, start time |
| `elasticfilesystem:DescribeFileSystems` | ID, size for each class, one or several zones, throughput, creation time |

All five only list. None can read a file, a snapshot's content or a secret, and none can change anything. The names of load
balancers and file systems are customer text and are treated like server names. ARNs, DNS names, descriptions and tags are dropped
at once. The same calls are added in four places that a test compares: the collector's list, the customer's role template, its
manual steps, and our session policy. Nothing changes in `infra/bootstrap`, and no function gets a new permission in our account.

**Roles that already exist** lack the five permissions. No real account is connected yet. If one is, the reading still works: the parts
that are refused are named in the report, and the page says how to update the role.

## The inventory file: version 3

New lists `load_balancers`, `nat_gateways`, `addresses`, `snapshots`, `file_systems`, each strict like the others, and new names for
`unread`. Traffic is stored as the hours with data and the sum in bytes. Limits: 5,000 of each. The contract is `aws-inventory-format.md`.
**Changed while building:** snapshots are one entry for each Region, with their number and the 200 oldest unused ones, and not a list of up to
100,000. The advice needs no more, and the file stays far below its size limit, also with daily backups. The reader still accepts versions 1 and 2, and shows these services by cost only.

## How the cost is worked out

- **Today:** from the bill, by its usage type, such as `NatGateway-Hours`. The saving on a load balancer uses its own
  list price and the customer's discount, because the bill does not name the type.
- **At the target:** the billed usage (hours, GB) times the target's list price for the same usage type, with today's
  discount only where the existing move rules already keep it. So no usage is guessed.
- If application and network load balancers are mixed and their capacity units have different prices, the higher
  one is taken and the figure has a note. (Corrected while building: it does not say "at most", because AWS also sells a dearer kind, Envoy.)
- A usage type that we do not know stays "not analysed". It is never guessed.
- An idle load balancer or NAT gateway frees its public addresses too. That is named, but not added to the saving.
- EFS counts for the data to move. Snapshots do not: the customer usually takes only the last one.

The price files get the new rows from the public price list (`AWSELB`, `AmazonVPC`, `AmazonEFS`, and `AmazonEC2`, which is read
already). They are refreshed for all 35 Regions, which also moves the refresh due on 2027-01-19.

## Cost

- **For us:** no new AWS resource. Reading takes a few seconds more for each Region.
- **For the customer:** the lists are free. The traffic figures cost 0.01 USD for 1,000 metrics, about one or two for each load
  balancer and NAT gateway, inside the existing cap.

## Order of work

1. Collector and reader, version 3, with the new permissions in all four places.
2. Prices for the new rows.
3. Savings and move, with their words in the page and both reports.
4. Fresh review, one pull request to dev for each step. The new permissions go live with step 1.

## Not checked yet

- For a classic load balancer the traffic figure is an estimate by AWS. Step 3 gives it low confidence and keeps it out of the total.
- The texts by which snapshots of machine images and of AWS Backup are recognised come from experience, not from a contract of AWS. The
  advice says "check first", and no amount is in the total.
- The names of these costs in Cost Explorer have not been compared with a bill that has all six services. An unknown name shows as
  "not analysed", so a wrong name can lose advice but not invent a cost.
- Nothing here has run against a real account other than the owner's first inventory file.
