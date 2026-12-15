import csv
import random
from datetime import date, timedelta
from pathlib import Path


def generate(path):
    rng = random.Random(42)
    products = [
        ("Desk lamp", "Home", 28), ("Ceramic mug", "Home", 12),
        ("Notebook set", "Office", 18), ("Standing desk", "Office", 430),
        ("USB-C hub", "Technology", 58), ("Wireless keyboard", "Technology", 72),
        ("Trail backpack", "Outdoors", 86), ("Insulated bottle", "Outdoors", 32),
    ]
    headers = ["Transaction ID", "Order Date", "Customer ID", "Product ID", "Product Name",
               "Category", "Region", "Quantity", "Unit Price", "Discount", "Revenue",
               "Payment Method", "Order Status"]
    rows = []
    for index in range(1200):
        product_id = rng.randrange(len(products))
        name, category, price = products[product_id]
        when = date(2025, 1, 1) + timedelta(days=rng.randrange(365))
        day = when.strftime("%m/%d/%Y" if index % 13 == 0 else "%Y-%m-%d")
        quantity = rng.randint(1, 8)
        discount = rng.choice([0, 0, .05, .10, .15, .25])
        region = rng.choice(["North", "South", "East", "West"])
        paid = rng.choices(["Completed", "Returned", "Pending"], weights=[89, 7, 4])[0]
        revenue = round(quantity * price * (1 - discount), 2)
        rows.append([
            f"T{index + 10001}", day, f"C{rng.randrange(100, 500)}", f"P{product_id + 1:03}",
            name, category.lower() if index % 31 == 0 else category,
            "" if index % 23 == 0 else region, -quantity if index % 47 == 0 else quantity,
            "unknown" if index % 101 == 0 else price, discount,
            "" if index % 53 == 0 else revenue * 95 if index % 127 == 0 else revenue,
            rng.choice(["Credit card", "Debit card", "Bank transfer", "Wallet"]), paid,
        ])
    rows.extend(rows[index].copy() for index in range(12))
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(headers)
        writer.writerows(rows)


if __name__ == "__main__":
    generate(Path(__file__).with_name("sales_dataset.csv"))
