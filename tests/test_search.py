#!/usr/bin/env python3
"""检索评分单元测试（无 GUI）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import search  # noqa: E402
from search import (
    card_idle_ok,
    card_search_score,
    digits_only,
    filter_and_sort_cards,
    normalize_fullwidth,
    normalize_query,
)


class SearchScoreTests(unittest.TestCase):
    def test_idle_filter_never_swiped(self) -> None:
        card = {"pos_idle_days": None, "pos_last_swipe_at": None}
        self.assertTrue(card_idle_ok(card, 30))

    def test_idle_filter_days(self) -> None:
        self.assertTrue(card_idle_ok({"pos_idle_days": 45}, 30))
        self.assertFalse(card_idle_ok({"pos_idle_days": 10}, 30))
        self.assertTrue(card_idle_ok({"pos_idle_days": 60}, 60))
        self.assertFalse(card_idle_ok({"pos_idle_days": 59}, 60))

    def test_digits_only(self) -> None:
        self.assertEqual(digits_only("尾号-8899"), "8899")
        self.assertEqual(digits_only(None), "")
        # 测试全角数字转换
        self.assertEqual(digits_only("尾号－８８９９"), "8899")

    def test_normalize_fullwidth(self) -> None:
        self.assertEqual(normalize_fullwidth("８８９９"), "8899")
        self.assertEqual(normalize_fullwidth("招行　金卡"), "招行 金卡")
        self.assertEqual(normalize_query("　８８９９　"), "8899")

    def test_exact_card_name(self) -> None:
        card = {
            "bill_id": 10,
            "card_name": "招行金卡",
            "bank_name": "招商银行",
            "person_name": "张三",
            "person_company": "",
        }
        score = card_search_score(card, "招行金卡")
        self.assertIsNotNone(score)
        self.assertGreaterEqual(score or 0, 1000)

    def test_fullwidth_query_match(self) -> None:
        card = {
            "bill_id": 88,
            "card_name": "卡8899",
            "bank_name": "工行",
            "person_name": "李四",
            "person_company": "",
        }
        # 使用全角数字查询
        score = card_search_score(card, "８８９９")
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
        score = card_search_score(card, "7933")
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
        self.assertIsNone(card_search_score(no_cc, "8164"))
        # 有 CreditCard 卡号字段后可搜
        score = card_search_score(card, "8164")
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
        score = card_search_score(card, "12345")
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
        self.assertIsNone(card_search_score(card, "zzzz"))

    def test_empty_query_matches_all_score_zero(self) -> None:
        card = {
            "bill_id": 1,
            "card_name": "A",
            "bank_name": "B",
            "person_name": "C",
            "person_company": "",
        }
        self.assertEqual(card_search_score(card, ""), 0)

    def test_matched_cards_order(self) -> None:
        cards = [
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
        matched = filter_and_sort_cards(cards, "8899", None, "all")
        self.assertEqual(len(matched), 2)
        # 精确卡名数字应排在前面
        self.assertEqual(int(matched[0]["bill_id"]), 2)

    def test_multi_card_subcard_name_search(self) -> None:
        card = {
            "bill_id": 8,
            "card_name": "咪咕泰迪熊信用卡等9张卡",
            "credit_card_names": ["咪咕泰迪熊信用卡", "浦发加速积分白金卡", "尊尚白金卡"],
            "bank_name": "上海浦东发展银行",
            "person_name": "李正X",
            "person_company": "",
        }
        score = card_search_score(card, "加速积分")
        self.assertIsNotNone(score)
        self.assertGreaterEqual(score or 0, 800)


class TodaySwipesAggregationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pos_machines = [
            {
                "id": 1,
                "name": "立刷01",
                "brand": "立刷",
                "holder_name": "张三",
                "settlement_bank": "招商银行",
                "account": "6225888800001234",
            },
            {
                "id": 2,
                "name": "盛付通02",
                "brand": "盛付通",
                "holder_name": "李四",
                "settlement_bank": "建设银行",
                "account": "621700005678",
            },
        ]
        self.cards = [
            {
                "bill_id": 101,
                "card_name": "经典白金卡",
                "bank_name": "招商银行",
                "person_name": "王五",
                "card_no_last4": "8888",
                "recent_swipes": [
                    {
                        "id": 1,
                        "pos_id": 1,
                        "swipe_date": "2026-08-27 10:00:00",
                        "amount": 0,
                    },
                    {
                        "id": 2,
                        "pos_id": 2,
                        "swipe_date": "2026-08-26 15:00:00",
                        "amount": 0,
                    },
                ],
            },
            {
                "bill_id": 102,
                "card_name": "龙卡信用卡",
                "bank_name": "建设银行",
                "person_name": "赵六",
                "card_no_last4": "9999",
                "recent_swipes": [
                    {
                        "id": 3,
                        "pos_id": 1,
                        "swipe_date": "2026-08-27 11:30:00",
                        "amount": 0,
                    },
                ],
            },
            {
                "bill_id": 103,
                "card_name": "车主卡",
                "bank_name": "广发银行",
                "person_name": "王五",
                "card_no_last4": "7777",
                "recent_swipes": [
                    {
                        "id": 4,
                        "pos_id": 2,
                        "swipe_date": "2026-08-27 14:20:00",
                        "amount": 0,
                    },
                ],
            },
        ]

    def test_get_today_swipes_filtering_and_enrichment(self) -> None:
        today_swipes = search.get_today_swipes(self.cards, self.pos_machines, target_date_str="2026-08-27")
        # 应该只提取出 2026-08-27 的 3 笔刷卡，排除 2026-08-26 的
        self.assertEqual(len(today_swipes), 3)

        # 检查各记录是否正确包含了 POS 结算银行
        s1 = next(s for s in today_swipes if s["swipe_id"] == 1)
        self.assertEqual(s1["pos_name"], "立刷01")
        self.assertEqual(s1["settlement_bank"], "招商银行")
        self.assertEqual(s1["card_bank_name"], "招商银行")
        self.assertEqual(s1["person_name"], "王五")

        s3 = next(s for s in today_swipes if s["swipe_id"] == 3)
        self.assertEqual(s3["pos_name"], "立刷01")
        self.assertEqual(s3["settlement_bank"], "招商银行")
        self.assertEqual(s3["card_bank_name"], "建设银行")

        s4 = next(s for s in today_swipes if s["swipe_id"] == 4)
        self.assertEqual(s4["pos_name"], "盛付通02")
        self.assertEqual(s4["settlement_bank"], "建设银行")
        self.assertEqual(s4["card_bank_name"], "广发银行")

    def test_aggregate_today_swipes(self) -> None:
        today_swipes = search.get_today_swipes(self.cards, self.pos_machines, target_date_str="2026-08-27")
        aggregated = search.aggregate_today_swipes(today_swipes)

        stats = aggregated["stats"]
        self.assertEqual(stats["total_swipes"], 3)
        self.assertEqual(stats["pos_count"], 2)
        self.assertEqual(stats["bank_count"], 3)
        self.assertEqual(stats["person_count"], 2)  # 王五, 赵六

        by_pos = aggregated["by_pos"]
        self.assertEqual(len(by_pos), 2)
        # 立刷01 刷了 2 笔（招行1 + 建行1）
        pos1 = next(p for p in by_pos if p["pos_id"] == 1)
        self.assertEqual(pos1["total_swipes"], 2)
        self.assertEqual(pos1["settlement_bank"], "招商银行")
        self.assertEqual(pos1["bank_counts"], {"招商银行": 1, "建设银行": 1})

        # 盛付通02 刷了 1 笔（广发1）
        pos2 = next(p for p in by_pos if p["pos_id"] == 2)
        self.assertEqual(pos2["total_swipes"], 1)
        self.assertEqual(pos2["settlement_bank"], "建设银行")
        self.assertEqual(pos2["bank_counts"], {"广发银行": 1})

        # 发卡行汇总
        by_card_bank = aggregated["by_card_bank"]
        self.assertEqual(len(by_card_bank), 3)

        # 到账银行汇总
        by_settle = aggregated["by_settlement_bank"]
        self.assertTrue(len(by_settle) >= 1)

        # safe_pos_id_match 测试
        self.assertTrue(search.safe_pos_id_match({"pos_id": 13}, 13))
        self.assertTrue(search.safe_pos_id_match({"id": 13}, 13))
        self.assertFalse(search.safe_pos_id_match({"pos_id": 14}, 13))

        # 格式化文本
        text = search.format_today_swipes_text(aggregated, date_str="2026-08-27")
        self.assertIn("立刷01", text)
        self.assertIn("结算银行: 招商银行", text)
        self.assertIn("盛付通02", text)
        self.assertIn("结算银行: 建设银行", text)
        self.assertIn("招商银行: 1 笔", text)


class PersonBankFundHelperTests(unittest.TestCase):
    def test_person_bank_matching_and_status(self) -> None:
        import main
        app_mock = object.__new__(main.SingleSwipeApp)
        app_mock.person_bank_funds = {
            "张三@@中国民生银行": {
                "person_name": "张三",
                "bank_name": "中国民生银行",
                "fund_status": "under_2k",
            },
            "李四@@招商银行": {
                "person_name": "李四",
                "bank_name": "招商银行",
                "fund_status": "no_money",
            },
        }

        # 1. 精确匹配
        self.assertEqual(
            main.SingleSwipeApp._get_person_bank_fund_status(app_mock, "张三", "中国民生银行"),
            "under_2k",
        )
        self.assertEqual(
            main.SingleSwipeApp._get_person_bank_fund_status(app_mock, "李四", "招商银行"),
            "no_money",
        )

        # 2. 核心行名匹配 (去前缀 '中国')
        self.assertEqual(
            main.SingleSwipeApp._get_person_bank_fund_status(app_mock, "张三", "民生银行"),
            "under_2k",
        )

        # 3. 未标记或不存在 -> 默认 has_money (有钱)
        self.assertEqual(
            main.SingleSwipeApp._get_person_bank_fund_status(app_mock, "王五", "招商银行"),
            "has_money",
        )
        self.assertEqual(
            main.SingleSwipeApp._get_person_bank_fund_status(app_mock, "张三", "工商银行"),
            "has_money",
        )


if __name__ == "__main__":
    unittest.main()
