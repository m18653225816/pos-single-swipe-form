# -*- coding: utf-8 -*-
"""
swipe_query_dialog.py
刷卡流水多维查询与对账汇总页面（包含日期查询、记录分组展示、以及到账银行汇总对账）。
"""
from __future__ import annotations

import tkinter as tk
from datetime import datetime, timedelta
from tkinter import messagebox, ttk
from typing import Any

from db_helper import fetch_swipe_records_by_date
from search import aggregate_today_swipes, format_today_swipes_text, get_today_swipes, safe_pos_id_match
from ui_theme import MAC, ui_font


class SwipeQueryDialog(tk.Toplevel):
    """刷卡记录查询与对账汇总页面：包含记录分组、到账银行汇总及多维查询。"""

    def __init__(self, master: Any) -> None:
        super().__init__(master)
        self.app = master
        self.title("刷卡流水查询与对账汇总")
        self.geometry("1100x720")
        self.minsize(920, 600)
        self.configure(bg=MAC["bg"])

        today_str = datetime.now().strftime("%Y-%m-%d")
        self.query_date_var = tk.StringVar(value=today_str)
        self.search_filter_var = tk.StringVar(value="")
        self.group_mode_var = tk.StringVar(value="settle")  # "settle", "pos", "person", "card_bank", "flat"

        # 筛选状态
        self.selected_settle_bank: str | None = None  # None = 全部
        self.selected_pos_filter: Any = None  # None = 全部
        self._settle_item_map: dict[str, str | None] = {}  # iid -> settle_bank
        self._pos_item_map: dict[str, Any] = {}  # iid -> pos_id

        self._all_swipes: list[dict[str, Any]] = []
        self._current_aggregated: dict[str, Any] = {}

        self._build_ui()
        self.do_query(today_str)

        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<F5>", lambda _e: self.do_query(self.query_date_var.get().strip()))
        self.focus_set()

    def _build_ui(self) -> None:
        # 1. 顶部控制栏（日期快速切换、自定义日期查询、关键词检索、复制对账文本）
        ctrl_card = tk.Frame(
            self,
            bg=MAC["card"],
            highlightbackground=MAC["border"],
            highlightthickness=1,
            padx=14,
            pady=10,
        )
        ctrl_card.pack(fill="x", padx=16, pady=(14, 8))

        row1 = tk.Frame(ctrl_card, bg=MAC["card"])
        row1.pack(fill="x")

        # 标题
        tk.Label(
            row1,
            text="📊 刷卡流水查询与对账",
            font=ui_font(13, "bold"),
            fg=MAC["text"],
            bg=MAC["card"],
        ).pack(side="left")

        # 日期快捷切换
        today = datetime.now()
        yest = today - timedelta(days=1)
        prev = today - timedelta(days=2)

        quick_frame = tk.Frame(row1, bg=MAC["card"])
        quick_frame.pack(side="left", padx=(16, 0))

        def make_date_cmd(ds: str):
            return lambda: self._on_quick_date(ds)

        ttk.Button(
            quick_frame,
            text=f"今日 ({today.strftime('%m-%d')})",
            style="Ghost.TButton",
            command=make_date_cmd(today.strftime("%Y-%m-%d")),
        ).pack(side="left", padx=(0, 4))

        ttk.Button(
            quick_frame,
            text=f"昨日 ({yest.strftime('%m-%d')})",
            style="Ghost.TButton",
            command=make_date_cmd(yest.strftime("%Y-%m-%d")),
        ).pack(side="left", padx=(0, 4))

        ttk.Button(
            quick_frame,
            text=f"前日 ({prev.strftime('%m-%d')})",
            style="Ghost.TButton",
            command=make_date_cmd(prev.strftime("%Y-%m-%d")),
        ).pack(side="left", padx=(0, 12))

        # 日期输入与查询
        tk.Label(row1, text="日期:", font=ui_font(9), fg=MAC["text_secondary"], bg=MAC["card"]).pack(side="left")
        self.date_entry = ttk.Entry(row1, textvariable=self.query_date_var, width=12, font=ui_font(9))
        self.date_entry.pack(side="left", padx=(4, 6))
        self.date_entry.bind("<Return>", lambda _e: self.do_query(self.query_date_var.get().strip()))

        ttk.Button(
            row1,
            text="🔍 查询",
            style="Primary.TButton",
            command=lambda: self.do_query(self.query_date_var.get().strip()),
        ).pack(side="left", padx=(0, 14))

        # 实时关键词过滤
        tk.Label(row1, text="过滤:", font=ui_font(9), fg=MAC["text_secondary"], bg=MAC["card"]).pack(side="left")
        filter_entry = ttk.Entry(row1, textvariable=self.search_filter_var, width=18, font=ui_font(9))
        filter_entry.pack(side="left", padx=(4, 6))
        self.search_filter_var.trace_add("write", lambda *_: self._on_filter_changed())

        # 右侧操作：复制对账与刷新
        ttk.Button(
            row1,
            text="📋 复制对账文本",
            style="Secondary.TButton",
            command=self._copy_summary_text,
        ).pack(side="right")

        ttk.Button(
            row1,
            text="🔄 刷新",
            style="Ghost.TButton",
            command=lambda: self.do_query(self.query_date_var.get().strip()),
        ).pack(side="right", padx=(0, 6))

        # 2. 指标卡栏（总笔数、到账银行数、刷卡机具数、发卡行数、持卡人数）
        metrics_row = tk.Frame(self, bg=MAC["bg"])
        metrics_row.pack(fill="x", padx=16, pady=(0, 8))

        self.metric_labels: dict[str, tk.Label] = {}
        metric_defs = [
            ("total_swipes", "今日刷卡总计", "0 笔", MAC["accent"], MAC["accent_soft"]),
            ("settle_count", "到账结算银行", "0 家", "#7048E8", "#F3F0FF"),
            ("pos_count", "刷卡 POS 机器", "0 台", "#0B7285", "#E3FAFC"),
            ("bank_count", "涉及发卡银行", "0 家", MAC["warning"], MAC["warning_soft"]),
            ("person_count", "涉及持卡人", "0 位", MAC["success"], MAC["success_soft"]),
        ]

        for key, label, default_val, fg_c, bg_c in metric_defs:
            m_card = tk.Frame(
                metrics_row,
                bg=bg_c,
                highlightbackground=MAC["border_soft"],
                highlightthickness=1,
                padx=12,
                pady=6,
            )
            m_card.pack(side="left", fill="x", expand=True, padx=3)
            tk.Label(m_card, text=label, font=ui_font(8), fg=MAC["text_secondary"], bg=bg_c).pack(anchor="w")
            val_lbl = tk.Label(m_card, text=default_val, font=ui_font(13, "bold"), fg=fg_c, bg=bg_c)
            val_lbl.pack(anchor="w", pady=(2, 0))
            self.metric_labels[key] = val_lbl

        # 3. 主界面分栏（左侧汇总导航 + 右侧分组流水清单）
        main_body = tk.Frame(self, bg=MAC["bg"])
        main_body.pack(fill="both", expand=True, padx=16, pady=(0, 10))

        # ── 左侧面板：汇总导航（Tab1 到账银行汇总，Tab2 POS机器） ──
        left_card = tk.Frame(
            main_body,
            bg=MAC["card"],
            highlightbackground=MAC["border"],
            highlightthickness=1,
            width=380,
        )
        left_card.pack(side="left", fill="both", padx=(0, 10))
        left_card.pack_propagate(False)

        left_nb = ttk.Notebook(left_card)
        left_nb.pack(fill="both", expand=True, padx=6, pady=6)

        # Tab 1: 到账银行汇总
        tab_settle = tk.Frame(left_nb, bg=MAC["card"])
        left_nb.add(tab_settle, text=" 🏦 到账银行汇总 ")

        settle_wrap = tk.Frame(tab_settle, bg=MAC["card"])
        settle_wrap.pack(fill="both", expand=True, padx=4, pady=4)

        self.settle_tree = ttk.Treeview(
            settle_wrap,
            columns=("settle_bank", "count", "pos_count"),
            show="headings",
            selectmode="browse",
        )
        self.settle_tree.heading("settle_bank", text="到账银行 (结算银行)", anchor="w")
        self.settle_tree.heading("count", text="刷卡笔数", anchor="center")
        self.settle_tree.heading("pos_count", text="归集机具", anchor="center")

        self.settle_tree.column("settle_bank", width=170, anchor="w")
        self.settle_tree.column("count", width=80, anchor="center")
        self.settle_tree.column("pos_count", width=90, anchor="center")

        s_yscroll = ttk.Scrollbar(settle_wrap, orient="vertical", command=self.settle_tree.yview)
        self.settle_tree.configure(yscrollcommand=s_yscroll.set)
        self.settle_tree.pack(side="left", fill="both", expand=True)
        s_yscroll.pack(side="right", fill="y")
        self.settle_tree.bind("<<TreeviewSelect>>", self._on_settle_selected)

        # Tab 2: 刷卡 POS 机器
        tab_pos = tk.Frame(left_nb, bg=MAC["card"])
        left_nb.add(tab_pos, text=" 🏧 刷卡 POS 机器 ")

        pos_wrap = tk.Frame(tab_pos, bg=MAC["card"])
        pos_wrap.pack(fill="both", expand=True, padx=4, pady=4)

        self.pos_tree = ttk.Treeview(
            pos_wrap,
            columns=("pos_name", "settlement", "count"),
            show="headings",
            selectmode="browse",
        )
        self.pos_tree.heading("pos_name", text="POS 机器 / 持有人", anchor="w")
        self.pos_tree.heading("settlement", text="结算银行", anchor="w")
        self.pos_tree.heading("count", text="笔数", anchor="center")

        self.pos_tree.column("pos_name", width=155, anchor="w")
        self.pos_tree.column("settlement", width=120, anchor="w")
        self.pos_tree.column("count", width=65, anchor="center")

        p_yscroll = ttk.Scrollbar(pos_wrap, orient="vertical", command=self.pos_tree.yview)
        self.pos_tree.configure(yscrollcommand=p_yscroll.set)
        self.pos_tree.pack(side="left", fill="both", expand=True)
        p_yscroll.pack(side="right", fill="y")
        self.pos_tree.bind("<<TreeviewSelect>>", self._on_pos_selected)

        # ── 右侧面板：流水清单与多维记录分组 ──
        right_card = tk.Frame(
            main_body,
            bg=MAC["card"],
            highlightbackground=MAC["border"],
            highlightthickness=1,
        )
        right_card.pack(side="left", fill="both", expand=True)

        r_head = tk.Frame(right_card, bg=MAC["card"], padx=12, pady=8)
        r_head.pack(fill="x")

        # 筛选提示
        self.filter_hint_var = tk.StringVar(value="当前显示：全部记录")
        tk.Label(
            r_head,
            textvariable=self.filter_hint_var,
            font=ui_font(10, "bold"),
            fg=MAC["accent"],
            bg=MAC["card"],
        ).pack(side="left")

        # 分组模式切换单选按钮
        grp_bar = tk.Frame(r_head, bg=MAC["card"])
        grp_bar.pack(side="right")

        tk.Label(grp_bar, text="分组方式:", font=ui_font(9), fg=MAC["text_secondary"], bg=MAC["card"]).pack(side="left", padx=(0, 4))
        modes = [
            ("🏦 按到账银行", "settle"),
            ("🏧 按POS机器", "pos"),
            ("👤 按持卡人", "person"),
            ("💳 按发卡银行", "card_bank"),
            ("📄 平铺流水", "flat"),
        ]
        for lbl, val in modes:
            rb = ttk.Radiobutton(
                grp_bar,
                text=lbl,
                value=val,
                variable=self.group_mode_var,
                command=self._render_records_tree,
            )
            rb.pack(side="left", padx=3)

        # 流水展示 Treeview（树形分组）
        tree_frame = tk.Frame(right_card, bg=MAC["card"])
        tree_frame.pack(fill="both", expand=True, padx=8, pady=(0, 6))

        cols = ("time", "pos", "settle", "card_bank", "card_name", "person", "last4")
        self.records_tree = ttk.Treeview(
            tree_frame,
            columns=cols,
            show="tree headings",
            selectmode="browse",
        )
        self.records_tree.heading("#0", text="分组 / 摘要", anchor="w")
        self.records_tree.heading("time", text="时间", anchor="center")
        self.records_tree.heading("pos", text="POS 机器", anchor="w")
        self.records_tree.heading("settle", text="到账银行 (结算)", anchor="w")
        self.records_tree.heading("card_bank", text="发卡银行", anchor="w")
        self.records_tree.heading("card_name", text="信用卡名称", anchor="w")
        self.records_tree.heading("person", text="持卡人", anchor="center")
        self.records_tree.heading("last4", text="尾号", anchor="center")

        self.records_tree.column("#0", width=160, minwidth=120, stretch=False)
        self.records_tree.column("time", width=80, anchor="center")
        self.records_tree.column("pos", width=140, anchor="w")
        self.records_tree.column("settle", width=110, anchor="w")
        self.records_tree.column("card_bank", width=110, anchor="w")
        self.records_tree.column("card_name", width=130, anchor="w")
        self.records_tree.column("person", width=70, anchor="center")
        self.records_tree.column("last4", width=55, anchor="center")

        # 标签着色
        self.records_tree.tag_configure("group_settle", foreground="#7048E8", font=ui_font(10, "bold"))
        self.records_tree.tag_configure("group_pos", foreground="#0B7285", font=ui_font(10, "bold"))
        self.records_tree.tag_configure("group_person", foreground=MAC["success"], font=ui_font(10, "bold"))
        self.records_tree.tag_configure("group_bank", foreground=MAC["warning"], font=ui_font(10, "bold"))

        r_yscroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.records_tree.yview)
        self.records_tree.configure(yscrollcommand=r_yscroll.set)
        self.records_tree.pack(side="left", fill="both", expand=True)
        r_yscroll.pack(side="right", fill="y")

        # 底部状态栏
        self.footer_lbl = tk.Label(
            right_card,
            text="",
            font=ui_font(8),
            fg=MAC["text_tertiary"],
            bg=MAC["card"],
            padx=12,
            pady=4,
            anchor="w",
        )
        self.footer_lbl.pack(fill="x")

    def _on_quick_date(self, date_str: str) -> None:
        self.query_date_var.set(date_str)
        self.do_query(date_str)

    def refresh_data(self) -> None:
        """刷新当前选中日期的流水与对账数据。"""
        self.do_query(self.query_date_var.get().strip())

    def do_query(self, date_str: str) -> None:
        """执行指定日期的流水查询与聚合。"""
        clean_date = date_str.strip()
        if not clean_date:
            return

        # 1. 优先尝试从数据库直接拉取完整流水
        cfg = getattr(self.app, "config_data", {})
        db_swipes = fetch_swipe_records_by_date(clean_date, cfg)

        if db_swipes:
            self._all_swipes = db_swipes
        else:
            # 回退：从已加载看板数据中获取
            self._all_swipes = get_today_swipes(
                getattr(self.app, "cards", []),
                getattr(self.app, "pos_machines", []),
                target_date_str=clean_date,
            )

        self._current_aggregated = aggregate_today_swipes(self._all_swipes)

        # 更新指标卡
        stats = self._current_aggregated.get("stats", {})
        self.metric_labels["total_swipes"].configure(text=f"{stats.get('total_swipes', 0)} 笔")
        self.metric_labels["settle_count"].configure(text=f"{stats.get('settle_count', 0)} 家")
        self.metric_labels["pos_count"].configure(text=f"{stats.get('pos_count', 0)} 台")
        self.metric_labels["bank_count"].configure(text=f"{stats.get('bank_count', 0)} 家")
        self.metric_labels["person_count"].configure(text=f"{stats.get('person_count', 0)} 位")

        self.selected_settle_bank = None
        self.selected_pos_filter = None
        self._render_settle_tree()
        self._render_pos_tree()
        self._render_records_tree()

    def _render_settle_tree(self) -> None:
        """渲染左侧 Tab 1：到账银行汇总。"""
        for item in self.settle_tree.get_children():
            self.settle_tree.delete(item)
        self._settle_item_map.clear()

        by_settle = self._current_aggregated.get("by_settlement_bank", [])
        total_swipes = self._current_aggregated.get("stats", {}).get("total_swipes", 0)

        # 首行：全部到账银行
        all_iid = self.settle_tree.insert(
            "",
            "end",
            values=("全部到账银行", f"{total_swipes} 笔", f"{len(by_settle)} 家行"),
        )
        self._settle_item_map[all_iid] = None

        selected_iid = all_iid
        for sb in by_settle:
            s_name = sb["settlement_bank"]
            count_str = f"{sb['total_swipes']} 笔"
            pos_str = f"{len(sb['pos_set'])} 台机"
            iid = self.settle_tree.insert(
                "",
                "end",
                values=(s_name, count_str, pos_str),
            )
            self._settle_item_map[iid] = s_name
            if self.selected_settle_bank == s_name:
                selected_iid = iid

        self.settle_tree.selection_set(selected_iid)
        self.settle_tree.focus(selected_iid)

    def _render_pos_tree(self) -> None:
        """渲染左侧 Tab 2：POS 机器列表。"""
        for item in self.pos_tree.get_children():
            self.pos_tree.delete(item)
        self._pos_item_map.clear()

        by_pos = self._current_aggregated.get("by_pos", [])
        total_swipes = self._current_aggregated.get("stats", {}).get("total_swipes", 0)

        # 首行：全部机器
        all_iid = self.pos_tree.insert(
            "",
            "end",
            values=("全部刷卡机器", f"共 {len(by_pos)} 台机器", f"{total_swipes} 笔"),
        )
        self._pos_item_map[all_iid] = None

        selected_iid = all_iid
        for p in by_pos:
            pid = p["pos_id"]
            brand_prefix = f"[{p.get('pos_brand')}] " if p.get("pos_brand") else ""
            holder_suffix = f" ({p.get('pos_holder_name')})" if p.get("pos_holder_name") and p.get("pos_holder_name") != "-" else ""
            p_name = f"{brand_prefix}{p['pos_name']}{holder_suffix}"
            settle = p.get("settlement_bank") or "-"
            count_str = f"{p['total_swipes']} 笔"
            iid = self.pos_tree.insert(
                "",
                "end",
                values=(p_name, settle, count_str),
            )
            self._pos_item_map[iid] = pid
            if self.selected_pos_filter is not None and safe_pos_id_match(p, self.selected_pos_filter):
                selected_iid = iid

        self.pos_tree.selection_set(selected_iid)
        self.pos_tree.focus(selected_iid)

    def _on_settle_selected(self, _event: Any = None) -> None:
        sel = self.settle_tree.selection()
        if not sel:
            return
        iid = sel[0]
        bank = self._settle_item_map.get(iid)
        self.selected_settle_bank = bank
        self.selected_pos_filter = None  # 互斥或重置
        self._render_records_tree()

    def _on_pos_selected(self, _event: Any = None) -> None:
        sel = self.pos_tree.selection()
        if not sel:
            return
        iid = sel[0]
        pos_id = self._pos_item_map.get(iid)
        self.selected_pos_filter = pos_id
        self.selected_settle_bank = None
        self._render_records_tree()

    def _on_filter_changed(self) -> None:
        self._render_records_tree()

    def _get_filtered_swipes(self) -> list[dict[str, Any]]:
        """根据左侧选择（到账银行 / POS机）及顶部搜索框过滤流水。"""
        swipes = list(self._all_swipes)

        # 1. 到账银行过滤
        if self.selected_settle_bank:
            swipes = [s for s in swipes if str(s.get("settlement_bank") or "").strip() == self.selected_settle_bank]

        # 2. POS 机具过滤 (支持 pos_id 匹配)
        if self.selected_pos_filter is not None:
            swipes = [s for s in swipes if safe_pos_id_match(s, self.selected_pos_filter)]

        # 3. 关键字过滤
        q = self.search_filter_var.get().strip().lower()
        if q:
            res = []
            for s in swipes:
                target_str = " ".join([
                    str(s.get("pos_name") or ""),
                    str(s.get("settlement_bank") or ""),
                    str(s.get("card_bank_name") or ""),
                    str(s.get("card_name") or ""),
                    str(s.get("person_name") or ""),
                    str(s.get("card_no_last4") or ""),
                ]).lower()
                if q in target_str:
                    res.append(s)
            swipes = res

        return swipes

    def _render_records_tree(self) -> None:
        """渲染右侧流水列表，支持按到账银行、POS机、持卡人、发卡行分组或平铺展示。"""
        for item in self.records_tree.get_children():
            self.records_tree.delete(item)

        filtered = self._get_filtered_swipes()
        mode = self.group_mode_var.get()

        # 更新提示
        hint_parts = []
        if self.selected_settle_bank:
            hint_parts.append(f"到账行：{self.selected_settle_bank}")
        if self.selected_pos_filter is not None:
            pos_label = f"POS#{self.selected_pos_filter}"
            for p in self._current_aggregated.get("by_pos", []):
                if safe_pos_id_match(p, self.selected_pos_filter):
                    pos_label = p.get("pos_name") or pos_label
                    break
            hint_parts.append(f"机具：{pos_label}")
        if not hint_parts:
            hint_parts.append("全部记录")
        q = self.search_filter_var.get().strip()
        if q:
            hint_parts.append(f"关键词:「{q}」")

        self.filter_hint_var.set(f"当前筛选：{' · '.join(hint_parts)} (共 {len(filtered)} 笔)")
        self.footer_lbl.configure(text=f"统计日期: {self.query_date_var.get()}  |  显示笔数: {len(filtered)} 笔  |  原始总流水: {len(self._all_swipes)} 笔")

        if not filtered:
            return

        if mode == "flat":
            # 平铺展示
            self.records_tree.column("#0", width=40, stretch=False)
            for idx, s in enumerate(filtered, start=1):
                time_str = s["swipe_date"].split()[-1][:8] if " " in s["swipe_date"] else s["swipe_date"]
                self.records_tree.insert(
                    "",
                    "end",
                    text=f"#{idx}",
                    values=(
                        time_str,
                        s.get("pos_name") or "-",
                        s.get("settlement_bank") or "-",
                        s.get("card_bank_name") or "-",
                        s.get("card_name") or "-",
                        s.get("person_name") or "-",
                        s.get("card_no_last4") or "-",
                    ),
                )
            return

        # 分组模式
        self.records_tree.column("#0", width=220, stretch=False)
        groups: dict[str, list[dict[str, Any]]] = {}

        if mode == "settle":
            # 按到账银行分组
            tag_name = "group_settle"
            for s in filtered:
                k = str(s.get("settlement_bank") or "未分配").strip()
                groups.setdefault(k, []).append(s)
            group_prefix = "🏦 到账行："

        elif mode == "pos":
            # 按 POS 机具分组
            tag_name = "group_pos"
            for s in filtered:
                k = str(s.get("pos_name") or "未知机具").strip()
                groups.setdefault(k, []).append(s)
            group_prefix = "🏧 机具："

        elif mode == "person":
            # 按持卡人分组
            tag_name = "group_person"
            for s in filtered:
                k = str(s.get("person_name") or "其他").strip()
                groups.setdefault(k, []).append(s)
            group_prefix = "👤 持卡人："

        else:  # card_bank
            # 按发卡银行分组
            tag_name = "group_bank"
            for s in filtered:
                k = str(s.get("card_bank_name") or "未分类").strip()
                groups.setdefault(k, []).append(s)
            group_prefix = "💳 发卡行："

        # 渲染各组及组内明细
        for g_name, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            summary_txt = f"{group_prefix}{g_name}  ({len(items)} 笔)"
            parent_id = self.records_tree.insert(
                "",
                "end",
                text=summary_txt,
                values=("", "", "", "", "", "", ""),
                tags=(tag_name,),
                open=True,
            )
            for s in items:
                time_str = s["swipe_date"].split()[-1][:8] if " " in s["swipe_date"] else s["swipe_date"]
                self.records_tree.insert(
                    parent_id,
                    "end",
                    text="",
                    values=(
                        time_str,
                        s.get("pos_name") or "-",
                        s.get("settlement_bank") or "-",
                        s.get("card_bank_name") or "-",
                        s.get("card_name") or "-",
                        s.get("person_name") or "-",
                        s.get("card_no_last4") or "-",
                    ),
                )

    def _copy_summary_text(self) -> None:
        """复制完整的统计与到账银行归集对账文本。"""
        text = format_today_swipes_text(self._current_aggregated, date_str=self.query_date_var.get().strip())
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            messagebox.showinfo("已复制", "包含【到账银行汇总】与流水明细的对账文本已成功复制到剪贴板！", parent=self)
        except Exception as exc:
            messagebox.showerror("复制失败", str(exc), parent=self)
