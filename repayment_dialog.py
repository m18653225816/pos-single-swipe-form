# -*- coding: utf-8 -*-
"""
repayment_dialog.py
账单还款确认弹窗（支持单卡与批量，明确展示还款日期，支持选择「全额还款」与「最低还款」）。
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any

from ui_theme import MAC, ui_font


class RepaymentConfirmDialog(tk.Toplevel):
    """账单还款确认弹窗：明确显示还款日期，选择全额还款或最低还款。"""

    def __init__(
        self,
        parent: tk.Misc,
        cards: list[dict[str, Any]],
        person_bank_funds: dict[str, dict[str, Any]] | None = None,
        title: str = "确认账单还款",
    ):
        super().__init__(parent)
        self.cards = list(cards or [])
        self.person_bank_funds = person_bank_funds or {}
        self.result: dict[str, Any] | None = None

        is_batch = len(self.cards) > 1
        self.title(f"{title} (批量 {len(self.cards)} 笔)" if is_batch else title)
        self.configure(bg=MAC["bg"])
        self.transient(parent)
        self.resizable(False, False)

        self.repay_type_var = tk.StringVar(value="full")  # "full" | "minimum"

        self._build_ui(is_batch)
        self.bind("<Escape>", lambda _e: self._on_cancel())
        self.bind("<Return>", lambda _e: self._on_confirm())

        # 居中显示
        self.update_idletasks()
        try:
            pw = parent.winfo_width()
            ph = parent.winfo_height()
            px = parent.winfo_rootx()
            py = parent.winfo_rooty()
            w = self.winfo_width()
            h = self.winfo_height()
            x = px + max(0, (pw - w) // 2)
            y = py + max(0, (ph - h) // 2)
            self.geometry(f"+{x}+{y}")
        except Exception:
            pass

        self.grab_set()
        self.focus_set()

    def _get_fund_status(self, person: str, bank: str) -> str:
        key = f"{person.strip()}@@{bank.strip()}"
        if key in self.person_bank_funds:
            return str(self.person_bank_funds[key].get("fund_status") or "has_money")
        for k, v in self.person_bank_funds.items():
            vp = str(v.get("person_name") or "").strip()
            vb = str(v.get("bank_name") or "").strip()
            if vp == person.strip() and (vb in bank or bank in vb):
                return str(v.get("fund_status") or "has_money")
        return "has_money"

    def _build_ui(self, is_batch: bool) -> None:
        outer = tk.Frame(self, bg=MAC["bg"], padx=20, pady=16)
        outer.pack(fill="both", expand=True)

        # 头部标题
        head = tk.Frame(outer, bg=MAC["bg"])
        head.pack(fill="x", pady=(0, 12))

        icon_lbl = tk.Label(
            head,
            text="💳",
            font=ui_font(18),
            bg=MAC["bg"],
        )
        icon_lbl.pack(side="left", padx=(0, 8))

        title_txt = f"批量账单还款确认（共 {len(self.cards)} 笔）" if is_batch else "账单还款确认"
        t_lbl = tk.Label(
            head,
            text=title_txt,
            font=ui_font(13, "bold"),
            fg=MAC["text"],
            bg=MAC["bg"],
        )
        t_lbl.pack(side="left")

        # 账单信息展示卡片
        info_card = tk.Frame(
            outer,
            bg=MAC["card"],
            highlightbackground=MAC["border"],
            highlightthickness=1,
            padx=16,
            pady=14,
        )
        info_card.pack(fill="x", pady=(0, 14))

        if not is_batch and self.cards:
            card = self.cards[0]
            person = str(card.get("person_name") or "-")
            bank = str(card.get("bank_name") or "-")
            cname = str(card.get("card_name") or f"#{card.get('bill_id')}")
            last4 = card.get("card_no_last4") or "-"
            repay_full = str(card.get("repayment_date") or "-")
            repay_label = str(card.get("repayment_date_label") or repay_full)
            days_left = card.get("repayment_days_left")

            if days_left is not None:
                if days_left == 0:
                    left_text = "今日到期还款！"
                    badge_bg = MAC["warning_soft"]
                    badge_fg = MAC["danger"]
                elif days_left > 0:
                    left_text = f"剩余 {days_left} 天到期"
                    badge_bg = MAC["accent_soft"]
                    badge_fg = MAC["accent"]
                else:
                    left_text = f"已逾期 {abs(days_left)} 天"
                    badge_bg = "#FEE2E2"
                    badge_fg = MAC["danger"]
            else:
                left_text = str(card.get("repayment_left_label") or "")
                badge_bg = MAC["fill"]
                badge_fg = MAC["text_secondary"]

            fund_st = self._get_fund_status(person, bank)
            fund_desc = {
                "has_money": "🟢 有钱 (充足)",
                "under_2k": "🟡 低于2K (紧张)",
                "no_money": "🔴 没钱 (无额度)",
            }.get(fund_st, "🟢 有钱")

            # 第一行：还款日期（最核心字段，高亮置顶放大）
            r_box = tk.Frame(info_card, bg="#F0F7FF", highlightbackground="#BCD9FF", highlightthickness=1, padx=12, pady=10)
            r_box.pack(fill="x", pady=(0, 10))

            tk.Label(
                r_box,
                text="📅 本期还款日：",
                font=ui_font(11, "bold"),
                fg="#0052B3",
                bg="#F0F7FF",
            ).pack(side="left")

            tk.Label(
                r_box,
                text=repay_full,
                font=ui_font(13, "bold"),
                fg="#0066D6",
                bg="#F0F7FF",
            ).pack(side="left", padx=(0, 10))

            tk.Label(
                r_box,
                text=f"【{left_text}】",
                font=ui_font(10, "bold"),
                fg=badge_fg,
                bg="#F0F7FF",
            ).pack(side="left")

            # 详情表格行
            fields = [
                ("持卡人 / 银行", f"{person}  ·  {bank}"),
                ("信用卡名称", f"{cname} (尾号 {last4})"),
                ("账单日 / 周期", f"每月 {card.get('bill_day') or '-'} 日  (周期: {card.get('bill_cycle_label') or '-'})"),
                ("当前资金状态", fund_desc),
                ("当前还款状态", "可刷" if card.get("status") == "ready" else ("已还" if card.get("status") == "repaid" else "已刷")),
            ]
            for label, val in fields:
                row = tk.Frame(info_card, bg=MAC["card"])
                row.pack(fill="x", pady=2)
                tk.Label(row, text=f"{label}：", font=ui_font(9), fg=MAC["text_secondary"], bg=MAC["card"], width=13, anchor="w").pack(side="left")
                tk.Label(row, text=val, font=ui_font(9, "bold" if "状态" in label else "normal"), fg=MAC["text"], bg=MAC["card"]).pack(side="left")
        else:
            # 批量还款清单
            tk.Label(
                info_card,
                text=f"将为以下 {len(self.cards)} 笔账单批量记录本期还款：",
                font=ui_font(10, "bold"),
                fg=MAC["text"],
                bg=MAC["card"],
            ).pack(anchor="w", pady=(0, 6))

            tree_frame = tk.Frame(info_card, bg=MAC["card"])
            tree_frame.pack(fill="both", expand=True)

            cols = ("bank", "card", "last4", "person", "repay_date", "status")
            batch_tree = ttk.Treeview(tree_frame, columns=cols, show="headings", height=min(6, len(self.cards)))
            batch_tree.heading("bank", text="银行", anchor="w")
            batch_tree.heading("card", text="卡名", anchor="w")
            batch_tree.heading("last4", text="尾号", anchor="center")
            batch_tree.heading("person", text="持卡人", anchor="center")
            batch_tree.heading("repay_date", text="还款日", anchor="center")
            batch_tree.heading("status", text="状态", anchor="center")

            batch_tree.column("bank", width=105, anchor="w")
            batch_tree.column("card", width=120, anchor="w")
            batch_tree.column("last4", width=50, anchor="center")
            batch_tree.column("person", width=65, anchor="center")
            batch_tree.column("repay_date", width=95, anchor="center")
            batch_tree.column("status", width=60, anchor="center")

            for c in self.cards:
                r_date = str(c.get("repayment_date_label") or c.get("repayment_date") or "-")
                days_left = c.get("repayment_days_left")
                if days_left is not None:
                    if days_left == 0:
                        r_date += " (今日)"
                    elif days_left > 0:
                        r_date += f" ({days_left}天)"
                st = str(c.get("status") or "ready")
                batch_tree.insert(
                    "",
                    "end",
                    values=(
                        c.get("bank_name") or "-",
                        c.get("card_name") or f"#{c.get('bill_id')}",
                        c.get("card_no_last4") or "-",
                        c.get("person_name") or "-",
                        r_date,
                        "已还" if st == "repaid" else ("已刷" if st == "swiped" else "可刷"),
                    ),
                )
            batch_tree.pack(fill="both", expand=True)

        # 还款类型选择卡片（全额还款 vs 最低还款）
        type_card = tk.Frame(
            outer,
            bg=MAC["card"],
            highlightbackground=MAC["border"],
            highlightthickness=1,
            padx=16,
            pady=12,
        )
        type_card.pack(fill="x", pady=(0, 16))

        tk.Label(
            type_card,
            text="选择本次还款方式：",
            font=ui_font(10, "bold"),
            fg=MAC["text"],
            bg=MAC["card"],
        ).pack(anchor="w", pady=(0, 8))

        # 选项 1: 全额还款
        opt1_frame = tk.Frame(type_card, bg=MAC["card"], cursor="hand2")
        opt1_frame.pack(fill="x", pady=4)
        r1 = ttk.Radiobutton(
            opt1_frame,
            text="🟢 全额还款（推荐）",
            value="full",
            variable=self.repay_type_var,
        )
        r1.pack(anchor="w")
        tk.Label(
            opt1_frame,
            text="   本期账单全部结清，授信额度恢复；资金状态自动重置为【🟢 有钱】",
            font=ui_font(8),
            fg=MAC["text_secondary"],
            bg=MAC["card"],
        ).pack(anchor="w", padx=(18, 0))

        # 选项 2: 最低还款
        opt2_frame = tk.Frame(type_card, bg=MAC["card"], cursor="hand2")
        opt2_frame.pack(fill="x", pady=(6, 4))
        r2 = ttk.Radiobutton(
            opt2_frame,
            text="🟡 最低还款",
            value="minimum",
            variable=self.repay_type_var,
        )
        r2.pack(anchor="w")
        tk.Label(
            opt2_frame,
            text="   仅还最低还款额（防逾期），可用额度仍紧张；资金状态自动标记为【🟡 低于2K】",
            font=ui_font(8),
            fg="#B45309",
            bg=MAC["card"],
        ).pack(anchor="w", padx=(18, 0))

        # 底部按钮栏
        btn_bar = tk.Frame(outer, bg=MAC["bg"])
        btn_bar.pack(fill="x")

        cancel_btn = ttk.Button(btn_bar, text="取消 (Esc)", style="Ghost.TButton", command=self._on_cancel)
        cancel_btn.pack(side="right", padx=(8, 0))

        confirm_btn = ttk.Button(btn_bar, text="确认还款 (Enter)", style="Primary.TButton", command=self._on_confirm)
        confirm_btn.pack(side="right")
        confirm_btn.focus_set()

    def _on_confirm(self) -> None:
        self.result = {
            "repayment_type": self.repay_type_var.get(),
        }
        self.destroy()

    def _on_cancel(self) -> None:
        self.result = None
        self.destroy()
