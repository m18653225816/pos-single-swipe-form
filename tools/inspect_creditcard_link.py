#!/usr/bin/env python3
from __future__ import annotations

import os
from pathlib import Path

import pymysql

env_path = Path(r"C:\Users\Administrator\pos-swipe-helper-three\.env")
for line in env_path.read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

conn = pymysql.connect(
    host=os.getenv("DB_HOST"),
    port=int(os.getenv("DB_PORT", "3306")),
    user=os.getenv("DB_USER"),
    password=os.getenv("DB_PASSWORD"),
    database=os.getenv("DB_NAME"),
    charset="utf8mb4",
    cursorclass=pymysql.cursors.DictCursor,
)
cur = conn.cursor()

print("=== CreditCard columns ===")
cur.execute("SHOW COLUMNS FROM CreditCard")
for r in cur.fetchall():
    print(f"{r['Field']:35} {r['Type']}")

print("\n=== CreditCard sample 15 ===")
cur.execute("SELECT * FROM CreditCard ORDER BY CreditCardID LIMIT 15")
for r in cur.fetchall():
    # mask middle of card no for display
    no = str(r.get("CreditCardNo") or "")
    masked = no
    if len(no) >= 8:
        masked = no[:4] + "*" * (len(no) - 8) + no[-4:]
    print(
        {
            "id": r.get("CreditCardID"),
            "name": r.get("CreditCardName"),
            "no_masked": masked,
            "no_len": len(no),
            "no_raw_tail": no[-6:] if no else "",
            "status": r.get("CreditCardStatus"),
            "flag": r.get("CreditCardFlag"),
            "person": r.get("PersonID") or r.get("person_id"),
            "bank": r.get("BankID") or r.get("bank_id"),
            "keys": list(r.keys()),
        }
    )

print("\n=== all CreditCard columns sample one row ===")
cur.execute("SELECT * FROM CreditCard LIMIT 1")
row = cur.fetchone()
if row:
    for k, v in row.items():
        if "No" in k or "no" in k.lower():
            s = str(v or "")
            print(k, "=", (s[:4] + "***" + s[-4:] if len(s) > 8 else s), "len", len(s))
        else:
            print(k, "=", v)

print("\n=== foreign keys / shared fields Bill vs CreditCard ===")
cur.execute("SHOW CREATE TABLE CreditCard")
print(cur.fetchone())

print("\n=== try join guesses ===")
# PersonID BankID common?
cur.execute("SHOW COLUMNS FROM CreditCard")
cc_cols = [r["Field"] for r in cur.fetchall()]
print("cc cols", cc_cols)

# join on PersonID + BankID?
if "PersonID" in cc_cols and "BankID" in cc_cols:
    cur.execute(
        """
        SELECT b.BillID, b.CardName, b.PersonID, b.BankID,
               c.CreditCardID, c.CreditCardName, c.CreditCardNo, c.CreditCardStatus
        FROM Bill b
        LEFT JOIN CreditCard c
          ON c.PersonID = b.PersonID AND c.BankID = b.BankID
         AND (c.CreditCardStatus = 1 OR c.CreditCardStatus IS NULL)
        WHERE b.BillStatus = 1
        ORDER BY b.BillID
        LIMIT 20
        """
    )
    for r in cur.fetchall():
        no = str(r.get("CreditCardNo") or "")
        print(
            f"Bill {r['BillID']:3} CardName={r['CardName']!r:20} "
            f"CC={r.get('CreditCardID')} name={r.get('CreditCardName')!r} "
            f"no_tail={no[-4:] if no else '-'} len={len(no)}"
        )

# count join multiplicity
if "PersonID" in cc_cols and "BankID" in cc_cols:
    cur.execute(
        """
        SELECT b.BillID, COUNT(c.CreditCardID) AS cc_n
        FROM Bill b
        LEFT JOIN CreditCard c
          ON c.PersonID = b.PersonID AND c.BankID = b.BankID
        WHERE b.BillStatus = 1
        GROUP BY b.BillID
        HAVING cc_n <> 1
        ORDER BY cc_n DESC
        LIMIT 20
        """
    )
    print("\nBills with non-1 CreditCard match count:")
    for r in cur.fetchall():
        print(r)

# CreditCardNo last4 vs CardName digits
print("\n=== CreditCardNo last4 vs CardName containing last4 ===")
cur.execute(
    """
    SELECT b.BillID, b.CardName, RIGHT(c.CreditCardNo, 4) AS last4, c.CreditCardNo
    FROM Bill b
    JOIN CreditCard c ON c.PersonID = b.PersonID AND c.BankID = b.BankID
    WHERE b.BillStatus = 1
      AND c.CreditCardNo IS NOT NULL AND c.CreditCardNo <> ''
    LIMIT 30
    """
)
for r in cur.fetchall():
    name = str(r["CardName"] or "")
    last4 = str(r["last4"] or "")
    print(r["BillID"], name, "last4", last4, "name_has_last4", last4 in name if last4 else None)

conn.close()
