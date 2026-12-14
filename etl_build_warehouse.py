#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ETL: DataCo Smart Supply Chain -> BIDM star/snowflake warehouse (stage 2).

Idempotent: re-running drops and rebuilds every object, so the warehouse is
always a pure function of the raw CSV. Nothing is hand-edited.

Source : /downloads/dataco/DataCoSupplyChainDataset.csv
         DataCo SMART SUPPLY CHAIN FOR BIG DATA ANALYSIS (Mendeley Data,
         DOI 10.17632/8x2fvg2k6.5, CC BY 4.0)
         sha256 fa6d022ed437155e1a2f0378710602848703c8a7f203f7ff5d77805bf8480aa6
Output : /downloads/bidm/warehouse_bidm.sqlite, /downloads/bidm/csv/*.csv,
         /downloads/bidm/etl_run_log.txt

Run: python3 etl_build_warehouse.py
"""

import hashlib
import os
import sqlite3

import sys
import urllib.request

import numpy as np
import pandas as pd

_HERE = os.path.dirname(os.path.abspath(__file__))
BASE = _HERE
RAW = os.path.join(_HERE, "dataco", "DataCoSupplyChainDataset.csv")
DB_PATH = os.path.join(BASE, "warehouse_bidm.sqlite")
CSV_DIR = os.path.join(BASE, "csv")
LOG_PATH = os.path.join(BASE, "etl_run_log.txt")

EXPECTED_SHA256 = "fa6d022ed437155e1a2f0378710602848703c8a7f203f7ff5d77805bf8480aa6"
RAW_URL = ("https://huggingface.co/idoyaaran/dataco-supply-chain-model/"
            "resolve/main/DataCoSupplyChainDataset.csv")
EXPECTED_ROWS = 180_519
EXPECTED_ORDERS = 65_752

log_lines = []


def log(msg=""):
    print(msg)
    log_lines.append(str(msg))


def rule(title):
    log()
    log("=" * 78)
    log(title)
    log("=" * 78)


cleaning_log = []


def note(step, action, detail):
    cleaning_log.append({"step": step, "action": action, "detail": detail})
    log(f"  [{step}] {action}")
    log(f"        {detail}")


# ---------------------------------------------------------------- 1. EXTRACT
rule("STEP 1 - EXTRACT")
if not os.path.exists(RAW):
    os.makedirs(os.path.dirname(RAW), exist_ok=True)
    log("Raw dataset not found. Downloading the licensed DataCo source...")
    try:
        urllib.request.urlretrieve(RAW_URL, RAW)
    except Exception as exc:
        log(f"Download failed: {exc}")
        log("Download the DataCo CSV manually and place it at: " + RAW)
        sys.exit(2)
sha = hashlib.sha256(open(RAW, "rb").read()).hexdigest()
log(f"source file      : {RAW}")
log(f"size (bytes)     : {os.path.getsize(RAW):,}")
log(f"sha256           : {sha}")
log(f"matches publisher: {sha == EXPECTED_SHA256}")

# Latin-1 (not UTF-8), CRLF line endings, comma separated. low_memory=False
# stops pandas from inferring dtypes per chunk.
df = pd.read_csv(RAW, encoding="latin-1", low_memory=False)
log(f"parsed shape     : {df.shape[0]:,} rows x {df.shape[1]} columns")

# ------------------------------------------------------------------ 2. CLEAN
rule("STEP 2 - CLEAN")

# 2.1 Header names carry trailing spaces in the raw file
#     ('Days for shipping (real)     '), which breaks every reference.
raw_cols = list(df.columns)
df.columns = [c.strip() for c in df.columns]
changed = [(r, c) for r, c in zip(raw_cols, df.columns) if r != c]
note("2.1", "Normalise whitespace in column names (check)",
     f"{len(changed)} of {len(raw_cols)} headers changed. The CSV header is already clean: "
     f"the trailing spaces ('Days for shipping (real)     ') appear only in the publisher's "
     f"data dictionary file, not in the data, so no rename was needed. Stripping is kept in "
     f"the script so a re-export of the source cannot break the column references.")

# 2.2 Drop the five columns that carry no information or carry risk.
drop_reasons = {
    "Order Zipcode": "86.23% null (155,679/180,519); redundant with the delivery geography",
    "Product Description": "100% null (180,519/180,519)",
    "Product Status": "constant 0 in every row (zero variance)",
    "Customer Email": "constant 'XXXXXXXXX' in every row; no information, PII-shaped",
    "Customer Password": "constant 'XXXXXXXXX' in every row; no information, PII-shaped",
}
for col, why in drop_reasons.items():
    stats = f"nulls={int(df[col].isna().sum()):,}, distinct={int(df[col].nunique(dropna=True)):,}"
    df = df.drop(columns=[col])
    note("2.2", f"Drop column '{col}'", f"{why} [{stats}]")
log(f"  columns after drops: {df.shape[1]}")

# 2.3 Explicit null handling for the two sparse fields that survive.
n_lname = int(df["Customer Lname"].isna().sum())
df["Customer Lname"] = df["Customer Lname"].fillna("Unknown")
note("2.3", "Customer Lname nulls -> literal 'Unknown'",
     f"{n_lname} rows. Filled, not dropped, so the line measures survive; the gap "
     f"stays visible as the value 'Unknown' in dim_customer.")

n_zip = int(df["Customer Zipcode"].isna().sum())
note("2.3", "Customer Zipcode nulls -> left NULL",
     f"{n_zip} rows. Those rows are field-shifted in the source (City='CA', "
     f"State='95758'), so no ZIP is imputed; the dimension column is NULL.")

# 2.4 Naming trap: three 'per order' columns are per LINE.
line_level = {c: int((df.groupby("Order Id")[c].nunique() > 1).sum())
              for c in ["Order Profit Per Order", "Order Item Total", "Benefit per order"]}
note("2.4", "'Order Profit Per Order' / 'Order Item Total' / 'Benefit per order' are PER-LINE",
     "; ".join(f"{c} varies inside {n:,} of 65,752 orders" for c, n in line_level.items())
     + ". A per-order name that takes different values on different lines of one order "
       "is a per-line value. It is summed at line grain and never treated as an "
       "order-level constant.")

# 2.5 'Benefit per order' is a byte-identical duplicate of 'Order Profit Per Order'.
dup_profit = bool((df["Benefit per order"] == df["Order Profit Per Order"]).all())
note("2.5", "'Benefit per order' == 'Order Profit Per Order'",
     f"Identical in all {len(df):,} rows ({dup_profit}). Both survive in the fact "
     f"(benefit_per_order, profit_per_line) for source traceability, but they are the "
     f"same number and must never be added together.")

# 2.6 'Electronics' is the name of two different category ids.
dups = [n for n in df["Category Name"].unique()
        if df.loc[df["Category Name"] == n, "Category Id"].nunique() > 1]
dup_detail = "; ".join(
    f"'{n}' -> ids {sorted(df.loc[df['Category Name'] == n, 'Category Id'].unique().tolist())}"
    f" (departments {sorted(df.loc[df['Category Name'] == n, 'Department Name'].unique().tolist())})"
    for n in dups)
note("2.6", "Category name is not unique - key the category on Category Id",
     f"{dup_detail}. 51 Category Ids, 50 Category Names. dim_category is therefore "
     f"keyed on source_category_id and carries the name as a label only.")

# 2.7 Geography is not a strict name hierarchy: 102 city names appear in more
#     than one region, 19 state codes in more than one country.
geo = df[["Market", "Order Region", "Order Country", "Order State", "Order City"]]
n_amb_city = int((geo.groupby("Order City")[["Market", "Order Region", "Order Country"]]
                  .nunique().max(axis=1) > 1).sum())
n_amb_state = int((geo.groupby("Order State")["Order Country"].nunique() > 1).sum())
note("2.7", "Build geography on the full 5-level path, not on city name alone",
     f"{n_amb_city} city names occur in more than one region/country and {n_amb_state} "
     f"state codes in more than one country. dim_geography therefore has one row per "
     f"distinct (market, region, country, state, city) path; grouping by a single "
     f"level is still a clean drill-down step.")

# 2.8 Dates: the raw strings are US-format month/day/year plus HH:MM.
od = pd.to_datetime(df["order date (DateOrders)"], format="%m/%d/%Y %H:%M")
sd = pd.to_datetime(df["shipping date (DateOrders)"], format="%m/%d/%Y %H:%M")
note("2.8", "Parse both date columns explicitly",
     f"format '%m/%d/%Y %H:%M'; order dates {od.min():%Y-%m-%d}..{od.max():%Y-%m-%d}, "
     f"shipping dates {sd.min():%Y-%m-%d}..{sd.max():%Y-%m-%d}, 0 parse failures.")

# 2.9 Text values carry trailing spaces ('Books ', 'West of USA '). Left in,
#     they split a single member into two in every GROUP BY, so they are
#     stripped here and the affected columns are reported.
trim_report = []
for c in [c for c in df.columns if df[c].dtype == object]:
    s = df[c].astype("string")
    n = int((s != s.str.strip()).sum())
    if n:
        df[c] = s.str.strip()
        trim_report.append(f"{c}={n:,} rows")
note("2.9", "Strip leading/trailing whitespace from text values",
     "; ".join(trim_report) + ". Without this, 'West of USA ' and 'West of USA' become "
     "two different regions and 'Books ' becomes a second category that matches no "
     "product name, which silently splits every OLAP group.")

# ---------------------------------------------------------------- 3. DERIVE
rule("STEP 3 - DERIVE (surrogate keys and warehouse attributes)")

# Every surrogate key is assigned from the sorted natural key, so a rebuild
# produces identical keys. Natural keys are kept in the dimensions for audit.
def add_surrogate(dim, natural_cols, key_name):
    dim = dim.sort_values(natural_cols, kind="mergesort").reset_index(drop=True)
    dim.insert(0, key_name, np.arange(1, len(dim) + 1, dtype="int64"))
    return dim


# 3.1 dim_date - one row per calendar day, covering BOTH date roles.
d_min, d_max = min(od.min(), sd.min()), max(od.max(), sd.max())
cal = pd.date_range(d_min.normalize(), d_max.normalize(), freq="D")
dim_date = pd.DataFrame({
    "date_key": cal.strftime("%Y%m%d").astype(int),
    "full_date": cal.strftime("%Y-%m-%d"),
    "year": cal.year,
    "quarter": cal.quarter,
    "year_quarter": cal.year.astype(str) + "-Q" + cal.quarter.astype(str),
    "month": cal.month,
    "month_name": cal.strftime("%B"),
    "day_of_month": cal.day,
    "day_of_week": cal.dayofweek + 1,          # 1 = Monday .. 7 = Sunday
    "day_name": cal.strftime("%A"),
    "iso_week": cal.isocalendar().week.astype(int),
    "is_weekend": (cal.dayofweek >= 5).astype(int),
})
log(f"  dim_date rows: {len(dim_date):,} days ({dim_date.full_date.iloc[0]}..{dim_date.full_date.iloc[-1]})")

# 3.2 dim_department / dim_category / dim_product - the snowflake branch
dim_department = add_surrogate(
    df[["Department Id", "Department Name"]].drop_duplicates()
      .rename(columns={"Department Id": "source_department_id",
                       "Department Name": "department_name"}),
    ["source_department_id"], "department_key")

cat = (df[["Category Id", "Category Name", "Department Id"]].drop_duplicates()
         .rename(columns={"Category Id": "source_category_id",
                          "Category Name": "category_name",
                          "Department Id": "source_department_id"}))
cat = cat.merge(dim_department[["department_key", "source_department_id"]],
                on="source_department_id", how="left")
dim_category = add_surrogate(cat, ["source_category_id"], "category_key")[
    ["category_key", "source_category_id", "category_name", "department_key"]]

prod = (df[["Order Item Cardprod Id", "Product Name", "Product Price",
            "Product Image", "Category Id"]].drop_duplicates()
          .rename(columns={"Order Item Cardprod Id": "source_product_card_id",
                           "Product Name": "product_name",
                           "Product Price": "product_price",
                           "Product Image": "product_image_url",
                           "Category Id": "source_category_id"}))
prod = prod.merge(dim_category[["category_key", "source_category_id"]],
                  on="source_category_id", how="left")
dim_product = add_surrogate(prod, ["source_product_card_id"], "product_key")[
    ["product_key", "source_product_card_id", "product_name", "product_price",
     "product_image_url", "category_key"]]

log(f"  dim_department rows: {len(dim_department):,}")
log(f"  dim_category   rows: {len(dim_category):,} (51 ids, 50 distinct names)")
log(f"  dim_product    rows: {len(dim_product):,}")

# 3.3 dim_customer - one row per customer, attributes as of the last order.
cust = (df.sort_values("order date (DateOrders)")
          .groupby("Customer Id").last().reset_index()
          [["Customer Id", "Customer Fname", "Customer Lname", "Customer Segment",
            "Customer City", "Customer State", "Customer Country", "Customer Street",
            "Customer Zipcode", "Latitude", "Longitude"]]
          .rename(columns={"Customer Id": "source_customer_id",
                           "Customer Fname": "first_name",
                           "Customer Lname": "last_name",
                           "Customer Segment": "segment",
                           "Customer City": "customer_city",
                           "Customer State": "customer_state",
                           "Customer Country": "customer_country",
                           "Customer Street": "customer_street",
                           "Customer Zipcode": "customer_zipcode",
                           "Latitude": "latitude",
                           "Longitude": "longitude"}))
dim_customer = add_surrogate(cust, ["source_customer_id"], "customer_key")
_amb = int((df.groupby("Customer Id")[["Customer Fname", "Customer Lname", "Customer Segment",
             "Customer City", "Customer State", "Customer Country", "Customer Street",
             "Latitude", "Longitude"]].nunique().max(axis=1) > 1).sum())
log(f"  dim_customer rows: {len(dim_customer):,}; Customer Ids with more than one "
    f"attribute set: {_amb} (0 means the customer dimension is safe at customer grain)")

# 3.4 dim_geography - delivery geography, one row per distinct 5-level path.
geo = (df[["Market", "Order Region", "Order Country", "Order State", "Order City"]]
       .drop_duplicates()
       .rename(columns={"Market": "market", "Order Region": "region",
                        "Order Country": "country", "Order State": "state",
                        "Order City": "city"}))
dim_geography = add_surrogate(geo, ["market", "region", "country", "state", "city"],
                              "geography_key")
log(f"  dim_geography  rows: {len(dim_geography):,} distinct market/region/country/state/city paths")

# 3.5 The three small conformed dimensions.
dim_shipping_mode = add_surrogate(
    df[["Shipping Mode", "Days for shipment (scheduled)"]].drop_duplicates()
      .rename(columns={"Shipping Mode": "shipping_mode",
                       "Days for shipment (scheduled)": "scheduled_days"}),
    ["shipping_mode"], "shipping_mode_key")

dim_order_status = add_surrogate(
    df[["Order Status"]].drop_duplicates().rename(columns={"Order Status": "order_status"}),
    ["order_status"], "order_status_key")

dim_payment_type = add_surrogate(
    df[["Type"]].drop_duplicates().rename(columns={"Type": "payment_type"}),
    ["payment_type"], "payment_type_key")

log(f"  dim_shipping_mode rows: {len(dim_shipping_mode)} "
    f"(scheduled days is 1:1 with mode: {dim_shipping_mode.set_index('shipping_mode')['scheduled_days'].to_dict()})")
log(f"  dim_order_status  rows: {len(dim_order_status)}")
log(f"  dim_payment_type  rows: {len(dim_payment_type)}")

# ------------------------------------------------------------------ 4. FACT
rule("STEP 4 - FACT TABLE (grain: one row per order line)")

NATURAL_KEYS = ["Customer Id", "Order Item Cardprod Id", "Market", "Order Region",
                "Order Country", "Order State", "Order City", "Shipping Mode",
                "Order Status", "Type"]
f = df[NATURAL_KEYS].copy()          # natural keys, kept only long enough to resolve surrogates
f["source_order_item_id"] = df["Order Item Id"].astype("int64")
f = f.join(pd.DataFrame({
    "source_order_id": df["Order Id"].astype("int64"),
    "order_date_key": od.dt.strftime("%Y%m%d").astype("int64"),
    "ship_date_key": sd.dt.strftime("%Y%m%d").astype("int64"),
    "sales": df["Sales"].astype(float),                                   # qty * unit price, before discount
    "quantity": df["Order Item Quantity"].astype("int64"),
    "discount_amount": df["Order Item Discount"].astype(float),
    "discount_rate": df["Order Item Discount Rate"].astype(float),
    "profit_per_line": df["Order Profit Per Order"].astype(float),
    "benefit_per_order": df["Benefit per order"].astype(float),           # identical to profit_per_line
    "scheduled_shipping_days": df["Days for shipment (scheduled)"].astype("int64"),
    "actual_shipping_days": df["Days for shipping (real)"].astype("int64"),  # LEAKAGE - see dq_leakage_guard
    "late_delivery_risk": df["Late_delivery_risk"].astype("int64"),        # the stage-5 target
}))

# Resolve every dimension key by joining on the natural key. A how='left'
# join is used deliberately: any unmatched row shows up as a NULL key and is
# caught by the referential-integrity check below instead of vanishing.
def key_lookup(dim, key_col, on):
    return dim[[key_col] + list(on.keys())].rename(columns=on)

f = (f
     .merge(key_lookup(dim_customer, "customer_key", {"source_customer_id": "Customer Id"}),
            on="Customer Id", how="left")
     .merge(key_lookup(dim_product, "product_key", {"source_product_card_id": "Order Item Cardprod Id"}),
            on="Order Item Cardprod Id", how="left")
     .merge(key_lookup(dim_geography, "geography_key",
                       {"market": "Market", "region": "Order Region", "country": "Order Country",
                        "state": "Order State", "city": "Order City"}),
            on=["Market", "Order Region", "Order Country", "Order State", "Order City"], how="left")
     .merge(key_lookup(dim_shipping_mode, "shipping_mode_key", {"shipping_mode": "Shipping Mode"}),
            on="Shipping Mode", how="left")
     .merge(key_lookup(dim_order_status, "order_status_key", {"order_status": "Order Status"}),
            on="Order Status", how="left")
     .merge(key_lookup(dim_payment_type, "payment_type_key", {"payment_type": "Type"}),
            on="Type", how="left"))

# Deterministic line key: source order-item order, 1..N.
f = f.sort_values("source_order_item_id", kind="mergesort").reset_index(drop=True)
f.insert(0, "order_line_key", np.arange(1, len(f) + 1, dtype="int64"))

fact = f[["order_line_key", "source_order_item_id", "source_order_id",
          "order_date_key", "ship_date_key", "customer_key", "product_key",
          "geography_key", "shipping_mode_key", "order_status_key", "payment_type_key",
          "sales", "quantity", "discount_amount", "discount_rate",
          "profit_per_line", "benefit_per_order", "scheduled_shipping_days",
          "actual_shipping_days", "late_delivery_risk"]]

log(f"  fact_order_lines rows: {len(fact):,} (expected {EXPECTED_ROWS:,})")
log(f"  distinct orders      : {fact.source_order_id.nunique():,} (expected {EXPECTED_ORDERS:,})")

# ------------------------------------------------- 5. LEAKAGE GUARD (evidence)
rule("STEP 5 - LEAKAGE GUARD")

# 'Delivery Status' is a perfect restatement of the target: every class-1 row
# is exactly 'Late delivery'. It is dropped from the warehouse entirely.
ct = pd.crosstab(df["Delivery Status"], df["Late_delivery_risk"])
delivery_status_is_copy = bool(((ct[1] > 0) == (ct.index == "Late delivery")).all())
log(f"  Delivery Status vs target crosstab:\n{ct.to_string()}")
log(f"  'Late delivery' == every class-1 row: {delivery_status_is_copy}")

# 'Days for shipping (real)' reproduces the target through a one-line rule:
# late <=> actual > scheduled. Measured here rather than asserted.
rule_agreement = float(((df["Days for shipping (real)"] >
                         df["Days for shipment (scheduled)"]).astype(int)
                        == df["Late_delivery_risk"]).mean())
log(f"  (actual shipping days > scheduled shipping days) == target in "
    f"{rule_agreement:.4%} of rows")

leakage_guard = pd.DataFrame([
    {"column_name": "Delivery Status", "source_column": "Delivery Status",
     "warehouse_status": "dropped from the warehouse",
     "evidence": f"'Late delivery' holds every one of the 98,977 class-1 rows and "
                 f"nothing else (crosstab confirmed: {delivery_status_is_copy}); the "
                 f"other 3 values hold only class-0 rows",
     "model_feature_allowed": 0},
    {"column_name": "actual_shipping_days", "source_column": "Days for shipping (real)",
     "warehouse_status": "kept in fact_order_lines for operational reporting, excluded from model features",
     "evidence": f"(actual > scheduled) reproduces late_delivery_risk in {rule_agreement:.4%} "
                 f"of the 180,519 rows, so a model given it learns the label, not the driver",
     "model_feature_allowed": 0},
    {"column_name": "late_delivery_risk", "source_column": "Late_delivery_risk",
     "warehouse_status": "kept in fact_order_lines",
     "evidence": "the stage-5 classification target (98,977 positive / 81,542 negative)",
     "model_feature_allowed": 0},
])

# ------------------------------------------------------------- 6. LOAD (DDL)
rule("STEP 6 - LOAD INTO SQLITE (explicit PK/FK constraints)")

DDL = {
"dim_date": """CREATE TABLE dim_date (
  date_key      INTEGER PRIMARY KEY,   -- YYYYMMDD
  full_date     TEXT NOT NULL,
  year          INTEGER NOT NULL,
  quarter       INTEGER NOT NULL,
  year_quarter  TEXT NOT NULL,
  month         INTEGER NOT NULL,
  month_name    TEXT NOT NULL,
  day_of_month  INTEGER NOT NULL,
  day_of_week   INTEGER NOT NULL,      -- 1=Mon .. 7=Sun
  day_name      TEXT NOT NULL,
  iso_week      INTEGER NOT NULL,
  is_weekend    INTEGER NOT NULL)""",

"dim_customer": """CREATE TABLE dim_customer (
  customer_key       INTEGER PRIMARY KEY,
  source_customer_id INTEGER NOT NULL,
  first_name         TEXT,
  last_name          TEXT,
  segment            TEXT,
  customer_city      TEXT,
  customer_state     TEXT,
  customer_country   TEXT,
  customer_street    TEXT,
  customer_zipcode   REAL,
  latitude           REAL,
  longitude          REAL)""",

"dim_department": """CREATE TABLE dim_department (
  department_key       INTEGER PRIMARY KEY,
  source_department_id INTEGER NOT NULL,
  department_name      TEXT NOT NULL)""",

"dim_category": """CREATE TABLE dim_category (
  category_key       INTEGER PRIMARY KEY,
  source_category_id INTEGER NOT NULL,
  category_name      TEXT NOT NULL,
  department_key     INTEGER NOT NULL REFERENCES dim_department(department_key))""",

"dim_product": """CREATE TABLE dim_product (
  product_key            INTEGER PRIMARY KEY,
  source_product_card_id INTEGER NOT NULL,
  product_name           TEXT NOT NULL,
  product_price          REAL,
  product_image_url      TEXT,
  category_key           INTEGER NOT NULL REFERENCES dim_category(category_key))""",

"dim_geography": """CREATE TABLE dim_geography (
  geography_key INTEGER PRIMARY KEY,
  market        TEXT NOT NULL,
  region        TEXT NOT NULL,
  country       TEXT NOT NULL,
  state         TEXT NOT NULL,
  city          TEXT NOT NULL)""",

"dim_shipping_mode": """CREATE TABLE dim_shipping_mode (
  shipping_mode_key INTEGER PRIMARY KEY,
  shipping_mode     TEXT NOT NULL,
  scheduled_days    INTEGER NOT NULL)""",

"dim_order_status": """CREATE TABLE dim_order_status (
  order_status_key INTEGER PRIMARY KEY,
  order_status     TEXT NOT NULL)""",

"dim_payment_type": """CREATE TABLE dim_payment_type (
  payment_type_key INTEGER PRIMARY KEY,
  payment_type     TEXT NOT NULL)""",

"fact_order_lines": """CREATE TABLE fact_order_lines (
  order_line_key         INTEGER PRIMARY KEY,
  source_order_item_id   INTEGER NOT NULL,
  source_order_id        INTEGER NOT NULL,
  order_date_key         INTEGER NOT NULL REFERENCES dim_date(date_key),
  ship_date_key          INTEGER NOT NULL REFERENCES dim_date(date_key),
  customer_key           INTEGER NOT NULL REFERENCES dim_customer(customer_key),
  product_key            INTEGER NOT NULL REFERENCES dim_product(product_key),
  geography_key          INTEGER NOT NULL REFERENCES dim_geography(geography_key),
  shipping_mode_key      INTEGER NOT NULL REFERENCES dim_shipping_mode(shipping_mode_key),
  order_status_key       INTEGER NOT NULL REFERENCES dim_order_status(order_status_key),
  payment_type_key       INTEGER NOT NULL REFERENCES dim_payment_type(payment_type_key),
  sales                  REAL    NOT NULL,   -- gross line sales, qty * unit price
  quantity               INTEGER NOT NULL,
  discount_amount        REAL    NOT NULL,
  discount_rate          REAL    NOT NULL,
  profit_per_line        REAL    NOT NULL,
  benefit_per_order      REAL    NOT NULL,   -- duplicate of profit_per_line
  scheduled_shipping_days INTEGER NOT NULL,
  actual_shipping_days   INTEGER NOT NULL,   -- LEAKAGE: excluded from model features
  late_delivery_risk     INTEGER NOT NULL)""",

"dq_leakage_guard": """CREATE TABLE dq_leakage_guard (
  column_name           TEXT PRIMARY KEY,
  source_column         TEXT,
  warehouse_status      TEXT,
  evidence              TEXT,
  model_feature_allowed INTEGER)""",
}

if os.path.exists(DB_PATH):
    os.remove(DB_PATH)          # idempotent rebuild
con = sqlite3.connect(DB_PATH)
con.execute("PRAGMA foreign_keys = ON")

for name, ddl in DDL.items():
    con.execute(f"DROP TABLE IF EXISTS {name}")
    con.execute(ddl)

tables = {
    "dim_date": dim_date, "dim_customer": dim_customer,
    "dim_department": dim_department, "dim_category": dim_category,
    "dim_product": dim_product, "dim_geography": dim_geography,
    "dim_shipping_mode": dim_shipping_mode, "dim_order_status": dim_order_status,
    "dim_payment_type": dim_payment_type, "fact_order_lines": fact,
    "dq_leakage_guard": leakage_guard,
}
for name, frame in tables.items():
    frame.to_sql(name, con, if_exists="append", index=False)

# Indexes on the fact's foreign keys: every OLAP query groups or filters on
# one of these, and without them SQLite scans 180k rows per join.
for col in ["order_date_key", "ship_date_key", "customer_key", "product_key",
            "geography_key", "shipping_mode_key", "order_status_key", "payment_type_key",
            "source_order_id"]:
    con.execute(f"CREATE INDEX ix_fact_{col} ON fact_order_lines({col})")
con.execute("CREATE INDEX ix_cat_dept ON dim_category(department_key)")
con.execute("CREATE INDEX ix_prod_cat ON dim_product(category_key)")

# Convenience views -------------------------------------------------------
con.execute("""
CREATE VIEW v_fact_denormalized AS
SELECT f.order_line_key, f.source_order_id, f.source_order_item_id,
       od.full_date AS order_date, od.year AS order_year, od.quarter AS order_quarter,
       od.year_quarter, od.month AS order_month, od.day_name,
       sd.full_date AS ship_date,
       c.segment, c.customer_country, c.customer_state, c.customer_city,
       p.product_name, cat.category_name, dpt.department_name,
       g.market, g.region, g.country, g.state, g.city,
       sm.shipping_mode, os.order_status, pt.payment_type,
       f.sales, f.quantity, f.discount_amount, f.discount_rate,
       f.profit_per_line, f.benefit_per_order,
       f.scheduled_shipping_days, f.actual_shipping_days, f.late_delivery_risk
FROM fact_order_lines f
JOIN dim_date od        ON od.date_key = f.order_date_key
JOIN dim_date sd        ON sd.date_key = f.ship_date_key
JOIN dim_customer c     ON c.customer_key = f.customer_key
JOIN dim_product p      ON p.product_key = f.product_key
JOIN dim_category cat   ON cat.category_key = p.category_key
JOIN dim_department dpt ON dpt.department_key = cat.department_key
JOIN dim_geography g    ON g.geography_key = f.geography_key
JOIN dim_shipping_mode sm ON sm.shipping_mode_key = f.shipping_mode_key
JOIN dim_order_status os  ON os.order_status_key = f.order_status_key
JOIN dim_payment_type pt  ON pt.payment_type_key = f.payment_type_key
""")

# Model-input view: the leakage columns are gone by construction, so stage 5
# cannot accidentally train on the label or on its 97.55% proxy.
con.execute("""
CREATE VIEW v_model_features AS
SELECT f.order_line_key, f.source_order_id,
       od.year AS order_year, od.quarter AS order_quarter, od.month AS order_month,
       od.day_of_week, od.day_name, od.is_weekend,
       c.segment, c.customer_country, c.customer_state,
       p.product_name, cat.category_name, dpt.department_name, p.product_price,
       g.market, g.region, g.country, g.state,
       sm.shipping_mode, os.order_status, pt.payment_type,
       f.sales, f.quantity, f.discount_amount, f.discount_rate,
       f.profit_per_line, f.scheduled_shipping_days
FROM fact_order_lines f
JOIN dim_date od        ON od.date_key = f.order_date_key
JOIN dim_customer c     ON c.customer_key = f.customer_key
JOIN dim_product p      ON p.product_key = f.product_key
JOIN dim_category cat   ON cat.category_key = p.category_key
JOIN dim_department dpt ON dpt.department_key = cat.department_key
JOIN dim_geography g    ON g.geography_key = f.geography_key
JOIN dim_shipping_mode sm ON sm.shipping_mode_key = f.shipping_mode_key
JOIN dim_order_status os  ON os.order_status_key = f.order_status_key
JOIN dim_payment_type pt  ON pt.payment_type_key = f.payment_type_key
""")
con.commit()
log(f"  database written : {DB_PATH} ({os.path.getsize(DB_PATH)/1e6:.1f} MB)")
log("  views            : v_fact_denormalized, v_model_features")

# --------------------------------------------- 7. REFERENTIAL INTEGRITY CHECK
rule("STEP 7 - REFERENTIAL INTEGRITY (every fact FK must resolve)")

FK_MAP = [
    ("order_date_key",    "dim_date",          "date_key"),
    ("ship_date_key",     "dim_date",          "date_key"),
    ("customer_key",      "dim_customer",      "customer_key"),
    ("product_key",       "dim_product",       "product_key"),
    ("geography_key",     "dim_geography",     "geography_key"),
    ("shipping_mode_key", "dim_shipping_mode", "shipping_mode_key"),
    ("order_status_key",  "dim_order_status",  "order_status_key"),
    ("payment_type_key",  "dim_payment_type",  "payment_type_key"),
]
ri_failures = 0
for fk, dim, pk in FK_MAP:
    orphan = con.execute(
        f"SELECT COUNT(*) FROM fact_order_lines f LEFT JOIN {dim} d "
        f"ON f.{fk} = d.{pk} WHERE f.{fk} IS NULL OR d.{pk} IS NULL").fetchone()[0]
    distinct = con.execute(f"SELECT COUNT(DISTINCT {fk}) FROM fact_order_lines").fetchone()[0]
    ri_failures += orphan
    log(f"  fact.{fk:18s} -> {dim}.{pk:18s} unresolved rows: {orphan:6d}   "
        f"(distinct keys used: {distinct:,})")

# Snowflake branch integrity: product -> category -> department
orphan_cat = con.execute(
    "SELECT COUNT(*) FROM dim_product p LEFT JOIN dim_category c "
    "ON p.category_key = c.category_key WHERE c.category_key IS NULL").fetchone()[0]
orphan_dep = con.execute(
    "SELECT COUNT(*) FROM dim_category c LEFT JOIN dim_department d "
    "ON c.department_key = d.department_key WHERE d.department_key IS NULL").fetchone()[0]
ri_failures += orphan_cat + orphan_dep
log(f"  dim_product.category_key -> dim_category : unresolved {orphan_cat}")
log(f"  dim_category.department_key -> dim_department : unresolved {orphan_dep}")
log(f"  PRAGMA foreign_key_check violations: {len(con.execute('PRAGMA foreign_key_check').fetchall())}")
log(f"  RESULT: {'PASS - 0 unresolved foreign keys' if ri_failures == 0 else f'FAIL - {ri_failures} unresolved'}")

# --------------------------------------------------- 8. VERIFY THE WAREHOUSE
rule("STEP 8 - RECONCILIATION AND SANITY CHECKS")

checks = []
def check(label, ok, detail):
    checks.append((label, ok, detail))
    log(f"  [{'PASS' if ok else 'FAIL'}] {label}: {detail}")

rows, orders = con.execute(
    "SELECT COUNT(*), COUNT(DISTINCT source_order_id) FROM fact_order_lines").fetchone()
check("fact row count", rows == EXPECTED_ROWS, f"{rows:,} (expected {EXPECTED_ROWS:,})")
check("order count", orders == EXPECTED_ORDERS, f"{orders:,} (expected {EXPECTED_ORDERS:,})")

sums = con.execute("SELECT ROUND(SUM(sales),2), ROUND(SUM(profit_per_line),2), SUM(quantity) "
                   "FROM fact_order_lines").fetchone()
check("measure reconciliation vs raw CSV",
      abs(sums[0] - round(df["Sales"].sum(), 2)) < 0.01,
      f"SUM(sales)={sums[0]:,.2f} vs raw {df['Sales'].sum():,.2f}; "
      f"SUM(profit)={sums[1]:,.2f}; SUM(qty)={sums[2]:,}")

target = con.execute("SELECT SUM(late_delivery_risk), COUNT(*) FROM fact_order_lines").fetchone()
check("target preserved", target[0] == 98_977,
      f"{target[0]:,} positives of {target[1]:,} = {target[0]/target[1]:.4%}")

log("\n  Late-delivery rate by shipping mode (from the warehouse):")
for mode, n, rate in con.execute("""
        SELECT sm.shipping_mode, COUNT(*), AVG(f.late_delivery_risk)
        FROM fact_order_lines f JOIN dim_shipping_mode sm USING (shipping_mode_key)
        GROUP BY 1 ORDER BY 3 DESC"""):
    log(f"    {mode:16s} {n:7,} lines   late rate {rate:.4f}")

log("\n  Dimension cardinalities:")
for t in ["dim_date", "dim_customer", "dim_product", "dim_category",
          "dim_department", "dim_geography", "dim_shipping_mode",
          "dim_order_status", "dim_payment_type"]:
    log(f"    {t:20s} {con.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]:7,}")

# --------------------------------------------------------------- 9. CSV DUMP
rule("STEP 9 - EXPORT EVERY TABLE TO CSV")
os.makedirs(CSV_DIR, exist_ok=True)
for name in tables:
    path = os.path.join(CSV_DIR, f"{name}.csv")
    pd.read_sql_query(f"SELECT * FROM {name}", con).to_csv(path, index=False, encoding="utf-8")
    log(f"  {path}  ({os.path.getsize(path):,} bytes)")

con.close()

# ----------------------------------------------------------- 10. WRITE THE LOG
rule("STEP 10 - RUN LOG")
log(f"finished: {pd.Timestamp.now():%Y-%m-%d %H:%M:%S}")
log(f"cleaning rules applied: {len(cleaning_log)}")
log(f"checks passed: {sum(1 for _, ok, _ in checks if ok)}/{len(checks)}")
log(f"referential integrity failures: {ri_failures}")
with open(LOG_PATH, "w", encoding="utf-8") as fh:
    fh.write("\n".join(log_lines) + "\n")
print(f"\nlog written to {LOG_PATH}")

# Fail loudly so a broken build is never mistaken for a good one.
if ri_failures or not all(ok for _, ok, _ in checks):
    sys.exit(1)
