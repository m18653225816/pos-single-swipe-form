#!/usr/bin/env python3
"""单元测试：信用卡换绑、对调与修改卡名测试。"""

from __future__ import annotations

import os
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 本文件包含会真实写库的往返测试：默认跳过，必须显式开启且指向测试库。
TEST_DB_ENABLED = os.environ.get("POS_TEST_DB") == "1"

from config import load_config
from db_helper import (
    execute_auto_reset_expired_bank_funds,
    execute_auto_reset_expired_person_bank_funds,
    execute_delete_bills,
    execute_rebind_cards,
    execute_reset_bank_fund_by_repayment,
    execute_reset_person_bank_fund_by_repayment,
    execute_swap_cards,
    execute_update_bank_fund_status,
    execute_update_card_name,
    execute_update_person_bank_fund_status,
    fetch_all_bank_fund_status,
    fetch_all_person_bank_fund_status,
    fetch_bill_rebind_info,
    fetch_repaid_bills_repayment_types,
    get_db_connection,
    record_repayment_type,
)


@unittest.skipUnless(
    TEST_DB_ENABLED,
    "写入型数据库测试默认跳过；设置 POS_TEST_DB=1 并指向测试库后再运行。",
)
class TestRebind(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = load_config()
        db_name = str(cfg.get("db_name") or "")
        allow_prod = os.environ.get("POS_TEST_DB_ALLOW_PRODUCTION") == "1"
        if not allow_prod and "test" not in db_name.lower():
            raise unittest.SkipTest(
                f"拒绝在疑似生产库 {db_name!r} 上运行写入测试；"
                "请使用名称含 test 的测试库，或显式设置 POS_TEST_DB_ALLOW_PRODUCTION=1。"
            )

    def setUp(self):
        self.cfg = load_config()

    def test_rebind_info_structure(self):
        # Bill 65 is 王会颖 G2 工行
        try:
            info = fetch_bill_rebind_info(65, self.cfg)
        except Exception as e:
            self.skipTest(f"DB not reachable in test environment: {e}")

        self.assertIn("bill", info)
        self.assertIn("candidates", info)

        bill = info["bill"]
        self.assertEqual(bill["bill_id"], 65)
        self.assertEqual(bill["person_name"], "王会颖")
        self.assertIn("工商", bill["bank_name"])

        candidates = info["candidates"]
        self.assertGreaterEqual(len(candidates), 1)

        # Check candidate structure
        for c in candidates:
            self.assertIn("credit_card_id", c)
            self.assertIn("card_name", c)
            self.assertIn("card_no", c)
            self.assertIn("last4", c)
            self.assertIn("is_current", c)

    def test_swap_cards_validation(self):
        # 1. 相同账单互换防御
        ok, msg = execute_swap_cards(63, 63, self.cfg)
        self.assertFalse(ok)
        self.assertIn("相同账单", msg)

        # 2. 不存在的账单防御
        ok, msg = execute_swap_cards(999999, 888888, self.cfg)
        self.assertFalse(ok)
        self.assertIn("不存在", msg)

    def test_swap_cards_roundtrip(self):
        """测试账单 63 和 74 的往返对调，验证卡片外键互换且往返复原一致。"""
        try:
            conn = get_db_connection(self.cfg)
        except Exception as e:
            self.skipTest(f"DB not reachable: {e}")

        with conn.cursor() as cur:
            cur.execute("SELECT CreditCardID, BillId FROM CreditCard WHERE BillId IN (63, 74) ORDER BY CreditCardID")
            initial_state = cur.fetchall()

        if not initial_state:
            self.skipTest("Bills 63/74 not available for test")

        try:
            # 第一次对调
            ok1, msg1 = execute_swap_cards(63, 74, self.cfg)
            self.assertTrue(ok1, f"First swap failed: {msg1}")

            # 第二次对调（复原）
            ok2, msg2 = execute_swap_cards(63, 74, self.cfg)
            self.assertTrue(ok2, f"Second swap failed: {msg2}")

            # 验证复原后数据完全一致
            with conn.cursor() as cur:
                cur.execute("SELECT CreditCardID, BillId FROM CreditCard WHERE BillId IN (63, 74) ORDER BY CreditCardID")
                final_state = cur.fetchall()

            self.assertEqual(initial_state, final_state)
        finally:
            conn.close()

    def test_update_card_name_roundtrip(self):
        """测试修改卡名功能及往返恢复。"""
        try:
            conn = get_db_connection(self.cfg)
        except Exception as e:
            self.skipTest(f"DB not reachable: {e}")

        test_cc_id = 488  # 赵松利 光大卡
        with conn.cursor() as cur:
            cur.execute("SELECT CreditCardID, CreditCardName FROM CreditCard WHERE CreditCardID = %s", (test_cc_id,))
            row = cur.fetchone()

        if not row:
            self.skipTest("Test card not found")

        orig_name = row["CreditCardName"]
        test_temp_name = orig_name + "_TEST_RENAMED"

        try:
            # 修改为测试名称
            ok1, msg1 = execute_update_card_name(test_cc_id, test_temp_name, self.cfg)
            self.assertTrue(ok1, f"Rename failed: {msg1}")

            conn.commit()  # 刷新 REPEATABLE READ 快照
            with conn.cursor() as cur:
                cur.execute("SELECT CreditCardName FROM CreditCard WHERE CreditCardID = %s", (test_cc_id,))
                self.assertEqual(cur.fetchone()["CreditCardName"], test_temp_name)

            # 复原回原名称
            ok2, msg2 = execute_update_card_name(test_cc_id, orig_name, self.cfg)
            self.assertTrue(ok2, f"Restore failed: {msg2}")

            conn.commit()  # 刷新 REPEATABLE READ 快照
            with conn.cursor() as cur:
                cur.execute("SELECT CreditCardName FROM CreditCard WHERE CreditCardID = %s", (test_cc_id,))
                self.assertEqual(cur.fetchone()["CreditCardName"], orig_name)
        finally:
            conn.close()

    def test_delete_bills_validation(self):
        # 1. 空 ID 列表防御
        ok, msg, count = execute_delete_bills([], self.cfg)
        self.assertFalse(ok)
        self.assertEqual(count, 0)
        self.assertIn("有效", msg)

        # 2. 不存在的账单防御
        ok, msg, count = execute_delete_bills([99999999], self.cfg)
        self.assertFalse(ok)
        self.assertEqual(count, 0)
        self.assertIn("未找到有效的启用账单", msg)

    def test_bank_fund_status_flow(self):
        test_bank = "测试虚拟银行_TEST"
        try:
            # 1. 标记为没钱
            ok, msg = execute_update_bank_fund_status(test_bank, "no_money", "2020-01-01", self.cfg)
            self.assertTrue(ok)
            all_funds = fetch_all_bank_fund_status(self.cfg)
            self.assertIn(test_bank, all_funds)
            self.assertEqual(all_funds[test_bank]["fund_status"], "no_money")

            # 2. 过期自动重置测试 (NextResetDate '2020-01-01' <= '2026-10-30')
            reset_names = execute_auto_reset_expired_bank_funds("2026-10-30", self.cfg)
            self.assertIn(test_bank, reset_names)
            all_funds = fetch_all_bank_fund_status(self.cfg)
            self.assertEqual(all_funds[test_bank]["fund_status"], "has_money")

            # 3. 再次标记没钱并还款重置测试
            execute_update_bank_fund_status(test_bank, "no_money", "2099-01-01", self.cfg)
            ok_repay, _ = execute_reset_bank_fund_by_repayment(test_bank, self.cfg)
            self.assertTrue(ok_repay)
            all_funds = fetch_all_bank_fund_status(self.cfg)
            self.assertEqual(all_funds[test_bank]["fund_status"], "has_money")
        finally:
            # 清理测试数据
            conn = get_db_connection(self.cfg)
            with conn.cursor() as cur:
                cur.execute("DELETE FROM BankFundStatus WHERE BankName = %s", (test_bank,))
            conn.commit()
            conn.close()

    def test_person_bank_fund_status_flow(self):
        test_person = "测试张三_TEST"
        test_bank = "测试民生行_TEST"
        test_key = f"{test_person}@@{test_bank}"
        try:
            # 1. 标记为低于2K
            ok, msg = execute_update_person_bank_fund_status(test_person, test_bank, "under_2k", "2099-01-01", self.cfg)
            self.assertTrue(ok)
            all_funds = fetch_all_person_bank_fund_status(self.cfg)
            self.assertIn(test_key, all_funds)
            self.assertEqual(all_funds[test_key]["fund_status"], "under_2k")

            # 2. 标记为没钱，并测试过期自动重置 (NextResetDate '2020-01-01' <= '2026-10-30')
            execute_update_person_bank_fund_status(test_person, test_bank, "no_money", "2020-01-01", self.cfg)
            reset_items = execute_auto_reset_expired_person_bank_funds("2026-10-30", self.cfg)
            self.assertIn((test_person, test_bank), reset_items)
            all_funds = fetch_all_person_bank_fund_status(self.cfg)
            self.assertEqual(all_funds[test_key]["fund_status"], "has_money")

            # 3. 再次标记没钱并测试还款重置
            execute_update_person_bank_fund_status(test_person, test_bank, "no_money", "2099-01-01", self.cfg)
            ok_repay, _ = execute_reset_person_bank_fund_by_repayment(test_person, test_bank, self.cfg)
            self.assertTrue(ok_repay)
            all_funds = fetch_all_person_bank_fund_status(self.cfg)
            self.assertEqual(all_funds[test_key]["fund_status"], "has_money")
        finally:
            conn = get_db_connection(self.cfg)
            with conn.cursor() as cur:
                cur.execute("DELETE FROM PersonBankFundStatus WHERE PersonName = %s AND BankName = %s", (test_person, test_bank))
            conn.commit()
            conn.close()

    def test_repayment_type_tracking(self):
        """测试账单还款类型（全额 vs 最低）记录与查询。"""
        # 使用存在的账单 (如 BillID 55) 测试
        ok = record_repayment_type(55, "minimum", self.cfg)
        self.assertTrue(ok)
        types = fetch_repaid_bills_repayment_types(self.cfg)
        self.assertEqual(types.get(55), "minimum")

        # 恢复为 full
        ok_full = record_repayment_type(55, "full", self.cfg)
        self.assertTrue(ok_full)
        types_after = fetch_repaid_bills_repayment_types(self.cfg)
        self.assertEqual(types_after.get(55), "full")


if __name__ == "__main__":
    unittest.main()
