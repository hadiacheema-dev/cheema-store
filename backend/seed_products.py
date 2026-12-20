
import json
from urllib.request import Request, urlopen
from urllib.error import HTTPError

URL = "http://127.0.0.1:8000/products"

products = [
    ("Wheat", "Chakki", "1001", "kg", 90, 110, 500, 50),
    ("Atta", "Chakki", "1002", "kg", 100, 120, 250, 30),
    ("Chokar", "Chakki", "1003", "kg", 40, 60, 100, 15),
    ("Fine Atta", "Chakki", "1004", "kg", 110, 130, 150, 20),
    ("Sugar", "Grocery", "1005", "kg", 150, 165, 100, 20),
    ("Basmati Rice", "Grocery", "1006", "kg", 280, 320, 80, 15),
    ("Daal Chana", "Grocery", "1007", "kg", 250, 280, 50, 10),
    ("Daal Masoor", "Grocery", "1008", "kg", 260, 290, 40, 10),
    ("Daal Moong", "Grocery", "1009", "kg", 320, 350, 30, 10),
    ("White Chana", "Grocery", "1010", "kg", 280, 310, 40, 10),
    ("Cooking Oil", "Grocery", "1011", "litre", 500, 550, 50, 10),
    ("Ghee", "Grocery", "1012", "kg", 480, 530, 40, 10),
    ("Salt", "Grocery", "1013", "packet", 45, 60, 30, 5),
    ("Tea", "Grocery", "1014", "packet", 450, 490, 20, 5),
    ("Surf", "Household", "1015", "packet", 250, 280, 25, 5),
    ("Soap", "Personal Care", "1016", "piece", 90, 110, 30, 5),
    ("Biscuits", "Snacks", "1017", "packet", 25, 30, 60, 10),
    ("Milk", "Dairy", "1018", "litre", 200, 230, 4, 10),
    ("Soft Drink", "Beverages", "1019", "bottle", 90, 110, 3, 10),
    ("Shampoo", "Personal Care", "1020", "bottle", 350, 400, 2, 5)
]

fields = [
    "name", "category", "barcode", "unit",
    "purchase_price", "selling_price",
    "stock_quantity", "minimum_stock"
]

added = 0
skipped = 0
failed = 0

for product in products:
    data = dict(zip(fields, product))

    request = Request(
        URL,
        data=json.dumps(data).encode(),
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    try:
        with urlopen(request, timeout=10) as response:
            print(f"Added: {data['name']}")
            added += 1

    except HTTPError as e:
        if e.code == 409:
            print(f"Already exists: {data['name']}")
            skipped += 1
        else:
            print(f"Failed: {data['name']} - {e.code}")
            failed += 1

print("\nImport finished!")
print(f"Added: {added}")
print(f"Skipped: {skipped}")
print(f"Failed: {failed}")
