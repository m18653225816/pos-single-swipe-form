#!/usr/bin/env python3
"""测试流水线方案规划算法模块：风控规避与最少 POS 集合覆盖。"""

from __future__ import annotations

import sys
from pathlib import Path
import os
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline_engine import (
    get_valid_pos_for_card,
    is_pos_valid_for_card,
    plan_minimal_pipeline_pos,
    serialize_plan,
)
from pipeline_planner import pipeline_execution_enabled, ready_executable_cards


class TestPipelineEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.pos_machines = [
            {"id": 6, "name": "丁点量贩式KTV", "brand": "小利生活", "holder_name": "赵松利", "settlement_bank": "招商银行"},
            {"id": 11, "name": "星语自助餐厅", "brand": "银盛尊享", "holder_name": "李正光", "settlement_bank": "北京银行"},
            {"id": 3, "name": "锦绣食府", "brand": "拉卡拉", "holder_name": "赵李娜", "settlement_bank": "工商银行"},
            {"id": 5, "name": "乐霓都饭店", "brand": "银盛尊享", "holder_name": "王春苓", "settlement_bank": "民生银行"},
        ]

    def test_same_holder_conflict(self) -> None:
        # 赵李娜的卡不能刷赵李娜名下的机子 (ID 3 锦绣食府)
        card = {
            "bill_id": 28,
            "card_name": "阳光标准金卡",
            "person_name": "赵李娜",
            "bank_name": "中国光大银行",
            "available_pos": self.pos_machines,
        }
        ok, reason = is_pos_valid_for_card(card, self.pos_machines[2])  # ID 3
        self.assertFalse(ok)
        self.assertIn("机主同名冲突", reason)

        # 刷 ID 6 (赵松利) 应该通过
        ok, reason = is_pos_valid_for_card(card, self.pos_machines[0])
        self.assertTrue(ok)

    def test_settlement_bank_conflict(self) -> None:
        # 民生卡规避民生结算行 POS (ID 5 乐霓都饭店)
        card = {
            "bill_id": 45,
            "card_name": "车车卡",
            "person_name": "赵李娜",
            "bank_name": "中国民生银行",
            "available_pos": self.pos_machines,
        }
        ok, reason = is_pos_valid_for_card(card, self.pos_machines[3])  # ID 5 (民生银行结算)
        self.assertFalse(ok)
        self.assertIn("结算行同行冲突", reason)

    def test_minimal_pos_plan(self) -> None:
        # 给定多张不同持卡人的卡，算法应给出最少的主力 POS 覆盖
        cards = [
            {"bill_id": 1, "person_name": "李正光", "bank_name": "中国光大银行", "available_pos": self.pos_machines},
            {"bill_id": 2, "person_name": "赵李娜", "bank_name": "中国光大银行", "available_pos": self.pos_machines},
            {"bill_id": 3, "person_name": "王春苓", "bank_name": "中国民生银行", "available_pos": self.pos_machines},
        ]
        result = plan_minimal_pipeline_pos(cards, self.pos_machines)
        self.assertEqual(result["total_cards"], 3)
        self.assertEqual(result["covered_cards"], 3)
        # ID 6 赵松利的机子可以同时覆盖李正光、赵李娜、王春苓 (且不是民生结算)
        self.assertEqual(result["pos_count"], 1)
        self.assertEqual(result["assigned_groups"][0]["pos"]["id"], 6)

    def test_serialize_plan(self) -> None:
        cards = [
            {"bill_id": 1, "card_name": "金卡", "person_name": "李正光", "bank_name": "中国光大银行", "available_pos": self.pos_machines},
        ]
        plan = plan_minimal_pipeline_pos(cards, self.pos_machines)
        serialized = serialize_plan("测试流水线方案", plan["assigned_groups"])
        self.assertEqual(serialized["plan_name"], "测试流水线方案")
        self.assertEqual(len(serialized["pos_groups"]), 1)
        self.assertEqual(len(serialized["pos_groups"][0]["cards"]), 1)

    def test_execution_disabled_by_default(self) -> None:
        with mock.patch.dict(os.environ, {"POS_ENABLE_PIPELINE": ""}, clear=False):
            self.assertFalse(pipeline_execution_enabled({"pipeline_execute_enabled": False}))
            self.assertTrue(pipeline_execution_enabled({"pipeline_execute_enabled": True}))

    def test_execution_env_overrides_config(self) -> None:
        with mock.patch.dict(os.environ, {"POS_ENABLE_PIPELINE": "1"}, clear=False):
            self.assertTrue(pipeline_execution_enabled({"pipeline_execute_enabled": False}))
        with mock.patch.dict(os.environ, {"POS_ENABLE_PIPELINE": "0"}, clear=False):
            self.assertFalse(pipeline_execution_enabled({"pipeline_execute_enabled": True}))

    def test_ready_cards_filter(self) -> None:
        cards = [
            {"bill_id": 1, "status": "ready"},
            {"bill_id": 2, "status": "repaid"},
            {"bill_id": 3, "status": "swiped"},
            {"bill_id": 4},
        ]
        ready, skipped = ready_executable_cards(cards)
        self.assertEqual([c["bill_id"] for c in ready], [1, 4])
        self.assertEqual(skipped, 2)


if __name__ == "__main__":
    unittest.main()
