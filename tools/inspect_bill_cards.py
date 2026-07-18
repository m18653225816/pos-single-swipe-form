#!/usr/bin/env python3
"""Inspect Bill table for card-number-like fields."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pymysql

# load env from helper three
env_path = Path(r"C:\Users\Administrator\pos-swipe-helper-three\.env")
if env_path.is_file():
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

conn = pymysql.connect(
    host=os.getenv("DB_HOST", "127.0.0.1"),
    port=int(os.getenv("DB_PORT", "3306")),
    user=os.getenv("DB_USER", "root"),
    password=os.getenv("DB_PASSWORD", ""),
    database=os.getenv("DB_NAME", "AccountManager"),
    charset="utf8mb4",
    cursorclass=pymysql.cursors.DictCursor,
)
cur = conn.cursor()

print("=== Bill columns ===")
cur.execute("SHOW COLUMNS FROM Bill")
cols = cur.fetchall()
for r in cols:
    print(f"{r['Field']:30} {r['Type']:25} null={r['Null']} key={r['Key']} default={r['Default']}")

print("\n=== Bill sample (status=1, 25 rows) key fields ===")
# select * then print interesting keys
cur.execute(
    """
    SELECT b.*, bank.BankName AS bank_name, p.PersonName AS person_name
    FROM Bill b
    LEFT JOIN Bank bank ON bank.BankID = b.BankID
    LEFT JOIN Person p ON p.PersonID = b.PersonID
    WHERE b.BillStatus = 1
    ORDER BY b.BillID
    LIMIT 25
    """
)
rows = cur.fetchall()
if rows:
    print("keys:", sorted(rows[0].keys()))
for r in rows:
    # prefer common card fields
    interesting = {
        k: r.get(k)
        for k in r
        if any(
            x in k.lower()
            for x in (
                "bill",
                "card",
                "bank",
                "person",
                "no",
                "num",
                "account",
                "status",
                "group",
            )
        )
    }
    print(interesting)

print("\n=== CardName distinct sample (40) ===")
cur.execute(
    """
    SELECT CardName, COUNT(*) AS cnt
    FROM Bill
    WHERE BillStatus = 1
    GROUP BY CardName
    ORDER BY cnt DESC, CardName
    LIMIT 40
    """
)
for r in cur.fetchall():
    print(repr(r["CardName"]), "x", r["cnt"])

print("\n=== rows where CardName has digits ===")
cur.execute(
    """
    SELECT BillID, CardName, BankID, PersonID
    FROM Bill
    WHERE BillStatus = 1
      AND CardName REGEXP '[0-9]'
    ORDER BY BillID
    LIMIT 30
    """
)
digit_rows = cur.fetchall()
print("count_sample", len(digit_rows))
for r in digit_rows:
    print(r)

print("\n=== null/empty CardName count ===")
cur.execute(
    """
    SELECT
      SUM(CASE WHEN CardName IS NULL OR TRIM(CardName)='' THEN 1 ELSE 0 END) AS empty_name,
      COUNT(*) AS total
    FROM Bill WHERE BillStatus=1
    """
)
print(cur.fetchone())

# all tables/columns mentioning card
print("\n=== schema scan: *card* / *no* columns ===")
cur.execute("SHOW TABLES")
tables = [list(t.values())[0] for t in cur.fetchall()]
for t in tables:
    cur.execute(f"SHOW COLUMNS FROM `{t}`")
    for c in cur.fetchall():
        name = c["Field"]
        low = name.lower()
        if any(k in low for k in ("card", "accountno", "cardno", "last4", "尾")):
            print(f"{t}.{name} ({c['Type']})")

conn.close()
print("\ndone")
