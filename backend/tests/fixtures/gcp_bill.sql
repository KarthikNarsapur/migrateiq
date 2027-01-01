-- The question about the bill, as it must be (DETAILED_BILL in collector/migrateiq_collect_gcp.py).
-- No engine has run it. Each part was compared by reading with docs/gcp-inventory-format.md.
-- Change a part here only after you have compared it again.
WITH bill AS (
  SELECT
    -- "Which rows": the chosen projects, and costs without a project.
    IFNULL(project.id, '') AS project,
    (IFNULL(project.id, '') = '' OR project.id IN UNNEST(@projects)) AS chosen,
    -- "kind": the first row of the table that fits. The month begins at midnight in Los Angeles.
    CASE
      WHEN LOWER(cost_type) = 'tax' THEN 'tax'
      WHEN LOWER(cost_type) = 'rounding_error' THEN 'rounding'
      WHEN LOWER(cost_type) = 'adjustment' THEN 'adjustment'
      WHEN IFNULL(LOWER(cost_type), '') != 'regular' THEN 'other'
      WHEN usage_start_time < TIMESTAMP(
        PARSE_DATE('%Y%m%d', CONCAT(@month, '01')), 'America/Los_Angeles') THEN 'earlier_month'
      WHEN LOWER(sku.description) LIKE 'commitment%' THEN 'commitment_fee'
      ELSE 'usage'
    END AS kind,
    IFNULL(resource.global_name, '') AS global_name,
    IFNULL(resource.name, '') AS name,
    IFNULL(location.zone, '') AS zone,
    IFNULL(IFNULL(NULLIF(location.region, ''), location.location), '') AS region,
    IFNULL(service.id, '') AS service_id,
    IFNULL(service.description, '') AS service,
    IFNULL(sku.id, '') AS sku_id,
    IFNULL(sku.description, '') AS sku,
    -- "first_usage", "last_usage": only use in the month itself.
    IF(
      usage_start_time >= TIMESTAMP(
        PARSE_DATE('%Y%m%d', CONCAT(@month, '01')), 'America/Los_Angeles')
      AND usage_start_time < TIMESTAMP(
        DATE_ADD(PARSE_DATE('%Y%m%d', CONCAT(@month, '01')), INTERVAL 1 MONTH),
        'America/Los_Angeles'),
      usage_start_time,
      NULL
    ) AS used_at,
    -- "Rounding, USD and the total": the rate of USD is always 1.
    currency,
    IF(currency = 'USD', 1, currency_conversion_rate) AS rate,
    -- The cost is one part without a type, and each credit is one more. UNNEST of NULL has no rows.
    ARRAY_CONCAT(
      [STRUCT('' AS type, IFNULL(cost, 0) AS amount)],
      ARRAY(
        SELECT AS STRUCT
          IFNULL(NULLIF(credit.type, ''), 'UNKNOWN') AS type,
          IFNULL(credit.amount, 0) AS amount
        FROM UNNEST(credits) AS credit
      )
    ) AS parts
  FROM TABLE_NAME
  WHERE invoice.month = @month
    /* RECENT_BILL
    AND (
      _PARTITIONTIME >= TIMESTAMP(
        DATE_SUB(PARSE_DATE('%Y%m%d', CONCAT(@month, '01')), INTERVAL 1 MONTH))
      OR _PARTITIONTIME IS NULL
    )
    */
),
amounts AS (
  SELECT
    bill.project,
    bill.chosen,
    -- Tax, rounding and other have no resource. The short name counts only without the full one.
    IF(bill.kind IN ('tax', 'rounding', 'other'), '', bill.global_name) AS global_name,
    IF(bill.kind IN ('tax', 'rounding', 'other') OR bill.global_name != '', '', bill.name)
      AS name,
    IF(bill.kind IN ('tax', 'rounding', 'other') OR bill.global_name != '', '', bill.zone)
      AS zone,
    bill.region,
    bill.service_id,
    bill.sku_id,
    bill.kind,
    part.type AS credit,
    bill.service,
    bill.sku,
    -- Each part is rounded once, before it is added. The rate goes from USD to the currency, so USD
    -- is the amount divided by it.
    CAST(part.amount AS NUMERIC) AS amount,
    CAST(IF(bill.rate > 0, part.amount / bill.rate, 0) AS NUMERIC) AS usd,
    (part.amount != 0 AND NOT IFNULL(bill.rate > 0, FALSE)) AS unrated,
    bill.currency,
    bill.used_at
  FROM bill, UNNEST(bill.parts) AS part
)
SELECT
  GROUPING(kind) AS is_total,
  project,
  global_name,
  name,
  zone,
  region,
  service_id,
  sku_id,
  kind,
  credit,
  -- Of the projects that were not chosen: only whether there are any, and the first and last use.
  MIN(IF(chosen, service, NULL)) AS service,
  MIN(IF(chosen, sku, NULL)) AS sku,
  SUM(IF(chosen, amount, 0)) AS amount,
  SUM(IF(chosen, usd, 0)) AS usd,
  LOGICAL_OR(chosen AND unrated) AS unrated,
  MIN(IF(chosen, currency, NULL)) AS first_currency,
  MAX(IF(chosen, currency, NULL)) AS last_currency,
  LOGICAL_OR(NOT chosen) AS other_projects,
  FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%SZ', MIN(used_at), 'UTC') AS first_usage,
  FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%SZ', MAX(used_at), 'UTC') AS last_usage
FROM amounts
GROUP BY GROUPING SETS (
  (chosen, project, global_name, name, zone, region, service_id, sku_id, kind, credit),
  ()
)
HAVING chosen OR GROUPING(kind) = 1
