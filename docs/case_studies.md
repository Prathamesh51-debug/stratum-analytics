# Reproducible business walkthroughs

These are synthetic fixtures for demonstration and regression checks. They are not customer case studies, production results, or evidence of business impact. All amounts are USD. The examples exercise local calculations and SQLite; they do not establish live OpenAI model accuracy or PostgreSQL compatibility.

## Reproduce the inputs and benchmark

From the repository root:

```powershell
.venv\Scripts\python.exe sample_data\generate_business_fixture.py
```

Upload the resulting files in this order when following the SQL examples:

1. `sample_data/business_orders.csv`: 12 orders.
2. `sample_data/business_customers.csv`: 5 dimension rows, including two versions of customer `c001`.
3. `sample_data/business_refunds.csv`: 5 rows, including a repeated refund `r002`.

Select these datasets in this order in the SQL workspace so they map to `dataset_1`, `dataset_2`, and `dataset_3`. SQL table aliases follow the submitted dataset order, not filenames.

Run `POST /api/evaluation/run` to create a local evaluation snapshot. `GET /api/evaluation/latest` returns the latest snapshot; `GET /api/evaluation` lists previous runs. The suite independently creates these fixtures in a temporary store, evaluates 14 references, deletes the temporary datasets, and saves only the result in the current workspace. Existing uploaded datasets are not used or changed.

Each snapshot records actual and expected answers, per-check outcomes, fixture hashes, an implementation hash, and package versions. The reference constants live in `sample_data/generate_business_fixture.py`. A passing result covers these specific examples. Live model evaluation remains pending, including when an API key is configured; the local benchmark never calls OpenAI.

## Walkthrough 1: Explain the difference between raw sales and net paid revenue

### Question and definitions

The question is: “How much paid revenue did January and February produce, after approved refunds, without inflating sales when joining customer records?”

Raw EDA includes all populated revenue values regardless of status or date validity. Business revenue uses orders with `Status = paid`, populated `Revenue`, and a valid `OrderDate` from January 1 inclusive to March 1 exclusive, 2026, in UTC. Eligible revenue includes the unmatched customer `c999`; missing dimension metadata does not erase an otherwise eligible order.

Net revenue subtracts approved, deduplicated refunds from their original order's month. This is an order-month attribution definition, not cash flow by refund date. The repeated `r002` row represents a replay of the same refund. For these fixtures, grouping by refund/order ID and taking the maximum amount recovers it once. Conflicting refund versions would require a documented business rule before using this approach on other data.

### Inspect and reconcile

Ask the local analyst “Show Revenue by Category” and “Show monthly Revenue trend.” These raw EDA prompts should show:

- Category sums: Software 820, Services 490, Hardware 355; total 1,665.
- Monthly raw sums: January 800, February 840. The invalid-date order adds another 25 to the overall raw total but cannot enter a calendar month.
- One missing revenue cell, one invalid date, one unknown customer, and two order statuses outside `paid`.

Configure the business metric with date `OrderDate`, value `Revenue`, status `Status`, allowed statuses `["paid"]`, aggregation `sum`, currency `USD`, timezone `UTC`. January `[2026-01-01, 2026-02-01)` should return 500 from four orders; February `[2026-02-01, 2026-03-01)` should return 340 from four orders. Thus eligible paid revenue totals 840. Status, date, and numeric exclusions explain why this differs from raw EDA.

The metric endpoint compares against the immediately preceding interval of equal duration. February's 28-day comparison is January 4 through February 1, with revenue 400: the response difference is -60 and percent change is -15%. It is not a comparison against all of January's 500. To compare whole calendar months, use the separately calculated monthly totals.

Preview a left join of orders and customers on `CustomerID`. Because `c001` occurs three times in orders and twice in customers, the preview should report many-to-many matching keys, 15 output rows from 12 orders, and raw revenue inflated from 1,665 to 1,915. Materialization without explicit permission for that multiplication must return HTTP 409. This detects the problem; it does not decide which customer version the business should use.

### Apply a stated deduplication policy

For this fixture, the most recent `UpdatedAt` is the current customer record. Ties are broken by `Region DESC` only to make this demonstration deterministic. Production data should use a stable source version identifier or another approved tie-breaking rule.

```sql
WITH customer_ranked AS (
  SELECT *, ROW_NUMBER() OVER (
    PARTITION BY CustomerID ORDER BY UpdatedAt DESC, Region DESC
  ) AS row_num
  FROM dataset_2
), customer_current AS (
  SELECT * FROM customer_ranked WHERE row_num = 1
), refund_unique AS (
  SELECT RefundID, OrderID, MAX(RefundAmount) AS RefundAmount
  FROM dataset_3
  WHERE RefundStatus = 'approved'
  GROUP BY RefundID, OrderID
), refund_by_order AS (
  SELECT OrderID, SUM(RefundAmount) AS refunded
  FROM refund_unique GROUP BY OrderID
), eligible_orders AS (
  SELECT o.*, COALESCE(c.Region, 'Unknown') AS Region,
         COALESCE(r.refunded, 0) AS refunded
  FROM dataset_1 o
  LEFT JOIN customer_current c ON o.CustomerID = c.CustomerID
  LEFT JOIN refund_by_order r ON o.OrderID = r.OrderID
  WHERE o.Status = 'paid' AND o.Revenue IS NOT NULL
    AND date(o.OrderDate) >= '2026-01-01'
    AND date(o.OrderDate) < '2026-03-01'
)
SELECT substr(OrderDate, 1, 7) AS month,
       SUM(Revenue - refunded) AS net_revenue
FROM eligible_orders
GROUP BY substr(OrderDate, 1, 7)
ORDER BY month;
```

Expected answers are January **470** (500 minus approved refunds of 30) and February **330** (340 minus 10). The requested refund of 5 is excluded, and the duplicate approved refund is counted once. The total net revenue is **800**. The benchmark executes this exact CTE/window reference and compares both rows against independently specified constants.

Materializing the SQL result creates a new dataset whose provenance records the query, source dataset IDs and versions, creation time, and whether the 1,000-row result cap truncated the data. The two-row reference is complete. Check the truncation flag before interpreting larger materialized outputs as full datasets.

## Walkthrough 2: Measure repeat activity while keeping data defects visible

### Question and definitions

The question is: “How many customers first observed in January returned in February, and which quality issues affect the interpretation?”

Use the orders table with `CustomerID` as entity, `OrderDate` as date, `Status` as status, allowed statuses `["paid"]`, timezone UTC, and the period `[2026-01-01, 2026-03-01)`. A customer's cohort is its first observed status-eligible month in the available order history. Monthly activity counts unique customers, so several orders by one customer do not increase retention. This is observed activity retention, not a subscription churn measure or acquisition cohort from a customer master.

Unlike revenue, the cohort definition does not require a populated amount. The missing-revenue row therefore remains eligible activity if its date and customer ID are valid. The unknown master-data customer `c999` is retained and flagged; an analysis limited to verified customers would require a separate, explicit policy.

### Check quality before reading the result

Run required-value validation for `Revenue`, date validation for `OrderDate`, and a foreign-key rule from orders `CustomerID` to customers `CustomerID`. Expected failure counts are **1**, **1**, and **1**, respectively. Inspect the customer dimension's uniqueness rule: both `c001` rows violate uniqueness, so the rule reports **2 failing rows**, representing one repeated key. The refund ID uniqueness rule similarly reports two failing rows for `r002`.

Use the cohort endpoint with the above definition. Expected January membership is `c001`, `c002`, and `c003`: size **3**. January activity is **3 / 3 = 100%**; February activity is **2 / 3 = 66.6667%**, from returning customers `c001` and `c002`. The February cohort contains `c004` and `c999`: size **2**, with **100%** activity in its first observed month. No March retention value is justified by this observation window.

This SQLite reference independently reproduces membership and unique monthly counts:

```sql
WITH eligible AS (
  SELECT CustomerID, substr(OrderDate, 1, 7) AS activity_month
  FROM dataset_1
  WHERE Status = 'paid' AND CustomerID IS NOT NULL
    AND date(OrderDate) IS NOT NULL
), first_seen AS (
  SELECT CustomerID, MIN(activity_month) AS cohort
  FROM eligible GROUP BY CustomerID
), sizes AS (
  SELECT cohort, COUNT(*) AS cohort_size
  FROM first_seen GROUP BY cohort
), activity AS (
  SELECT DISTINCT e.CustomerID, e.activity_month, f.cohort
  FROM eligible e JOIN first_seen f USING (CustomerID)
  WHERE e.activity_month >= '2026-01' AND e.activity_month < '2026-03'
)
SELECT a.cohort, a.activity_month, s.cohort_size,
       COUNT(DISTINCT a.CustomerID) AS active_customers,
       100.0 * COUNT(DISTINCT a.CustomerID) / s.cohort_size AS retention_percent
FROM activity a JOIN sizes s USING (cohort)
WHERE a.cohort >= '2026-01' AND a.cohort < '2026-03'
GROUP BY a.cohort, a.activity_month, s.cohort_size
ORDER BY a.cohort, a.activity_month;
```

Expected rows are January/January `(3, 3, 100%)`, January/February `(3, 2, 66.6667%)`, and February/February `(2, 2, 100%)`, where each tuple is cohort size, active customers, and retention. The query emits observed activity rows; for other datasets, explicitly add a month grid when zero-activity months need to appear.

Save the cohort and quality configurations in a workflow, run it, and retain the immutable run snapshot. Its dataset version and configuration explain the calculation. Re-running after approved cleaning should create another run instead of replacing the earlier evidence. The current evaluation suite checks quality failures and the first walkthrough's financial references; this second walkthrough's retention answers are a reproducible manual extension, not an extra scored benchmark claim.
