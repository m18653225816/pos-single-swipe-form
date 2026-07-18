#!/usr/bin/env python3
"""检索评分单元测试（无 GUI）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import main as app  # noqa: E402


class FakeApp(app.SingleSwipeApp):
    """跳过 Tk 初始化，只复用检索方法。"""

    def __init__(self) -> None:  # type: ignore[no-untyped-def]
        # 不调用 tk.Tk.__init__
        self.cards = []
        self.search_var = type("V", (), {"get": lambda self: self._v, "_v": ""})()
        # simpler: store query externally
        self._q = ""

    def set_q(self, q: str) -> None:
        self._q = q

    def _query(self) -> str:
        return self._q


class SearchScoreTests(unittest.TestCase):
    def setUp(self) -> None:
        # 直接测评分函数：挂到假实例上
        self.helper = object.__new__(app.SingleSwipeApp)
        self.helper.idle_mode = type("V", (), {"get": lambda _s: "off"})()
        self.helper.bill_group_filter = type("V", (), {"get": lambda _s: "all"})()
        self.helper.card_group_by = type("V", (), {"get": lambda _s: "bill_group"})()

    def test_idle_filter_never_swiped(self) -> None:
        self.helper.idle_mode = type("V", (), {"get": lambda _s: "30"})()
        card = {"pos_idle_days": None, "pos_last_swipe_at": None}
        self.assertTrue(self.helper._card_idle_ok(card))

    def test_idle_filter_days(self) -> None:
        self.helper.idle_mode = type("V", (), {"get": lambda _s: "30"})()
        self.assertTrue(self.helper._card_idle_ok({"pos_idle_days": 45}))
        self.assertFalse(self.helper._card_idle_ok({"pos_idle_days": 10}))
        self.helper.idle_mode = type("V", (), {"get": lambda _s: "60"})()
        self.assertTrue(self.helper._card_idle_ok({"pos_idle_days": 60}))
        self.assertFalse(self.helper._card_idle_ok({"pos_idle_days": 59}))

    def test_digits_only(self) -> None:
        self.assertEqual(app.digits_only("尾号-8899"), "8899")
        self.assertEqual(app.digits_only(None), "")

    def test_exact_card_name(self) -> None:
        card = {
            "bill_id": 10,
            "card_name": "招行金卡",
            "bank_name": "招商银行",
            "person_name": "张三",
            "person_company": "",
        }
        score = self.helper._card_search_score(card, "招行金卡")
        self.assertIsNotNone(score)
        self.assertGreaterEqual(score or 0, 1000)

    def test_digit_fragment_in_card_name(self) -> None:
        card = {
            "bill_id": 88,
            "card_name": "卡8899",
            "bank_name": "工行",
            "person_name": "李四",
            "person_company": "",
        }
        score = self.helper._card_search_score(card, "8899")
        self.assertIsNotNone(score)
        self.assertGreaterEqual(score or 0, 800)

    def test_real_card_no_last4(self) -> None:
        card = {
            "bill_id": 16,
            "card_name": "日本樱花卡金7933",
            "bank_name": "建行",
            "person_name": "王会颖",
            "person_company": "",
            "card_no": "6221000011117933",
            "card_no_last4": "7933",
            "card_nos": ["6221000011117933"],
            "card_no_last4s": ["7933"],
        }
        score = self.helper._card_search_score(card, "7933")
        self.assertIsNotNone(score)
        self.assertGreaterEqual(score or 0, 1040)

    def test_real_card_no_full(self) -> None:
        card = {
            "bill_id": 13,
            "card_name": "黑牡丹白金卡",
            "bank_name": "工行",
            "person_name": "王会颖",
            "person_company": "",
            "card_no": "5240111122228164",
            "card_no_last4": "8164",
            "card_nos": ["5240111122228164"],
            "card_no_last4s": ["8164"],
        }
        # 卡名无数字时，仅靠 CardName 搜不到尾号
        no_cc = {
            **card,
            "card_no": None,
            "card_no_last4": None,
            "card_nos": [],
            "card_no_last4s": [],
        }
        self.assertIsNone(self.helper._card_search_score(no_cc, "8164"))
        # 有 CreditCard 卡号字段后可搜
        score = self.helper._card_search_score(card, "8164")
        self.assertIsNotNone(score)
        self.assertGreaterEqual(score or 0, 1040)

    def test_bill_id(self) -> None:
        card = {
            "bill_id": 12345,
            "card_name": "普卡",
            "bank_name": "民生",
            "person_name": "王五",
            "person_company": "",
        }
        score = self.helper._card_search_score(card, "12345")
        self.assertIsNotNone(score)
        self.assertGreaterEqual(score or 0, 950)

    def test_no_match(self) -> None:
        card = {
            "bill_id": 1,
            "card_name": "A",
            "bank_name": "B",
            "person_name": "C",
            "person_company": "",
        }
        self.assertIsNone(self.helper._card_search_score(card, "zzzz"))

    def test_empty_query_matches_all_score_zero(self) -> None:
        card = {
            "bill_id": 1,
            "card_name": "A",
            "bank_name": "B",
            "person_name": "C",
            "person_company": "",
        }
        self.assertEqual(self.helper._card_search_score(card, ""), 0)

    def test_matched_cards_order(self) -> None:
        helper = object.__new__(app.SingleSwipeApp)
        helper.idle_mode = type("V", (), {"get": lambda _s: "off"})()
        helper.bill_group_filter = type("V", (), {"get": lambda _s: "all"})()
        helper.card_group_by = type("V", (), {"get": lambda _s: "bill_group"})()
        helper.cards = [
            {
                "bill_id": 1,
                "card_name": "含8899附属",
                "bank_name": "X",
                "person_name": "A",
                "person_company": "",
            },
            {
                "bill_id": 2,
                "card_name": "8899",
                "bank_name": "Y",
                "person_name": "B",
                "person_company": "",
            },
        ]
        helper.search_var = type("V", (), {"get": lambda _self: "8899"})()
        matched = helper._matched_cards()
        self.assertEqual(len(matched), 2)
        # 精确卡名数字应排在前面
        self.assertEqual(int(matched[0]["bill_id"]), 2)


if __name__ == "__main__":
    unittest.main()
