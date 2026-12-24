/** Made-up savings and a made-up move with every part of docs/aws-assessment-api.md filled in. */

type Json = Record<string, unknown>;

const suggestion = (kind: string, resource: Json, change: [string, string], amounts: [string, string, string], over: Json = {}): Json => ({
  kind,
  resource: { kind: "server", region: "ap-south-1", id: null, name: null, ...resource },
  current: change[0],
  proposed: change[1],
  today: amounts[0],
  after: amounts[1],
  saving: amounts[2],
  confidence: "medium",
  notes: [],
  upfront: null,
  cpu_p95: null,
  cpu_maximum: null,
  memory_maximum: null,
  ...over,
});

const API = { id: "i-0a1b2c3d4e5f60001", name: "orders-api-1" };

export const SAVINGS: Json = {
  basis: "bill",
  prices_as_of: "2026-12-22",
  today: "4812.50",
  after: "3701.32",
  saving: "1111.18",
  suggestions: [
    suggestion("savings_plan", { kind: "account", region: null }, ["on demand", "Compute Savings Plan, 1 year, no upfront, 1.12 USD per hour"], ["1230.40", "817.60", "412.80"]),
    suggestion("smaller_size", API, ["m5.2xlarge", "m5.xlarge"], ["588.24", "294.12", "294.12"], {
      notes: ["memory_not_reduced"],
      cpu_p95: 21,
      cpu_maximum: 38.5,
      memory_maximum: 44.2,
    }),
    suggestion("reserved_database", { kind: "database_class", id: "db.r5.large, postgres, postgresql-license, multi" }, ["on demand", "1 Reserved Instance, 1 year, no upfront"], ["452.60", "294.19", "158.41"]),
    suggestion("newer_generation", { id: "i-0a1b2c3d4e5f60002", name: "reporting-batch" }, ["c5.2xlarge", "c7i.2xlarge"], ["412.45", "296.20", "116.25"], { notes: ["half_core_vcpus"], cpu_p95: 64.1, cpu_maximum: 91 }),
    suggestion("gp2_to_gp3", { kind: "disk", id: "vol-0f9e8d7c6b5a40001" }, ["gp2", "gp3, 3000 IOPS, 250 MiB/s"], ["228.00", "164.40", "63.60"], { confidence: "high" }),
    suggestion("unattached_volume", { kind: "disk", id: "vol-0f9e8d7c6b5a40002", region: "eu-west-1" }, ["gp3", "deleted"], ["44.00", "0.00", "44.00"]),
    suggestion("gp2_to_gp3", { kind: "disk", id: "vol-0f9e8d7c6b5a40003" }, ["gp2", "gp3, 3000 IOPS, 128 MiB/s"], ["85.00", "63.00", "22.00"], { confidence: "high" }),
  ],
  suggestions_count: 7,
  options: [
    suggestion("reserved_database", { kind: "database_class", id: "db.r5.large, postgres, postgresql-license, multi" }, ["on demand", "1 Reserved Instance, 3 years, all upfront"], ["452.60", "190.00", "262.60"], {
      confidence: "low",
      notes: ["instead_of_1_year"],
      upfront: "6840.00",
    }),
    suggestion("graviton", API, ["m5.2xlarge", "m7g.xlarge"], ["588.24", "238.70", "349.54"], { confidence: "low", cpu_p95: 21, cpu_maximum: 38.5, memory_maximum: 44.2 }),
    suggestion("s3_infrequent_access", { kind: "bucket", id: "customer-documents-archive" }, ["S3 Standard", "S3 Standard-IA"], ["118.20", "65.10", "53.10"], { confidence: "low" }),
  ],
  options_count: 3,
  no_plan: null,
  skipped: [
    { resource_kind: "database", reason: "not_shown_to_run_all_the_time_so_no_reservation", count: 1 },
    { resource_kind: "server", reason: "not_enough_cpu_history", count: 2 },
    { resource_kind: "server", reason: "spot", count: 3 },
  ],
  unmatched: {
    total: "640.10",
    by_reason: [
      { reason: "other_service", amount: "540.10" },
      { reason: "unknown_usage", amount: "100.00" },
    ],
    rows: [
      { region: "ap-south-1", service: "Amazon CloudFront", reason: "other_service", amount: "500.00" },
      { region: "ap-south-1", service: "EC2 - Other", reason: "unknown_usage", amount: "100.00" },
      { region: "global", service: "Amazon Route 53", reason: "other_service", amount: "40.10" },
    ],
    count: 3,
  },
  limits: [
    "shared_commitments_not_visible",
    "monthly_totals_do_not_show_the_hours_of_use",
    "a_new_resource_may_have_replaced_a_deleted_one",
    "savings_assume_the_new_type_gets_the_same_discount",
  ],
  regions_not_priced: [],
};

const service = (name: string, region: string, over: Json): Json => ({
  service: name,
  region,
  list_today: null,
  list_target: null,
  compared: 0,
  not_compared: 0,
  real_today: null,
  estimated_target: null,
  estimate_notes: [],
  estimate_gap: null,
  priced_share: null,
  ...over,
});

export const MOVE: Json = {
  target_region: "ap-southeast-1",
  account: "same",
  source_regions: ["ap-south-1", "eu-west-1"],
  regions_left_out: [{ region: "me-south-1", reason: "not_in_file" }],
  prices_as_of: "2026-12-22",
  list_today: "3890.20",
  list_target: "4279.22",
  estimate: { today: "3388.40", target: "3727.24", not_estimated: 2, notes: ["discount_may_not_move"] },
  services: [
    service("servers", "ap-south-1", { list_today: "2610.00", list_target: "2871.00", compared: 14, not_compared: 3, real_today: "2231.09", estimated_target: "2454.20", estimate_notes: ["discount_may_not_move"], priced_share: 0.91 }),
    service("disks", "ap-south-1", { list_today: "610.20", list_target: "671.22", compared: 22, real_today: "598.31", estimated_target: "658.14", priced_share: 1 }),
    service("databases", "ap-south-1", { list_today: "570.00", list_target: "627.00", compared: 2, not_compared: 1, real_today: "559.00", estimated_target: "614.90", priced_share: 0.88 }),
    service("buckets", "ap-south-1", { list_today: "100.00", list_target: "110.00", compared: 6, not_compared: 2, real_today: "118.20", estimate_gap: "size_unknown" }),
    service("disks", "eu-west-1", { not_compared: 1, real_today: "44.00", estimate_gap: "nothing_to_compare" }),
  ],
  bill: {
    total: "4812.50",
    after_discounts: true,
    staying: "61.80",
    not_analysed: "1200.10",
    not_analysed_rows: [
      { region: "ap-south-1", service: "Amazon CloudFront", amount: "500.00" },
      { region: "global", service: "Amazon Route 53", amount: "40.10" },
    ],
    not_analysed_count: 12,
  },
  not_priced: [
    { service: "servers", reason: "spot", count: 3 },
    { service: "buckets", reason: "not_measured", count: 2 },
  ],
  item_notes: [{ service: "servers", note: "stopped", count: 1 }],
  blockers: [
    { kind: "server_type", region: "ap-south-1", name: "m5.large", detail: "RunInstances", resources: ["i-0a1b2c3d4e5f60011", "i-0a1b2c3d4e5f60012"], resources_count: 2, alternative: "m6i.large", notes: [] },
    { kind: "database_class", region: "ap-south-1", name: "db.r5.large", detail: "postgres, multi", resources: ["orders-db"], resources_count: 1, alternative: "db.r6i.large", notes: ["engine_version_not_checked"] },
    { kind: "disk_type", region: "eu-west-1", name: "io2", detail: "", resources: ["vol-0f9e8d7c6b5a40009"], resources_count: 1, alternative: null, notes: [] },
  ],
  blockers_count: 3,
  data: [
    { region: "ap-south-1", disks_gb: "4300.00", databases_gb: "500.00", buckets_gb: "5120.50", file_systems_gb: "0.00", total_gb: "9920.50", unknown_sizes: 2, transfer_cost: "853.16", transfer_status: "priced" },
    { region: "eu-west-1", disks_gb: "500.00", databases_gb: "0.00", buckets_gb: "0.00", file_systems_gb: null, total_gb: "500.00", unknown_sizes: 0, transfer_cost: null, transfer_status: "not_priced" },
  ],
  transfer_total: "853.16",
  both_sides: { days: 30, cost: "4220.33", not_priced: 4 },
  commitments: [
    { kind: "reserved_server", region: "ap-south-1", description: "m5.large", product: "Linux/UNIX", count: 2, hourly_commitment: null, payment: "No Upfront", ends_at: "2027-06-01T00:00:00Z", tied_to: ["region"] },
    { kind: "savings_plan", region: "ap-south-1", description: "EC2Instance", product: null, count: null, hourly_commitment: "0.125", payment: "All Upfront", ends_at: null, tied_to: ["region"] },
  ],
  commitments_count: 2,
  buckets_without_region: 0,
  buckets_not_measured: 2,
  bill_warnings: [],
  not_included: [
    "snapshots_and_images",
    "network_components",
    "data_transfer_at_the_target",
    "requests",
    "encryption_keys",
    "changes_during_the_move",
    "tools_and_downtime",
    "licences",
  ],
};
