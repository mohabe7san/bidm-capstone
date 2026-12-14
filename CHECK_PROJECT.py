from pathlib import Path
import importlib.util
import sqlite3
import sys

ROOT = Path(__file__).resolve().parent
DB = ROOT / "warehouse_bidm.sqlite"
REQUIRED = {
    "fact_order_lines": 180_519,
    "dim_customer": 20_652,
    "dim_product": 118,
    "dim_geography": 3_772,
    "dim_date": None,
    "dim_shipping_mode": 4,
    "dim_category": 51,
    "dim_department": 11,
    "dim_order_status": None,
    "dim_payment_type": None,
}

def main():
    print("BIDM project integrity check")
    print("-" * 42)
    missing = [f for f in ["app.py", "etl_build_warehouse.py", "olap_queries.sql",
                            "BIDM_stages_4_5.ipynb", "mohab_bdim_dashboard.pbix",
                            "BIDM_report_DataCo-10081096.docx", "requirements.txt"]
               if not (ROOT / f).exists()]
    if missing:
        print("MISSING FILES:", ", ".join(missing))
    else:
        print("Project files: PASS")
    if not DB.exists():
        print("Database: FAIL - warehouse_bidm.sqlite is missing")
        return 1
    con = sqlite3.connect(DB)
    try:
        for table, expected in REQUIRED.items():
            try:
                count = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                ok = expected is None or count == expected
                print(f"{'PASS' if ok else 'FAIL'} {table}: {count:,}" +
                      (f" (expected {expected:,})" if expected is not None else ""))
                if not ok:
                    missing.append(table)
            except sqlite3.Error as exc:
                print(f"FAIL {table}: {exc}")
                missing.append(table)
        try:
            n = con.execute("SELECT COUNT(*) FROM v_fact_denormalized").fetchone()[0]
            print(f"{'PASS' if n == 180519 else 'FAIL'} v_fact_denormalized: {n:,}")
            if n != 180519:
                missing.append("v_fact_denormalized")
        except sqlite3.Error as exc:
            print("FAIL v_fact_denormalized:", exc)
            missing.append("v_fact_denormalized")
        fk = con.execute("PRAGMA foreign_key_check").fetchall()
        print(f"{'PASS' if not fk else 'FAIL'} foreign_key_check: {len(fk)} issue(s)")
        if fk:
            missing.append("foreign keys")
    finally:
        con.close()
    for mod in ["streamlit", "pandas", "plotly"]:
        print(f"{'PASS' if importlib.util.find_spec(mod) else 'INFO'} Python package {mod}: " +
              ("installed" if importlib.util.find_spec(mod) else "not installed yet (launcher installs it)"))
    if missing:
        print("\nResult: CHECK FAILED - review the items above.")
        return 1
    print("\nResult: ALL PROJECT FILE AND DATABASE CHECKS PASSED.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
