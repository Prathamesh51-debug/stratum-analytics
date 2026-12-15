"""Generate small, deterministic synthetic fixtures; no customer evidence is implied.

Run ``python sample_data/generate_business_fixture.py`` from the repository root.
The constants below are independent, hand-calculated benchmark references.
"""

import argparse
from pathlib import Path


ORDERS = """OrderID,CustomerID,OrderDate,Revenue,Category,Status,Currency
o001,c001,2026-01-02,100,Hardware,paid,USD
o002,c002,2026-01-05,200,Software,paid,USD
o003,c001,2026-01-15,50,Hardware,paid,USD
o004,c003,2026-01-20,300,Services,cancelled,USD
o005,c003,2026-01-25,150,Services,paid,USD
o006,c002,2026-02-02,120,Software,paid,USD
o007,c004,2026-02-10,80,Hardware,paid,USD
o008,c001,2026-02-15,100,Hardware,paid,USD
o009,c999,2026-02-20,40,Services,paid,USD
o010,c004,not-a-date,25,Hardware,paid,USD
o011,c004,2026-02-25,,Hardware,paid,USD
o012,c002,2026-02-26,500,Software,pending,USD
"""

CUSTOMERS = """CustomerID,Segment,Region,UpdatedAt
c001,Enterprise,North,2025-12-01
c001,Enterprise,West,2026-01-01
c002,SMB,East,2026-01-01
c003,SMB,West,2026-01-01
c004,Enterprise,North,2026-01-01
"""

REFUNDS = """RefundID,OrderID,RefundDate,RefundAmount,RefundStatus
r001,o001,2026-01-10,20,approved
r002,o006,2026-02-12,10,approved
r002,o006,2026-02-12,10,approved
r003,o007,2026-02-15,5,requested
r004,o003,2026-01-30,10,approved
"""

REFERENCE = {
    'rows': 12,
    'missing_revenue': 1,
    'raw_revenue_sum': 1665,
    'raw_revenue_mean': 1665 / 11,
    'revenue_above_100_count': 5,
    'paid_row_count': 10,
    'category_revenue': {'Software': 820, 'Services': 490, 'Hardware': 355},
    'raw_monthly_revenue': {'2026-01': 800, '2026-02': 840},
    'eligible_paid_revenue': 840,
    'january_paid_revenue': 500,
    'monthly_net_revenue': [{'month': '2026-01', 'net_revenue': 470.0}, {'month': '2026-02', 'net_revenue': 330.0}],
    'join_guard': {'predicted_rows': 15, 'source_revenue': 1665, 'joined_revenue': 1915, 'blocked': True},
    'quality_failures': {'missing_revenue': 1, 'invalid_dates': 1, 'unknown_customers': 1},
}


# Upload order must be orders, customers, refunds to reproduce these aliases.
SQL_NET_REVENUE = """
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
ORDER BY month
""".strip()


def fixture_contents():
    return {
        'business_orders.csv': ORDERS.encode('utf-8'),
        'business_customers.csv': CUSTOMERS.encode('utf-8'),
        'business_refunds.csv': REFUNDS.encode('utf-8'),
    }


def write_fixtures(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, content in fixture_contents().items():
        path = directory / name
        path.write_bytes(content)
        paths.append(path)
    return paths


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    for generated in write_fixtures(args.output):
        print(generated)
