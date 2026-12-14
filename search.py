#!/usr/bin/env python3
"""卡片检索与评分计算模块：纯函数封装，负责关键词评分、全半角规范化与卡片筛选。"""

from __future__ import annotations

import re
from typing import Any


def normalize_fullwidth(text: str) -> str:
    """将全角字符（全角数字 ０-９、全角字母 Ａ-Ｚ/ａ-ｚ、全角空格 \u3000）转换为标准半角。"""
    if not text:
        return ""
    result = []
    for char in str(text):
        code = ord(char)
        if code == 0x3000:  # 全角空格
            result.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:  # 全角 ASCII 字符范围
            result.append(chr(code - 0xFEE0))
        else:
            result.append(char)
    return "".join(result)


def digits_only(value: Any) -> str:
    """仅保留数字字符（支持全角数字自动转换为半角数字）。"""
    text = normalize_fullwidth(str(value or ""))
    return re.sub(r"\D+", "", text)


def normalize_query(value: str) -> str:
    """标准化搜索关键词：全角转半角、去除前后首尾空格并转换为小写。"""
    normalized = normalize_fullwidth(str(value or ""))
    return normalized.strip().lower()


def card_idle_ok(card: dict[str, Any], idle_days_threshold: int | None) -> bool:
    """该机未消费筛选：从未刷过该 POS，或空闲天数 >= 阈值。"""
    if idle_days_threshold is None:
        return True
    idle = card.get("pos_idle_days")
    if idle is None:
        return True  # 从未在该机消费
    try:
        return int(idle) >= idle_days_threshold
    except (TypeError, ValueError):
        return True


def format_idle(card: dict[str, Any]) -> str:
    """格式化卡片在该 POS 的空闲消费说明。"""
    idle = card.get("pos_idle_days")
    last = card.get("pos_last_swipe_at")
    if idle is None and not last:
        return "从未"
    if idle is None:
        return "-"
    try:
        days = int(idle)
    except (TypeError, ValueError):
        return "-"
    if days >= 60:
        return f"{days}天(~{days // 30}月)"
    return f"{days}天"


def card_group_ok(card: dict[str, Any], bill_group_filter: str) -> bool:
    """判断卡片是否满足账单分组筛选条件。"""
    if bill_group_filter == "all":
        return True
    try:
        return int(card.get("bill_group") or 1) == int(bill_group_filter)
    except (TypeError, ValueError):
        return bill_group_filter == "1"


def card_search_score(card: dict[str, Any], query: str) -> int | None:
    """返回匹配分（越大越靠前）；不匹配返回 None。无查询时返回 0。

    卡号说明：
    - Bill.CardName 多为产品名（如「大莱白金卡」），不一定含数字
    - 真实卡号来自 API 的 card_no / card_nos / card_no_last4(s)（CreditCard 表）
    """
    q = normalize_query(query)
    if not q:
        return 0

    card_name = str(card.get("card_name") or "")
    credit_names = [str(x) for x in (card.get("credit_card_names") or []) if x]
    all_names = [card_name]
    for cn in credit_names:
        if cn not in all_names:
            all_names.append(cn)

    bank = str(card.get("bank_name") or "")
    person = str(card.get("person_name") or "")
    bill_id = str(card.get("bill_id") or "")
    company = str(card.get("person_company") or "")
    best_no = str(card.get("card_no") or "")
    best_last4 = str(card.get("card_no_last4") or "")
    all_nos = [str(x) for x in (card.get("card_nos") or []) if x]
    all_last4s = [str(x) for x in (card.get("card_no_last4s") or []) if x]
    if best_no and best_no not in all_nos:
        all_nos.append(best_no)
    if best_last4 and best_last4 not in all_last4s:
        all_last4s.append(best_last4)

    bank_l = normalize_query(bank)
    person_l = normalize_query(person)
    company_l = normalize_query(company)
    q_digits = digits_only(q)
    bill_digits = digits_only(bill_id)

    score = 0
    # —— 真实卡号（优先）——
    if q_digits and len(q_digits) >= 4:
        for no in all_nos:
            no_d = digits_only(no)
            if not no_d:
                continue
            if q_digits == no_d:
                score = max(score, 1100)
            elif no_d.endswith(q_digits):
                score = max(score, 1050 if len(q_digits) >= 4 else 900)
            elif q_digits in no_d and len(q_digits) >= 6:
                score = max(score, 980)
        for last4 in all_last4s:
            last4_d = digits_only(last4)
            if q_digits == last4_d or (len(q_digits) == 4 and q_digits == last4_d):
                score = max(score, 1040)
            elif last4_d.endswith(q_digits) and len(q_digits) >= 3:
                score = max(score, 900)

    # 卡名 CardName（支持主卡名及合并账单中的多张卡名）
    for n in all_names:
        nl = normalize_query(n)
        nd = digits_only(n)
        if q == nl:
            score = max(score, 1000)
        elif q_digits and nd and nd == q_digits:
            pure = nd == n.strip() or nl == q_digits
            score = max(score, 980 if pure else 860)
        if nl.startswith(q) and q:
            score = max(score, 920)
        if q_digits and nd.startswith(q_digits) and len(q_digits) >= 2:
            score = max(score, 900 if nd == q_digits else 880)
        if q and q in nl:
            score = max(score, 800)
        if q_digits and len(q_digits) >= 2 and q_digits in nd:
            score = max(score, 780)

    # BillID
    if q == bill_id or (q_digits and q_digits == bill_digits and bill_digits):
        score = max(score, 950)
    elif bill_id.startswith(q) or (q_digits and bill_digits.endswith(q_digits) and len(q_digits) >= 2):
        score = max(score, 700)
    # 银行 / 持卡人
    if q in bank_l:
        score = max(score, 500)
    if q in person_l:
        score = max(score, 480)
    if q in company_l:
        score = max(score, 300)
    names_hay = " ".join(normalize_query(n) for n in all_names)
    hay = f"{bank_l} {names_hay} {person_l} {bill_id} {company_l} {best_last4}"
    if score == 0 and q in hay:
        score = 200

    return score if score > 0 else None


def filter_and_sort_cards(
    cards: list[dict[str, Any]],
    query: str,
    idle_days_threshold: int | None,
    bill_group_filter: str,
) -> list[dict[str, Any]]:
    """筛选并对卡片列表排序，按得分降序、分组、空闲天数降序等规则多维度排序。"""
    scored: list[tuple[int, dict[str, Any]]] = []
    for card in cards:
        if not card_idle_ok(card, idle_days_threshold):
            continue
        if not card_group_ok(card, bill_group_filter):
            continue
        score = card_search_score(card, query)
        if score is None:
            continue
        scored.append((score, card))

    scored.sort(
        key=lambda item: (
            -item[0],
            int(item[1].get("bill_group") or 1),
            # 空闲筛选时：越久未刷越靠前
            -(item[1].get("pos_idle_days") if item[1].get("pos_idle_days") is not None else 10**9),
            str(item[1].get("bank_name") or ""),
            str(item[1].get("card_name") or ""),
            int(item[1].get("bill_id") or 0),
        )
    )
    return [c for _, c in scored]


def safe_pos_id_match(pos: dict[str, Any], target_id: Any) -> bool:
    """安全匹配 POS 对象的 ID（兼容 id 或 pos_id）。"""
    pid = pos.get("pos_id") if "pos_id" in pos else pos.get("id")
    if pid is None or target_id is None:
        return False
    try:
        return int(pid) == int(target_id)
    except (TypeError, ValueError):
        return str(pid).strip() == str(target_id).strip()


def get_today_swipes(
    cards: list[dict[str, Any]],
    pos_machines: list[dict[str, Any]],
    target_date_str: str | None = None,
) -> list[dict[str, Any]]:
    """提取指定日期（默认当天）的所有刷卡记录，并补全 POS 机器（包含结算银行）与卡片发卡行信息。"""
    from datetime import datetime

    if not target_date_str:
        target_date_str = datetime.now().strftime("%Y-%m-%d")

    pos_map: dict[Any, dict[str, Any]] = {}
    for p in pos_machines:
        pid = p.get("id")
        if pid is not None:
            pos_map[pid] = p
            try:
                pos_map[int(pid)] = p
            except (TypeError, ValueError):
                pass

    today_swipes: list[dict[str, Any]] = []
    seen_keys: set[tuple] = set()

    for card in cards:
        recent_swipes = card.get("recent_swipes") or []
        for sr in recent_swipes:
            swipe_date = str(sr.get("swipe_date") or "").strip()
            if not swipe_date.startswith(target_date_str):
                continue

            pos_id = sr.get("pos_id")
            bill_id = card.get("bill_id") or sr.get("bill_id")
            swipe_id = sr.get("id") or sr.get("swipe_id")

            # 唯一去重键
            if swipe_id is not None:
                key = (int(swipe_id),)
            else:
                key = (pos_id, bill_id, swipe_date)

            if key in seen_keys:
                continue
            seen_keys.add(key)

            pos_obj = pos_map.get(pos_id) or next(
                (p for p in pos_machines if safe_pos_id_match(p, pos_id)), {}
            )

            # 结算银行：优先从 POS 对象提取，其次从 swipe_record，最后从 account 兜底
            settlement_bank = (
                str(pos_obj.get("settlement_bank") or "").strip()
                or str(sr.get("settlement_bank") or "").strip()
                or str(pos_obj.get("account") or "").strip()
                or str(sr.get("pos_account") or "").strip()
                or "未填结算银行"
            )

            card_bank = str(card.get("bank_name") or sr.get("bank_name") or "未填银行").strip()
            card_name = str(card.get("card_name") or f"#{bill_id}").strip()
            person_name = str(card.get("person_name") or sr.get("person_name") or "-").strip()

            last4 = str(card.get("card_no_last4") or "").strip()
            if not last4:
                last4s = card.get("card_no_last4s") or []
                if last4s:
                    last4 = str(last4s[0]).strip()

            today_swipes.append({
                "swipe_id": swipe_id,
                "swipe_date": swipe_date,
                "amount": float(sr.get("amount") or 0),
                "pos_id": pos_id,
                "pos_name": str(pos_obj.get("name") or sr.get("pos_name") or f"POS#{pos_id}").strip(),
                "pos_brand": str(pos_obj.get("brand") or sr.get("pos_brand") or "").strip(),
                "pos_holder_name": str(pos_obj.get("holder_name") or sr.get("pos_holder_name") or "-").strip(),
                "settlement_bank": settlement_bank,
                "pos_account": str(pos_obj.get("account") or sr.get("pos_account") or "").strip(),
                "pos_appearance": pos_obj.get("appearance") or sr.get("pos_appearance"),
                "bill_id": bill_id,
                "card_bank_name": card_bank,
                "card_name": card_name,
                "person_name": person_name,
                "card_no_last4": last4 or "-",
                "card_no_masked": str(card.get("card_no_masked") or "-").strip(),
            })

    # 按刷卡时间降序排列
    today_swipes.sort(key=lambda s: str(s.get("swipe_date") or ""), reverse=True)
    return today_swipes


def aggregate_today_swipes(today_swipes: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总当天刷卡数据：按 POS 机器、按到账银行（结算银行）、按发卡银行、总统计及对账文本。"""
    by_pos: dict[Any, dict[str, Any]] = {}
    by_settlement_bank: dict[str, dict[str, Any]] = {}
    by_card_bank: dict[str, dict[str, Any]] = {}
    unique_persons: set[str] = set()

    for s in today_swipes:
        pid = s["pos_id"]
        settle_bank = str(s.get("settlement_bank") or "未设置").strip()
        cbank = str(s.get("card_bank_name") or "未设置").strip()
        pname = str(s.get("pos_name") or f"POS#{pid}").strip()
        person = str(s.get("person_name") or "-").strip()

        # 1. POS 机器分组
        if pid not in by_pos:
            by_pos[pid] = {
                "pos_id": pid,
                "pos_name": pname,
                "pos_brand": s.get("pos_brand") or "",
                "pos_holder_name": s.get("pos_holder_name") or "-",
                "settlement_bank": settle_bank,
                "pos_account": s.get("pos_account") or "",
                "pos_appearance": s.get("pos_appearance"),
                "total_swipes": 0,
                "bank_counts": {},  # {card_bank_name: count}
                "swipes": [],
            }
        by_pos[pid]["total_swipes"] += 1
        by_pos[pid]["bank_counts"][cbank] = by_pos[pid]["bank_counts"].get(cbank, 0) + 1
        by_pos[pid]["swipes"].append(s)

        # 2. 到账银行（结算银行）汇总与分组
        if settle_bank not in by_settlement_bank:
            by_settlement_bank[settle_bank] = {
                "settlement_bank": settle_bank,
                "total_swipes": 0,
                "pos_set": set(),
                "pos_counts": {},
                "persons": set(),
                "card_banks": set(),
                "swipes": [],
            }
        by_settlement_bank[settle_bank]["total_swipes"] += 1
        by_settlement_bank[settle_bank]["pos_set"].add(pname)
        by_settlement_bank[settle_bank]["pos_counts"][pname] = by_settlement_bank[settle_bank]["pos_counts"].get(pname, 0) + 1
        by_settlement_bank[settle_bank]["card_banks"].add(cbank)
        if person and person != "-":
            by_settlement_bank[settle_bank]["persons"].add(person)
        by_settlement_bank[settle_bank]["swipes"].append(s)

        # 3. 发卡行分组
        if cbank not in by_card_bank:
            by_card_bank[cbank] = {
                "card_bank_name": cbank,
                "total_swipes": 0,
                "pos_counts": {},  # {pos_name: count}
                "persons": set(),
                "swipes": [],
            }
        by_card_bank[cbank]["total_swipes"] += 1
        by_card_bank[cbank]["pos_counts"][pname] = by_card_bank[cbank]["pos_counts"].get(pname, 0) + 1
        if person and person != "-":
            by_card_bank[cbank]["persons"].add(person)
            unique_persons.add(person)
        by_card_bank[cbank]["swipes"].append(s)

    # 排序：POS 机器、到账银行、发卡行均按笔数降序
    pos_list = sorted(by_pos.values(), key=lambda x: -x["total_swipes"])
    settle_list = sorted(by_settlement_bank.values(), key=lambda x: -x["total_swipes"])
    bank_list = sorted(by_card_bank.values(), key=lambda x: -x["total_swipes"])

    stats = {
        "total_swipes": len(today_swipes),
        "pos_count": len(by_pos),
        "settle_count": len(by_settlement_bank),
        "bank_count": len(by_card_bank),
        "person_count": len(unique_persons),
    }

    return {
        "stats": stats,
        "by_pos": pos_list,
        "by_settlement_bank": settle_list,
        "by_card_bank": bank_list,
        "all_swipes": today_swipes,
    }


def format_today_swipes_text(aggregated_data: dict[str, Any], date_str: str | None = None) -> str:
    """生成格式整洁的当天刷卡机器与银行明细对账文本。"""
    from datetime import datetime

    if not date_str:
        date_str = datetime.now().strftime("%Y-%m-%d")

    stats = aggregated_data.get("stats") or {}
    pos_list = aggregated_data.get("by_pos") or []
    settle_list = aggregated_data.get("by_settlement_bank") or []
    bank_list = aggregated_data.get("by_card_bank") or []

    lines = [
        f"【当天刷卡统计与明细 · {date_str}】",
        f"总笔数: {stats.get('total_swipes', 0)} 笔 | 结算到账行: {stats.get('settle_count', len(settle_list))} 家 | 刷卡机器: {stats.get('pos_count', 0)} 台 | 发卡银行: {stats.get('bank_count', 0)} 家 | 持卡人: {stats.get('person_count', 0)} 位",
        "-" * 50,
        "一、到账银行汇总（资金归集对账）：",
    ]

    if not settle_list:
        lines.append("（今日暂无到账记录）")
    else:
        for idx, sb in enumerate(settle_list, start=1):
            pos_desc = ", ".join(f"{p} ({c}笔)" for p, c in sorted(sb["pos_counts"].items(), key=lambda kv: -kv[1]))
            persons_str = "、".join(sorted(sb["persons"])) or "-"
            lines.append(f"{idx}. {sb['settlement_bank']}: 共 {sb['total_swipes']} 笔")
            lines.append(f"   ▶ 归集机具: {pos_desc}")
            lines.append(f"   ▶ 涉及持卡人: {persons_str}")

    lines.append("-" * 50)
    lines.append("二、当天刷卡机器（含结算银行）：")

    if not pos_list:
        lines.append("（今日暂无刷卡记录）")
    else:
        for idx, pos in enumerate(pos_list, start=1):
            brand_str = f"[{pos['pos_brand']}] " if pos.get("pos_brand") else ""
            holder_str = f" · 持有人:{pos['pos_holder_name']}" if pos.get("pos_holder_name") != "-" else ""
            lines.append(f"{idx}. {brand_str}{pos['pos_name']}{holder_str}")
            lines.append(f"   ▶ 结算银行: {pos['settlement_bank']}")
            lines.append(f"   ▶ 今日刷卡: {pos['total_swipes']} 笔")
            bank_desc = ", ".join(f"{b} {c}笔" for b, c in sorted(pos["bank_counts"].items(), key=lambda kv: -kv[1]))
            lines.append(f"   ▶ 发卡行明细: {bank_desc}")
            lines.append("")

    lines.append("-" * 50)
    lines.append("三、发卡银行汇总明细：")
    if not bank_list:
        lines.append("（无）")
    else:
        for b in bank_list:
            pos_desc = ", ".join(f"{p} {c}笔" for p, c in sorted(b["pos_counts"].items(), key=lambda kv: -kv[1]))
            lines.append(f"· {b['card_bank_name']}: {b['total_swipes']} 笔 (涉及机器: {pos_desc})")

    lines.append("-" * 50)
    lines.append("四、详细刷卡流水：")
    all_swipes = aggregated_data.get("all_swipes") or []
    if not all_swipes:
        lines.append("（无）")
    else:
        for s in all_swipes:
            time_part = s["swipe_date"].split()[-1] if " " in s["swipe_date"] else s["swipe_date"]
            lines.append(
                f"[{time_part}] POS: {s['pos_name']} (结算行: {s['settlement_bank']}) "
                f"→ 卡: {s['card_bank_name']} · {s['card_name']} ({s['person_name']} 尾号{s['card_no_last4']})"
            )

    return "\n".join(lines)
