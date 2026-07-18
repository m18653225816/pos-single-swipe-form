#!/usr/bin/env python3
"""Evaluate best Bill <-> CreditCard matching strategy."""
from __future__ import annotations

import os
import re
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

cur.execute(
    """
    SELECT BillID, CardName, PersonID, BankID FROM Bill WHERE BillStatus=1
    """
)
bills = cur.fetchall()
cur.execute(
    """
    SELECT CreditCardID, CreditCardName, CreditCardNo, BillLinkKey, PersonID, BankID
    FROM CreditCard WHERE CreditCardStatus=1
    """
)
cards = cur.fetchall()

by_pb: dict[tuple[int, int], list] = {}
for c in cards:
    by_pb.setdefault((int(c["PersonID"]), int(c["BankID"])), []).append(c)


def digits(s):
    return re.sub(r"\D+", "", str(s or ""))


matched = 0
unique = 0
multi = 0
none = 0
examples = []
for b in bills:
    name = str(b.get("CardName") or "")
    name_digits = digits(name)
    cands = by_pb.get((int(b["PersonID"]), int(b["BankID"])), [])
    scored = []
    for c in cands:
        no = str(c.get("CreditCardNo") or "")
        last4 = no[-4:] if len(no) >= 4 else ""
        link = str(c.get("BillLinkKey") or "").strip()
        cname = str(c.get("CreditCardName") or "")
        score = 0
        if link and link in name:
            score = max(score, 100)
        if last4 and last4 in name:
            score = max(score, 90)
        if name_digits and name_digits == last4:
            score = max(score, 95)
        if name and name in cname:
            score = max(score, 50)
        if cname and cname in name:
            score = max(score, 50)
        if score > 0:
            scored.append((score, c))
    if not scored and len(cands) == 1:
        scored = [(10, cands[0])]
    scored.sort(key=lambda x: -x[0])
    if not scored:
        none += 1
        continue
    matched += 1
    top = [c for s, c in scored if s == scored[0][0]]
    if len(top) == 1:
        unique += 1
        if len(examples) < 8:
            no = str(top[0]["CreditCardNo"])
            examples.append((b["BillID"], name, no[-4:], scored[0][0]))
    else:
        multi += 1

print("bills", len(bills), "matched", matched, "unique", unique, "multi", multi, "none", none)
print("examples", examples)

# how many credit cards
print("credit cards active", len(cards))
conn.close()
