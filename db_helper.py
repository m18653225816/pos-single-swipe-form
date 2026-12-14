#!/usr/bin/env python3
"""数据库直连与换绑辅助模块：支持同名同行信用卡换绑、对调与卡名修改。"""

from __future__ import annotations

import os
from typing import Any
import pymysql
from pymysql.cursors import DictCursor

from logger import logger


def _resolve_db_password(config: dict[str, Any]) -> str:
    """密码只从配置或环境变量读取，不在代码中保留任何默认值。"""
    password = str(config.get("db_password") or os.environ.get("POS_DB_PASSWORD") or "")
    if not password:
        raise RuntimeError(
            "数据库密码未配置：请设置环境变量 POS_DB_PASSWORD，"
            "或在本机 config.json 中填写 db_password。"
        )
    return password


def get_db_connection(config: dict[str, Any]) -> pymysql.Connection:
    """获取 AccountManagerV2 数据库连接。"""
    host = str(config.get("db_host") or "192.168.1.111")
    port = int(config.get("db_port") or 3306)
    user = str(config.get("db_user") or "root")
    password = _resolve_db_password(config)
    database = str(config.get("db_name") or "AccountManagerV2")

    return pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=False,
        connect_timeout=10,
    )


def fetch_bill_rebind_info(bill_id: int, config: dict[str, Any]) -> dict[str, Any]:
    """查询指定账单信息及其同名同行下的所有候选卡片列表。"""
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            # 1. 查询账单基础信息（卡名直接从关联信用卡取）
            cur.execute(
                """
                SELECT
                    b.BillID AS bill_id,
                    b.BankID AS bank_id,
                    b.PersonID AS person_id,
                    (SELECT c.CreditCardName FROM CreditCard c WHERE c.BillId = b.BillID AND c.CreditCardStatus = 1 ORDER BY c.CreditCardFlag ASC, c.CreditCardID ASC LIMIT 1) AS bill_label,
                    b.BillDay AS bill_day,
                    b.BillGroup AS bill_group,
                    bank.BankName AS bank_name,
                    p.PersonName AS person_name
                FROM Bill b
                JOIN Bank bank ON bank.BankID = b.BankID
                JOIN Person p ON p.PersonID = b.PersonID
                WHERE b.BillID = %s AND b.BillStatus = 1
                """,
                (bill_id,),
            )
            bill = cur.fetchone()
            if not bill:
                raise ValueError(f"未找到有效账单 (BillID={bill_id})")

            # 2. 查询同名同行的所有启用信用卡
            cur.execute(
                """
                SELECT
                    c.CreditCardID AS credit_card_id,
                    c.CreditCardName AS card_name,
                    c.CreditCardNo AS card_no,
                    c.CreditCardFlag AS flag,
                    c.BillId AS bill_id,
                    (SELECT obc.CreditCardName FROM CreditCard obc WHERE obc.BillId = c.BillId AND obc.CreditCardStatus = 1 ORDER BY obc.CreditCardFlag ASC, obc.CreditCardID ASC LIMIT 1) AS other_bill_label,
                    ob.BillDay AS other_bill_day,
                    ob.BillGroup AS other_bill_group
                FROM CreditCard c
                LEFT JOIN Bill ob ON ob.BillID = c.BillId AND ob.BillStatus = 1
                WHERE c.PersonID = %s AND c.BankID = %s AND c.CreditCardStatus = 1
                ORDER BY (c.BillId = %s) DESC, c.CreditCardFlag ASC, c.CreditCardID ASC
                """,
                (bill["person_id"], bill["bank_id"], bill_id),
            )
            candidates = cur.fetchall()

            cards = []
            for c in candidates:
                cno = str(c.get("card_no") or "").strip()
                last4 = cno[-4:] if len(cno) >= 4 else (cno or "-")
                cno_formatted = " ".join([cno[i:i + 4] for i in range(0, len(cno), 4)]) if cno.isdigit() else cno
                is_cur = (c.get("bill_id") == bill_id)

                cards.append({
                    "credit_card_id": int(c["credit_card_id"]),
                    "card_name": str(c.get("card_name") or ""),
                    "card_no": cno,
                    "card_no_formatted": cno_formatted,
                    "last4": last4,
                    "flag": int(c.get("flag") or 0),
                    "is_primary": (int(c.get("flag") or 0) == 0),
                    "is_current": is_cur,
                    "current_bill_id": c.get("bill_id"),
                    "other_bill_label": c.get("other_bill_label"),
                    "other_bill_day": c.get("other_bill_day"),
                    "other_bill_group": c.get("other_bill_group"),
                })

            return {
                "bill": bill,
                "candidates": cards,
            }
    finally:
        conn.close()


def execute_swap_cards(
    bill_id_a: int,
    bill_id_b: int,
    config: dict[str, Any],
) -> tuple[bool, str]:
    """
    在数据库事务中执行两个账单之间的卡片原子对调 (Swap)：
    - bill_id_a 原绑定的所有有效卡片转移给 bill_id_b
    - bill_id_b 原绑定的所有有效卡片转移给 bill_id_a
    - 纯外键关联操作，无冗余标签和触发器干扰
    """
    if bill_id_a == bill_id_b:
        return False, "相同账单无需互换"

    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            # 1. 查询并校验两账单
            cur.execute(
                """
                SELECT BillID, PersonID, BankID
                FROM Bill
                WHERE BillID IN (%s, %s) AND BillStatus = 1
                """,
                (bill_id_a, bill_id_b),
            )
            bills = {b["BillID"]: b for b in cur.fetchall()}
            if len(bills) != 2:
                return False, "互换的账单不存在或已停用"

            ba = bills[bill_id_a]
            bb = bills[bill_id_b]
            if ba["PersonID"] != bb["PersonID"] or ba["BankID"] != bb["BankID"]:
                return False, "两个账单必须属于同一个持卡人和同一家银行才能互换"

            # 2. 查询两账单当前绑定的有效卡片
            cur.execute(
                """
                SELECT CreditCardID, CreditCardName, BillId
                FROM CreditCard
                WHERE BillId IN (%s, %s) AND CreditCardStatus = 1
                """,
                (bill_id_a, bill_id_b),
            )
            rows = cur.fetchall()
            card_ids_a = [r["CreditCardID"] for r in rows if r["BillId"] == bill_id_a]
            card_ids_b = [r["CreditCardID"] for r in rows if r["BillId"] == bill_id_b]

            if not card_ids_a and not card_ids_b:
                return False, "两个账单均未绑定任何卡片，无需互换"

            # 3. 全部解绑当前两账单的卡片
            cur.execute(
                """
                UPDATE CreditCard
                SET BillId = NULL
                WHERE BillId IN (%s, %s)
                """,
                (bill_id_a, bill_id_b),
            )

            # 4. 互换分配卡片
            if card_ids_a:
                placeholders_a = ",".join(["%s"] * len(card_ids_a))
                cur.execute(
                    f"UPDATE CreditCard SET BillId = %s WHERE CreditCardID IN ({placeholders_a})",
                    [bill_id_b] + card_ids_a,
                )

            if card_ids_b:
                placeholders_b = ",".join(["%s"] * len(card_ids_b))
                cur.execute(
                    f"UPDATE CreditCard SET BillId = %s WHERE CreditCardID IN ({placeholders_b})",
                    [bill_id_a] + card_ids_b,
                )

            conn.commit()
            logger.info("账单卡片对调成功: bill_a=%s, bill_b=%s", bill_id_a, bill_id_b)
            return True, f"互换成功！账单 #{bill_id_a} 与 账单 #{bill_id_b} 的绑定卡片已互相调换"
    except Exception as exc:
        conn.rollback()
        logger.exception("执行账单卡片对调异常: a=%s, b=%s", bill_id_a, bill_id_b)
        return False, f"互换失败：{exc}"
    finally:
        conn.close()


def execute_rebind_cards(
    bill_id: int,
    selected_card_ids: list[int],
    config: dict[str, Any],
) -> tuple[bool, str]:
    """
    在数据库事务中执行卡片换绑：
    - 将本账单原绑定但未选中的卡片解绑（BillId = NULL）
    - 将选中的卡片绑定到本账单（BillId = bill_id）
    - 卡片原属于其他账单时，自动从原账单移至本账单
    """
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            # 1. 校验目标账单
            cur.execute(
                "SELECT BillID, PersonID, BankID FROM Bill WHERE BillID = %s AND BillStatus = 1",
                (bill_id,),
            )
            bill = cur.fetchone()
            if not bill:
                return False, f"账单 #{bill_id} 不存在或已停用"

            # 2. 校验选中的卡片
            if selected_card_ids:
                placeholders = ",".join(["%s"] * len(selected_card_ids))
                cur.execute(
                    f"""
                    SELECT CreditCardID, PersonID, BankID, CreditCardName, BillId
                    FROM CreditCard
                    WHERE CreditCardID IN ({placeholders})
                    """,
                    selected_card_ids,
                )
                checked_cards = cur.fetchall()
                if len(checked_cards) != len(selected_card_ids):
                    return False, "部分选中的卡片不存在"
                for cc in checked_cards:
                    if cc["PersonID"] != bill["PersonID"] or cc["BankID"] != bill["BankID"]:
                        return False, f"卡片【{cc['CreditCardName']}】与本账单的持卡人或银行不一致，无法换绑"

            # 3. 解绑本账单原有的、未被勾选的卡片
            if selected_card_ids:
                placeholders_sel = ",".join(["%s"] * len(selected_card_ids))
                cur.execute(
                    f"""
                    UPDATE CreditCard
                    SET BillId = NULL
                    WHERE BillId = %s AND CreditCardID NOT IN ({placeholders_sel})
                    """,
                    [bill_id] + selected_card_ids,
                )
            else:
                cur.execute("UPDATE CreditCard SET BillId = NULL WHERE BillId = %s", (bill_id,))

            # 4. 绑定新勾选的卡片到本账单
            if selected_card_ids:
                placeholders_sel = ",".join(["%s"] * len(selected_card_ids))
                cur.execute(
                    f"""
                    UPDATE CreditCard
                    SET BillId = %s
                    WHERE CreditCardID IN ({placeholders_sel})
                    """,
                    [bill_id] + selected_card_ids,
                )

            conn.commit()
            logger.info("换绑成功: bill_id=%s, target_card_ids=%s", bill_id, selected_card_ids)
            return True, f"换绑成功，已绑定 {len(selected_card_ids)} 张卡片"
    except Exception as exc:
        conn.rollback()
        logger.exception("执行卡片换绑异常 bill_id=%s", bill_id)
        return False, f"换绑失败：{exc}"
    finally:
        conn.close()


def execute_update_card_name(
    credit_card_id: int,
    new_card_name: str,
    config: dict[str, Any],
) -> tuple[bool, str]:
    """
    修改信用卡名称：
    - 直接在 CreditCard 表中更新 CreditCardName
    - 看板与所有关联账单直接以此名称为准，全局即时生效
    """
    clean_name = str(new_card_name or "").strip()
    if not clean_name:
        return False, "卡名不能为空"

    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE CreditCard SET CreditCardName = %s WHERE CreditCardID = %s",
                (clean_name, credit_card_id),
            )
            if cur.rowcount == 0:
                return False, f"未找到卡片 #{credit_card_id}"
            conn.commit()
            logger.info("卡名修改成功: credit_card_id=%s, new_name=%s", credit_card_id, clean_name)
            return True, f"卡名已修改为「{clean_name}」"
    except Exception as exc:
        conn.rollback()
        logger.exception("修改卡名异常: credit_card_id=%s", credit_card_id)
        return False, f"修改卡名失败：{exc}"
    finally:
        conn.close()


def execute_delete_bills(
    bill_ids: list[int],
    config: dict[str, Any],
) -> tuple[bool, str, int]:
    """
    在数据库事务中批量停用/删除账单，并解除其关联的信用卡：
    - 将指定 BillID 的 BillStatus 置为 0（停用账单）
    - 将关联这批账单的 CreditCard 表中 BillId 置为 NULL（释放为未绑定卡片）
    返回: (成功标识, 提示信息, 停用账单数量)
    """
    clean_ids = [int(i) for i in bill_ids if i is not None]
    if not clean_ids:
        return False, "没有选中的有效账单 ID", 0

    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            placeholders = ",".join(["%s"] * len(clean_ids))
            cur.execute(
                f"SELECT BillID FROM Bill WHERE BillID IN ({placeholders}) AND BillStatus = 1",
                clean_ids,
            )
            found_rows = cur.fetchall()
            found_ids = [r["BillID"] for r in found_rows]
            if not found_ids:
                return False, "未找到有效的启用账单，可能已被删除或不存在", 0

            placeholders_found = ",".join(["%s"] * len(found_ids))

            # 1. 解除关联信用卡的绑定 (BillId = NULL)
            cur.execute(
                f"UPDATE CreditCard SET BillId = NULL WHERE BillId IN ({placeholders_found})",
                found_ids,
            )
            unbound_card_count = cur.rowcount

            # 2. 停用账单 (BillStatus = 0)
            cur.execute(
                f"UPDATE Bill SET BillStatus = 0 WHERE BillID IN ({placeholders_found})",
                found_ids,
            )
            disabled_bill_count = cur.rowcount

            conn.commit()
            logger.info(
                "删除账单成功: bill_ids=%s, disabled_bills=%s, unbound_cards=%s",
                found_ids,
                disabled_bill_count,
                unbound_card_count,
            )
            msg = f"成功删除 {disabled_bill_count} 个账单，已释放 {unbound_card_count} 张关联信用卡"
            return True, msg, disabled_bill_count
    except Exception as exc:
        conn.rollback()
        logger.exception("执行删除账单异常 bill_ids=%s", clean_ids)
        return False, f"删除账单失败：{exc}", 0
    finally:
        conn.close()


def ensure_bank_fund_status_table(config: dict[str, Any]) -> None:
    """确保 BankFundStatus 状态表在数据库中已创建。"""
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS BankFundStatus (
                    BankName VARCHAR(100) NOT NULL PRIMARY KEY,
                    BankID INT NULL,
                    FundStatus VARCHAR(20) NOT NULL DEFAULT 'has_money',
                    MarkedAt DATETIME NULL,
                    NextResetDate DATE NULL,
                    UpdatedAt DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )
            conn.commit()
    except Exception as exc:
        logger.exception("创建 BankFundStatus 表异常: %s", exc)
    finally:
        conn.close()


def fetch_all_bank_fund_status(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """查询所有银行的资金状态记录（BankName -> 详细数据）。"""
    ensure_bank_fund_status_table(config)
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT BankName, BankID, FundStatus, MarkedAt, NextResetDate, UpdatedAt
                FROM BankFundStatus
                """
            )
            rows = cur.fetchall()
            res = {}
            for r in rows:
                b_name = str(r["BankName"] or "").strip()
                if b_name:
                    res[b_name] = {
                        "bank_name": b_name,
                        "bank_id": r.get("BankID"),
                        "fund_status": str(r.get("FundStatus") or "has_money"),
                        "marked_at": str(r.get("MarkedAt") or ""),
                        "next_reset_date": str(r.get("NextResetDate") or ""),
                    }
            return res
    except Exception as exc:
        logger.exception("查询 BankFundStatus 异常: %s", exc)
        return {}
    finally:
        conn.close()


def execute_update_bank_fund_status(
    bank_name: str,
    fund_status: str,
    next_reset_date: str | None,
    config: dict[str, Any],
    bank_id: int | None = None,
) -> tuple[bool, str]:
    """更新指定发卡银行的资金状态 ('has_money' | 'no_money')。"""
    clean_name = str(bank_name or "").strip()
    if not clean_name:
        return False, "银行名称不能为空"

    clean_status = "no_money" if str(fund_status).strip().lower() == "no_money" else "has_money"
    ensure_bank_fund_status_table(config)
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO BankFundStatus (BankName, BankID, FundStatus, MarkedAt, NextResetDate)
                VALUES (%s, %s, %s, NOW(), %s)
                ON DUPLICATE KEY UPDATE
                    FundStatus = VALUES(FundStatus),
                    MarkedAt = VALUES(MarkedAt),
                    NextResetDate = VALUES(NextResetDate),
                    BankID = COALESCE(VALUES(BankID), BankID)
                """,
                (clean_name, bank_id, clean_status, next_reset_date),
            )
            conn.commit()
            status_text = "没钱" if clean_status == "no_money" else "有钱"
            logger.info("银行【%s】资金状态更新为【%s】，NextResetDate=%s", clean_name, status_text, next_reset_date)
            return True, f"已将【{clean_name}】标记为【{status_text}】"
    except Exception as exc:
        conn.rollback()
        logger.exception("更新银行资金状态异常: bank=%s", clean_name)
        return False, f"更新资金状态失败：{exc}"
    finally:
        conn.close()


def execute_reset_bank_fund_by_repayment(bank_name: str, config: dict[str, Any]) -> tuple[bool, str]:
    """在账单还款成功后，将该账单所属银行重置为【有钱】。"""
    clean_name = str(bank_name or "").strip()
    if not clean_name:
        return False, "银行名称为空"

    ensure_bank_fund_status_table(config)
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE BankFundStatus
                SET FundStatus = 'has_money', NextResetDate = NULL
                WHERE (BankName = %s OR %s LIKE CONCAT('%%', BankName, '%%') OR BankName LIKE CONCAT('%%', %s, '%%'))
                  AND FundStatus = 'no_money'
                """,
                (clean_name, clean_name, clean_name),
            )
            affected = cur.rowcount
            conn.commit()
            if affected > 0:
                logger.info("账单还款触发重置：银行【%s】已重置为【有钱】", clean_name)
                return True, f"银行【{clean_name}】已自动重置为【有钱】"
            return True, "银行原先已有钱，无需重置"
    except Exception as exc:
        conn.rollback()
        logger.exception("还款重置银行资金状态异常: bank=%s", clean_name)
        return False, f"重置失败：{exc}"
    finally:
        conn.close()


def execute_auto_reset_expired_bank_funds(today_str: str, config: dict[str, Any]) -> list[str]:
    """检查并重置所有已过还款日的银行（NextResetDate <= today_str）回【有钱】状态。"""
    if not today_str:
        return []

    ensure_bank_fund_status_table(config)
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT BankName, NextResetDate
                FROM BankFundStatus
                WHERE FundStatus = 'no_money'
                  AND NextResetDate IS NOT NULL
                  AND NextResetDate <= %s
                """,
                (today_str,),
            )
            expired_rows = cur.fetchall()
            if not expired_rows:
                return []

            expired_names = [r["BankName"] for r in expired_rows]
            placeholders = ",".join(["%s"] * len(expired_names))
            cur.execute(
                f"""
                UPDATE BankFundStatus
                SET FundStatus = 'has_money', NextResetDate = NULL
                WHERE BankName IN ({placeholders})
                """,
                expired_names,
            )
            conn.commit()
            logger.info("自动重置已过还款日的银行状态: %s", expired_names)
            return expired_names
    except Exception as exc:
        conn.rollback()
        logger.exception("执行自动重置已过还款日银行异常: %s", exc)
        return []
    finally:
        conn.close()


def ensure_person_bank_fund_status_table(config: dict[str, Any]) -> None:
    """确保 PersonBankFundStatus 表在数据库中已创建。"""
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS PersonBankFundStatus (
                    PersonName VARCHAR(50) NOT NULL,
                    BankName VARCHAR(100) NOT NULL,
                    FundStatus VARCHAR(20) NOT NULL DEFAULT 'has_money',
                    MarkedAt DATETIME NULL,
                    NextResetDate DATE NULL,
                    UpdatedAt DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                    PRIMARY KEY (PersonName, BankName)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )
            conn.commit()
    except Exception as exc:
        logger.exception("创建 PersonBankFundStatus 表异常: %s", exc)
    finally:
        conn.close()


def fetch_all_person_bank_fund_status(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """查询所有 (PersonName, BankName) 的资金状态 ('has_money' | 'under_2k' | 'no_money')。"""
    ensure_person_bank_fund_status_table(config)
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT PersonName, BankName, FundStatus, MarkedAt, NextResetDate, UpdatedAt
                FROM PersonBankFundStatus
                """
            )
            rows = cur.fetchall()
            res = {}
            for r in rows:
                p_name = str(r["PersonName"] or "").strip()
                b_name = str(r["BankName"] or "").strip()
                if p_name and b_name:
                    key = f"{p_name}@@{b_name}"
                    res[key] = {
                        "person_name": p_name,
                        "bank_name": b_name,
                        "fund_status": str(r.get("FundStatus") or "has_money"),
                        "marked_at": str(r.get("MarkedAt") or ""),
                        "next_reset_date": str(r.get("NextResetDate") or ""),
                    }
            return res
    except Exception as exc:
        logger.exception("查询 PersonBankFundStatus 异常: %s", exc)
        return {}
    finally:
        conn.close()


def execute_update_person_bank_fund_status(
    person_name: str,
    bank_name: str,
    fund_status: str,
    next_reset_date: str | None,
    config: dict[str, Any],
) -> tuple[bool, str]:
    """更新指定 (持卡人, 发卡银行) 的资金状态 ('has_money' | 'under_2k' | 'no_money')。"""
    clean_p = str(person_name or "").strip()
    clean_b = str(bank_name or "").strip()
    if not clean_p or not clean_b:
        return False, "持卡人或银行名称不能为空"

    status_val = str(fund_status).strip().lower()
    if status_val not in ("has_money", "under_2k", "no_money"):
        status_val = "has_money"

    status_label_map = {
        "has_money": "有钱",
        "under_2k": "低于2K",
        "no_money": "没钱",
    }
    label = status_label_map[status_val]

    ensure_person_bank_fund_status_table(config)
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO PersonBankFundStatus (PersonName, BankName, FundStatus, MarkedAt, NextResetDate)
                VALUES (%s, %s, %s, NOW(), %s)
                ON DUPLICATE KEY UPDATE
                    FundStatus = VALUES(FundStatus),
                    MarkedAt = VALUES(MarkedAt),
                    NextResetDate = VALUES(NextResetDate)
                """,
                (clean_p, clean_b, status_val, next_reset_date),
            )
            conn.commit()
            logger.info("持卡人【%s · %s】资金状态更新为【%s】，NextResetDate=%s", clean_p, clean_b, label, next_reset_date)
            return True, f"已将【{clean_p} · {clean_b}】标记为【{label}】"
    except Exception as exc:
        conn.rollback()
        logger.exception("更新持卡人资金状态异常: person=%s bank=%s", clean_p, clean_b)
        return False, f"更新资金状态失败：{exc}"
    finally:
        conn.close()


def execute_reset_person_bank_fund_by_repayment(
    person_name: str,
    bank_name: str,
    config: dict[str, Any],
) -> tuple[bool, str]:
    """还款成功后将该 (持卡人, 银行) 的资金状态自动重置为【has_money】。"""
    clean_p = str(person_name or "").strip()
    clean_b = str(bank_name or "").strip()
    if not clean_p or not clean_b:
        return False, "持卡人或银行名称为空"

    ensure_person_bank_fund_status_table(config)
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE PersonBankFundStatus
                SET FundStatus = 'has_money', NextResetDate = NULL
                WHERE PersonName = %s
                  AND (BankName = %s OR %s LIKE CONCAT('%%', BankName, '%%') OR BankName LIKE CONCAT('%%', %s, '%%'))
                  AND FundStatus IN ('no_money', 'under_2k')
                """,
                (clean_p, clean_b, clean_b, clean_b),
            )
            affected = cur.rowcount
            conn.commit()
            if affected > 0:
                logger.info("账单还款触发重置：持卡人【%s · %s】已重置为【有钱】", clean_p, clean_b)
                return True, f"【{clean_p} · {clean_b}】已自动重置为【有钱】"
            return True, "持卡人原先已有钱，无需重置"
    except Exception as exc:
        conn.rollback()
        logger.exception("还款重置持卡人资金状态异常: person=%s bank=%s", clean_p, clean_b)
        return False, f"重置失败：{exc}"
    finally:
        conn.close()


def execute_auto_reset_expired_person_bank_funds(today_str: str, config: dict[str, Any]) -> list[tuple[str, str]]:
    """自动将所有已过还款日 (NextResetDate <= today_str) 的 (持卡人, 银行) 重置为【has_money】。"""
    if not today_str:
        return []

    ensure_person_bank_fund_status_table(config)
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT PersonName, BankName, NextResetDate
                FROM PersonBankFundStatus
                WHERE FundStatus IN ('no_money', 'under_2k')
                  AND NextResetDate IS NOT NULL
                  AND NextResetDate <= %s
                """,
                (today_str,),
            )
            expired_rows = cur.fetchall()
            if not expired_rows:
                return []

            res = []
            for r in expired_rows:
                pn = str(r["PersonName"])
                bn = str(r["BankName"])
                cur.execute(
                    """
                    UPDATE PersonBankFundStatus
                    SET FundStatus = 'has_money', NextResetDate = NULL
                    WHERE PersonName = %s AND BankName = %s
                    """,
                    (pn, bn),
                )
                res.append((pn, bn))
            conn.commit()
            logger.info("自动重置已过还款日的持卡人银行资金状态: %s", res)
            return res
    except Exception as exc:
        conn.rollback()
        logger.exception("执行自动重置已过还款日持卡人资金异常: %s", exc)
        return []
    finally:
        conn.close()


def fetch_repaid_bills_repayment_types(config: dict[str, Any]) -> dict[int, str]:
    """查询所有已还账单的还款类型 ('full' 或 'minimum')。"""
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT BillID, RepaymentType
                FROM Repayment
                WHERE RepaymentStatus = 1
                ORDER BY RepaymentID ASC
                """
            )
            res = {}
            for r in cur.fetchall():
                b_id = int(r["BillID"])
                r_type = str(r.get("RepaymentType") or "full").strip().lower()
                res[b_id] = "minimum" if r_type == "minimum" else "full"
            return res
    except Exception as exc:
        logger.exception("查询已还账单还款类型异常: %s", exc)
        return {}
    finally:
        conn.close()


def record_repayment_type(bill_id: int, repayment_type: str, config: dict[str, Any]) -> bool:
    """更新指定账单最新还款记录的类型 ('full' 或 'minimum')。"""
    clean_type = "minimum" if str(repayment_type).strip().lower() == "minimum" else "full"
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE Repayment
                SET RepaymentType = %s
                WHERE BillID = %s AND RepaymentStatus = 1
                ORDER BY RepaymentID DESC
                LIMIT 1
                """,
                (clean_type, int(bill_id)),
            )
            conn.commit()
            return True
    except Exception as exc:
        conn.rollback()
        logger.exception("更新账单还款类型失败: bill_id=%s type=%s exc=%s", bill_id, clean_type, exc)
        return False
    finally:
        conn.close()


def fetch_swipe_records_by_date(date_str: str, config: dict[str, Any]) -> list[dict[str, Any]]:
    """从数据库查询指定日期的刷卡流水明细（包含机具信息、到账银行、发卡行、卡名卡号、持卡人）。"""
    if not date_str:
        return []
    conn = get_db_connection(config)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT 
                    sr.Id AS swipe_id,
                    sr.SwipeDate AS swipe_date,
                    sr.Amount AS amount,
                    sr.PosId AS pos_id,
                    pm.Name AS pos_name,
                    pm.Brand AS pos_brand,
                    pm.SettlementBank AS settlement_bank,
                    pm.Account AS pos_account,
                    holder.PersonName AS pos_holder_name,
                    b.BillID AS bill_id,
                    card_bank.BankName AS card_bank_name,
                    p.PersonName AS person_name,
                    cc.CreditCardName AS card_name,
                    cc.CreditCardNo AS card_no
                FROM SwipeRecord sr
                JOIN PosMachine pm ON pm.Id = sr.PosId
                LEFT JOIN Person holder ON holder.PersonID = pm.HolderPersonID
                JOIN Bill b ON b.BillID = sr.BillId
                JOIN Bank card_bank ON card_bank.BankID = b.BankID
                JOIN Person p ON p.PersonID = b.PersonID
                LEFT JOIN CreditCard cc ON cc.BillId = b.BillID
                WHERE DATE(sr.SwipeDate) = %s
                ORDER BY sr.SwipeDate DESC
                """,
                (date_str,),
            )
            rows = cur.fetchall()
            results = []
            for r in rows:
                c_no = str(r.get("card_no") or "").strip()
                last4 = c_no[-4:] if len(c_no) >= 4 else "-"
                results.append({
                    "swipe_id": r.get("swipe_id"),
                    "swipe_date": str(r.get("swipe_date") or ""),
                    "amount": float(r.get("amount") or 0),
                    "pos_id": r.get("pos_id"),
                    "pos_name": str(r.get("pos_name") or f"POS#{r.get('pos_id')}").strip(),
                    "pos_brand": str(r.get("pos_brand") or "").strip(),
                    "pos_holder_name": str(r.get("pos_holder_name") or "-").strip(),
                    "settlement_bank": str(r.get("settlement_bank") or "未设置").strip(),
                    "pos_account": str(r.get("pos_account") or "").strip(),
                    "bill_id": r.get("bill_id"),
                    "card_bank_name": str(r.get("card_bank_name") or "未设置").strip(),
                    "card_name": str(r.get("card_name") or f"#{r.get('bill_id')}").strip(),
                    "card_no": c_no,
                    "card_no_last4": last4,
                    "person_name": str(r.get("person_name") or "-").strip(),
                })
            return results
    except Exception as exc:
        logger.exception("查询日期刷卡明细失败: date=%s exc=%s", date_str, exc)
        return []
    finally:
        conn.close()





