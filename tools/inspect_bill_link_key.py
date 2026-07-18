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

print("=== BillLinkKey sample ===")
cur.execute(
    """
    SELECT CreditCardID, CreditCardName, CreditCardNo, BillLinkKey, PersonID, BankID, CreditCardStatus
    FROM CreditCard
    WHERE BillLinkKey IS NOT NULL AND BillLinkKey <> ''
    ORDER BY CreditCardID
    LIMIT 40
    """
)
for r in cur.fetchall():
    no = str(r["CreditCardNo"] or "")
    print(
        f"CC{r['CreditCardID']:4} link={r['BillLinkKey']!r:20} name={r['CreditCardName']!r:24} "
        f"tail={no[-4:]} p={r['PersonID']} b={r['BankID']} st={r['CreditCardStatus']}"
    )

print("\n=== join Bill by PersonID+BankID and BillLinkKey in CardName ===")
cur.execute(
    """
    SELECT b.BillID, b.CardName, c.CreditCardID, c.CreditCardName, c.BillLinkKey,
           RIGHT(c.CreditCardNo, 4) AS last4, c.CreditCardNo
    FROM Bill b
    JOIN CreditCard c
      ON c.PersonID = b.PersonID
     AND c.BankID = b.BankID
     AND c.CreditCardStatus = 1
     AND c.BillLinkKey IS NOT NULL
     AND c.BillLinkKey <> ''
     AND b.CardName LIKE CONCAT('%', c.BillLinkKey, '%')
    WHERE b.BillStatus = 1
    ORDER BY b.BillID
    LIMIT 40
    """
)
rows = cur.fetchall()
print("matched", len(rows))
for r in rows:
    print(r["BillID"], r["CardName"], "->", r["BillLinkKey"], "CC", r["CreditCardID"], "last4", r["last4"])

print("\n=== coverage: bills with at least one CreditCard via BillLinkKey ===")
cur.execute(
    """
    SELECT
      (SELECT COUNT(*) FROM Bill WHERE BillStatus=1) AS bills,
      COUNT(DISTINCT b.BillID) AS bills_with_cc
    FROM Bill b
    JOIN CreditCard c
      ON c.PersonID = b.PersonID
     AND c.BankID = b.BankID
     AND c.CreditCardStatus = 1
     AND c.BillLinkKey IS NOT NULL
     AND c.BillLinkKey <> ''
     AND b.CardName LIKE CONCAT('%', c.BillLinkKey, '%')
    WHERE b.BillStatus = 1
    """
)
print(cur.fetchone())

print("\n=== join by last4 in CardName ===")
cur.execute(
    """
    SELECT b.BillID, b.CardName, c.CreditCardID, RIGHT(c.CreditCardNo,4) last4
    FROM Bill b
    JOIN CreditCard c
      ON c.PersonID = b.PersonID AND c.BankID = b.BankID AND c.CreditCardStatus = 1
     AND b.CardName LIKE CONCAT('%', RIGHT(c.CreditCardNo, 4), '%')
    WHERE b.BillStatus = 1
    ORDER BY b.BillID
    LIMIT 30
    """
)
for r in cur.fetchall():
    print(r)

print("\n=== search demo: last4 7933 ===")
cur.execute(
    """
    SELECT c.CreditCardID, c.CreditCardName, c.CreditCardNo, c.BillLinkKey, c.PersonID, c.BankID,
           b.BillID, b.CardName
    FROM CreditCard c
    LEFT JOIN Bill b
      ON b.PersonID = c.PersonID AND b.BankID = c.BankID AND b.BillStatus = 1
     AND (
       (c.BillLinkKey IS NOT NULL AND c.BillLinkKey <> '' AND b.CardName LIKE CONCAT('%', c.BillLinkKey, '%'))
       OR b.CardName LIKE CONCAT('%', RIGHT(c.CreditCardNo, 4), '%')
     )
    WHERE c.CreditCardNo LIKE '%7933' OR c.CreditCardNo LIKE '%3903'
    """
)
for r in cur.fetchall():
    no = str(r["CreditCardNo"] or "")
    print({**r, "CreditCardNo": no[:4] + "***" + no[-4:]})

# How does AccountManager Dock link? search code
conn.close()
