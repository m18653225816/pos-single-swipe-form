#!/usr/bin/env python3
"""流水线方案规划核心算法引擎：风控规则判定、最少 POS 集合覆盖与方案序列化。"""

from __future__ import annotations

from datetime import datetime
from typing import Any


def is_pos_valid_for_card(card: dict[str, Any], pos: dict[str, Any]) -> tuple[bool, str]:
    """
    判断某台 POS 机是否合规可刷该卡。
    返回: (是否合规, 原因说明)
    """
    pos_id = int(pos.get("id") or 0)
    avail_pos = card.get("available_pos") or []
    avail_ids = {int(p.get("id") or 0) for p in avail_pos}
    
    # 1. 周期内同机唯一检查
    if avail_pos and pos_id not in avail_ids:
        return False, "当前账单周期内已在该机消费过"

    # 2. 机主同名规避
    holder_name = str(pos.get("holder_name") or "").strip()
    person_name = str(card.get("person_name") or "").strip()
    if holder_name and person_name:
        if holder_name == person_name or holder_name in person_name or person_name in holder_name:
            return False, f"机主同名冲突（持卡人与机主均为: {holder_name}）"

    # 3. 结算行同行规避
    settlement_bank = str(pos.get("settlement_bank") or "").strip()
    bank_name = str(card.get("bank_name") or "").strip()
    if settlement_bank and bank_name:
        # 民生等特定银行卡规避同行结算
        if "民生" in bank_name and "民生" in settlement_bank:
            return False, f"结算行同行冲突（{bank_name} 规避 {settlement_bank} 结算机）"

    return True, "合规可用"


def get_valid_pos_for_card(card: dict[str, Any], all_pos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """获取单张卡片所有合规可刷的 POS 机列表。"""
    valid_list = []
    for pos in all_pos:
        ok, _ = is_pos_valid_for_card(card, pos)
        if ok:
            valid_list.append(pos)
    return valid_list


def plan_minimal_pipeline_pos(
    selected_cards: list[dict[str, Any]],
    all_pos: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    高效流水线作业规划：最少 POS 集合覆盖算法 (Greedy Set Cover)。
    目标：在满足所有风控规则前提下，用最少数量的主力 POS 机覆盖所有已选卡片。
    
    返回:
    {
        "assigned_groups": [
            {
                "pos": dict,
                "cards": list[dict],
                "card_count": int
            }, ...
        ],
        "unassigned_cards": list[dict],
        "total_cards": int,
        "covered_cards": int,
        "pos_count": int
    }
    """
    if not selected_cards:
        return {
            "assigned_groups": [],
            "unassigned_cards": [],
            "total_cards": 0,
            "covered_cards": 0,
            "pos_count": 0,
        }

    # 1. 计算每张卡合规可用的 POS 集合
    pos_map = {int(p["id"]): p for p in all_pos}
    card_valid_pos_map: dict[int, set[int]] = {}
    
    for c in selected_cards:
        bill_id = int(c["bill_id"])
        valid_pos_set = {int(p["id"]) for p in get_valid_pos_for_card(c, all_pos)}
        card_valid_pos_map[bill_id] = valid_pos_set

    remaining_bill_ids = {int(c["bill_id"]) for c in selected_cards}
    cards_by_id = {int(c["bill_id"]): c for c in selected_cards}
    
    pos_assignments: dict[int, list[dict[str, Any]]] = {}
    
    # 2. 贪心集合覆盖迭代
    while remaining_bill_ids:
        best_pos_id = None
        best_covered: set[int] = set()

        for pid, pos in pos_map.items():
            # 计算该 POS 能够覆盖的剩余卡片集合
            covered = {
                bid for bid in remaining_bill_ids
                if pid in card_valid_pos_map[bid]
            }
            if len(covered) > len(best_covered):
                best_covered = covered
                best_pos_id = pid
            elif len(covered) == len(best_covered) and len(covered) > 0:
                # 平局时偏好：优先选该机具空闲天数更多或品牌差异化的
                pass

        if not best_pos_id or not best_covered:
            # 剩余卡片没有任何可用 POS 能覆盖
            break

        pos_assignments[best_pos_id] = [cards_by_id[bid] for bid in sorted(best_covered)]
        remaining_bill_ids -= best_covered

    unassigned = [cards_by_id[bid] for bid in remaining_bill_ids]

    # 按分配卡片数量从多到少排序主力 POS 分组
    assigned_groups = []
    sorted_pos_ids = sorted(pos_assignments.keys(), key=lambda pid: -len(pos_assignments[pid]))
    for pid in sorted_pos_ids:
        assigned_groups.append({
            "pos": pos_map[pid],
            "cards": pos_assignments[pid],
            "card_count": len(pos_assignments[pid]),
        })

    return {
        "assigned_groups": assigned_groups,
        "unassigned_cards": unassigned,
        "total_cards": len(selected_cards),
        "covered_cards": len(selected_cards) - len(unassigned),
        "pos_count": len(assigned_groups),
    }


def serialize_plan(
    plan_name: str,
    assigned_groups: list[dict[str, Any]],
    unassigned_cards: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """序列化方案为 JSON 字典。"""
    groups_data = []
    for g in assigned_groups:
        pos = g["pos"]
        cards_data = []
        for c in g["cards"]:
            cards_data.append({
                "bill_id": int(c.get("bill_id") or 0),
                "card_name": c.get("card_name"),
                "card_no": c.get("card_no"),
                "card_no_last4": c.get("card_no_last4"),
                "bank_name": c.get("bank_name"),
                "person_name": c.get("person_name"),
                "person_company": c.get("person_company"),
                "bill_group": int(c.get("bill_group") or 1),
                "bill_day": int(c.get("bill_day") or 0),
                "repayment_date": c.get("repayment_date"),
                "status": c.get("status", "ready"),
                "swipe_status": c.get("swipe_status", "pending"),  # pending, done, failed
            })
        groups_data.append({
            "pos_id": int(pos["id"]),
            "pos_name": pos.get("name"),
            "pos_brand": pos.get("brand"),
            "holder_name": pos.get("holder_name"),
            "holder_company": pos.get("holder_company"),
            "settlement_bank": pos.get("settlement_bank"),
            "cards": cards_data,
        })

    return {
        "plan_name": plan_name or f"流水线作业方案_{datetime.now().strftime('%Y%m%d_%H%M')}",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "version": "1.0",
        "pos_groups": groups_data,
        "unassigned_cards": unassigned_cards or [],
    }
