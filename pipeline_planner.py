#!/usr/bin/env python3
"""POS 流水线作业方案工具：选卡 → 最少主力 POS 智能规划 → 方案保存/载入 → 流水线集中连刷与统一登记。"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from api import ApiClient, new_request_id
from config import DEFAULT_CONFIG, load_config, save_config
from logger import logger, read_app_version
from pipeline_engine import (
    get_valid_pos_for_card,
    is_pos_valid_for_card,
    plan_minimal_pipeline_pos,
    serialize_plan,
)
from search import (
    card_group_ok,
    card_search_score,
    digits_only,
    normalize_query,
)
from ui_theme import MAC, ui_font


def pipeline_execution_enabled(config_data: dict[str, Any] | None = None) -> bool:
    """现场流水线登记默认停用；必须显式开启才允许写库。

    优先级：环境变量 POS_ENABLE_PIPELINE > config.json 的
    pipeline_execute_enabled。规划、保存、导出方案不受此开关影响。
    """
    env_raw = str(os.environ.get("POS_ENABLE_PIPELINE") or "").strip().lower()
    if env_raw:
        return env_raw in ("1", "true", "yes", "on")
    if config_data is None:
        try:
            config_data = load_config()
        except Exception:
            return False
    return bool(config_data.get("pipeline_execute_enabled", False))


def ready_executable_cards(cards: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """批量登记只允许状态为 ready 的卡片，返回 (可执行卡片, 跳过数量)。"""
    ready: list[dict[str, Any]] = []
    skipped = 0
    for card in cards:
        status = str(card.get("status") or "ready").strip().lower()
        if status == "ready":
            ready.append(card)
        else:
            skipped += 1
    return ready, skipped


class PipelinePlannerApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.config_data = load_config()
        self.app_version = read_app_version()
        self.api = ApiClient(
            str(self.config_data.get("api_base_url") or DEFAULT_CONFIG["api_base_url"]),
            float(self.config_data.get("request_timeout_sec") or 30),
            str(self.config_data.get("api_token") or ""),
        )
        self.execution_enabled = pipeline_execution_enabled(self.config_data)

        self.title(f"POS 流水线作业方案 · 智能规划与统一登记 v{self.app_version}")
        self.geometry("1400x860")
        self.minsize(1080, 680)

        # 数据状态
        self.pos_machines: list[dict[str, Any]] = []
        self.cards: list[dict[str, Any]] = []
        self.selected_bill_ids: set[int] = set()
        self.current_plan: dict[str, Any] = {}
        self.busy = False

        # 界面变量
        self.api_url_var = tk.StringVar(value=self.api.base_url)
        self.status_var = tk.StringVar(value="正在连接 API...")
        self.search_var = tk.StringVar()
        self.selected_summary_var = tk.StringVar(value="已选择 0 张卡片")
        self.plan_name_var = tk.StringVar(value=f"流水线方案_{datetime.now().strftime('%m%d_%H%M')}")
        self.plan_summary_var = tk.StringVar(value="尚未生成方案，请在左侧选卡后点击「生成流水线方案」")

        # 卡片勾选状态映射: bill_id -> BooleanVar
        self._card_check_vars: dict[int, tk.BooleanVar] = {}
        # 结果树映射
        self._tree_item_map: dict[str, dict[str, Any]] = {}
        # 流水线卡片行控件引用
        self._pipeline_row_widgets: dict[tuple[int, int], dict[str, Any]] = {}  # (pos_id, bill_id) -> widgets

        self.configure(bg=MAC["bg"])
        self._build_ui()
        self.after(100, self.refresh_data)

    def _build_ui(self) -> None:
        # ── 1. 顶部 Header 栏 ──
        header = tk.Frame(self, bg=MAC["card"], highlightbackground=MAC["border"], highlightthickness=1, padx=16, pady=10)
        header.pack(fill="x", side="top")

        # 标题与副标题
        title_box = tk.Frame(header, bg=MAC["card"])
        title_box.pack(side="left")
        
        badge = tk.Label(
            title_box,
            text="方案二",
            font=ui_font(10, "bold"),
            fg="#FFFFFF",
            bg=MAC["accent"],
            padx=6,
            pady=2,
        )
        badge.pack(side="left", padx=(0, 8))

        tk.Label(
            title_box,
            text="POS 高效流水线作业 · 规划与统一登记",
            font=ui_font(13, "bold"),
            fg=MAC["text"],
            bg=MAC["card"],
        ).pack(side="left")

        # 右侧 API 状态与刷新
        api_box = tk.Frame(header, bg=MAC["card"])
        api_box.pack(side="right")

        tk.Label(api_box, text="API 服务:", font=ui_font(9), fg=MAC["text_secondary"], bg=MAC["card"]).pack(side="left", padx=(0, 4))
        self.api_status_label = tk.Label(
            api_box,
            textvariable=self.status_var,
            font=ui_font(9, "bold"),
            fg=MAC["accent"],
            bg=MAC["accent_soft"],
            padx=8,
            pady=3,
        )
        self.api_status_label.pack(side="left", padx=(0, 10))

        btn_refresh = tk.Button(
            api_box,
            text="🔄 刷新数据",
            font=ui_font(9),
            bg=MAC["fill"],
            fg=MAC["text"],
            activebackground=MAC["fill_hover"],
            bd=0,
            padx=10,
            pady=3,
            cursor="hand2",
            command=self.refresh_data,
        )
        btn_refresh.pack(side="left")

        # ── 2. 主体左右分栏 PanedWindow ──
        paned = tk.PanedWindow(self, orient="horizontal", bg=MAC["border_soft"], bd=0, sashwidth=4)
        paned.pack(fill="both", expand=True, padx=12, pady=12)

        # ── 左侧面板：选卡与预设 ──
        left_frame = tk.Frame(paned, bg=MAC["card"], highlightbackground=MAC["border"], highlightthickness=1)
        paned.add(left_frame, minsize=520, width=580)
        self._build_left_card_selector(left_frame)

        # ── 右侧面板：方案展示与流水线作业 ──
        right_frame = tk.Frame(paned, bg=MAC["card"], highlightbackground=MAC["border"], highlightthickness=1)
        paned.add(right_frame, minsize=560)
        self._build_right_pipeline_view(right_frame)

    def _build_left_card_selector(self, parent: tk.Frame) -> None:
        # 左侧顶部标题
        top_bar = tk.Frame(parent, bg=MAC["card"], padx=14, pady=10)
        top_bar.pack(fill="x")

        tk.Label(
            top_bar,
            text="① 选择目标卡片",
            font=ui_font(12, "bold"),
            fg=MAC["text"],
            bg=MAC["card"],
        ).pack(side="left")

        tk.Label(
            top_bar,
            textvariable=self.selected_summary_var,
            font=ui_font(10, "bold"),
            fg=MAC["accent"],
            bg=MAC["card"],
        ).pack(side="right")

        # 快捷预设按钮栏
        preset_bar = tk.Frame(parent, bg=MAC["fill"], padx=8, pady=6)
        preset_bar.pack(fill="x", padx=12, pady=(0, 8))

        tk.Label(
            preset_bar,
            text="快捷勾选预设:",
            font=ui_font(9, "bold"),
            fg=MAC["text"],
            bg=MAC["fill"],
        ).pack(side="left", padx=(0, 6))

        presets = [
            ("光大(全部)", lambda: self._apply_preset("ceb_all")),
            ("光大(第1组)", lambda: self._apply_preset("ceb_g1")),
            ("光大(第2组)", lambda: self._apply_preset("ceb_g2")),
            ("光大(第3组)", lambda: self._apply_preset("ceb_g3")),
            ("农业银行", lambda: self._apply_preset("abc")),
            ("民生(赵李娜/王春苓)", lambda: self._apply_preset("cmbc_target")),
            ("今日推荐", lambda: self._apply_preset("recommended")),
        ]

        for text, cmd in presets:
            btn = tk.Button(
                preset_bar,
                text=text,
                font=ui_font(8),
                bg=MAC["card"],
                fg=MAC["text"],
                activebackground=MAC["accent_soft"],
                bd=0,
                padx=6,
                pady=2,
                cursor="hand2",
                command=cmd,
            )
            btn.pack(side="left", padx=2)

        # 搜索框与选择控制
        filter_bar = tk.Frame(parent, bg=MAC["card"], padx=12, pady=4)
        filter_bar.pack(fill="x")

        search_entry = tk.Entry(
            filter_bar,
            textvariable=self.search_var,
            font=ui_font(10),
            bg=MAC["fill"],
            fg=MAC["text"],
            bd=0,
            relief="flat",
        )
        search_entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 8))
        self.search_var.trace_add("write", lambda *_: self._render_card_tree())

        btn_select_all = tk.Button(
            filter_bar,
            text="全选",
            font=ui_font(8),
            bg=MAC["fill"],
            bd=0,
            padx=8,
            pady=3,
            command=self._select_all_visible,
        )
        btn_select_all.pack(side="left", padx=2)

        btn_clear_all = tk.Button(
            filter_bar,
            text="清空",
            font=ui_font(8),
            bg=MAC["fill"],
            bd=0,
            padx=8,
            pady=3,
            command=self._clear_all_selected,
        )
        btn_clear_all.pack(side="left", padx=2)

        # 卡片 Treeview 表格
        tree_frame = tk.Frame(parent, bg=MAC["card"], padx=12, pady=6)
        tree_frame.pack(fill="both", expand=True)

        columns = ("check", "bank", "card_name", "last4", "person", "group", "bill_day", "repay", "status")
        self.card_tree = ttk.Treeview(
            tree_frame,
            columns=columns,
            show="headings",
            selectmode="browse",
        )
        self.card_tree.heading("check", text="选择", anchor="center")
        self.card_tree.heading("bank", text="银行", anchor="w")
        self.card_tree.heading("card_name", text="卡名", anchor="w")
        self.card_tree.heading("last4", text="尾号", anchor="center")
        self.card_tree.heading("person", text="持卡人", anchor="w")
        self.card_tree.heading("group", text="组", anchor="center")
        self.card_tree.heading("bill_day", text="账单日", anchor="center")
        self.card_tree.heading("repay", text="还款日", anchor="center")
        self.card_tree.heading("status", text="状态", anchor="center")

        self.card_tree.column("check", width=42, anchor="center")
        self.card_tree.column("bank", width=90, anchor="w")
        self.card_tree.column("card_name", width=120, anchor="w")
        self.card_tree.column("last4", width=55, anchor="center")
        self.card_tree.column("person", width=65, anchor="w")
        self.card_tree.column("group", width=35, anchor="center")
        self.card_tree.column("bill_day", width=50, anchor="center")
        self.card_tree.column("repay", width=70, anchor="center")
        self.card_tree.column("status", width=55, anchor="center")

        scrollbar = ttk.Scrollbar(tree_frame, orient="vertical", command=self.card_tree.yview)
        self.card_tree.configure(yscrollcommand=scrollbar.set)

        self.card_tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.card_tree.bind("<Button-1>", self._on_tree_click)
        self.card_tree.bind("<space>", self._on_tree_space)

        # 底部生成方案按钮
        bottom_box = tk.Frame(parent, bg=MAC["card"], padx=14, pady=12)
        bottom_box.pack(fill="x", side="bottom")

        btn_plan = tk.Button(
            bottom_box,
            text="⚡ 生成高效流水线方案 (最少主力 POS)",
            font=ui_font(11, "bold"),
            bg=MAC["accent"],
            fg="#FFFFFF",
            activebackground=MAC["accent_pressed"],
            activeforeground="#FFFFFF",
            bd=0,
            padx=16,
            pady=9,
            cursor="hand2",
            command=self.generate_pipeline_plan,
        )
        btn_plan.pack(fill="x")

    def _build_right_pipeline_view(self, parent: tk.Frame) -> None:
        # 右侧顶部工具栏
        top_bar = tk.Frame(parent, bg=MAC["card"], padx=14, pady=10)
        top_bar.pack(fill="x")

        tk.Label(
            top_bar,
            text="② 流水线集中作业与登记",
            font=ui_font(12, "bold"),
            fg=MAC["text"],
            bg=MAC["card"],
        ).pack(side="left")

        # 方案管理按钮
        plan_btn_box = tk.Frame(top_bar, bg=MAC["card"])
        plan_btn_box.pack(side="right")

        tk.Button(
            plan_btn_box,
            text="💾 保存方案",
            font=ui_font(9),
            bg=MAC["fill"],
            fg=MAC["text"],
            bd=0,
            padx=8,
            pady=3,
            cursor="hand2",
            command=self.save_plan_to_file,
        ).pack(side="left", padx=3)

        tk.Button(
            plan_btn_box,
            text="📂 载入方案",
            font=ui_font(9),
            bg=MAC["fill"],
            fg=MAC["text"],
            bd=0,
            padx=8,
            pady=3,
            cursor="hand2",
            command=self.load_plan_from_file,
        ).pack(side="left", padx=3)

        tk.Button(
            plan_btn_box,
            text="📋 复制文本",
            font=ui_font(9),
            bg=MAC["fill"],
            fg=MAC["text"],
            bd=0,
            padx=8,
            pady=3,
            cursor="hand2",
            command=self.copy_plan_text,
        ).pack(side="left", padx=3)

        # 方案概览提示 Banner
        self.banner_frame = tk.Frame(parent, bg=MAC["accent_soft"], padx=14, pady=8)
        self.banner_frame.pack(fill="x", padx=12, pady=(0, 8))

        self.banner_label = tk.Label(
            self.banner_frame,
            textvariable=self.plan_summary_var,
            font=ui_font(10, "bold"),
            fg=MAC["accent"],
            bg=MAC["accent_soft"],
            justify="left",
        )
        self.banner_label.pack(side="left", fill="x")
        if not self.execution_enabled:
            tk.Label(
                self.banner_frame,
                text="现场登记已停用 · 仅规划",
                font=ui_font(9, "bold"),
                fg=MAC["danger"],
                bg=MAC["accent_soft"],
            ).pack(side="right")

        # 可滚动的流水线 POS 容器
        scroll_container = tk.Frame(parent, bg=MAC["card"])
        scroll_container.pack(fill="both", expand=True, padx=12, pady=4)

        self.pipeline_canvas = tk.Canvas(scroll_container, bg=MAC["card"], bd=0, highlightthickness=0)
        self.pipeline_scrollbar = ttk.Scrollbar(scroll_container, orient="vertical", command=self.pipeline_canvas.yview)
        self.pipeline_inner_frame = tk.Frame(self.pipeline_canvas, bg=MAC["card"])

        self.pipeline_inner_frame.bind(
            "<Configure>",
            lambda e: self.pipeline_canvas.configure(scrollregion=self.pipeline_canvas.bbox("all")),
        )
        self.pipeline_canvas_window = self.pipeline_canvas.create_window(
            (0, 0), window=self.pipeline_inner_frame, anchor="nw"
        )
        self.pipeline_canvas.configure(yscrollcommand=self.pipeline_scrollbar.set)

        self.pipeline_canvas.pack(side="left", fill="both", expand=True)
        self.pipeline_scrollbar.pack(side="right", fill="y")

        # 保证宽度自适应
        self.pipeline_canvas.bind(
            "<Configure>",
            lambda e: self.pipeline_canvas.itemconfig(self.pipeline_canvas_window, width=e.width),
        )

        # 底部统一登记操作栏
        bottom_bar = tk.Frame(parent, bg=MAC["fill"], padx=14, pady=10)
        bottom_bar.pack(fill="x", side="bottom")

        self.btn_batch_all = tk.Button(
            bottom_bar,
            text="🚀 一键登记全方案所有卡片 (逐笔安全调度)",
            font=ui_font(11, "bold"),
            bg=MAC["success"],
            fg="#FFFFFF",
            activebackground="#2DA84E",
            activeforeground="#FFFFFF",
            bd=0,
            padx=16,
            pady=8,
            cursor="hand2",
            command=self.execute_batch_swipe_all,
            state="normal" if self.execution_enabled else "disabled",
        )
        self.btn_batch_all.pack(side="right")

        self.progress_label = tk.Label(
            bottom_bar,
            text=(
                "准备就绪"
                if self.execution_enabled
                else "仅规划模式 · 需 POS_ENABLE_PIPELINE=1 才可现场登记"
            ),
            font=ui_font(9),
            fg=MAC["text_secondary"],
            bg=MAC["fill"],
        )
        self.progress_label.pack(side="left")

    # ── 数据刷新与 API 交互 ──
    def refresh_data(self) -> None:
        if self.busy:
            return
        self.busy = True
        self.status_var.set("正在拉取数据...")
        self.api_status_label.configure(bg=MAC["warning_soft"], fg=MAC["warning"])

        def _worker() -> None:
            try:
                pos_list = self.api.request("GET", "/api/pos-machines")
                self.pos_machines = [p for p in pos_list if int(p.get("status") or 1) == 1]
                
                # 拉取卡片全集
                first_pos_id = self.pos_machines[0]["id"] if self.pos_machines else 1
                dash = self.api.request("GET", f"/api/dashboard?pos_id={first_pos_id}")
                self.cards = dash.get("cards", [])

                self.after(0, self._on_data_loaded, True, None)
            except Exception as e:
                logger.exception("拉取 API 数据失败")
                self.after(0, self._on_data_loaded, False, str(e))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_data_loaded(self, success: bool, error_msg: str | None) -> None:
        self.busy = False
        if success:
            self.status_var.set(f"已连接 ({len(self.pos_machines)} 台 POS, {len(self.cards)} 张卡)")
            self.api_status_label.configure(bg=MAC["success_soft"], fg=MAC["success"])
            self._render_card_tree()
        else:
            self.status_var.set(f"连接失败: {error_msg}")
            self.api_status_label.configure(bg=MAC["danger"], fg="#FFFFFF")
            messagebox.showerror("连接错误", f"无法连接到 API 服务：\n{error_msg}\n\n请检查 API 地址与网络。")

    # ── 卡片勾选与预设逻辑 ──
    def _render_card_tree(self) -> None:
        for item in self.card_tree.get_children():
            self.card_tree.delete(item)
        self._tree_item_map.clear()

        query = normalize_query(self.search_var.get())

        for c in self.cards:
            bill_id = int(c["bill_id"])
            if query:
                score = card_search_score(c, query)
                if score is None:
                    continue

            is_checked = bill_id in self.selected_bill_ids
            check_mark = "☑" if is_checked else "☐"

            bank = str(c.get("bank_name") or "")
            card_name = str(c.get("card_name") or "")
            last4 = str(c.get("card_no_last4") or (c.get("card_no") or "")[-4:])
            person = str(c.get("person_name") or "")
            group = str(c.get("bill_group") or 1)
            bill_day = f"{c.get('bill_day')}日"
            repay = str(c.get("repayment_date") or "")[5:]  # mm-dd
            status = str(c.get("status_label") or "可刷")

            item_id = self.card_tree.insert(
                "",
                "end",
                values=(check_mark, bank, card_name, last4, person, group, bill_day, repay, status),
            )
            self._tree_item_map[item_id] = c

        self._update_selected_summary()

    def _on_tree_click(self, event: tk.Event) -> None:
        region = self.card_tree.identify_region(event.x, event.y)
        if region in ("cell", "tree"):
            item_id = self.card_tree.identify_row(event.y)
            if item_id:
                self._toggle_tree_item(item_id)

    def _on_tree_space(self, _event: tk.Event) -> None:
        selected = self.card_tree.selection()
        for item_id in selected:
            self._toggle_tree_item(item_id)

    def _toggle_tree_item(self, item_id: str) -> None:
        card = self._tree_item_map.get(item_id)
        if not card:
            return
        bill_id = int(card["bill_id"])
        if bill_id in self.selected_bill_ids:
            self.selected_bill_ids.remove(bill_id)
            new_check = "☐"
        else:
            self.selected_bill_ids.add(bill_id)
            new_check = "☑"

        current_vals = list(self.card_tree.item(item_id, "values"))
        current_vals[0] = new_check
        self.card_tree.item(item_id, values=current_vals)
        self._update_selected_summary()

    def _update_selected_summary(self) -> None:
        count = len(self.selected_bill_ids)
        self.selected_summary_var.set(f"已选择 {count} 张卡片")

    def _select_all_visible(self) -> None:
        for item_id in self.card_tree.get_children():
            card = self._tree_item_map.get(item_id)
            if card:
                self.selected_bill_ids.add(int(card["bill_id"]))
                current_vals = list(self.card_tree.item(item_id, "values"))
                current_vals[0] = "☑"
                self.card_tree.item(item_id, values=current_vals)
        self._update_selected_summary()

    def _clear_all_selected(self) -> None:
        self.selected_bill_ids.clear()
        for item_id in self.card_tree.get_children():
            current_vals = list(self.card_tree.item(item_id, "values"))
            current_vals[0] = "☐"
            self.card_tree.item(item_id, values=current_vals)
        self._update_selected_summary()

    def _apply_preset(self, preset_key: str) -> None:
        self.selected_bill_ids.clear()
        for c in self.cards:
            bill_id = int(c["bill_id"])
            bank = str(c.get("bank_name") or "")
            person = str(c.get("person_name") or "")
            group = int(c.get("bill_group") or 1)
            advice_kind = str(c.get("advice_kind") or "")

            match = False
            if preset_key == "ceb_all" and "光大" in bank:
                match = True
            elif preset_key == "ceb_g1" and "光大" in bank and group == 1:
                match = True
            elif preset_key == "ceb_g2" and "光大" in bank and group == 2:
                match = True
            elif preset_key == "ceb_g3" and "光大" in bank and group == 3:
                match = True
            elif preset_key == "abc" and ("农业" in bank or "农行" in bank):
                match = True
            elif preset_key == "cmbc_target" and "民生" in bank and ("赵李娜" in person or "王春苓" in person):
                match = True
            elif preset_key == "recommended" and advice_kind == "recommended":
                match = True

            if match:
                self.selected_bill_ids.add(bill_id)

        self._render_card_tree()

    # ── 流水线方案生成与展示 ──
    def generate_pipeline_plan(self) -> None:
        if not self.selected_bill_ids:
            messagebox.showwarning("提示", "请先在左侧列表中勾选需要刷卡的卡片！")
            return

        selected_cards = [c for c in self.cards if int(c["bill_id"]) in self.selected_bill_ids]
        
        # 调用核心贪心集合覆盖算法
        plan_result = plan_minimal_pipeline_pos(selected_cards, self.pos_machines)
        self.current_plan = plan_result
        self._render_pipeline_ui(plan_result)

    def _render_pipeline_ui(self, plan_result: dict[str, Any]) -> None:
        # 清空内部控件
        for widget in self.pipeline_inner_frame.winfo_children():
            widget.destroy()
        self._pipeline_row_widgets.clear()

        groups = plan_result.get("assigned_groups", [])
        unassigned = plan_result.get("unassigned_cards", [])
        total = plan_result.get("total_cards", 0)
        covered = plan_result.get("covered_cards", 0)
        pos_count = len(groups)

        summary_text = f"✨ 智能方案已生成：已选 {total} 张卡 → 仅需 {pos_count} 台主力 POS 即可完成集中流水线作业！"
        if unassigned:
            summary_text += f" (注: {len(unassigned)} 张卡受风控限制无合规 POS)"
        self.plan_summary_var.set(summary_text)

        if not groups and not unassigned:
            tk.Label(
                self.pipeline_inner_frame,
                text="暂无可分配的流水线方案",
                font=ui_font(11),
                fg=MAC["text_secondary"],
                bg=MAC["card"],
                pady=40,
            ).pack()
            return

        # 依次渲染主力 POS 分组
        for idx, g in enumerate(groups, start=1):
            pos = g["pos"]
            cards = g["cards"]
            pos_id = int(pos["id"])

            group_shell = tk.Frame(
                self.pipeline_inner_frame,
                bg=MAC["card"],
                highlightbackground=MAC["border"],
                highlightthickness=1,
                padx=12,
                pady=10,
            )
            group_shell.pack(fill="x", pady=6)

            # POS 头部信息
            head_row = tk.Frame(group_shell, bg=MAC["card"])
            head_row.pack(fill="x", pady=(0, 8))

            pos_badge = tk.Label(
                head_row,
                text=f"主力 POS #{idx}",
                font=ui_font(10, "bold"),
                fg="#FFFFFF",
                bg=MAC["accent"],
                padx=6,
                pady=2,
            )
            pos_badge.pack(side="left", padx=(0, 8))

            title_text = f"ID {pos_id} · {pos.get('name')}   (品牌: {pos.get('brand')} | 机主: {pos.get('holder_name')} | 结算: {pos.get('settlement_bank')})"
            tk.Label(
                head_row,
                text=title_text,
                font=ui_font(11, "bold"),
                fg=MAC["text"],
                bg=MAC["card"],
            ).pack(side="left")

            count_label = tk.Label(
                head_row,
                text=f"本组包含 {len(cards)} 张卡",
                font=ui_font(9, "bold"),
                fg=MAC["accent"],
                bg=MAC["accent_soft"],
                padx=6,
                pady=2,
            )
            count_label.pack(side="left", padx=10)

            btn_group_swipe = tk.Button(
                head_row,
                text="⚡ 登记本机全部卡片",
                font=ui_font(9, "bold"),
                bg=MAC["accent"],
                fg="#FFFFFF",
                activebackground=MAC["accent_pressed"],
                activeforeground="#FFFFFF",
                bd=0,
                padx=10,
                pady=3,
                cursor="hand2",
                command=lambda pid=pos_id, cs=cards: self.execute_batch_swipe_group(pid, cs),
                state="normal" if self.execution_enabled else "disabled",
            )
            btn_group_swipe.pack(side="right")

            # 卡片清单表
            card_table = tk.Frame(group_shell, bg=MAC["fill"], padx=1, pady=1)
            card_table.pack(fill="x")

            # 表头
            tbl_head = tk.Frame(card_table, bg=MAC["tree_head"], padx=6, pady=4)
            tbl_head.pack(fill="x")
            
            tk.Label(tbl_head, text="卡片信息", font=ui_font(9, "bold"), fg=MAC["text"], bg=MAC["tree_head"], width=24, anchor="w").pack(side="left")
            tk.Label(tbl_head, text="持卡人", font=ui_font(9, "bold"), fg=MAC["text"], bg=MAC["tree_head"], width=10, anchor="w").pack(side="left")
            tk.Label(tbl_head, text="账单日/组", font=ui_font(9, "bold"), fg=MAC["text"], bg=MAC["tree_head"], width=12, anchor="center").pack(side="left")
            tk.Label(tbl_head, text="登记状态", font=ui_font(9, "bold"), fg=MAC["text"], bg=MAC["tree_head"], width=14, anchor="center").pack(side="left")
            tk.Label(tbl_head, text="操作", font=ui_font(9, "bold"), fg=MAC["text"], bg=MAC["tree_head"], width=10, anchor="center").pack(side="right")

            # 表体行
            for c in cards:
                bill_id = int(c["bill_id"])
                row = tk.Frame(card_table, bg=MAC["card"], padx=6, pady=4)
                row.pack(fill="x", pady=1)

                card_str = f"{c.get('bank_name')} - {c.get('card_name')} ({str(c.get('card_no_last4') or '')[-4:]})"
                tk.Label(row, text=card_str, font=ui_font(9), fg=MAC["text"], bg=MAC["card"], width=24, anchor="w").pack(side="left")

                person_str = f"{c.get('person_name')}"
                tk.Label(row, text=person_str, font=ui_font(9), fg=MAC["text"], bg=MAC["card"], width=10, anchor="w").pack(side="left")

                info_str = f"{c.get('bill_day')}日 (第{c.get('bill_group')}组)"
                tk.Label(row, text=info_str, font=ui_font(9), fg=MAC["text_secondary"], bg=MAC["card"], width=12, anchor="center").pack(side="left")

                lbl_status = tk.Label(
                    row,
                    text="⏳ 待登记",
                    font=ui_font(9),
                    fg=MAC["text_secondary"],
                    bg=MAC["card"],
                    width=14,
                    anchor="center",
                )
                lbl_status.pack(side="left")

                btn_single_swipe = tk.Button(
                    row,
                    text="登记单笔",
                    font=ui_font(8),
                    bg=MAC["fill"],
                    fg=MAC["text"],
                    activebackground=MAC["accent_soft"],
                    bd=0,
                    padx=6,
                    pady=2,
                    cursor="hand2",
                    command=lambda pid=pos_id, bid=bill_id, card_dict=c: self.execute_single_swipe(pid, bid, card_dict),
                    state="normal" if self.execution_enabled else "disabled",
                )
                btn_single_swipe.pack(side="right")

                self._pipeline_row_widgets[(pos_id, bill_id)] = {
                    "status_label": lbl_status,
                    "button": btn_single_swipe,
                    "row": row,
                }

        # 无法分配风控卡片展示
        if unassigned:
            un_shell = tk.Frame(
                self.pipeline_inner_frame,
                bg="#FFF8F8",
                highlightbackground=MAC["danger"],
                highlightthickness=1,
                padx=12,
                pady=10,
            )
            un_shell.pack(fill="x", pady=6)

            tk.Label(
                un_shell,
                text=f"⚠ 无法合规分配的卡片 ({len(unassigned)} 张，已规避同名/同机冲突)",
                font=ui_font(10, "bold"),
                fg=MAC["danger"],
                bg="#FFF8F8",
            ).pack(anchor="w", pady=(0, 4))

            for c in unassigned:
                txt = f"• {c.get('bank_name')} - {c.get('card_name')} | 持卡人: {c.get('person_name')} (原因: 所有可用机具均存在同名或同行冲突)"
                tk.Label(un_shell, text=txt, font=ui_font(9), fg=MAC["text_secondary"], bg="#FFF8F8").pack(anchor="w")

    # ── 方案保存、载入与导出 ──
    def save_plan_to_file(self) -> None:
        if not self.current_plan or not self.current_plan.get("assigned_groups"):
            messagebox.showwarning("提示", "当前暂无可保存的方案，请先生成方案！")
            return

        file_path = filedialog.asksaveasfilename(
            title="保存流水线作业方案",
            defaultextension=".json",
            filetypes=[("JSON 方案文件", "*.json"), ("所有文件", "*.*")],
            initialfile=f"流水线方案_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json",
        )
        if not file_path:
            return

        serialized = serialize_plan(
            self.plan_name_var.get(),
            self.current_plan["assigned_groups"],
            self.current_plan.get("unassigned_cards"),
        )
        try:
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(serialized, f, ensure_ascii=False, indent=2)
            messagebox.showinfo("成功", f"方案已成功保存到：\n{file_path}")
        except Exception as e:
            messagebox.showerror("错误", f"保存方案失败：{e}")

    def load_plan_from_file(self) -> None:
        file_path = filedialog.askopenfilename(
            title="载入流水线作业方案",
            filetypes=[("JSON 方案文件", "*.json"), ("所有文件", "*.*")],
        )
        if not file_path:
            return

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            pos_map = {int(p["id"]): p for p in self.pos_machines}
            assigned_groups = []
            selected_ids = set()

            for g in data.get("pos_groups", []):
                pid = int(g["pos_id"])
                pos_obj = pos_map.get(pid, {
                    "id": pid,
                    "name": g.get("pos_name"),
                    "brand": g.get("pos_brand"),
                    "holder_name": g.get("holder_name"),
                    "settlement_bank": g.get("settlement_bank"),
                })
                cards_list = g.get("cards", [])
                for c in cards_list:
                    selected_ids.add(int(c["bill_id"]))

                assigned_groups.append({
                    "pos": pos_obj,
                    "cards": cards_list,
                    "card_count": len(cards_list),
                })

            self.selected_bill_ids = selected_ids
            self._render_card_tree()

            self.current_plan = {
                "assigned_groups": assigned_groups,
                "unassigned_cards": data.get("unassigned_cards", []),
                "total_cards": len(selected_ids),
                "covered_cards": len(selected_ids),
                "pos_count": len(assigned_groups),
            }
            self.plan_name_var.set(data.get("plan_name") or Path(file_path).stem)
            self._render_pipeline_ui(self.current_plan)
            messagebox.showinfo("成功", f"方案已载入：{data.get('plan_name')}")
        except Exception as e:
            messagebox.showerror("错误", f"载入方案失败：{e}")

    def copy_plan_text(self) -> None:
        if not self.current_plan or not self.current_plan.get("assigned_groups"):
            messagebox.showwarning("提示", "当前暂无方案可复制！")
            return

        lines = [
            f"📋 【POS 高效流水线作业方案】",
            f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"主力 POS 数量: {len(self.current_plan['assigned_groups'])} 台 | 总卡数: {self.current_plan['total_cards']} 张",
            "=" * 60,
        ]

        for idx, g in enumerate(self.current_plan["assigned_groups"], start=1):
            pos = g["pos"]
            lines.append(f"\n【第 {idx} 站 主力 POS】 ID {pos['id']} · {pos['name']} ({pos.get('brand')} / {pos.get('holder_name')})")
            lines.append(f"  待连刷卡片 ({len(g['cards'])} 张):")
            for c in g["cards"]:
                lines.append(f"    - {c.get('bank_name')} | {c.get('card_name')} ({str(c.get('card_no_last4') or '')[-4:]}) | 持卡人: {c.get('person_name')}")

        text = "\n".join(lines)
        self.clipboard_clear()
        self.clipboard_append(text)
        messagebox.showinfo("已复制", "方案文本已成功复制到剪贴板！")

    # ── 消费登记执行逻辑 ──
    def _require_execution_enabled(self) -> bool:
        if self.execution_enabled:
            return True
        messagebox.showwarning(
            "现场登记已停用",
            "流水线工具当前只用于规划、保存和导出方案。\n\n"
            "确需现场登记时，请设置环境变量 POS_ENABLE_PIPELINE=1 "
            "或配置 pipeline_execute_enabled=true 后重启程序。",
            parent=self,
        )
        return False

    def execute_single_swipe(self, pos_id: int, bill_id: int, card_dict: dict[str, Any]) -> None:
        if self.busy:
            return
        if not self._require_execution_enabled():
            return

        card_name = f"{card_dict.get('bank_name')}-{card_dict.get('card_name')}({card_dict.get('person_name')})"
        status = str(card_dict.get("status") or "ready").strip().lower()
        status_label = str(card_dict.get("status_label") or status)
        if status != "ready":
            if not messagebox.askyesno(
                "非可刷状态确认",
                f"该卡当前状态为「{status_label}」，不是可刷状态。\n\n"
                f"卡片: {card_name}\n\n确认仍要在 POS ID {pos_id} 上登记？",
                parent=self,
            ):
                return
        elif not messagebox.askyesno(
            "确认登记消费",
            f"确定在 POS ID {pos_id} 上登记消费？\n\n卡片: {card_name}",
            parent=self,
        ):
            return

        widgets = self._pipeline_row_widgets.get((pos_id, bill_id))
        if widgets:
            widgets["status_label"].configure(text="⏳ 正在登记...", fg=MAC["warning"])
            widgets["button"].configure(state="disabled")

        request_id = new_request_id()

        def _worker() -> None:
            try:
                self.api.request(
                    "POST",
                    "/api/swipes",
                    {"bill_id": bill_id, "pos_id": pos_id, "request_id": request_id},
                )
                self.after(0, self._on_single_swipe_done, pos_id, bill_id, True, "✅ 登记成功")
            except Exception as e:
                self.after(0, self._on_single_swipe_done, pos_id, bill_id, False, f"❌ 失败: {e}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_single_swipe_done(self, pos_id: int, bill_id: int, success: bool, msg: str) -> None:
        widgets = self._pipeline_row_widgets.get((pos_id, bill_id))
        if widgets:
            if success:
                widgets["status_label"].configure(text="✅ 已登记", fg=MAC["success"])
                widgets["button"].configure(state="disabled")
                widgets["row"].configure(bg=MAC["success_soft"])
            else:
                widgets["status_label"].configure(text=msg, fg=MAC["danger"])
                if self.execution_enabled:
                    widgets["button"].configure(state="normal")

    def execute_batch_swipe_group(self, pos_id: int, cards: list[dict[str, Any]]) -> None:
        if self.busy:
            return
        if not self._require_execution_enabled():
            return

        ready_cards, skipped = ready_executable_cards(cards)
        if not ready_cards:
            messagebox.showwarning(
                "没有可登记卡片",
                f"本组 {len(cards)} 张卡片中没有状态为可刷的卡片，已全部跳过。",
                parent=self,
            )
            return

        msg = (
            f"确定在 【POS ID {pos_id}】 上连续登记本组 {len(ready_cards)} 张可刷卡片？\n\n"
            "系统将自动逐笔调用接口并反馈进度。"
        )
        if skipped:
            msg += f"\n\n已自动排除 {skipped} 张非可刷状态卡片。"
        if not messagebox.askyesno("确认流水线连刷登记", msg, parent=self):
            return

        self._start_batch_thread([(pos_id, int(c["bill_id"])) for c in ready_cards])

    def execute_batch_swipe_all(self) -> None:
        if self.busy:
            return
        if not self._require_execution_enabled():
            return
        if not self.current_plan or not self.current_plan.get("assigned_groups"):
            messagebox.showwarning("提示", "当前暂无流水线方案！", parent=self)
            return

        all_tasks = []
        skipped = 0
        for g in self.current_plan["assigned_groups"]:
            pos_id = int(g["pos"]["id"])
            ready_cards, group_skipped = ready_executable_cards(g["cards"])
            skipped += group_skipped
            for c in ready_cards:
                all_tasks.append((pos_id, int(c["bill_id"])))

        if not all_tasks:
            messagebox.showwarning(
                "没有可登记卡片",
                "当前方案中没有状态为可刷的卡片，已全部跳过。",
                parent=self,
            )
            return

        msg = f"【统一登记全方案】\n\n共 {len(all_tasks)} 笔可刷交易，将按主力 POS 分组顺序逐笔登记。\n\n是否确认开始？"
        if skipped:
            msg += f"\n\n已自动排除 {skipped} 张非可刷状态卡片。"
        if not messagebox.askyesno("确认统一登记全方案", msg, parent=self):
            return

        self._start_batch_thread(all_tasks)

    def _start_batch_thread(self, task_list: list[tuple[int, int]]) -> None:
        if not self._require_execution_enabled():
            return
        self.busy = True
        self.btn_batch_all.configure(state="disabled")

        def _worker() -> None:
            total = len(task_list)
            success_count = 0
            fail_count = 0

            for idx, (pos_id, bill_id) in enumerate(task_list, start=1):
                self.after(0, lambda i=idx, t=total: self.progress_label.configure(text=f"正在登记 ({i}/{t})..."))
                widgets = self._pipeline_row_widgets.get((pos_id, bill_id))
                if widgets:
                    self.after(0, lambda w=widgets: w["status_label"].configure(text="⏳ 登记中...", fg=MAC["warning"]))

                try:
                    self.api.request(
                        "POST",
                        "/api/swipes",
                        {"bill_id": bill_id, "pos_id": pos_id, "request_id": new_request_id()},
                    )
                    success_count += 1
                    self.after(0, self._on_single_swipe_done, pos_id, bill_id, True, "✅ 已登记")
                except Exception as e:
                    fail_count += 1
                    self.after(0, self._on_single_swipe_done, pos_id, bill_id, False, f"❌ 失败: {e}")

                # 间隔 400ms 防止并发抖动
                time.sleep(0.4)

            self.after(0, self._on_batch_complete, total, success_count, fail_count)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_batch_complete(self, total: int, success: int, fail: int) -> None:
        self.busy = False
        self.btn_batch_all.configure(state="normal" if self.execution_enabled else "disabled")
        self.progress_label.configure(text=f"全部登记完成：成功 {success} 笔，失败 {fail} 笔")
        messagebox.showinfo("流水线登记完成", f"已完成 {total} 笔流水线登记：\n\n• 成功: {success} 笔\n• 失败: {fail} 笔")


def main() -> None:
    app = PipelinePlannerApp()
    app.mainloop()


if __name__ == "__main__":
    main()
