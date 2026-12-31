#!/usr/bin/env python3
"""POS 单卡消费 Form：选 POS → 卡号/卡名简易检索 → 确认单笔记消费（POST /api/swipes）。"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
import traceback
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any

from api import ApiClient, ApiTimeoutError, new_request_id
from db_helper import (
    execute_auto_reset_expired_bank_funds,
    execute_auto_reset_expired_person_bank_funds,
    execute_delete_bills,
    execute_reset_bank_fund_by_repayment,
    execute_reset_person_bank_fund_by_repayment,
    execute_update_bank_fund_status,
    execute_update_person_bank_fund_status,
    fetch_all_bank_fund_status,
    fetch_all_person_bank_fund_status,
    fetch_repaid_bills_repayment_types,
    record_repayment_type,
)
from rebind_dialog import EditCardNameDialog, RebindCardDialog
from repayment_dialog import RepaymentConfirmDialog
from swipe_query_dialog import SwipeQueryDialog
from config import (
    APP_DISPLAY_NAME,
    DEFAULT_CONFIG,
    config_path,
    load_config,
    save_config,
)
from logger import (
    SESSION_LOG_PATH,
    logger,
    open_path_in_explorer,
    read_app_version,
    read_release_summary,
    setup_logging,
)
from search import (
    aggregate_today_swipes,
    card_group_ok,
    card_idle_ok,
    card_search_score,
    digits_only,
    filter_and_sort_cards,
    format_idle,
    format_today_swipes_text,
    get_today_swipes,
    normalize_query,
    safe_pos_id_match,
)
from ui_theme import IDLE_MODES, MAC, STATUS_LABELS, UI_FAMILY, UI_FAMILY_FALLBACK, ui_font




def safe_id_match(pos: dict[str, Any], target_id: Any) -> bool:
    pid = pos.get("id")
    if pid is None or target_id is None:
        return False
    try:
        return int(pid) == int(target_id)
    except (TypeError, ValueError):
        return str(pid).strip() == str(target_id).strip()


class SingleSwipeApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.config_data = load_config()
        self.app_version = read_app_version()
        self.release_summary = read_release_summary()
        self.api = ApiClient(
            str(self.config_data.get("api_base_url") or DEFAULT_CONFIG["api_base_url"]),
            float(self.config_data.get("request_timeout_sec") or 30),
            str(self.config_data.get("api_token") or ""),
        )
        base_title = str(self.config_data.get("window_title") or DEFAULT_CONFIG["window_title"])
        self.title(f"{base_title}  v{self.app_version}")
        self.geometry(str(self.config_data.get("window_geometry") or DEFAULT_CONFIG["window_geometry"]))
        self.minsize(820, 560)

        self.pos_machines: list[dict[str, Any]] = []
        self.cards: list[dict[str, Any]] = []
        self.bank_funds: dict[str, dict[str, Any]] = {}
        self.person_bank_funds: dict[str, dict[str, Any]] = {}
        self._fund_status_available = True
        self.bill_repayment_types: dict[int, str] = {}
        last_pos = self.config_data.get("last_pos_id")
        self.selected_pos_id: int | None = int(last_pos) if last_pos is not None else None
        self.selected_bill_id: int | None = None
        self._pos_tile_buttons: dict[int, Any] = {}
        self._tree_iids: dict[str, int] = {}  # card leaf iid -> bill_id
        self._auto_job: str | None = None
        self._connected = False
        self.busy = False
        self._search_job: str | None = None
        self._show_all: bool = False  # 「全部卡片」快捷标签激活时为 True
        self.selected_banks: set[str] = set()  # 银行多选面板选中的银行全称
        self._bank_picker: Any = None
        self._compact_mode: bool = False
        self._last_submit: tuple[int, int] | None = None
        self._last_submit_at: float = 0.0
        # 结果未知时保留 request_id，同一卡+POS 重试复用，便于服务端幂等去重。
        self._pending_request_ids: dict[tuple[int, int], str] = {}

        last_idle = str(self.config_data.get("last_idle_mode") or "off")
        if last_idle not in {k for k, _ in IDLE_MODES}:
            last_idle = "off"
        self.idle_mode = tk.StringVar(value=last_idle)
        last_group = str(self.config_data.get("last_bill_group") or "all")
        if last_group not in ("all", "1", "2", "3"):
            last_group = "all"
        self.bill_group_filter = tk.StringVar(value=last_group)
        last_card_group_by = str(self.config_data.get("last_card_group_by") or "bill_group")
        if last_card_group_by not in ("bill_group", "bank", "person", "none"):
            last_card_group_by = "bill_group"
        self.card_group_by = tk.StringVar(value=last_card_group_by)
        self.search_var = tk.StringVar()
        self.status_var = tk.StringVar(value="未连接")
        self.today_stats_var = tk.StringVar(value="当天刷卡: 0台机 · 0笔")
        self.pos_meta_var = tk.StringVar(value="点下方磁贴选择当前 POS")
        self.result_title_var = tk.StringVar(value="卡片列表")
        self.detail_var = tk.StringVar(value="① 选机器 → ② 找卡 → ③ 确认记消费")
        self.summary_var = tk.StringVar(value="")
        self.auto_refresh_var = tk.IntVar(value=int(self.config_data.get("auto_refresh_sec") or 0))
        self._today_swipes_cache: dict[str, Any] = {}
        self._today_dialog: Any = None

        logger.info(
            "启动 UI v%s title=%s api=%s last_pos=%s",
            self.app_version,
            self.title(),
            self.api.base_url,
            self.selected_pos_id,
        )
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(80, self.refresh_all)
        self._schedule_auto_refresh()

    def _clean_bank_name_core(self, bank: str) -> str:
        """提取银行核心名称，便于在 '中国民生银行' 与 '民生银行' 间建立匹配。"""
        b = str(bank or "").strip()
        for prefix in ("中国",):
            if b.startswith(prefix) and len(b) > len(prefix) + 2:
                return b[len(prefix):]
        return b

    def _get_person_bank_fund_info(self, person_name: str, bank_name: str) -> dict[str, Any] | None:
        """根据 (持卡人, 银行) 查找资金状态记录。"""
        p_clean = str(person_name or "").strip()
        b_clean = str(bank_name or "").strip()
        if not p_clean or not b_clean:
            return None
        exact_key = f"{p_clean}@@{b_clean}"
        if exact_key in self.person_bank_funds:
            return self.person_bank_funds[exact_key]

        b_core = self._clean_bank_name_core(b_clean)
        for k, v in self.person_bank_funds.items():
            vp = str(v.get("person_name") or "").strip()
            vb = str(v.get("bank_name") or "").strip()
            if vp == p_clean:
                vb_core = self._clean_bank_name_core(vb)
                if b_clean == vb or b_core == vb_core or b_core in vb or vb_core in b_clean:
                    return v
        return None

    def _get_person_bank_fund_status(self, person_name: str, bank_name: str) -> str:
        """返回指定 (持卡人, 银行) 的资金状态；数据库不可用时返回 'unknown'。"""
        if not self.__dict__.get("_fund_status_available", True):
            return "unknown"
        info = self._get_person_bank_fund_info(person_name, bank_name)
        return str(info.get("fund_status") or "has_money") if info else "has_money"

    def _get_bank_fund_info(self, bank_name: str) -> dict[str, Any] | None:
        b_clean = str(bank_name or "").strip()
        if not b_clean:
            return None
        if b_clean in self.bank_funds:
            return self.bank_funds[b_clean]
        for k, v in self.bank_funds.items():
            if k in b_clean or b_clean in k:
                return v
        return None

    def _get_bank_fund_status(self, bank_name: str) -> str:
        info = self._get_bank_fund_info(bank_name)
        return str(info.get("fund_status") or "has_money") if info else "has_money"

    # ── UI ──────────────────────────────────────────────
    def _card_shell(self, parent: tk.Misc, **pack_kw: Any) -> tk.Frame:
        """macOS 白卡片：浅描边 + 圆角感（tk 用边框模拟）。"""
        shell = tk.Frame(
            parent,
            bg=MAC["card"],
            highlightbackground=MAC["border"],
            highlightthickness=1,
            bd=0,
        )
        shell.pack(**pack_kw)
        return shell

    def _step_title(self, parent: tk.Misc, step: str, title: str, meta_var: tk.StringVar | None = None) -> tk.Frame:
        row = tk.Frame(parent, bg=MAC["card"])
        row.pack(fill="x")
        badge = tk.Label(
            row,
            text=step,
            font=ui_font(10, "bold"),
            fg="#FFFFFF",
            bg=MAC["accent"],
            width=2,
            padx=2,
            pady=1,
        )
        badge.pack(side="left")
        if not hasattr(self, "_step_badges"):
            self._step_badges: dict[str, tk.Label] = {}
        self._step_badges[str(step)] = badge
        tk.Label(
            row,
            text=title,
            font=ui_font(12, "bold"),
            fg=MAC["text"],
            bg=MAC["card"],
        ).pack(side="left", padx=(8, 0))
        if meta_var is not None:
            tk.Label(
                row,
                textvariable=meta_var,
                font=ui_font(9),
                fg=MAC["text_secondary"],
                bg=MAC["card"],
            ).pack(side="left", padx=(10, 0))
        return row

    def _panel_group_label(self, parent: tk.Misc, text: str) -> tk.Frame:
        """右侧操作栏分组标题：左右细线夹一行小字。"""
        row = tk.Frame(parent, bg=MAC["card"])
        row.pack(fill="x", pady=(6, 2))
        tk.Frame(row, bg=MAC["border_soft"], height=1).pack(side="left", fill="x", expand=True, pady=5)
        tk.Label(row, text=text, font=ui_font(8), fg=MAC["text_tertiary"], bg=MAC["card"]).pack(
            side="left", padx=6
        )
        tk.Frame(row, bg=MAC["border_soft"], height=1).pack(side="left", fill="x", expand=True, pady=5)
        return row

    def _render_segment(
        self,
        parent: tk.Misc,
        items: list[tuple[str, str]],
        current: str,
        on_pick,
        store_attr: str,
    ) -> None:
        """macOS 分段控件：胶囊按钮组。"""
        # 彻底清空 parent 下所有控件（包括旧 bar 容器，防止空 Frame 残留挤压导致空白）
        for child in parent.winfo_children():
            try:
                child.destroy()
            except tk.TclError:
                pass
        bar = tk.Frame(parent, bg=MAC["fill"], padx=2, pady=2)
        bar.pack(side="left")
        widgets: list[tk.Widget] = [bar]
        for key, label in items:
            selected = key == current
            chip = tk.Label(
                bar,
                text=label,
                font=ui_font(9, "bold" if selected else "normal"),
                fg="#FFFFFF" if selected else MAC["text"],
                bg=MAC["accent"] if selected else MAC["fill"],
                padx=10,
                pady=4,
                cursor="hand2",
            )
            chip.pack(side="left", padx=1)
            chip.bind("<Button-1>", lambda _e, k=key: on_pick(k))
            widgets.append(chip)
        setattr(self, store_attr, widgets)

    def _build_ui(self) -> None:
        self.configure(bg=MAC["bg"])
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
            style.configure(".", background=MAC["bg"], font=ui_font(10), foreground=MAC["text"])
            style.configure("TFrame", background=MAC["bg"])
            style.configure("TLabel", background=MAC["bg"], foreground=MAC["text"])
            style.configure("TEntry", fieldbackground="#FFFFFF", foreground=MAC["text"], padding=6)
            style.configure("Search.TEntry", fieldbackground="#FFFFFF", foreground=MAC["text"], padding=8, borderwidth=0, relief="flat")
            style.map("Search.TEntry", bordercolor=[("focus", "#FFFFFF")], lightcolor=[("focus", "#FFFFFF")])
            # 紧凑模式用更薄的输入框，把高度让给结果列表。
            style.configure("Compact.TEntry", fieldbackground="#FFFFFF", foreground=MAC["text"], padding=3, borderwidth=0, relief="flat")
            style.configure(
                "Horizontal.TScrollbar",
                troughcolor=MAC["bg"],
                background=MAC["border"],
                arrowcolor=MAC["text_tertiary"],
                borderwidth=0,
                relief="flat",
                gripcount=0,
                arrowsize=10,
            )
            style.configure(
                "Vertical.TScrollbar",
                troughcolor=MAC["card"],
                background=MAC["border"],
                arrowcolor=MAC["text_tertiary"],
                borderwidth=0,
                relief="flat",
                gripcount=0,
                arrowsize=10,
            )
            style.configure(
                "Treeview",
                rowheight=30,
                font=ui_font(10),
                fieldbackground=MAC["card"],
                background=MAC["card"],
                foreground=MAC["text"],
                borderwidth=0,
            )
            style.configure(
                "Treeview.Heading",
                font=ui_font(9, "bold"),
                background=MAC["tree_head"],
                foreground=MAC["text_secondary"],
                relief="flat",
                borderwidth=0,
            )
            style.map(
                "Treeview",
                background=[("selected", MAC["selected_row"])],
                foreground=[("selected", MAC["text"])],
            )
            style.map("Treeview.Heading", background=[("active", MAC["fill"])])
            style.configure(
                "Primary.TButton",
                padding=(16, 11),
                font=ui_font(11, "bold"),
                background=MAC["accent"],
                foreground="#FFFFFF",
                borderwidth=0,
                focuscolor=MAC["accent"],
            )
            style.map(
                "Primary.TButton",
                background=[
                    ("active", MAC["accent_pressed"]),
                    ("disabled", "#A8CFFF"),
                    ("pressed", MAC["accent_pressed"]),
                ],
                foreground=[("disabled", "#F0F7FF")],
            )
            style.configure(
                "Secondary.TButton",
                padding=(12, 9),
                font=ui_font(10),
                background=MAC["fill"],
                foreground=MAC["text"],
                borderwidth=0,
            )
            style.map("Secondary.TButton", background=[("active", MAC["fill_hover"]), ("disabled", MAC["fill"])])
            style.configure(
                "Ghost.TButton",
                padding=(10, 6),
                font=ui_font(9),
                background=MAC["bg"],
                foreground=MAC["accent"],
                borderwidth=0,
            )
            style.map("Ghost.TButton", background=[("active", MAC["accent_soft"])], foreground=[("active", MAC["accent"])])
            style.configure(
                "Danger.TButton",
                padding=(10, 6),
                font=ui_font(9),
                background=MAC["card"],
                foreground=MAC["danger"],
                borderwidth=0,
            )
            style.map(
                "Danger.TButton",
                background=[("active", "#FFF0EE"), ("disabled", MAC["card"])],
                foreground=[("active", MAC["danger"]), ("disabled", "#F3B4B0")],
            )
            style.configure("Title.TLabel", font=ui_font(15, "bold"), background=MAC["bg"], foreground=MAC["text"])
            style.configure("Muted.TLabel", foreground=MAC["text_secondary"], background=MAC["bg"], font=ui_font(9))
            style.configure("Detail.TLabel", foreground=MAC["text"], background=MAC["card"], font=ui_font(10))
            style.configure("Status.TLabel", foreground=MAC["success"], background=MAC["bg"], font=ui_font(9))
            style.configure("TCombobox", padding=4, fieldbackground="#FFFFFF")
        except tk.TclError:
            pass

        # ── 顶栏 ──
        header = tk.Frame(self, bg=MAC["bg"])
        header.pack(fill="x", padx=14, pady=(10, 4))
        left_h = tk.Frame(header, bg=MAC["bg"])
        left_h.pack(side="left", fill="x", expand=True)
        tk.Label(
            left_h,
            text=f"单卡消费",
            font=ui_font(17, "bold"),
            fg=MAC["text"],
            bg=MAC["bg"],
        ).pack(side="left")
        tk.Label(
            left_h,
            text=f"v{self.app_version}",
            font=ui_font(10),
            fg=MAC["text_tertiary"],
            bg=MAC["bg"],
        ).pack(side="left", padx=(8, 0), pady=(4, 0))
        # 状态胶囊
        self.status_pill = tk.Label(
            left_h,
            textvariable=self.status_var,
            font=ui_font(9),
            fg=MAC["success"],
            bg=MAC["success_soft"],
            padx=10,
            pady=3,
        )
        self.status_pill.pack(side="left", padx=(14, 0), pady=(2, 0))
        # 当天刷卡统计胶囊
        self.today_pill = tk.Label(
            left_h,
            textvariable=self.today_stats_var,
            font=ui_font(9, "bold"),
            fg="#0B7285",
            bg="#E3FAFC",
            padx=10,
            pady=3,
            cursor="hand2",
        )
        self.today_pill.pack(side="left", padx=(8, 0), pady=(2, 0))
        self.today_pill.bind("<Button-1>", lambda _e: self.show_today_swipes_dialog())

        ttk.Button(header, text="日志", style="Ghost.TButton", command=self._open_log_clicked).pack(side="right")
        ttk.Button(header, text="当天刷卡  F6", style="Ghost.TButton", command=self.show_today_swipes_dialog).pack(
            side="right", padx=(0, 4)
        )
        ttk.Button(header, text="刷新  F5", style="Ghost.TButton", command=self.refresh_all).pack(
            side="right", padx=(0, 4)
        )

        # API 次要行（弱化，不抢主路径）
        api_row = tk.Frame(self, bg=MAC["bg"])
        api_row.pack(fill="x", padx=14, pady=(0, 4))
        tk.Label(api_row, text="API", font=ui_font(8), fg=MAC["text_tertiary"], bg=MAC["bg"]).pack(side="left")
        self.api_entry = ttk.Entry(api_row, width=30, style="Compact.TEntry")
        self.api_entry.insert(0, self.api.base_url)
        self.api_entry.pack(side="left", padx=(6, 6), ipady=1)
        ttk.Button(api_row, text="保存", style="Ghost.TButton", command=self._save_prefs_clicked).pack(side="left", pady=0)
        self.auto_combo = ttk.Combobox(api_row, width=6, state="readonly", values=["关", "30秒", "60秒", "120秒"])
        sec = int(self.auto_refresh_var.get() or 0)
        self.auto_combo.set({0: "关", 30: "30秒", 60: "60秒", 120: "120秒"}.get(sec, "关"))
        self.auto_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_auto_refresh_changed(self.auto_combo.get()))
        self.auto_combo.pack_forget()

        # ── ① 选机器 ──
        pos_card = self._card_shell(self, fill="x", padx=14, pady=(0, 8))
        pos_inner = tk.Frame(pos_card, bg=MAC["card"])
        pos_inner.pack(fill="x", padx=12, pady=(8, 8))
        self.pos_inner = pos_inner
        self._pos_step_row = self._step_title(pos_inner, "1", "选机器", self.pos_meta_var)
        # 小窗口下用下拉框替代品牌胶囊，避免隐藏品牌切换入口。
        self.brand_combo = ttk.Combobox(self._pos_step_row, state="readonly", width=10)
        self.brand_combo.bind("<<ComboboxSelected>>", self._on_brand_combo)
        self.brand_combo.pack_forget()
        # 小窗口下用单行下拉替代整块磁贴看板，给结果列表留出更多高度。
        self.pos_combo = ttk.Combobox(self._pos_step_row, state="readonly", width=30)
        self.pos_combo.bind("<<ComboboxSelected>>", self._on_pos_combo)
        self.pos_combo.pack_forget()
        self._pos_combo_items: list[tuple[int, str]] = []

        self.brand_filter = tk.StringVar(value="")
        self.brand_chip_row = tk.Frame(pos_inner, bg=MAC["card"])
        self.brand_chip_row.pack(fill="x", pady=(5, 3))
        self._brand_chip_widgets: list[tk.Widget] = []

        self.pos_board_container = tk.Frame(pos_inner, bg=MAC["card"], height=72)
        self.pos_board_container.pack(fill="x")
        self.pos_board_container.pack_propagate(False)

        # 单行横向滚动：机器再多也不会把「找卡/列表」挤出屏幕。
        self.pos_canvas = tk.Canvas(
            self.pos_board_container, bg=MAC["card"], highlightthickness=0, height=56
        )
        self.pos_canvas.pack(side="top", fill="both", expand=True)
        self.pos_scroll = ttk.Scrollbar(
            self.pos_board_container, orient="horizontal", command=self.pos_canvas.xview, style="Horizontal.TScrollbar"
        )
        self.pos_scroll.pack_forget()
        self.pos_canvas.configure(xscrollcommand=self._on_pos_xscroll)

        self.pos_board = tk.Frame(self.pos_canvas, bg=MAC["card"])
        self._pos_board_window = self.pos_canvas.create_window((0, 0), window=self.pos_board, anchor="nw")
        self.pos_board.bind("<Configure>", self._on_pos_board_configure)
        self.pos_canvas.bind("<Configure>", self._on_pos_canvas_configure)
        self.pos_canvas.bind("<Shift-MouseWheel>", self._on_pos_mousewheel)
        self._pos_tile_buttons: dict[int, Any] = {}

        # ── ② 找卡：大搜索 + 智能快捷 Chip 标签 ──
        tools = self._card_shell(self, fill="x", padx=14, pady=(0, 8))
        tools_inner = tk.Frame(tools, bg=MAC["card"])
        tools_inner.pack(fill="x", padx=12, pady=(8, 8))
        self.tools_inner = tools_inner
        self._tools_step_row = self._step_title(tools_inner, "2", "找卡")

        # 主搜索行（独占一行，视觉中心；单层描边，聚焦时外框变蓝）
        search_row = tk.Frame(tools_inner, bg=MAC["card"])
        search_row.pack(fill="x", pady=(6, 4))
        self.search_row = search_row
        search_wrap = tk.Frame(
            search_row,
            bg="#FFFFFF",
            highlightbackground=MAC["border"],
            highlightthickness=1,
        )
        search_wrap.pack(side="left", fill="x", expand=True)
        tk.Label(
            search_wrap,
            text="⌕",
            font=ui_font(13),
            fg=MAC["text_tertiary"],
            bg="#FFFFFF",
            padx=8,
        ).pack(side="left")
        self.search_entry = ttk.Entry(search_wrap, textvariable=self.search_var, style="Search.TEntry")
        self.search_entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 8))
        self.search_entry.bind("<FocusIn>", lambda _e: search_wrap.configure(highlightbackground=MAC["accent"]))
        self.search_entry.bind("<FocusOut>", lambda _e: search_wrap.configure(highlightbackground=MAC["border"]))
        ttk.Button(search_row, text="清空", style="Ghost.TButton", command=self._clear_search).pack(
            side="left", padx=(8, 0)
        )

        self.search_var.trace_add("write", lambda *_: (self._schedule_search(), self._render_quick_tags()))

        # 当前筛选摘要 + 高级筛选开关（筛选默认折叠，降低视觉噪音）
        filter_bar = tk.Frame(tools_inner, bg=MAC["card"])
        filter_bar.pack(fill="x", pady=(2, 0))
        self.filter_summary_var = tk.StringVar(value="")
        self.filter_summary_lbl = tk.Label(
            filter_bar,
            textvariable=self.filter_summary_var,
            font=ui_font(9),
            fg=MAC["text_secondary"],
            bg=MAC["card"],
            anchor="w",
        )
        self.filter_summary_lbl.pack(side="left")
        # 排列方式常驻摘要行，折叠/展开都不额外占一行；side=right 按逆序 pack
        self.advanced_toggle_btn = ttk.Button(
            filter_bar, text="高级筛选 ⌄", style="Ghost.TButton", command=self._toggle_advanced_filters
        )
        self.advanced_toggle_btn.pack(side="right")
        self.group_by_combo = ttk.Combobox(
            filter_bar, state="readonly", width=9, values=["按账单组", "按银行", "按持卡人", "平铺"]
        )
        _gmap = {"bill_group": "按账单组", "bank": "按银行", "person": "按持卡人", "none": "平铺"}
        self.group_by_combo.set(_gmap.get(self.card_group_by.get(), "按账单组"))
        self.group_by_combo.bind("<<ComboboxSelected>>", self._on_group_by_changed)
        self.group_by_combo.pack(side="right", padx=(0, 8))
        tk.Label(
            filter_bar, text="排列", font=ui_font(9), fg=MAC["text_tertiary"], bg=MAC["card"]
        ).pack(side="right", padx=(0, 4))

        # 高级筛选面板（默认折叠，展开后按需显示）
        self.advanced_frame = tk.Frame(tools_inner, bg=MAC["card"])
        self._advanced_open = False

        # ── 核心属性筛选：两行排布，窄窗口不横向裁切 ──
        attr_row = tk.Frame(self.advanced_frame, bg=MAC["card"])
        attr_row.pack(fill="x", pady=(4, 4))

        # [属性 1] 账单组
        tk.Label(
            attr_row, text="账单组", font=ui_font(9, "bold"), fg=MAC["text_secondary"], bg=MAC["card"]
        ).pack(side="left", padx=(0, 6))
        self.group_seg_host = tk.Frame(attr_row, bg=MAC["card"])
        self.group_seg_host.pack(side="left")
        self._group_seg_widgets: list[tk.Widget] = []
        self._refresh_group_segment()

        # 分隔符
        tk.Label(
            attr_row, text="│", font=ui_font(9), fg=MAC["border_soft"], bg=MAC["card"]
        ).pack(side="left", padx=12)

        # [属性 2] 消费周期（空闲天数）
        tk.Label(
            attr_row, text="消费周期", font=ui_font(9, "bold"), fg=MAC["text_secondary"], bg=MAC["card"]
        ).pack(side="left", padx=(0, 6))
        self.idle_seg_host = tk.Frame(attr_row, bg=MAC["card"])
        self.idle_seg_host.pack(side="left")
        self._idle_seg_widgets: list[tk.Widget] = []
        self._refresh_idle_segment()

        attr_row2 = tk.Frame(self.advanced_frame, bg=MAC["card"])
        attr_row2.pack(fill="x", pady=(2, 6))

        # [属性 3] 显示范围（全部卡片 vs 智能推荐）
        tk.Label(
            attr_row2, text="显示范围", font=ui_font(9, "bold"), fg=MAC["text_secondary"], bg=MAC["card"]
        ).pack(side="left", padx=(0, 6))
        self.scope_seg_host = tk.Frame(attr_row2, bg=MAC["card"])
        self.scope_seg_host.pack(side="left")
        self._scope_seg_widgets: list[tk.Widget] = []
        self._refresh_scope_segment()

        # 右侧：重置所有筛选按钮
        ttk.Button(
            attr_row2, text="↺ 重置所有筛选", style="Ghost.TButton", command=self._reset_all_filters
        ).pack(side="right")

        # ── 发卡银行快捷导航 ──
        bank_row = tk.Frame(self.advanced_frame, bg=MAC["card"])
        bank_row.pack(fill="x", pady=(2, 2))

        tk.Label(
            bank_row, text="发卡银行", font=ui_font(9, "bold"), fg=MAC["text_secondary"], bg=MAC["card"]
        ).pack(side="left", anchor="n", pady=6, padx=(0, 8))

        self.bank_chip_host = tk.Frame(bank_row, bg=MAC["card"])
        self.bank_chip_host.pack(side="left", fill="x", expand=True)
        self.bank_chip_host.bind("<Configure>", self._on_bank_chip_host_configure)
        self._bank_chip_widgets: list[tk.Widget] = []
        self._last_bank_chip_width = 0

        self._render_bank_chips()
        self._update_filter_summary()

        # ── ③ 列表 + 预览确认 ──
        main = tk.Frame(self, bg=MAC["bg"])
        main.pack(fill="both", expand=True, padx=14, pady=(0, 10))
        self.main_frame = main

        list_card = self._card_shell(main, side="left", fill="both", expand=True)
        list_head = tk.Frame(list_card, bg=MAC["card"])
        list_head.pack(fill="x", padx=12, pady=(8, 4))
        step3 = tk.Label(
            list_head,
            text="3",
            font=ui_font(10, "bold"),
            fg="#FFFFFF",
            bg=MAC["accent"],
            width=2,
            padx=2,
            pady=1,
        )
        step3.pack(side="left")
        if not hasattr(self, "_step_badges"):
            self._step_badges: dict[str, tk.Label] = {}
        self._step_badges["3"] = step3
        self.list_title_lbl = tk.Label(
            list_head,
            textvariable=self.result_title_var,
            font=ui_font(13, "bold"),
            fg=MAC["text"],
            bg=MAC["card"],
        )
        self.list_title_lbl.pack(side="left", padx=(8, 0))
        # 列表工具栏：统计与清除选择贴近操作对象
        self.list_summary_lbl = tk.Label(
            list_head,
            textvariable=self.summary_var,
            font=ui_font(9),
            fg=MAC["text_secondary"],
            bg=MAC["card"],
        )
        self.list_summary_lbl.pack(side="right", padx=(12, 0))
        ttk.Button(list_head, text="清除选择", style="Ghost.TButton", command=self._clear_selection).pack(
            side="right", padx=(4, 0)
        )

        tree_wrap = tk.Frame(list_card, bg=MAC["card"])
        tree_wrap.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        columns = ("bank", "card", "card_no", "last4", "person", "repay_date", "idle", "status")
        self.tree = ttk.Treeview(tree_wrap, columns=columns, show="tree headings", selectmode="browse", height=6)
        self.list_frame = list_card
        self._all_columns = columns
        headings = {
            "bank": "发卡银行",
            "card": "卡名",
            "card_no": "卡号",
            "last4": "尾号",
            "person": "持卡人",
            "repay_date": "还款日",
            "idle": "空闲",
            "status": "状态",
        }
        widths = {
            "bank": 118,
            "card": 150,
            "card_no": 168,
            "last4": 52,
            "person": 72,
            "repay_date": 96,
            "idle": 56,
            "status": 108,
        }
        self._column_widths = widths
        self.tree.heading("#0", text="", anchor="w")
        self.tree.column("#0", width=40, minwidth=34, stretch=False)
        for col in columns:
            align = "center" if col in ("card_no", "last4", "person", "repay_date", "idle", "status") else "w"
            self.tree.heading(col, text=headings[col], anchor=align)
            should_stretch = False
            self.tree.column(
                col,
                width=widths[col],
                minwidth=max(40, widths[col] - 30),
                anchor=align,
                stretch=should_stretch,
            )
        self._apply_responsive_columns(1180)
        # 细滚动条（macOS 列表有滚动才直观）
        yscroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        # 先 pack 滚动条，避免表格 expand 吃掉它的宽度导致滚动条不可见。
        yscroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<MouseWheel>", lambda e: self.tree.yview_scroll(int(-1 * (e.delta / 120)), "units"))
        self.tree.bind("<Configure>", self._on_tree_configure)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<Double-1>", self._on_tree_double)
        self.tree.bind("<Button-3>", self._on_tree_right_click)
        self.tree.bind("<Button-2>", self._on_tree_right_click)
        # 行文字保持中性深灰，状态色只由「状态」列的圆点表达，避免整片绿刺眼
        self.tree.tag_configure("repaid", foreground=MAC["text"])
        self.tree.tag_configure("swiped", foreground=MAC["text_secondary"])
        self.tree.tag_configure("ready", foreground=MAC["text"])
        self.tree.tag_configure("under_2k", background="#FFF9E6", foreground=MAC["text"])
        self.tree.tag_configure("no_money", background="#FFEBEA", foreground=MAC["text"])
        self.tree.tag_configure("repaid_minimum", background="#FFF4E5", foreground=MAC["text"])
        self.tree.tag_configure("group", foreground=MAC["text_secondary"], font=ui_font(9, "bold"))
        # 空结果引导：表格无行时显示，替代一整块空白
        self.empty_hint = tk.Label(
            list_card,
            text="输入尾号 / 卡名开始找卡\n或点「高级筛选」查看「该机未消费」的推荐卡片",
            font=ui_font(10),
            fg=MAC["text_tertiary"],
            bg=MAC["card"],
            justify="center",
        )
        self.empty_hint.place(relx=0.5, rely=0.28, anchor="center")
        self.empty_hint.place_forget()

        # 右侧预览（宽度随窗口自适应，270~210px）
        action = tk.Frame(
            main,
            bg=MAC["card"],
            highlightbackground=MAC["border"],
            highlightthickness=1,
            width=270,
        )
        action.pack(side="right", fill="y", padx=(12, 0), before=list_card)
        action.pack_propagate(False)
        self.action_panel = action
        act_inner = tk.Frame(action, bg=MAC["card"])
        act_inner.pack(fill="both", expand=True, padx=14, pady=10)
        act_inner.grid_columnconfigure(0, weight=1)
        act_inner.grid_rowconfigure(4, weight=1)
        self.act_inner = act_inner

        preview_head = tk.Frame(act_inner, bg=MAC["card"])
        self.preview_head = preview_head
        preview_head.grid(row=0, column=0, sticky="ew")
        tk.Label(
            preview_head,
            text="确认",
            font=ui_font(12, "bold"),
            fg=MAC["text"],
            bg=MAC["card"],
        ).pack(side="left")
        tk.Label(
            preview_head,
            text="当前卡片",
            font=ui_font(9),
            fg=MAC["text_tertiary"],
            bg=MAC["card"],
        ).pack(side="left", padx=(8, 0), pady=(2, 0))

        # 预览卡片区：高度随文字自适应，标题与副标题不被裁切
        self.preview_shell = tk.Frame(
            act_inner,
            bg=MAC["accent_soft"],
            highlightbackground=MAC["border_soft"],
            highlightthickness=1,
        )
        self.preview_shell.grid(row=1, column=0, sticky="ew", pady=(8, 6))

        preview_pad = tk.Frame(self.preview_shell, bg=MAC["accent_soft"])
        preview_pad.pack(fill="both", expand=True, padx=12, pady=8)
        self.preview_title = tk.Label(
            preview_pad,
            text="尚未选卡",
            font=ui_font(11, "bold"),
            fg=MAC["text"],
            bg=MAC["accent_soft"],
            anchor="w",
            justify="left",
            wraplength=230,
        )
        self.preview_title.pack(fill="x")
        self.preview_sub = tk.Label(
            preview_pad,
            text="选机器后搜卡，点选结果即预览",
            font=ui_font(9),
            fg=MAC["text_secondary"],
            bg=MAC["accent_soft"],
            anchor="w",
            justify="left",
            wraplength=230,
        )
        self.preview_sub.pack(fill="x", pady=(4, 0))

        # 预览 → 详情 → 主按钮紧邻成组，剩余高度自然留在下方，避免上下割裂
        panel_actions = tk.Frame(act_inner, bg=MAC["card"])
        panel_actions.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        self.panel_actions = panel_actions

        detail_container = tk.Frame(act_inner, bg=MAC["card"])
        detail_container.grid(row=2, column=0, sticky="ew", pady=(0, 2))
        self.detail_container = detail_container

        self.detail_label = tk.Label(
            detail_container,
            textvariable=self.detail_var,
            font=ui_font(9),
            fg=MAC["text_secondary"],
            bg=MAC["card"],
            anchor="nw",
            justify="left",
            wraplength=230,
        )
        self.detail_label.pack(anchor="nw", fill="both", expand=True)
        detail_container.bind("<Configure>", self._on_detail_resize)

        # 紧凑模式下详情被隐藏，用一块短摘要保留关键信息（不占列表高度）。
        self.compact_summary_var = tk.StringVar(value="未选卡\n输入尾号 / 卡名后选择")
        self.compact_summary = tk.Label(
            act_inner,
            textvariable=self.compact_summary_var,
            font=ui_font(9),
            fg=MAC["text_secondary"],
            bg=MAC["card"],
            anchor="nw",
            justify="left",
            wraplength=180,
        )
        self.compact_summary.grid(row=2, column=0, sticky="new", pady=(0, 6))
        self.compact_summary.grid_remove()

        self.submit_btn = ttk.Button(
            panel_actions, text="确认记消费  ⏎", style="Primary.TButton", command=self.submit_swipe, state="disabled"
        )
        self.submit_btn.pack(fill="x", pady=(6, 2))

        style.configure(
            "Tool.TButton",
            padding=(6, 4),
            font=ui_font(9),
            background=MAC["fill"],
            foreground=MAC["text"],
            borderwidth=0,
        )
        style.map("Tool.TButton", background=[("active", MAC["fill_hover"]), ("disabled", MAC["fill"])])
        self._group_common = self._panel_group_label(panel_actions, "常用操作")
        self._group_common.pack(fill="x", pady=(8, 2))

        # P1 常用操作常驻，2x2 紧凑排布；批量与危险操作降级到「更多」或独立危险区
        self.secondary_box = tk.Frame(panel_actions, bg=MAC["card"])
        self.secondary_box.pack(fill="x")
        self.secondary_box.grid_columnconfigure(0, weight=1, uniform="tool_btn")
        self.secondary_box.grid_columnconfigure(1, weight=1, uniform="tool_btn")
        self.repay_btn = ttk.Button(
            self.secondary_box, text="账单还款", style="Tool.TButton", command=self.submit_repayment, state="disabled"
        )
        self.repay_btn.grid(row=0, column=0, sticky="ew", padx=(0, 3), pady=(0, 3))
        self.rename_btn = ttk.Button(
            self.secondary_box, text="修改卡名", style="Tool.TButton", command=self._open_edit_card_name_dialog, state="disabled"
        )
        self.rename_btn.grid(row=0, column=1, sticky="ew", pady=(0, 3))
        self.fund_status_btn = ttk.Button(
            self.secondary_box, text="资金状态", style="Tool.TButton", command=self._open_fund_status_popup, state="disabled"
        )
        self.fund_status_btn.grid(row=1, column=0, sticky="ew", padx=(0, 3))
        self.rebind_btn = ttk.Button(
            self.secondary_box, text="换绑卡片", style="Tool.TButton", command=self._open_current_rebind_dialog, state="disabled"
        )
        self.rebind_btn.grid(row=1, column=1, sticky="ew")
        self.bank_fund_btn = self.fund_status_btn

        # 产品定位为单笔消费：不设批量入口，更多操作只承载次级工具
        self.more_btn = ttk.Button(
            panel_actions, text="更多操作 ▾", style="Ghost.TButton", command=self._show_more_menu
        )
        self.more_btn.pack(fill="x", pady=(6, 0))

        # 危险操作独立分区：红字白底 + 至少 12px 间距，不铺大面积红色背景
        self._group_danger = self._panel_group_label(panel_actions, "危险操作")
        self._group_danger.pack(fill="x", pady=(14, 2))
        self.delete_btn = ttk.Button(
            panel_actions, text="删除账单", style="Danger.TButton", command=self.submit_delete_bills, state="disabled"
        )
        self.delete_btn.pack(fill="x")
        self.panel_hint = tk.Label(
            panel_actions,
            text="↑↓ 选择 · ⏎ 提交\n双击直接确认 · Esc 清除",
            font=ui_font(8),
            fg=MAC["text_tertiary"],
            bg=MAC["card"],
            justify="left",
        )

        # ── 底部状态栏：快捷键提示始终可见，不占右侧操作区高度 ──
        status_bar = tk.Frame(self, bg=MAC["bg"], height=22)
        status_bar.pack(fill="x", padx=14, pady=(0, 4))
        status_bar.pack_propagate(False)
        tk.Label(
            status_bar,
            text="↑↓ 选择 · ⏎ 提交 · 双击确认 · Esc 清除",
            font=ui_font(8),
            fg=MAC["text_tertiary"],
            bg=MAC["bg"],
        ).pack(side="left")
        tk.Label(
            status_bar,
            text="F5 刷新 · F6 当天刷卡 · F2 改卡名",
            font=ui_font(8),
            fg=MAC["text_tertiary"],
            bg=MAC["bg"],
        ).pack(side="right")

        self.bind("<F2>", lambda _e: self._open_edit_card_name_dialog())
        self.bind("<F5>", lambda _e: self.refresh_all())
        self.bind("<F6>", lambda _e: self.show_today_swipes_dialog())
        self.bind("<Control-t>", lambda _e: self.show_today_swipes_dialog())
        self.bind("<Control-T>", lambda _e: self.show_today_swipes_dialog())
        self.bind("<Return>", self._on_enter)
        self.bind("<Escape>", self._on_escape)
        self.bind("<Configure>", self._on_window_configure)
        self._update_filter_summary()
        self._update_step_states()
        self.search_entry.focus_set()

    def _apply_responsive_columns(self, width: int) -> None:
        """按窗口宽度隐藏低优先级列，避免 820x560 下表格被裁切。"""
        tree = getattr(self, "tree", None)
        if tree is None or not hasattr(self, "_all_columns"):
            return
        all_cols = list(self._all_columns)
        if width >= 1150:
            visible = all_cols
        elif width >= 1010:
            visible = [c for c in all_cols if c != "card_no"]
        elif width >= 950:
            visible = [c for c in all_cols if c not in ("card_no", "idle")]
        elif width >= 870:
            visible = [c for c in all_cols if c not in ("card_no", "idle", "repay_date")]
        else:
            visible = [c for c in all_cols if c not in ("card_no", "idle", "repay_date", "person")]
        try:
            tree.configure(displaycolumns=visible)
        except tk.TclError:
            pass
        self._layout_column_widths(visible, tree.winfo_width() if tree.winfo_ismapped() else 0)

    def _layout_column_widths(self, visible: list[str], tree_width: int) -> None:
        """按信息权重分配列宽：大窗口不右侧留白，也不把每列平均拉散。"""
        tree = getattr(self, "tree", None)
        base = getattr(self, "_column_widths", None)
        if tree is None or not base or tree_width <= 1:
            return
        total = sum(base.get(c, 0) for c in visible)
        if total <= 0:
            return
        extra = tree_width - 40 - total  # 40 = 左侧树列（分组缩进）
        weights = {
            "card": 0.32,
            "bank": 0.22,
            "card_no": 0.16,
            "status": 0.12,
            "repay_date": 0.08,
            "person": 0.05,
            "idle": 0.03,
            "last4": 0.02,
        }
        caps = {
            "card": 300,
            "bank": 220,
            "card_no": 240,
            "status": 160,
            "repay_date": 140,
            "person": 110,
            "idle": 80,
            "last4": 70,
        }
        shares = [0] * len(visible)
        if extra > 0:
            for idx, col in enumerate(visible):
                room = max(0, caps.get(col, 120) - base.get(col, 60))
                shares[idx] = min(room, int(extra * weights.get(col, 0)))
        else:
            # 空间不足时按可读性顺序回收，避免卡号等关键列被裁掉半个数字。
            floors = {
                "card": 122,
                "bank": 110,
                "repay_date": 90,
                "person": 66,
                "idle": 50,
                "status": 100,
                "last4": 48,
                "card_no": 150,
            }
            deficit = -extra
            for col in ("card", "bank", "person", "idle", "repay_date", "last4", "status", "card_no"):
                if deficit <= 0:
                    break
                if col not in visible:
                    continue
                room = base.get(col, 0) - floors.get(col, 40)
                take = min(deficit, max(0, room))
                shares[visible.index(col)] = -take
                deficit -= take
        try:
            for idx, col in enumerate(visible):
                tree.column(col, width=max(40, base.get(col, 60) + shares[idx]), stretch=False)
        except tk.TclError:
            pass

    def _on_tree_configure(self, event: tk.Event) -> None:
        width = int(event.width)
        if width == getattr(self, "_last_tree_width", -1):
            return
        self._last_tree_width = width
        tree = self.tree
        try:
            visible = [c for c in self._all_columns if c in tree.cget("displaycolumns")]
        except tk.TclError:
            return
        self._layout_column_widths(visible, width)

    def _on_window_configure(self, event: tk.Event) -> None:
        """窗口尺寸变化时：调整右侧栏宽度，并切换小窗紧凑模式。"""
        if event.widget is not self:
            return
        width, height = int(event.width), int(event.height)
        if (width, height) == getattr(self, "_last_layout_size", None):
            return
        self._last_layout_size = (width, height)
        if not hasattr(self, "detail_label") or not hasattr(self, "preview_head"):
            return
        self._apply_responsive_columns(width)
        target = 270 if width >= 1100 else 250 if width >= 950 else 230 if width >= 860 else 210
        try:
            if int(self.action_panel.cget("width")) != target:
                self.action_panel.configure(width=target)
                self.detail_label.configure(wraplength=max(170, target - 36))
                self.preview_title.configure(wraplength=max(150, target - 36))
                self.preview_sub.configure(wraplength=max(150, target - 36))
        except tk.TclError:
            pass
        compact = height < 700
        if compact != getattr(self, "_compact_mode", None):
            self._compact_mode = compact
            self._apply_compact_mode(compact)

    def _on_quick_bank_tag(self, bank_full: str) -> None:
        """切换单个银行筛选，再次点击取消。"""
        cur = set(self.selected_banks)
        if bank_full in cur:
            cur.discard(bank_full)
        else:
            cur = {bank_full}
        self.selected_banks = cur
        self._render_quick_tags()
        self._render_results()
        self._update_detail()
        self._update_submit_state()

    def _refresh_scope_segment(self) -> None:
        """刷新显示范围分段控件：智能推荐 vs 全部卡片。"""
        if not hasattr(self, "scope_seg_host"):
            return

        def pick(key: str) -> None:
            self._show_all = (key == "all")
            self._refresh_scope_segment()
            self._render_results(auto_select_first=False)
            self._update_detail()

        current_key = "all" if getattr(self, "_show_all", False) else "recommended"
        self._render_segment(
            self.scope_seg_host,
            [("recommended", "智能推荐"), ("all", "全部卡片")],
            current_key,
            pick,
            "_scope_seg_widgets",
        )
        self._update_filter_summary()

    def _reset_all_filters(self) -> None:
        """重置所有筛选：清空搜索框、账单组、消费周期，展示全部卡片。"""
        self.search_var.set("")
        self.selected_banks = set()
        self.bill_group_filter.set("all")
        self.idle_mode.set("off")
        self._show_all = True
        self._refresh_group_segment()
        self._refresh_idle_segment()
        self._refresh_scope_segment()
        self._render_bank_chips()
        self._render_results(auto_select_first=True)
        self._update_detail()

    def _render_quick_tags(self) -> None:
        """全量刷新所有筛选行：保持向后兼容。"""
        self._refresh_group_segment()
        self._refresh_idle_segment()
        self._refresh_scope_segment()
        self._render_bank_chips()

    def _toggle_advanced_filters(self) -> None:
        """展开/折叠高级筛选面板。"""
        if not hasattr(self, "advanced_frame"):
            return
        self._advanced_open = not getattr(self, "_advanced_open", False)
        if self._advanced_open:
            self.advanced_frame.pack(fill="x", pady=(4, 0))
            self.advanced_toggle_btn.configure(text="高级筛选 ⌃")
        else:
            self.advanced_frame.pack_forget()
            self.advanced_toggle_btn.configure(text="高级筛选 ⌄")

    def _show_more_menu(self) -> None:
        """次级操作菜单：低频账单工具收纳于此。"""
        menu = tk.Menu(self, tearoff=0)
        for label, btn, cmd in (
            ("账单还款", self.repay_btn, self.submit_repayment),
            ("换绑卡片", self.rebind_btn, self._open_current_rebind_dialog),
            ("修改卡名", self.rename_btn, self._open_edit_card_name_dialog),
            ("资金状态", self.fund_status_btn, self._open_fund_status_popup),
        ):
            menu.add_command(label=label, font=ui_font(10), state=str(btn.cget("state")), command=cmd)
        menu.add_separator()
        menu.add_command(
            label="⌨ 快捷键说明",
            font=ui_font(10),
            command=self._show_shortcuts,
        )
        menu.add_command(
            label="🗑️ 删除账单（高危）",
            font=ui_font(10),
            state=str(self.delete_btn.cget("state")),
            command=self.submit_delete_bills,
        )
        x = self.more_btn.winfo_rootx()
        y = self.more_btn.winfo_rooty() + self.more_btn.winfo_height()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _show_shortcuts(self) -> None:
        messagebox.showinfo(
            "快捷键",
            "F5  刷新\n"
            "F6 / Ctrl+T  当天刷卡\n"
            "F2  修改卡名\n"
            "↑ / ↓  选择卡片\n"
            "Enter  提交当前卡片\n"
            "Esc  清除检索 / 选择\n"
            "双击  直接确认提交",
            parent=self,
        )

    def _apply_compact_mode(self, compact: bool) -> None:
        """小窗口模式：收起 POS 磁贴与预览详情，保证结果列表有足够高度。"""
        try:
            badges = getattr(self, "_step_badges", {})
            if compact:
                for w in (self.preview_head, self.preview_shell, self.detail_container):
                    w.grid_remove()
                self.compact_summary.grid()
                for w in (
                    self.panel_hint,
                    self._group_common,
                    self.secondary_box,
                    self._group_danger,
                    self.delete_btn,
                ):
                    w.pack_forget()
                # 步骤 2 被收起后，单独保留 1/3 编号会造成跳号，索性只留标题。
                for b in badges.values():
                    b.pack_forget()
                if hasattr(self, "_tools_step_row"):
                    self._tools_step_row.pack_forget()
                if hasattr(self, "brand_chip_row"):
                    self.brand_chip_row.pack_forget()
                if hasattr(self, "pos_board_container"):
                    self.pos_board_container.pack_forget()
                if hasattr(self, "pos_combo"):
                    self._sync_pos_combo()
                if hasattr(self, "pos_inner"):
                    self.pos_inner.pack_configure(pady=(5, 5))
                if hasattr(self, "tools_inner"):
                    self.tools_inner.pack_configure(pady=(5, 5))
                if hasattr(self, "search_row"):
                    self.search_row.pack_configure(pady=(4, 2))
                if hasattr(self, "search_entry"):
                    self.search_entry.pack_configure(ipady=2)
                    self.search_entry.configure(style="Compact.TEntry")
                if hasattr(self, "main_frame"):
                    self.main_frame.pack_configure(pady=(0, 6))
                self.act_inner.pack_configure(padx=10, pady=4)
                self.submit_btn.pack_configure(pady=(4, 2))
                self.more_btn.pack_configure(pady=(3, 2))
            else:
                for b in badges.values():
                    if not b.winfo_manager():
                        siblings = b.master.winfo_children()
                        if len(siblings) > 1:
                            b.pack(side="left", before=siblings[1])
                        else:
                            b.pack(side="left")
                if hasattr(self, "_tools_step_row") and not self._tools_step_row.winfo_manager():
                    self._tools_step_row.pack(fill="x", before=self.search_row)
                if hasattr(self, "pos_combo"):
                    self.pos_combo.pack_forget()
                if hasattr(self, "pos_board_container") and not self.pos_board_container.winfo_manager():
                    self.pos_board_container.pack(fill="x", after=self._pos_step_row)
                if hasattr(self, "pos_inner"):
                    self.pos_inner.pack_configure(pady=(8, 8))
                if hasattr(self, "tools_inner"):
                    self.tools_inner.pack_configure(pady=(8, 8))
                if hasattr(self, "search_row"):
                    self.search_row.pack_configure(pady=(6, 4))
                if hasattr(self, "search_entry"):
                    self.search_entry.pack_configure(ipady=4)
                    self.search_entry.configure(style="Search.TEntry")
                if hasattr(self, "main_frame"):
                    self.main_frame.pack_configure(pady=(0, 10))
                self._render_brand_chips([b for b, _ in self._group_pos_by_brand()])
                for w in (
                    self.submit_btn,
                    self._group_common,
                    self.secondary_box,
                    self.more_btn,
                    self._group_danger,
                    self.delete_btn,
                ):
                    w.pack_forget()
                self.submit_btn.pack(fill="x", pady=(6, 2))
                self._group_common.pack(fill="x", pady=(8, 2))
                self.secondary_box.pack(fill="x")
                self.more_btn.pack(fill="x", pady=(6, 0))
                self._group_danger.pack(fill="x", pady=(14, 2))
                self.delete_btn.pack(fill="x")
                self.act_inner.pack_configure(padx=14, pady=10)
                self.preview_head.grid()
                self.preview_shell.grid()
                self.detail_container.grid()
                self.compact_summary.grid_remove()
        except tk.TclError:
            pass

    def _update_filter_summary(self) -> None:
        """刷新筛选摘要文案，折叠状态下也能看到当前生效条件。"""
        if not hasattr(self, "filter_summary_var"):
            return
        # 流程引导：未选机器时优先提示，避免误以为搜索已生效
        if getattr(self, "selected_pos_id", None) is None:
            self.filter_summary_var.set("请先选择一台 POS 机器")
            if hasattr(self, "filter_summary_lbl"):
                self.filter_summary_lbl.configure(fg=MAC["warning"])
            return
        if hasattr(self, "filter_summary_lbl"):
            self.filter_summary_lbl.configure(fg=MAC["text_secondary"])
        parts: list[str] = []
        query = (self.search_var.get() or "").strip()
        if query:
            parts.append(f"关键词「{query[:16]}」")
        if self.selected_banks:
            parts.append(f"银行 {len(self.selected_banks)} 家")
        group = str(self.bill_group_filter.get() or "all")
        if group != "all":
            parts.append(f"账单组 G{group}" if group.isdigit() else f"账单组 {group}")
        threshold = self._idle_days_threshold()
        if threshold is not None:
            parts.append(f"未消费≥{threshold}天")
        if getattr(self, "_show_all", False):
            parts.append("全部卡片")
        self.filter_summary_var.set(" · ".join(parts) if parts else "输入尾号 / 卡名开始检索")

    def _update_step_states(self) -> None:
        """轻量步骤态：已完成=绿、当前=蓝、未开始=灰。"""
        badges = getattr(self, "_step_badges", None)
        if not badges:
            return
        has_pos = getattr(self, "selected_pos_id", None) is not None
        has_card = getattr(self, "selected_bill_id", None) is not None
        states = {
            "1": "done" if has_pos else "current",
            "2": "done" if has_card else ("current" if has_pos else "pending"),
            "3": "current" if has_card else "pending",
        }
        colors = {"done": MAC["success"], "current": MAC["accent"], "pending": "#C7C7CC"}
        for step, state in states.items():
            badge = badges.get(step)
            if badge is None:
                continue
            try:
                badge.configure(bg=colors[state])
            except tk.TclError:
                pass

    def _on_bank_chip_host_configure(self, _event: tk.Event) -> None:
        """银行筛选已收敛为单行入口，容器宽度变化无需重排。"""
        return

    def _render_bank_chips(self) -> None:
        """渲染发卡银行快捷导航 Chip（首项为全部银行，后接各大银行简称+最后消费日）。"""
        if getattr(self, "_rendering_bank_chips", False):
            return
        self._rendering_bank_chips = True
        try:
            self._render_bank_chips_inner()
        finally:
            self._rendering_bank_chips = False

    @staticmethod
    def _bank_short_name(full: str) -> str:
        """银行全称转简称，供银行选择面板与筛选摘要共用。"""
        prefixes = (
            ("中国银行", "中行"),
            ("中国工商银行", "工行"),
            ("工商银行", "工行"),
            ("中国农业银行", "农行"),
            ("农业银行", "农行"),
            ("中国建设银行", "建行"),
            ("建设银行", "建行"),
            ("交通银行", "交行"),
            ("招商银行", "招行"),
            ("中信银行", "中信行"),
            ("中国光大银行", "光大行"),
            ("光大银行", "光大行"),
            ("中国民生银行", "民生行"),
            ("民生银行", "民生行"),
            ("中国平安银行", "平安行"),
            ("平安银行", "平安行"),
            ("上海浦东发展银行", "浦发行"),
            ("浦发银行", "浦发行"),
            ("中国邮政储蓄银行", "邮储行"),
            ("邮政储蓄银行", "邮储行"),
            ("兴业银行", "兴业行"),
            ("华夏银行", "华夏行"),
            ("汇丰银行", "汇丰行"),
            ("河北银行", "河北行"),
        )
        for prefix, short in prefixes:
            if full.startswith(prefix):
                return short
        return (
            full.replace("中国", "")
            .replace("股份有限公司", "")
            .replace("有限责任公司", "")
            .replace("银行", "行")
        )

    def _bank_catalog(self) -> list[dict[str, Any]]:
        """汇总卡表里的银行简称、卡片数与最后消费日，按卡片数降序。"""
        bank_info: dict[str, dict[str, Any]] = {}
        for c in getattr(self, "cards", []):
            b_full = str(c.get("bank_name") or "").strip()
            if not b_full:
                continue
            short = self._bank_short_name(b_full)
            info = bank_info.setdefault(
                short, {"short": short, "count": 0, "last_swipe": None, "full_names": set()}
            )
            info["count"] += 1
            info["full_names"].add(b_full)
            last = str(c.get("pos_last_swipe_at") or "").strip()
            if last and (info["last_swipe"] is None or last > info["last_swipe"]):
                info["last_swipe"] = last
        out: list[dict[str, Any]] = []
        for info in bank_info.values():
            last = info["last_swipe"] or ""
            if len(last) >= 10 and last[4] == "-" and last[7] == "-":
                date_str = last[5:10]
            else:
                date_str = last[:10] if last else "从未"
            out.append(
                {
                    "short": info["short"],
                    "count": info["count"],
                    "date": date_str,
                    "full_names": sorted(info["full_names"], key=len),
                }
            )
        return sorted(out, key=lambda x: -x["count"])

    def _render_bank_chips_inner(self) -> None:
        """发卡银行入口收敛为单行：点开 Toplevel 多选面板，不占高级筛选多行。"""
        if not hasattr(self, "bank_chip_host"):
            return
        for w in list(self.bank_chip_host.winfo_children()):
            w.destroy()
        self._bank_chip_widgets: list[tk.Widget] = []
        banks = self._bank_catalog()
        selected = getattr(self, "selected_banks", set())
        if not selected:
            text = f"发卡银行 · 全部银行（{len(banks)} 家）  ▾"
        else:
            names = [b["short"] for b in banks if b["full_names"][0] in selected]
            text = f"发卡银行 · 已选 {len(selected)} 家：{'、'.join(names[:3])}{'…' if len(names) > 3 else ''}  ▾"
        btn = tk.Label(
            self.bank_chip_host,
            text=text,
            font=ui_font(9),
            fg=MAC["accent"] if selected else MAC["text"],
            bg=MAC["accent_soft"] if selected else MAC["fill"],
            highlightbackground=MAC["accent"] if selected else MAC["border_soft"],
            highlightthickness=1,
            padx=10,
            pady=4,
            anchor="w",
            cursor="hand2",
        )
        btn.pack(side="left")
        btn.bind("<Button-1>", lambda _e: self._open_bank_picker())
        self._bank_chip_widgets.append(btn)

    def _open_bank_picker(self) -> None:
        """发卡银行多选面板：可连续点选多家，即时刷新结果，不占主界面高度。"""
        picker = getattr(self, "_bank_picker", None)
        if picker is not None and picker.winfo_exists():
            picker.lift()
            return
        top = tk.Toplevel(self)
        top.title("选择发卡银行")
        top.configure(bg=MAC["card"])
        top.transient(self)
        top.resizable(False, False)
        self._bank_picker = top
        top.bind("<Destroy>", lambda _e: setattr(self, "_bank_picker", None))

        holder = tk.Frame(top, bg=MAC["card"])
        holder.pack(fill="both", expand=True, padx=12, pady=12)
        head = tk.Frame(holder, bg=MAC["card"])
        head.pack(fill="x", pady=(0, 8))
        tk.Label(
            head, text="发卡银行（可多选）", font=ui_font(11, "bold"), fg=MAC["text"], bg=MAC["card"]
        ).pack(side="left")

        def apply_banks(new_selection: set[str]) -> None:
            self.selected_banks = new_selection
            self._render_bank_chips()
            self._update_filter_summary()
            self._render_results()
            self._update_detail()
            self._update_submit_state()

        ttk.Button(
            head, text="完成", style="Ghost.TButton", command=top.destroy
        ).pack(side="right")
        ttk.Button(
            head,
            text="全部银行",
            style="Ghost.TButton",
            command=lambda: (apply_banks(set()), top.destroy()),
        ).pack(side="right", padx=(0, 6))

        banks = self._bank_catalog()
        cols = 3
        body = tk.Frame(holder, bg=MAC["card"])
        body.pack(fill="both", expand=True)
        for idx, b in enumerate(banks):
            names = set(b["full_names"])
            chosen = bool(self.selected_banks & names)
            bg = MAC["accent_soft"] if chosen else MAC["card"]
            cell = tk.Frame(
                body,
                bg=bg,
                highlightbackground=MAC["accent"] if chosen else MAC["border"],
                highlightthickness=1,
                padx=8,
                pady=5,
                cursor="hand2",
            )
            cell.grid(row=1 + idx // cols, column=idx % cols, padx=4, pady=4, sticky="ew")
            body.grid_columnconfigure(idx % cols, weight=1, uniform="bank_cell")
            row1 = tk.Frame(cell, bg=bg)
            row1.pack(fill="x")
            tk.Label(
                row1,
                text=("✓ " if chosen else "") + b["short"],
                font=ui_font(9, "bold"),
                fg=MAC["accent"] if chosen else MAC["text"],
                bg=bg,
            ).pack(side="left")
            tk.Label(row1, text=f"{b['count']}张", font=ui_font(8), fg=MAC["text_tertiary"], bg=bg).pack(side="right")
            tk.Label(
                cell, text=f"最后消费 {b['date']}", font=ui_font(8), fg=MAC["text_secondary"], bg=bg, anchor="w"
            ).pack(fill="x")

            def toggle(_e: Any = None, group: set[str] = names) -> None:
                cur = set(self.selected_banks)
                if cur & group:
                    cur -= group
                else:
                    cur |= group
                top.destroy()
                apply_banks(cur)
                self._open_bank_picker()

            for w in (cell, *cell.winfo_children()):
                w.bind("<Button-1>", toggle)

        top.update_idletasks()
        x = min(max(self.winfo_rootx() + 40, 0), self.winfo_screenwidth() - top.winfo_reqwidth() - 20)
        y = min(max(self.winfo_rooty() + 80, 0), self.winfo_screenheight() - top.winfo_reqheight() - 20)
        top.geometry(f"+{x}+{y}")

    def _on_bank_chip_right_click(self, event: tk.Event, bank_full: str, bank_short: str) -> None:
        """右键点击发卡银行 Chip：快速过滤查看该银行卡片。"""
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(
            label=f"🔍 仅看【{bank_short}】卡片",
            font=ui_font(10),
            command=lambda: self._on_quick_bank_tag(bank_full),
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def update_person_bank_fund(
        self,
        person_name: str,
        bank_name: str,
        target_status: str,
    ) -> None:
        """更新指定 (持卡人, 发卡银行) 的资金状态：'has_money' | 'under_2k' | 'no_money'。"""
        clean_p = str(person_name or "").strip()
        clean_b = str(bank_name or "").strip()
        if not clean_p or not clean_b:
            return

        from datetime import date
        today_str = date.today().strftime("%Y-%m-%d")

        next_reset: str | None = None
        if target_status in ("under_2k", "no_money"):
            dates = []
            for c in self.cards:
                cp = str(c.get("person_name") or "").strip()
                cb = str(c.get("bank_name") or "").strip()
                if cp == clean_p and (clean_b in cb or cb in clean_b):
                    d = str(c.get("repayment_date") or "").strip()
                    if d:
                        dates.append(d)
            if dates:
                upcoming = sorted([d for d in dates if d >= today_str])
                next_reset = upcoming[0] if upcoming else sorted(dates)[0]

        try:
            ok, msg = execute_update_person_bank_fund_status(
                clean_p, clean_b, target_status, next_reset, self.config_data
            )
        except Exception as exc:
            ok, msg = False, str(exc)
            logger.warning("更新资金状态失败: %s", exc)
        if ok:
            self._fund_status_available = True
            try:
                self.person_bank_funds = fetch_all_person_bank_fund_status(self.config_data)
            except Exception as exc:
                self._fund_status_available = False
                logger.warning("资金状态已更新，但刷新缓存失败: %s", exc)
            self._render_results(auto_select_first=False)
            self._update_detail()
            self._update_submit_state()
            status_desc = {
                "has_money": "🟢 有钱",
                "under_2k": "🟡 低于2K",
                "no_money": "🔴 没钱",
            }.get(target_status, target_status)
            tip = f"已将【{clean_p} · {clean_b}】标记为【{status_desc}】"
            if next_reset and target_status in ("under_2k", "no_money"):
                tip += f"（还款日 {next_reset} 过后将自动重置为有钱）"
            self.status_var.set(tip)
            logger.info(tip)
        else:
            messagebox.showerror("更新失败", msg, parent=self)

    def _open_fund_status_popup(self, event: tk.Event | None = None) -> None:
        """点击右侧面板资金按钮，弹出有钱/低于2K/没钱选择菜单。"""
        card = self._selected_card()
        if not card:
            return
        clean_p = str(card.get("person_name") or "").strip()
        clean_b = str(card.get("bank_name") or "").strip()
        if not clean_p or not clean_b:
            return

        menu = tk.Menu(self, tearoff=0)
        curr = self._get_person_bank_fund_status(clean_p, clean_b)

        menu.add_command(
            label=f"{'✔ ' if curr == 'has_money' else '    '}🟢 有钱 (额度充足/可刷)",
            font=ui_font(10, "bold" if curr == "has_money" else "normal"),
            command=lambda: self.update_person_bank_fund(clean_p, clean_b, "has_money"),
        )
        menu.add_command(
            label=f"{'✔ ' if curr == 'under_2k' else '    '}🟡 低于2K (额度紧张)",
            font=ui_font(10, "bold" if curr == "under_2k" else "normal"),
            command=lambda: self.update_person_bank_fund(clean_p, clean_b, "under_2k"),
        )
        menu.add_command(
            label=f"{'✔ ' if curr == 'no_money' else '    '}🔴 没钱 (无可用额度)",
            font=ui_font(10, "bold" if curr == "no_money" else "normal"),
            command=lambda: self.update_person_bank_fund(clean_p, clean_b, "no_money"),
        )

        try:
            if event and hasattr(event, "x_root"):
                x, y = event.x_root, event.y_root
            elif hasattr(self, "fund_status_btn"):
                x = self.fund_status_btn.winfo_rootx()
                y = self.fund_status_btn.winfo_rooty() + self.fund_status_btn.winfo_height()
            else:
                x, y = self.winfo_pointerxy()
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def toggle_bank_fund_status(self, bank_full: str, target_status: str | None = None) -> None:
        """向后兼容的银行资金切换方法。"""
        card = self._selected_card()
        clean_p = str(card.get("person_name") or "").strip() if card else ""
        if clean_p:
            self.update_person_bank_fund(clean_p, bank_full, target_status or "has_money")

    def _toggle_current_card_bank_fund(self) -> None:
        self._open_fund_status_popup()

    def _refresh_idle_segment(self) -> None:
        def pick(key: str) -> None:
            if self.idle_mode.get() == key:
                return
            self.idle_mode.set(key)
            self._refresh_idle_segment()
            self._on_idle_mode_changed()

        self._render_segment(
            self.idle_seg_host,
            [("off", "全部周期"), ("30", "≥1个月未刷"), ("60", "≥2个月未刷")],
            self.idle_mode.get(),
            pick,
            "_idle_seg_widgets",
        )
        self._update_filter_summary()

    def _refresh_group_segment(self) -> None:
        def pick(key: str) -> None:
            if self.bill_group_filter.get() == key:
                return
            self.bill_group_filter.set(key)
            self._refresh_group_segment()
            self._on_group_filter_changed()

        self._render_segment(
            self.group_seg_host,
            [("all", "全部"), ("1", "G1"), ("2", "G2"), ("3", "G3")],
            self.bill_group_filter.get(),
            pick,
            "_group_seg_widgets",
        )
        self._update_filter_summary()

    # ── prefs ───────────────────────────────────────────
    def _persist_prefs(self) -> None:
        self.config_data["api_base_url"] = self.api_entry.get().strip() or DEFAULT_CONFIG["api_base_url"]
        self.config_data["last_pos_id"] = self.selected_pos_id
        self.config_data["last_idle_mode"] = self.idle_mode.get()
        self.config_data["last_bill_group"] = self.bill_group_filter.get()
        self.config_data["last_card_group_by"] = self.card_group_by.get()
        self.config_data["auto_refresh_sec"] = int(self.auto_refresh_var.get() or 0)
        try:
            self.config_data["window_geometry"] = self.geometry()
        except tk.TclError:
            pass
        save_config(self.config_data)

    def _save_prefs_clicked(self) -> None:
        self._apply_api_url()
        self._persist_prefs()
        logger.info("配置已保存 path=%s api=%s", config_path(), self.api.base_url)
        messagebox.showinfo("配置", f"已保存到\n{config_path()}", parent=self)

    def _open_log_clicked(self) -> None:
        path = SESSION_LOG_PATH or (logs_dir() / "latest.log")
        logger.info("用户打开日志: %s", path)
        try:
            if path.is_file():
                open_path_in_explorer(path)
            else:
                open_path_in_explorer(logs_dir())
        except RuntimeError as exc:
            messagebox.showerror("打开日志失败", str(exc), parent=self)

    def _on_close(self) -> None:
        logger.info("窗口关闭，保存偏好")
        self._persist_prefs()
        logger.info("==== 会话结束 ====")
        self.destroy()

    def _on_auto_refresh_changed(self, label: str) -> None:
        mapping = {"关": 0, "30秒": 30, "60秒": 60, "120秒": 120}
        self.auto_refresh_var.set(mapping.get(label, 0))
        self._schedule_auto_refresh()

    def _schedule_auto_refresh(self) -> None:
        if self._auto_job is not None:
            try:
                self.after_cancel(self._auto_job)
            except tk.TclError:
                pass
            self._auto_job = None
        sec = int(self.auto_refresh_var.get() or 0)
        if sec > 0:
            self._auto_job = self.after(sec * 1000, self._auto_refresh_tick)

    def _auto_refresh_tick(self) -> None:
        self._auto_job = None
        if not self.busy and self._connected and self.selected_pos_id is not None:
            keep_bill = self.selected_bill_id
            self.load_dashboard(restore_bill_id=keep_bill)
        self._schedule_auto_refresh()

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        if busy:
            self.submit_btn.configure(state="disabled")
            if hasattr(self, "repay_btn"):
                self.repay_btn.configure(state="disabled")
            if hasattr(self, "rebind_btn"):
                self.rebind_btn.configure(state="disabled")
            if hasattr(self, "rename_btn"):
                self.rename_btn.configure(state="disabled")
            if hasattr(self, "delete_btn"):
                self.delete_btn.configure(state="disabled")
            if hasattr(self, "bank_fund_btn"):
                self.bank_fund_btn.configure(state="disabled")
        else:
            self._update_submit_state()

    def _idle_days_threshold(self) -> int | None:
        mode = self.idle_mode.get()
        if mode == "30":
            return 30
        if mode == "60":
            return 60
        return None

    def _is_idle_filter_on(self) -> bool:
        return self._idle_days_threshold() is not None

    def _on_idle_mode_changed(self) -> None:
        logger.info("空闲筛选切换 mode=%s", self.idle_mode.get())
        self.selected_bill_id = None
        self._persist_prefs()
        self._render_results(auto_select_first=False)
        self._update_detail()

    def _on_group_filter_changed(self) -> None:
        logger.info("账单组筛选 g=%s", self.bill_group_filter.get())
        self._persist_prefs()
        self._render_results(auto_select_first=False)

    def _on_group_by_changed(self, _event: Any = None) -> None:
        label = self.group_by_combo.get()
        mapping = {
            "按账单组": "bill_group",
            "账单组 G1-3": "bill_group",
            "按银行": "bank",
            "按持卡人": "person",
            "平铺": "none",
            "不分组": "none",
        }
        self.card_group_by.set(mapping.get(label, "bill_group"))
        logger.info("展示分组 by=%s", self.card_group_by.get())
        self._persist_prefs()
        self._render_results(auto_select_first=False)

    @staticmethod
    def _brand_name(pos: dict[str, Any]) -> str:
        return str(pos.get("brand") or "").strip() or "未填写品牌"

    @staticmethod
    def _holder_name(pos: dict[str, Any]) -> str:
        return str(pos.get("holder_name") or "").strip() or "未指定持有人"

    def _group_pos_by_brand(self) -> list[tuple[str, list[dict[str, Any]]]]:
        by_brand: dict[str, list[dict[str, Any]]] = {}
        for pos in self.pos_machines:
            brand = self._brand_name(pos)
            by_brand.setdefault(brand, []).append(pos)
        for brand, items in by_brand.items():
            items.sort(
                key=lambda p: (
                    int(p.get("holder_person_id") or 0),
                    self._holder_name(p),
                    str(p.get("name") or ""),
                )
            )
        return sorted(by_brand.items(), key=lambda kv: kv[0])

    @staticmethod
    def _machine_colors(appearance: Any) -> tuple[str, str]:
        """对齐 Web machineColorTokens：返回 (bg, border)。"""
        text = str(appearance or "").strip()
        colors = [
            ("浅红", "#ffe3e3", "#fa5252"),
            ("深红", "#ffc9c9", "#c92a2a"),
            ("浅橙", "#ffe8cc", "#e8590c"),
            ("深橙", "#ffd8a8", "#d9480f"),
            ("浅黄", "#fff9db", "#f59f00"),
            ("深黄", "#fff3bf", "#e67700"),
            ("浅绿", "#ebfbee", "#2f9e44"),
            ("深绿", "#d3f9d8", "#2b8a3e"),
            ("浅青", "#e3fafc", "#0c8599"),
            ("深青", "#c5f6fa", "#0b7285"),
            ("浅蓝", "#e7f5ff", "#339af0"),
            ("深蓝", "#d0ebff", "#1c7ed6"),
            ("天蓝", "#e7f5ff", "#228be6"),
            ("宝蓝", "#dbe4ff", "#4263eb"),
            ("浅紫", "#f3f0ff", "#7950f2"),
            ("深紫", "#e5dbff", "#7048e8"),
            ("浅粉", "#fff0f6", "#e64980"),
            ("深粉", "#ffdeeb", "#d6336c"),
            ("银灰", "#f1f3f5", "#868e96"),
            ("红", "#f8d7da", "#dc3545"),
            ("橙", "#ffe5d0", "#fd7e14"),
            ("黄", "#fff3cd", "#997404"),
            ("绿", "#d1e7dd", "#198754"),
            ("青", "#cff4fc", "#0dcaf0"),
            ("蓝", "#cfe2ff", "#0d6efd"),
            ("紫", "#e2d9f3", "#6f42c1"),
            ("粉", "#f8d7eb", "#d63384"),
            ("黑", "#e9ecef", "#212529"),
            ("白", "#f8f9fa", "#ced4da"),
            ("灰", "#e9ecef", "#6c757d"),
            ("银", "#eef0f1", "#868e96"),
            ("金", "#fff3cd", "#b58100"),
        ]
        ordered = sorted(colors, key=lambda x: -len(x[0]))
        for keyword, bg, border in ordered:
            if keyword in text:
                return bg, border
        return "#f8f9fa", "#adb5bd"

    def _render_brand_chips(self, brands: list[str]) -> None:
        for w in getattr(self, "_brand_chip_widgets", []):
            try:
                w.destroy()
            except tk.TclError:
                pass
        self._brand_chip_widgets = []
        current = self.brand_filter.get()
        if not current or current not in brands:
            current = brands[0] if brands else ""
            self.brand_filter.set(current)
        if hasattr(self, "brand_chip_row") and hasattr(self, "pos_board_container"):
            if len(brands) <= 1 or getattr(self, "_compact_mode", False):
                self.brand_chip_row.pack_forget()
            elif not self.brand_chip_row.winfo_manager():
                self.brand_chip_row.pack(
                    fill="x", pady=(6, 4), before=self.pos_board_container
                )
        if hasattr(self, "brand_combo"):
            self.brand_combo.configure(values=brands)
            if current:
                self.brand_combo.set(current)
            show_combo = bool(brands) and getattr(self, "_compact_mode", False) and len(brands) > 1
            if show_combo:
                if not self.brand_combo.winfo_manager():
                    self.brand_combo.pack(side="right", padx=(6, 0))
            else:
                self.brand_combo.pack_forget()

        for brand in brands:
            selected = brand == self.brand_filter.get()
            btn = tk.Label(
                self.brand_chip_row,
                text=brand,
                font=ui_font(9, "bold" if selected else "normal"),
                fg="#FFFFFF" if selected else MAC["text_secondary"],
                bg=MAC["accent"] if selected else MAC["card"],
                highlightbackground=MAC["accent"] if selected else MAC["border"],
                highlightthickness=1,
                padx=10,
                pady=3,
                cursor="hand2",
            )
            btn.pack(side="left", padx=(0, 6))
            btn.bind("<Button-1>", lambda _e, b=brand: self._on_brand_chip(b))
            self._brand_chip_widgets.append(btn)

    def _on_brand_chip(self, brand: str) -> None:
        if self.brand_filter.get() == brand:
            return
        self.brand_filter.set(brand)
        logger.info("切换品牌 chip=%s", brand)
        self._render_pos_board()

    def _on_brand_combo(self, _event: Any = None) -> None:
        brand = str(self.brand_combo.get() or "").strip()
        if not brand or brand == self.brand_filter.get():
            return
        self.brand_filter.set(brand)
        logger.info("切换品牌 combo=%s", brand)
        self._render_pos_board()

    def _sync_pos_combo(self) -> None:
        """紧凑模式下的 POS 下拉：列出全部启用机器，不受品牌筛选影响。"""
        if not hasattr(self, "pos_combo"):
            return
        items: list[tuple[int, str]] = []
        for pos in self.pos_machines:
            try:
                pid = int(pos["id"])
            except (KeyError, TypeError, ValueError):
                continue
            name = str(pos.get("name") or f"POS#{pid}")
            brand = self._brand_name(pos)
            items.append((pid, f"{pid} · {name}（{brand}）"))
        self._pos_combo_items = items
        self.pos_combo.configure(values=[label for _pid, label in items])
        selected_label = next(
            (label for pid, label in items if pid == self.selected_pos_id), ""
        )
        self.pos_combo.set(selected_label)
        if getattr(self, "_compact_mode", False):
            if not self.pos_combo.winfo_manager():
                self.pos_combo.pack(side="right", padx=(6, 0))
        else:
            self.pos_combo.pack_forget()

    def _on_pos_combo(self, _event: Any = None) -> None:
        label = str(self.pos_combo.get() or "")
        pos_id = next((pid for pid, text in self._pos_combo_items if text == label), None)
        if pos_id is not None:
            self._select_pos(pos_id)

    def _on_pos_board_configure(self, _event: Any = None) -> None:
        """滚动区域随磁贴内容更新。"""
        try:
            self.pos_canvas.configure(scrollregion=self.pos_canvas.bbox("all"))
            self._resize_pos_board()
        except tk.TclError:
            pass

    def _on_pos_canvas_configure(self, event: tk.Event) -> None:
        self._resize_pos_board(int(event.width))

    def _on_pos_xscroll(self, lo: str, hi: str) -> None:
        """仅当磁贴超出画布宽度时显示滚动条，避免常驻一条灰色 3D 滚动条。"""
        try:
            overflow = float(hi) < 0.999
            if overflow and not self.pos_scroll.winfo_manager():
                self.pos_scroll.pack(side="bottom", fill="x", pady=(0, 2))
            elif not overflow and self.pos_scroll.winfo_manager():
                self.pos_scroll.pack_forget()
        except (ValueError, tk.TclError):
            pass

    def _resize_pos_board(self, canvas_width: int | None = None) -> None:
        if not hasattr(self, "pos_canvas") or not hasattr(self, "pos_board"):
            return
        if canvas_width is None:
            canvas_width = self.pos_canvas.winfo_width()
        try:
            need = max(canvas_width, self.pos_board.winfo_reqwidth())
            if getattr(self, "_pos_board_width", None) == need:
                return
            self._pos_board_width = need
            self.pos_canvas.itemconfigure(self._pos_board_window, width=need)
        except tk.TclError:
            pass

    def _on_pos_mousewheel(self, event: tk.Event) -> str:
        try:
            self.pos_canvas.xview_scroll(int(-1 * (event.delta / 120)), "units")
        except tk.TclError:
            pass
        return "break"

    def _render_pos_board(self) -> None:
        """只显示当前品牌的磁贴，单行横向滚动，避免挤压下方列表。"""
        for child in self.pos_board.winfo_children():
            child.destroy()
        self._pos_tile_buttons.clear()

        groups = self._group_pos_by_brand()
        brands = [b for b, _ in groups]
        self._sync_pos_combo()
        if not brands:
            tk.Label(
                self.pos_board,
                text="没有启用的 POS",
                font=ui_font(10),
                fg=MAC["text_tertiary"],
                bg=MAC["card"],
            ).pack(pady=12)
            self._render_brand_chips([])
            return

        self._render_brand_chips(brands)
        brand = self.brand_filter.get()
        if brand not in brands:
            brand = brands[0]
            self.brand_filter.set(brand)
            self._render_brand_chips(brands)

        machines = dict(groups).get(brand, [])
        if not machines:
            tk.Label(
                self.pos_board,
                text="该品牌下无机器",
                font=ui_font(10),
                fg=MAC["text_tertiary"],
                bg=MAC["card"],
            ).pack(pady=8)
            return

        # 单行排列；机器多时由横向滚动条承载，不再换成多行。
        mosaic = tk.Frame(self.pos_board, bg=MAC["card"])
        mosaic.pack(fill="x")
        for idx, pos in enumerate(machines):
            self._build_pos_tile(mosaic, pos, 0, idx, len(machines))
        self.pos_board.update_idletasks()
        self._on_pos_board_configure()

    def _build_pos_tile(
        self, parent: tk.Misc, pos: dict[str, Any], row: int, col: int, total_cols: int = 4
    ) -> None:
        pos_id = int(pos["id"])
        selected = self.selected_pos_id == pos_id
        _, machine_border = self._machine_colors(pos.get("appearance"))
        bg = MAC["accent_soft"] if selected else MAC["card"]
        border = MAC["accent"] if selected else MAC["border"]
        bd = 2 if selected else 1

        name = str(pos.get("name") or f"POS#{pos_id}")
        holder = self._holder_name(pos)
        settle = str(pos.get("settlement_bank") or pos.get("account") or "未填结算")
        digits = re.sub(r"\D+", "", str(pos.get("account") or pos.get("holder_phone") or ""))
        tail = digits[-4:] if len(digits) >= 4 else ""
        line2 = holder if not tail else f"{holder} · {tail}"

        today_pos_data = getattr(self, "_today_swipes_cache", {}).get("by_pos_map", {}).get(pos_id)
        today_count = today_pos_data.get("total_swipes", 0) if today_pos_data else 0

        tile = tk.Frame(parent, bg=bg, highlightbackground=border, highlightthickness=bd, padx=8, pady=4)
        tile.grid(row=row, column=col, padx=4, pady=4, sticky="nw")
        parent.grid_columnconfigure(col, weight=0, minsize=220)

        # 左侧细色条保留机器 appearance 语义，未选中保持白底以免整排发蓝
        stripe = tk.Frame(tile, bg=MAC["accent"] if selected else machine_border, width=3)
        stripe.pack(side="left", fill="y", padx=(0, 7), pady=1)
        body = tk.Frame(tile, bg=bg)
        body.pack(side="left", fill="both", expand=True)

        name_row = tk.Frame(body, bg=bg)
        name_row.pack(fill="x")

        lbl_name = tk.Label(
            name_row,
            text=(("✓ " if selected else "") + name)[:14],
            font=ui_font(10, "bold"),
            fg=MAC["accent"] if selected else MAC["text"],
            bg=bg,
            anchor="w",
        )
        lbl_name.pack(side="left")

        lbl_today = None
        if today_count > 0:
            lbl_today = tk.Label(
                name_row,
                text=f"今日{today_count}笔",
                font=ui_font(8, "bold"),
                fg="#0B7285",
                bg="#E3FAFC",
                padx=3,
                pady=1,
            )
            lbl_today.pack(side="right")

        lbl_meta = tk.Label(body, text=line2[:20], font=ui_font(8), fg=MAC["text_secondary"], bg=bg, anchor="w")
        lbl_meta.pack(fill="x")
        lbl_acc = tk.Label(body, text=f"结算: {settle[:14]}", font=ui_font(8), fg=MAC["text_secondary"], bg=bg, anchor="w")
        lbl_acc.pack(fill="x")

        def on_click(_e: Any = None, pid: int = pos_id) -> None:
            self._select_pos(pid)

        bind_widgets = [tile, stripe, body, name_row, lbl_name, lbl_meta, lbl_acc]
        if lbl_today is not None:
            bind_widgets.append(lbl_today)
        for w in bind_widgets:
            w.bind("<Button-1>", on_click)
            w.configure(cursor="hand2")
        self._pos_tile_buttons[pos_id] = tile

    def _select_pos(self, pos_id: int) -> None:
        if self.selected_pos_id == pos_id:
            return
        self.selected_pos_id = pos_id
        self.selected_bill_id = None
        # 同步品牌芯片到该机品牌
        pos = next((p for p in self.pos_machines if int(p["id"]) == pos_id), None)
        if pos:
            brand = self._brand_name(pos)
            if brand != self.brand_filter.get():
                self.brand_filter.set(brand)
        logger.info("选择 POS id=%s (tile)", pos_id)
        self._update_pos_meta()
        # 重建磁贴以刷新「已选」标记（机器数少，成本可忽略）
        self._render_pos_board()
        self._persist_prefs()
        self._update_filter_summary()
        self._update_step_states()
        self.load_dashboard()

    def _highlight_pos_tiles(self) -> None:
        """兼容旧调用：重建当前品牌磁贴选中态。"""
        if self.pos_machines:
            self._render_pos_board()

    def _render_pos_tree(self) -> None:
        """兼容旧调用名 → 磁贴看板。"""
        self._render_pos_board()

    def _update_pos_meta(self) -> None:
        pos = next((p for p in self.pos_machines if safe_id_match(p, self.selected_pos_id)), None)
        if not pos:
            self.pos_meta_var.set("点下方磁贴选择当前 POS")
            return
        brand = self._brand_name(pos)
        holder = self._holder_name(pos)
        bank = pos.get("settlement_bank") or pos.get("account") or "-"
        today_pos_data = getattr(self, "_today_swipes_cache", {}).get("by_pos_map", {}).get(int(pos["id"]))
        today_str = f"  ·  今日已刷 {today_pos_data['total_swipes']} 笔" if today_pos_data else ""
        self.pos_meta_var.set(f"当前 {pos.get('name')}  ·  {brand}  ·  {holder}  ·  结算: {bank}{today_str}")

    def _selected_pos_label(self) -> str:
        pos = next((p for p in self.pos_machines if safe_id_match(p, self.selected_pos_id)), None)
        if pos:
            return str(pos.get("name") or f"#{self.selected_pos_id}")
        return str(self.selected_pos_id or "")

    def _apply_api_url(self) -> None:
        url = self.api_entry.get().strip() or DEFAULT_CONFIG["api_base_url"]
        self.api = ApiClient(url, float(self.config_data.get("request_timeout_sec") or 30))

    # ── data ────────────────────────────────────────────
    def refresh_all(self) -> None:
        if self.busy:
            return
        self._apply_api_url()
        self.status_var.set("连接中…")
        logger.info("刷新连接 api=%s", self.api.base_url)

        def work() -> None:
            try:
                version = self.api.request("GET", "/api/version")
                pos_list = self.api.request("GET", "/api/pos-machines")
                self.after(0, lambda v=version, p=pos_list: self._on_refresh_ok(v, p))
            except Exception as exc:
                msg = str(exc)
                logger.error("刷新失败: %s\n%s", msg, traceback.format_exc())
                self.after(0, lambda m=msg: self._on_refresh_fail(m))

        threading.Thread(target=work, daemon=True).start()

    def _on_refresh_ok(self, version: dict, pos_list: list) -> None:
        self._connected = True
        # Form 契约：有 status 时只保留启用机（1）；旧 API 无 status 则全收
        raw_pos = list(pos_list or [])
        self.pos_machines = [
            p
            for p in raw_pos
            if p.get("status") is None or int(p.get("status") or 0) == 1
        ]
        name = version.get("name") or "API"
        ver = version.get("version") or "?"
        port = version.get("port") or ""
        api_summary = (version.get("summary") or "").strip()
        self._api_summary = api_summary
        # 顶栏只保留必要信息，避免 820 宽时把右侧按钮挤出屏幕。
        status = f"已连接 · {name} v{ver}"
        self.status_var.set(status)
        self._set_status_pill(connected=True)
        logger.info(
            "连接成功 name=%s version=%s port=%s pos_count=%s raw_pos=%s summary=%s",
            name,
            ver,
            port,
            len(self.pos_machines),
            len(raw_pos),
            api_summary or "-",
        )

        # 默认品牌：优先当前选中 POS 的品牌
        groups = self._group_pos_by_brand()
        if groups:
            target_id = self.selected_pos_id
            brand = groups[0][0]
            if target_id is not None:
                pos = next((p for p in self.pos_machines if safe_id_match(p, target_id)), None)
                if pos:
                    brand = self._brand_name(pos)
            self.brand_filter.set(brand)
        self._render_pos_board()
        target_id = self.selected_pos_id
        exists = target_id is not None and any(safe_id_match(p, target_id) for p in self.pos_machines)
        if exists:
            self._update_pos_meta()
            self.load_dashboard(restore_bill_id=self.selected_bill_id)
            return
        if self.pos_machines:
            first = self._group_pos_by_brand()[0][1][0]
            self.selected_pos_id = int(first["id"]) if first.get("id") is not None else None
            self.brand_filter.set(self._brand_name(first))
            self._update_pos_meta()
            self._render_pos_board()
            self._persist_prefs()
            self.load_dashboard()
        else:
            self.pos_meta_var.set("无可用 POS")
            self.summary_var.set("无可用 POS")

    def _on_refresh_fail(self, message: str) -> None:
        self._connected = False
        brief = message if len(message) <= 60 else message[:60] + "…"
        self.status_var.set(f"未连接 · {brief}")
        self._set_status_pill(connected=False)
        logger.warning("连接失败展示: %s", message)
        self.pos_machines = []
        self.cards = []
        self._render_pos_board()
        self.selected_bill_id = None
        self._render_results()
        self._update_detail()

    def load_dashboard(self, *, restore_bill_id: int | None = None) -> None:
        if self.selected_pos_id is None or self.busy:
            return
        pos_id = self.selected_pos_id
        logger.info("加载看板 pos_id=%s restore_bill_id=%s", pos_id, restore_bill_id)

        def work() -> None:
            try:
                data = self.api.request("GET", f"/api/dashboard?pos_id={pos_id}")
            except Exception as exc:
                msg = str(exc)
                logger.error("加载看板失败: %s\n%s", msg, traceback.format_exc())
                self.after(0, lambda m=msg: messagebox.showerror("加载失败", m, parent=self))
                return
            # 资金状态/还款状态来自本机直连库；不可用时只降级展示，不阻断单笔消费。
            funds: dict | None = None
            repay_types: dict | None = None
            db_error = ""
            try:
                from datetime import date
                today_str = date.today().strftime("%Y-%m-%d")
                execute_auto_reset_expired_person_bank_funds(today_str, self.config_data)
                funds = fetch_all_person_bank_fund_status(self.config_data)
                repay_types = fetch_repaid_bills_repayment_types(self.config_data)
            except Exception as exc:
                db_error = str(exc)
                funds, repay_types = {}, {}
                logger.warning("资金/还款状态读取失败（不影响单笔消费）: %s", db_error)
            self.after(
                0,
                lambda d=data, b=restore_bill_id, f=funds, rt=repay_types, e=db_error: self._on_dashboard(
                    d, b, f, rt, e
                ),
            )

        threading.Thread(target=work, daemon=True).start()

    def _on_dashboard(
        self,
        data: dict,
        restore_bill_id: int | None,
        funds: dict | None = None,
        repay_types: dict | None = None,
        db_error: str = "",
    ) -> None:
        if funds is not None:
            self.person_bank_funds = funds
            self.bank_funds = funds
        self._fund_status_available = not db_error
        if repay_types is not None:
            self.bill_repayment_types = repay_types
        cards = list(data.get("cards") or [])
        if not cards:
            for group in data.get("groups") or []:
                cards.extend(group.get("items") or [])
        self.cards = cards
        stats = data.get("stats") or {}
        ready = stats.get("ready", sum(1 for c in cards if c.get("status") == "ready"))
        logger.info(
            "看板已加载 cards=%s ready=%s stats=%s",
            len(cards),
            ready,
            {k: stats.get(k) for k in ("ready", "repaid", "swiped", "total") if k in stats} or stats,
        )

        self._update_today_cache()
        self._render_pos_board()
        self._update_pos_meta()

        if restore_bill_id is not None and any(int(c["bill_id"]) == int(restore_bill_id) for c in self.cards):
            self.selected_bill_id = int(restore_bill_id)
        elif self.selected_bill_id is not None and not any(
            int(c["bill_id"]) == int(self.selected_bill_id) for c in self.cards
        ):
            self.selected_bill_id = None

        self._render_quick_tags()
        self._render_results()
        self._update_detail()
        if db_error and str(self.status_var.get()).startswith("已连接"):
            self.status_var.set("已连接 · 资金状态离线")
        self.search_entry.focus_set()

    # ── search / match ──────────────────────────────────
    def _schedule_search(self) -> None:
        if self._search_job is not None:
            try:
                self.after_cancel(self._search_job)
            except tk.TclError:
                pass
        self._search_job = self.after(120, self._apply_search_now)

    def _set_result_title(self, text: str) -> None:
        self.result_title_var.set(text)

    def _apply_search_now(self) -> None:
        self._search_job = None
        self._render_results(auto_select_first=True)

    def _clear_search(self) -> None:
        self.search_var.set("")
        self.selected_banks = set()
        self._show_all = False
        self.selected_bill_id = None
        self._render_quick_tags()
        self._render_results()
        self._update_detail()
        self.search_entry.focus_set()

    def _card_idle_ok(self, card: dict[str, Any]) -> bool:
        """该机未消费筛选：从未刷过该 POS，或空闲天数 >= 阈值。"""
        return card_idle_ok(card, self._idle_days_threshold())

    def _format_idle(self, card: dict[str, Any]) -> str:
        return format_idle(card)

    def _card_search_score(self, card: dict[str, Any], query: str) -> int | None:
        """返回匹配分（越大越靠前）；不匹配返回 None。无查询时返回 0。"""
        return card_search_score(card, query)

    def _card_group_ok(self, card: dict[str, Any]) -> bool:
        return card_group_ok(card, self.bill_group_filter.get())

    def _matched_cards(self) -> list[dict[str, Any]]:
        cards = self.cards
        if self.selected_banks:
            cards = [c for c in cards if str(c.get("bank_name") or "").strip() in self.selected_banks]
        return filter_and_sort_cards(
            cards,
            self.search_var.get(),
            self._idle_days_threshold(),
            self.bill_group_filter.get(),
        )

    def _group_key_for_card(self, card: dict[str, Any]) -> tuple[str, str]:
        """返回 (group_id, group_label)。"""
        mode = self.card_group_by.get()
        if mode == "bank":
            name = str(card.get("bank_name") or "未填银行")
            return (f"bank:{name}", name)
        if mode == "person":
            name = str(card.get("person_name") or "未填持卡人")
            return (f"person:{name}", name)
        if mode == "none":
            return ("all", "全部")
        g = int(card.get("bill_group") or 1)
        return (f"g:{g}", f"G{g}")

    def _render_results(self, *, auto_select_first: bool = False) -> None:
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self._tree_iids.clear()
        self._update_filter_summary()

        def _show_empty_hint(show: bool) -> None:
            hint = getattr(self, "empty_hint", None)
            if hint is None:
                return
            if show and not hint.winfo_manager():
                hint.place(relx=0.5, rely=0.28, anchor="center")
            elif not show and hint.winfo_manager():
                hint.place_forget()

        if self.selected_pos_id is None:
            self._set_result_title("先在上方选一台 POS")
            self.summary_var.set("")
            _show_empty_hint(True)
            self._update_submit_state()
            return

        query = (self.search_var.get() or "").strip()
        idle_on = self._is_idle_filter_on()
        threshold = self._idle_days_threshold()
        show_all = getattr(self, "_show_all", False)
        matched = self._matched_cards()

        # 无空闲筛选、无关键字、未选银行、未开启「全部显示」时：不刷全表，防误点
        if not idle_on and not query and not show_all and not self.selected_banks:
            self._set_result_title("输入尾号 / 卡名开始找卡")
            self.summary_var.set(f"库内 {len(self.cards)} 张")
            self.selected_bill_id = None
            _show_empty_hint(True)
            self._update_detail()
            self._update_submit_state()
            return

        # 分组展示（对齐 Web bill_group / 银行 / 持卡人）
        groups: dict[str, list[dict[str, Any]]] = {}
        group_labels: dict[str, str] = {}
        for card in matched:
            gid, glabel = self._group_key_for_card(card)
            groups.setdefault(gid, []).append(card)
            group_labels[gid] = glabel

        def _group_sort_key(gid: str) -> tuple:
            if gid.startswith("g:"):
                return (0, int(gid.split(":")[1]))
            return (1, group_labels.get(gid, gid))

        for gid in sorted(groups.keys(), key=_group_sort_key):
            cards_in_g = groups[gid]
            parent = ""
            if self.card_group_by.get() != "none":
                parent = self.tree.insert(
                    "",
                    "end",
                    text=f"{group_labels[gid]}  ({len(cards_in_g)})",
                    values=("", "", "", "", "", "", "", ""),
                    tags=("group",),
                    open=True,
                )
            for card in cards_in_g:
                bill_id = int(card["bill_id"])
                status = card.get("status") or "ready"
                last4 = card.get("card_no_last4") or ""
                if not last4:
                    last4s = card.get("card_no_last4s") or []
                    if len(last4s) == 1:
                        last4 = last4s[0]
                    elif len(last4s) > 1:
                        last4 = f"{last4s[0]}…"

                c_no = str(card.get("card_no") or "").strip()
                all_nos = card.get("card_nos") or []
                if not c_no and all_nos:
                    c_no = str(all_nos[0])
                if ">" in c_no:
                    c_no = c_no.split(">")[-1].strip()
                masked = str(card.get("card_no_masked") or "").strip()
                if masked:
                    card_no_display = masked
                elif c_no.isdigit() and len(c_no) >= 12:
                    card_no_display = f"{c_no[:4]} **** **** {c_no[-4:]}"
                elif c_no:
                    card_no_display = " ".join([c_no[i:i+4] for i in range(0, len(c_no), 4)])
                else:
                    card_no_display = "-"
                if len(all_nos) > 1:
                    card_no_display += "…"

                gtag = f"G{int(card.get('bill_group') or 1)}"
                p_name = str(card.get("person_name") or "").strip()
                b_name = str(card.get("bank_name") or "").strip()
                p_fund = self._get_person_bank_fund_status(p_name, b_name)

                # 还款日期格式化
                repay_label = str(card.get("repayment_date_label") or "").strip()
                repay_full = str(card.get("repayment_date") or "").strip()
                days_left = card.get("repayment_days_left")
                if not repay_label and repay_full:
                    parts = repay_full.split("-")
                    if len(parts) >= 3:
                        repay_label = f"{parts[1]}-{parts[2]}"
                    else:
                        repay_label = repay_full

                if repay_label:
                    if days_left is not None:
                        if days_left == 0:
                            repay_display = f"{repay_label} (今日)"
                        elif days_left > 0:
                            repay_display = f"{repay_label} (剩{days_left}天)"
                        else:
                            repay_display = f"{repay_label} (逾{abs(days_left)}天)"
                    else:
                        repay_display = repay_label
                else:
                    repay_display = "-"

                repay_kind = self.bill_repayment_types.get(bill_id, "full")
                if status == "repaid":
                    base_status = "已还(最低)" if repay_kind == "minimum" else "已还"
                else:
                    base_status = STATUS_LABELS.get(status, status)

                bank_display = b_name
                if p_fund == "no_money":
                    status_display = f"🔴 没钱 · {base_status}"
                    row_tags = (status, "no_money")
                elif p_fund == "under_2k":
                    status_display = f"🟡 低于2K · {base_status}"
                    row_tags = (status, "under_2k")
                else:
                    status_display = f"● {base_status}"
                    if status == "repaid" and repay_kind == "minimum":
                        row_tags = (status, "repaid_minimum")
                    else:
                        row_tags = (status,)

                iid = self.tree.insert(
                    parent,
                    "end",
                    text=gtag if self.card_group_by.get() == "none" else "",
                    values=(
                        bank_display,
                        card.get("card_name") or f"#{bill_id}",
                        card_no_display,
                        last4 or "-",
                        card.get("person_name") or "",
                        repay_display,
                        self._format_idle(card),
                        status_display,
                    ),
                    tags=row_tags,
                )
                self._tree_iids[iid] = bill_id

        _show_empty_hint(not matched)
        g_label = self.bill_group_filter.get()
        g_txt = f" G{g_label}" if g_label != "all" else ""
        if idle_on:
            self._set_result_title(f"未消费≥{threshold}天{g_txt} · {len(matched)} 张")
            self.summary_var.set(f"共 {len(matched)} 张")
        elif show_all:
            self._set_result_title(f"全部卡片{g_txt} · {len(matched)} 张")
            self.summary_var.set(f"共 {len(matched)} 张")
        else:
            self._set_result_title(f"检索结果{g_txt} · {len(matched)} 张")
            self.summary_var.set(f"共 {len(matched)} 张")
        logger.debug(
            "检索 q=%r idle=%s matched=%s cards=%s",
            query,
            threshold,
            len(matched),
            len(self.cards),
        )

        target = self.selected_bill_id
        if target is not None:
            for iid, bill_id in self._tree_iids.items():
                if bill_id == target:
                    self.tree.selection_set(iid)
                    self.tree.focus(iid)
                    self.tree.see(iid)
                    break
            else:
                self.selected_bill_id = None
        if (self.selected_bill_id is None) and auto_select_first and matched and not idle_on:
            first_iid = next(iter(self._tree_iids))
            self.tree.selection_set(first_iid)
            self.tree.focus(first_iid)
            self.selected_bill_id = self._tree_iids[first_iid]

        self._update_detail()
        self._update_submit_state()

    def _on_tree_select(self, _event: Any = None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        iid = sel[0]
        bill_id = self._tree_iids.get(iid)
        if bill_id is None:
            # 点到分组节点：不改变当前选中卡
            return
        self.selected_bill_id = bill_id
        self._update_detail()
        self._update_submit_state()

    def _on_tree_double(self, _event: tk.Event) -> str | None:
        self.submit_swipe()
        return "break"

    def _selected_card(self) -> dict[str, Any] | None:
        if self.selected_bill_id is None:
            return None
        return next((c for c in self.cards if int(c["bill_id"]) == int(self.selected_bill_id)), None)

    def _set_status_pill(self, connected: bool | None = None, warning: bool = False) -> None:
        """顶栏状态胶囊着色。"""
        pill = getattr(self, "status_pill", None)
        if pill is None:
            return
        try:
            if warning:
                pill.configure(fg=MAC["warning"], bg=MAC["warning_soft"])
            elif connected is False:
                pill.configure(fg=MAC["danger"], bg="#FFEBEA")
            elif connected is True:
                pill.configure(fg=MAC["success"], bg=MAC["success_soft"])
        except tk.TclError:
            pass

    def _on_detail_resize(self, event: tk.Event) -> None:
        """详情区高度变化时重新裁行，避免出现被截断的半行。"""
        height = int(event.height)
        if height == getattr(self, "_detail_height", -1):
            return
        self._detail_height = height
        self._fit_detail_text()

    def _set_detail_lines(self, lines: list[str]) -> None:
        """保存完整详情文本，并按当前可用高度渲染。"""
        self._detail_lines_full = list(lines)
        self._fit_detail_text()

    def _fit_detail_text(self) -> None:
        """按详情区高度裁剪行数，超出时以「…」收尾，而不是截出半行。"""
        lines = getattr(self, "_detail_lines_full", None)
        label = getattr(self, "detail_label", None)
        if not lines or label is None:
            return
        try:
            font = tkfont.Font(font=label.cget("font"))
            line_h = max(1, int(font.metrics("linespace")))
            # 右侧面板从上到下排布，详情可用高度 = 面板高 - 预览/按钮/间距占用
            panel_h = int(self.action_panel.winfo_height())
            used_h = (
                int(self.preview_head.winfo_height())
                + int(self.preview_shell.winfo_height())
                + int(self.panel_actions.winfo_height())
                + 40
            )
            avail = max(0, panel_h - used_h)
            wrap = int(float(label.cget("wraplength") or 0)) or 10 ** 6
        except (tk.TclError, ValueError):
            self.detail_var.set("\n".join(lines))
            return
        if avail <= 1:
            # 尚未完成布局，先放全文；<Configure> 触发后会再次校正。
            self.detail_var.set("\n".join(lines))
            return
        max_rows = max(1, (avail - 2) // line_h)
        shown: list[str] = []
        used = 0
        for text in lines:
            rows = max(1, -(-font.measure(text) // wrap))
            if used + rows > max_rows:
                break
            shown.append(text)
            used += rows
        if len(shown) < len(lines):
            if used + 1 <= max_rows:
                shown.append("…（窗口加高可显示更多）")
            else:
                # 放不下提示行时，退掉末尾行，用「…」独占最后一行。
                while shown and used + 1 > max_rows:
                    used -= max(1, -(-font.measure(shown[-1]) // wrap))
                    shown.pop()
                shown.append("…")
        self.detail_var.set("\n".join(shown))

    def _update_detail(self) -> None:
        card = self._selected_card()
        if not card:
            if hasattr(self, "preview_title"):
                self.preview_title.configure(text="尚未选卡")
                self.preview_sub.configure(text="选机器后搜卡，点选结果即预览")
                try:
                    self.preview_shell.configure(bg=MAC["accent_soft"])
                    for w in self.preview_shell.winfo_children():
                        w.configure(bg=MAC["accent_soft"])
                        for c in w.winfo_children():
                            if isinstance(c, tk.Label):
                                c.configure(bg=MAC["accent_soft"])
                except tk.TclError:
                    pass
            self._set_detail_lines(
                [
                    "① 输入尾号 / 卡名检索",
                    "② 点选结果行",
                    "③ 确认记消费（⏎）",
                ]
            )
            self.compact_summary_var.set("未选卡\n输入尾号 / 卡名后选择")
            self._apply_confirm_focus(False)
            return
        status = card.get("status") or "ready"
        last4s = card.get("card_no_last4s") or []
        last4_text = card.get("card_no_last4") or (", ".join(last4s[:6]) if last4s else "-")
        bank = str(card.get("bank_name") or "-")
        cname = str(card.get("card_name") or f"#{card.get('bill_id')}")
        person = str(card.get("person_name") or "-")
        p_fund = self._get_person_bank_fund_status(person, bank)
        p_fund_short = "有钱"
        if p_fund == "no_money":
            p_fund_short = "🔴 没钱"
            sub_fund = "  ·  🔴没钱"
            pbg = "#FFEBEA"
        elif p_fund == "under_2k":
            p_fund_short = "🟡 低于2K"
            sub_fund = "  ·  🟡低于2K"
            pbg = "#FFF9E6"
        elif p_fund == "unknown":
            p_fund_short = "⚪ 离线"
            sub_fund = "  ·  ⚪资金离线"
            pbg = MAC["fill"]
        else:
            p_fund_short = "🟢 有钱"
            sub_fund = ""
            if status == "ready":
                pbg = MAC["success_soft"]
            elif status == "repaid":
                pbg = MAC["warning_soft"]
            else:
                pbg = MAC["fill"]

        if hasattr(self, "preview_title"):
            self.preview_title.configure(text=f"{bank}  ·  {cname}")
            self.preview_sub.configure(
                text=f"尾号 {last4_text}  ·  {person}  ·  {STATUS_LABELS.get(status, status)}{sub_fund}"
            )
            try:
                self.preview_shell.configure(bg=pbg)
                for w in self.preview_shell.winfo_children():
                    w.configure(bg=pbg)
                    for c in w.winfo_children():
                        if isinstance(c, tk.Label):
                            c.configure(bg=pbg)
            except tk.TclError:
                pass
        lines = []
        if len(last4s) > 1:
            lines.append(f"合并账单  共 {len(last4s)} 张卡")
            lines.append(f"主卡卡号  {card.get('card_no_masked') or '-'}")
            lines.append(f"全部尾号  {', '.join(last4s)}")
        else:
            lines.append(f"卡号  {card.get('card_no_masked') or '-'}")
        # 顺序按现场关注度排：窗口较矮时被裁掉的是次要信息。
        lines.append(f"{person} · {bank} ({p_fund_short})")
        lines.append(f"本期还款日  {card.get('repayment_date') or '-'} ({card.get('repayment_left_label') or '-'})")
        if card.get("advice"):
            lines.append(f"建议  {card.get('advice')}")
        lines.append(f"该机空闲  {self._format_idle(card)}")
        lines.append(f"账单日 / 周期  每月 {card.get('bill_day') or '-'} 日 ({card.get('bill_cycle_label') or '-'})")
        lines.append(f"该机上次  {card.get('pos_last_swipe_at') or '从未'}")
        if self.selected_pos_id is not None:
            lines.append(f"目标 POS  {self._selected_pos_label()}")
        lines.append(f"BillID  {card.get('bill_id')}")
        self._set_detail_lines(lines)
        self.compact_summary_var.set(
            f"{cname}\n尾号 {last4_text} · {person}\n{bank}\n"
            f"{STATUS_LABELS.get(status, status)} · {p_fund_short}"
        )
        self._apply_confirm_focus(True)

    def _apply_confirm_focus(self, active: bool) -> None:
        """选卡后高亮确认区域（不抢输入焦点，避免破坏连续录入）。"""
        self._update_step_states()
        panel = getattr(self, "action_panel", None)
        if panel is None:
            return
        try:
            panel.configure(highlightbackground=MAC["accent"] if active else MAC["border"])
        except tk.TclError:
            pass

    def _update_submit_state(self) -> None:
        if self.busy:
            self.submit_btn.configure(state="disabled")
            if hasattr(self, "repay_btn"):
                self.repay_btn.configure(state="disabled")
            if hasattr(self, "rebind_btn"):
                self.rebind_btn.configure(state="disabled")
            if hasattr(self, "rename_btn"):
                self.rename_btn.configure(state="disabled")
            if hasattr(self, "delete_btn"):
                self.delete_btn.configure(state="disabled")
            if hasattr(self, "bank_fund_btn"):
                self.bank_fund_btn.configure(state="disabled")
            return
        single_ok = self._connected and self.selected_pos_id is not None and self._selected_card() is not None
        self.submit_btn.configure(state="normal" if single_ok else "disabled")
        if hasattr(self, "repay_btn"):
            self.repay_btn.configure(
                state="normal" if self._connected and self._selected_card() is not None else "disabled",
                text="💳 账单还款",
            )
        if hasattr(self, "rebind_btn"):
            self.rebind_btn.configure(state="normal" if self._selected_card() is not None else "disabled")
        if hasattr(self, "rename_btn"):
            card = self._selected_card()
            can_rename = bool(card and card.get("credit_card_id"))
            self.rename_btn.configure(state="normal" if can_rename else "disabled")
        if hasattr(self, "delete_btn"):
            if self._selected_card() is not None:
                self.delete_btn.configure(state="normal", text="删除账单")
            else:
                self.delete_btn.configure(state="disabled", text="删除账单")
        btn = getattr(self, "fund_status_btn", None) or getattr(self, "bank_fund_btn", None)
        if btn is not None:
            card = self._selected_card()
            if card:
                p_name = str(card.get("person_name") or "").strip()
                b_name = str(card.get("bank_name") or "").strip()
                p_fund = self._get_person_bank_fund_status(p_name, b_name)
                if p_fund == "unknown":
                    btn.configure(state="disabled", text="⚪ 资金状态：离线")
                else:
                    if p_fund == "no_money":
                        btn_txt = "🔴 资金状态：没钱"
                    elif p_fund == "under_2k":
                        btn_txt = "🟡 资金状态：低于2K"
                    else:
                        btn_txt = "🟢 资金状态：有钱"
                    btn.configure(state="normal", text=btn_txt)
            else:
                btn.configure(state="disabled", text="💰 资金状态")

    def _clear_selection(self) -> None:
        self.selected_bill_id = None
        self.tree.selection_remove(self.tree.selection())
        self._render_results()
        self._update_detail()
        self._update_submit_state()
        self.search_entry.focus_set()

    # ── keyboard ────────────────────────────────────────
    def _on_enter(self, _event: tk.Event) -> str | None:
        focus = self.focus_get()
        if focus is self.api_entry:
            self.refresh_all()
            return "break"
        if focus is self.search_entry:
            query = (self.search_var.get() or "").strip()
            active_filter = bool(query) or self._is_idle_filter_on() or getattr(self, "_show_all", False)
            matched = self._matched_cards() if active_filter else []
            # 防误刷：输入新条件后，未等防抖渲染就回车，旧选中卡可能已不在结果里。
            # 先让选中项与当前可见结果对齐，再决定是否提交。
            if matched:
                visible_ids = {int(c["bill_id"]) for c in matched}
                if self.selected_bill_id is not None and self.selected_bill_id not in visible_ids:
                    self.selected_bill_id = None
            elif query:
                self.selected_bill_id = None
            if len(matched) == 1 and not self._is_idle_filter_on():
                self.selected_bill_id = int(matched[0]["bill_id"])
                self._render_results()
                self.submit_swipe()
                return "break"
            if matched and self.selected_bill_id is None and not self._is_idle_filter_on():
                self.selected_bill_id = int(matched[0]["bill_id"])
                self._render_results()
                self._update_detail()
                return "break"
            if self._selected_card() is not None:
                self.submit_swipe()
                return "break"
            self._apply_search_now()
            return "break"
        if self._selected_card() is not None:
            self.submit_swipe()
            return "break"
        return None

    def _on_escape(self, _event: tk.Event) -> str | None:
        if self.search_var.get():
            self._clear_search()
            return "break"
        self._clear_selection()
        return "break"

    # ── submit single swipe ─────────────────────────────
    def submit_swipe(self) -> None:
        if self.busy:
            return
        if self.selected_pos_id is None:
            messagebox.showwarning("提示", "请先选择 POS", parent=self)
            return
        card = self._selected_card()
        if not card:
            messagebox.showwarning("提示", "请先检索并选中一张银行卡", parent=self)
            return

        bill_id = int(card["bill_id"])
        pos_id = int(self.selected_pos_id)
        now = time.monotonic()
        # 先判重，再弹确认窗：避免操作员确认后又被拦，白点一次。
        if self._last_submit == (bill_id, pos_id) and now - self._last_submit_at < 4.0:
            messagebox.showwarning(
                "重复提交已拦截",
                "这张卡刚刚在同一个 POS 提交过。\n\n"
                "请先点「刷新」核对当天流水，确认未记账后再提交；\n"
                "如确需再记一笔，请等待 4 秒后重试。",
                parent=self,
            )
            return
        if not self._confirm_dialog(card):
            return

        self._last_submit = (bill_id, pos_id)
        self._last_submit_at = now
        request_id = self._pending_request_ids.get((bill_id, pos_id)) or new_request_id()
        self._pending_request_ids[(bill_id, pos_id)] = request_id
        logger.info(
            "提交记消费 bill_id=%s pos_id=%s request_id=%s card=%s bank=%s person=%s status=%s",
            bill_id,
            pos_id,
            request_id,
            card.get("card_name"),
            card.get("bank_name"),
            card.get("person_name"),
            card.get("status"),
        )
        self._set_busy(True)
        self.status_var.set("提交中…")

        def work() -> None:
            try:
                result = self.api.request(
                    "POST",
                    "/api/swipes",
                    {"bill_id": bill_id, "pos_id": pos_id, "request_id": request_id},
                )
                self.after(0, lambda r=result, c=card, rid=request_id: self._on_submit_ok(r, c, rid))
            except Exception as exc:
                msg = str(exc)
                logger.error(
                    "提交失败 bill_id=%s pos_id=%s request_id=%s: %s\n%s",
                    bill_id,
                    pos_id,
                    request_id,
                    msg,
                    traceback.format_exc(),
                )
                self.after(0, lambda m=msg, rid=request_id: self._on_submit_fail(m, rid))

        threading.Thread(target=work, daemon=True).start()

    def _confirm_dialog(self, card: dict[str, Any]) -> bool:
        status = card.get("status") or "ready"
        pos_label = self._selected_pos_label()
        lines = [
            f"将使用 POS「{pos_label}」记 1 笔消费：",
            "",
            f"银行：{card.get('bank_name') or '-'}",
            f"卡名：{card.get('card_name') or '-'}",
            f"持卡人：{card.get('person_name') or '-'}",
            f"BillID：{card.get('bill_id')}",
            f"状态：{STATUS_LABELS.get(status, status)}",
            "",
        ]
        if status == "repaid":
            lines.append("⚠ 该卡本期已还，确认仍要记消费？")
            lines.append("")
        elif status == "swiped":
            lines.append("⚠ 本周期该 POS 已对该卡记过消费，确认再记一笔？")
            lines.append("")

        p_name = str(card.get("person_name") or "-")
        b_name = str(card.get("bank_name") or "-")
        p_fund = self._get_person_bank_fund_status(p_name, b_name)
        if p_fund == "no_money":
            lines.append(f"⚠【资金警告】持卡人「{p_name}」在「{b_name}」当前标记为【🔴 没钱】！")
            lines.append("该银行额度可能已用完，确认仍要继续记消费？")
            lines.append("")
        elif p_fund == "under_2k":
            lines.append(f"ℹ【资金提示】持卡人「{p_name}」在「{b_name}」当前标记为【🟡 低于2K】（额度紧张）。")
            lines.append("")
        elif p_fund == "unknown":
            lines.append("ℹ 资金状态离线（数据库不可用），本次确认未校验额度标记。")
            lines.append("")

        lines.append("金额为 0（与看板一致，仅记消费关系）。")
        lines.append("确认后立即写入，本程序不提供一键撤销。")

        title = "确认记消费"
        if status in ("repaid", "swiped") or p_fund == "no_money":
            title = "确认记消费（需特别确认）"
        ok = messagebox.askokcancel(title, "\n".join(lines), parent=self, default=messagebox.CANCEL)
        logger.info(
            "确认窗结果 ok=%s bill_id=%s status=%s pos=%s",
            ok,
            card.get("bill_id"),
            status,
            pos_label,
        )
        return ok

    def _on_submit_ok(self, result: dict, card: dict[str, Any], request_id: str = "") -> None:
        self._set_busy(False)
        # 成功后清除待定 request_id：同一卡下一周期再记时必须是新请求。
        for key, rid in list(self._pending_request_ids.items()):
            if rid == request_id:
                self._pending_request_ids.pop(key, None)
        swipe_id = result.get("id") or result.get("swipe_id") or "-"
        when = result.get("swipe_date") or "-"
        replay = bool(result.get("idempotent_replay"))
        logger.info(
            "记消费成功 bill_id=%s swipe_id=%s when=%s request_id=%s replay=%s result=%s",
            card.get("bill_id"),
            swipe_id,
            when,
            request_id,
            replay,
            result,
        )
        messagebox.showinfo(
            "已存在（未重复记账）" if replay else "成功",
            (
                "服务端已存在同一 request_id，未重复写入。\n\n"
                if replay
                else "已记 1 笔消费\n\n"
            )
            + f"银行：{card.get('bank_name') or '-'}\n"
            f"卡名：{card.get('card_name') or '-'}\n"
            f"持卡人：{card.get('person_name') or '-'}\n"
            f"SwipeID：{swipe_id}\n"
            f"时间：{when}",
            parent=self,
        )
        self.status_var.set(f"完成 · 已记 BillID {card.get('bill_id')}")
        # 现场连刷：清空检索，保留 POS，准备下一张
        if not self._is_idle_filter_on():
            self.search_var.set("")
        self.selected_bill_id = None
        self.load_dashboard(restore_bill_id=None)
        self.search_entry.focus_set()

    def _on_submit_fail(self, message: str, request_id: str = "") -> None:
        self._set_busy(False)
        if "结果未知" in message or "请求超时" in message or "连接中断" in message:
            self.status_var.set("结果未知 · 请刷新核对")
            if request_id:
                message += f"\n\n对账用 request_id：{request_id}"
        else:
            self.status_var.set("提交失败")
        logger.error("提交失败展示: %s", message)
        messagebox.showerror("提交失败", message, parent=self)

    def _update_today_cache(self) -> None:
        """根据当前卡片与 POS 列表更新当天刷卡数据缓存及顶栏统计。"""
        raw_swipes = get_today_swipes(self.cards, self.pos_machines)
        self._today_swipes_cache = aggregate_today_swipes(raw_swipes)
        by_pos_map = {p["pos_id"]: p for p in self._today_swipes_cache.get("by_pos", [])}
        self._today_swipes_cache["by_pos_map"] = by_pos_map
        stats = self._today_swipes_cache.get("stats", {})
        pos_count = stats.get("pos_count", 0)
        total_swipes = stats.get("total_swipes", 0)
        self.today_stats_var.set(f"当天刷卡: {pos_count}台机 · {total_swipes}笔")
        if self._today_dialog is not None and self._today_dialog.winfo_exists():
            self._today_dialog.refresh_data()

    # ── repayment ───────────────────────────────────────
    def submit_repayment(self, target_cards: list[dict[str, Any]] | None = None) -> None:
        if self.busy:
            return
        card = target_cards[0] if target_cards else self._selected_card()
        if not card:
            messagebox.showwarning("提示", "请先检索并选中银行卡", parent=self)
            return

        dlg = RepaymentConfirmDialog(self, [card], self.person_bank_funds)
        self.wait_window(dlg)
        if not dlg.result:
            return

        repay_type = dlg.result.get("repayment_type", "full")
        bill_id = int(card["bill_id"])
        logger.info("提交账单还款 bill_id=%s type=%s", bill_id, repay_type)
        self._set_busy(True)
        type_desc = "全额" if repay_type == "full" else "最低"
        self.status_var.set(f"还款提交中… ({type_desc})")

        def work() -> None:
            try:
                self.api.request("POST", "/api/repayments", {"bill_id": bill_id})
            except Exception as exc:
                msg = str(exc)
                logger.error("账单 bill_id=%s 还款失败: %s\n%s", bill_id, msg, traceback.format_exc())
                self.after(0, lambda m=msg: self._on_repayment_fail(m))
                return
            # 还款已写入 API；本地还款类型记录失败不应回滚为“还款失败”。
            try:
                record_repayment_type(bill_id, repay_type, self.config_data)
            except Exception as exc:
                logger.warning("还款类型本地记录失败 bill_id=%s: %s", bill_id, exc)
            self.after(0, lambda: self._on_repayment_ok(card, repay_type))

        threading.Thread(target=work, daemon=True).start()

    def _on_repayment_ok(self, card: dict[str, Any], repayment_type: str = "full") -> None:
        self._set_busy(False)
        p_name = str(card.get("person_name") or "").strip()
        b_name = str(card.get("bank_name") or "").strip()
        db_ok = True
        try:
            if p_name and b_name:
                if repayment_type == "minimum":
                    # 最低还款 -> 资金状态设为低于2K
                    execute_update_person_bank_fund_status(
                        p_name, b_name, "under_2k", card.get("repayment_date"), self.config_data
                    )
                else:
                    # 全额还款 -> 资金状态重置为有钱
                    execute_reset_person_bank_fund_by_repayment(p_name, b_name, self.config_data)

            self.person_bank_funds = fetch_all_person_bank_fund_status(self.config_data)
            self.bank_funds = fetch_all_bank_fund_status(self.config_data)
            self.bill_repayment_types = fetch_repaid_bills_repayment_types(self.config_data)
        except Exception as exc:
            db_ok = False
            logger.warning("还款成功但资金状态刷新失败: %s", exc)
        self.load_dashboard(restore_bill_id=self.selected_bill_id)

        type_text = "全额还款" if repayment_type == "full" else "最低还款"
        fund_hint = "已恢复为【🟢有钱】" if repayment_type == "full" else "已标记为【🟡低于2K】"
        if not db_ok:
            fund_hint = "未更新（数据库不可用）"
        self.status_var.set(f"还款成功 ({type_text}) · BillID {card.get('bill_id')}")
        messagebox.showinfo(
            "还款成功",
            f"账单【{card.get('card_name') or card.get('bill_id')}】已成功记录【{type_text}】！\n持卡人资金状态{fund_hint}。",
            parent=self,
        )

    def _on_repayment_fail(self, message: str) -> None:
        self._set_busy(False)
        self.status_var.set("还款失败")
        messagebox.showerror("还款失败", f"账单还款失败：{message}", parent=self)

    # ── delete bills ────────────────────────────────────
    def submit_delete_bills(self, target_cards: list[dict[str, Any]] | None = None) -> None:
        if self.busy:
            return
        card = target_cards[0] if target_cards else self._selected_card()
        if not card:
            messagebox.showwarning("提示", "请先检索并选中要删除的账单", parent=self)
            return

        if not self._confirm_delete_dialog(card):
            return

        bill_id = int(card["bill_id"])
        logger.info("执行删除/停用账单 bill_id=%s", bill_id)
        self._set_busy(True)
        self.status_var.set("删除账单中…")

        def work() -> None:
            try:
                ok, msg, _count = execute_delete_bills([bill_id], self.config_data)
            except Exception as exc:
                msg = str(exc)
                logger.error("删除账单 bill_id=%s 失败: %s\n%s", bill_id, msg, traceback.format_exc())
                ok = False
            self.after(0, lambda: self._on_delete_done(ok, msg, bill_id))

        threading.Thread(target=work, daemon=True).start()

    def _confirm_delete_dialog(self, card: dict[str, Any]) -> bool:
        lines = [
            "⚠ 高危操作确认：",
            "",
            f"确定要删除账单【{card.get('card_name') or card.get('bill_id')}】吗？",
            "",
            f"持卡人：{card.get('person_name') or '-'}",
            f"银行：{card.get('bank_name') or '-'}",
            f"BillID：{card.get('bill_id')}",
            "",
            "【执行后果】",
            "1. 停用该账单（BillStatus=0，系统看板不再展示该账单）",
            "2. 解除该账单下所有绑定信用卡的关联（释放为自由卡片）",
            "",
            "确认删除吗？",
        ]
        return messagebox.askyesno("确认删除账单", "\n".join(lines), parent=self, default=messagebox.NO)

    def _on_delete_done(self, ok: bool, msg: str, bill_id: int) -> None:
        self._set_busy(False)
        if ok:
            if self.selected_bill_id == bill_id:
                self.selected_bill_id = None

            self.status_var.set("删除成功")
            messagebox.showinfo("删除成功", msg, parent=self)
            self.load_dashboard(restore_bill_id=None)
            self._update_detail()
            self._update_submit_state()
        else:
            self.status_var.set("删除失败")
            messagebox.showerror("删除失败", msg, parent=self)

    def _on_tree_right_click(self, event: tk.Event) -> None:
        """表格右键菜单：支持同名同行换绑卡片、复制卡号/卡名、快速筛选。"""
        row = self.tree.identify_row(event.y)
        if not row:
            return
        bill_id = self._tree_iids.get(row)
        if bill_id is None:
            return
        self.tree.selection_set(row)
        self.tree.focus(row)
        self.selected_bill_id = bill_id
        self._update_detail()
        self._update_submit_state()

        card = self._selected_card()
        if not card:
            return

        menu = tk.Menu(self, tearoff=0)
        repay_label = "💳 记账单还款..."
        delete_label = "🗑️ 删除账单..."
        repay_cmd = lambda c=card: self.submit_repayment([c])
        delete_cmd = lambda c=card: self.submit_delete_bills([c])

        menu.add_command(
            label=repay_label,
            font=ui_font(10, "bold"),
            command=repay_cmd,
        )
        p_name = str(card.get("person_name") or "").strip()
        b_name = str(card.get("bank_name") or "").strip()
        curr_fund = self._get_person_bank_fund_status(p_name, b_name)

        fund_menu = tk.Menu(menu, tearoff=0)
        fund_menu.add_command(
            label=f"{'✔ ' if curr_fund == 'has_money' else '    '}🟢 有钱 (充足/可刷)",
            font=ui_font(10, "bold" if curr_fund == "has_money" else "normal"),
            command=lambda p=p_name, b=b_name: self.update_person_bank_fund(p, b, "has_money"),
        )
        fund_menu.add_command(
            label=f"{'✔ ' if curr_fund == 'under_2k' else '    '}🟡 低于2K (额度紧张)",
            font=ui_font(10, "bold" if curr_fund == "under_2k" else "normal"),
            command=lambda p=p_name, b=b_name: self.update_person_bank_fund(p, b, "under_2k"),
        )
        fund_menu.add_command(
            label=f"{'✔ ' if curr_fund == 'no_money' else '    '}🔴 没钱 (无可用额度)",
            font=ui_font(10, "bold" if curr_fund == "no_money" else "normal"),
            command=lambda p=p_name, b=b_name: self.update_person_bank_fund(p, b, "no_money"),
        )
        menu.add_cascade(
            label=f"💰 资金状态【{p_name} · {b_name}】",
            menu=fund_menu,
            font=ui_font(10),
        )
        menu.add_separator()
        menu.add_command(
            label="🔄 换绑卡片 (同名同行)...",
            font=ui_font(10),
            command=lambda: self.show_rebind_dialog(bill_id),
        )
        menu.add_command(
            label="✏️ 修改卡名...",
            font=ui_font(10),
            command=self._open_edit_card_name_dialog,
        )
        menu.add_command(
            label=delete_label,
            font=ui_font(10),
            command=delete_cmd,
        )
        menu.add_separator()

        card_no = str(card.get("card_no") or "").strip()
        all_nos = card.get("card_nos") or []
        if not card_no and all_nos:
            card_no = str(all_nos[0]).strip()
        if card_no:
            menu.add_command(
                label=f"📋 复制卡号 ({card.get('card_no_last4') or '...'})",
                command=lambda c=card_no: self._copy_to_clip(c, "卡号已复制到剪贴板"),
            )
        card_name = str(card.get("card_name") or "").strip()
        if card_name:
            menu.add_command(
                label="📋 复制卡名",
                command=lambda cn=card_name: self._copy_to_clip(cn, "卡名已复制到剪贴板"),
            )
        person = str(card.get("person_name") or "").strip()
        if person:
            menu.add_command(
                label=f"🔍 仅看持卡人: {person}",
                command=lambda p=person: self._quick_filter_search(p),
            )
        bank = str(card.get("bank_name") or "").strip()
        if bank:
            menu.add_command(
                label=f"🔍 仅看银行: {bank}",
                command=lambda b=bank: self._quick_filter_search(b),
            )

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _open_current_rebind_dialog(self) -> None:
        """从右侧面板按钮打开当前选中账单的换绑弹窗。"""
        if self.selected_bill_id is not None:
            self.show_rebind_dialog(self.selected_bill_id)

    def show_rebind_dialog(self, bill_id: int) -> None:
        """弹出指定账单的换绑卡片对话框。"""
        RebindCardDialog(self, bill_id)

    def _open_edit_card_name_dialog(self) -> None:
        """打开修改当前选中卡片名称的对话框。"""
        card = self._selected_card()
        if not card:
            return
        cc_id = card.get("credit_card_id")
        if not cc_id:
            messagebox.showinfo("提示", "该账单当前未绑定实体信用卡，请先通过「换绑卡片」绑定信用卡后再修改卡名。", parent=self)
            return

        c_nos = card.get("card_nos") or []
        card_no = str(card.get("card_no") or (c_nos[0] if c_nos else ""))
        EditCardNameDialog(
            master=self,
            credit_card_id=int(cc_id),
            current_name=str(card.get("card_name") or ""),
            bank_name=str(card.get("bank_name") or ""),
            person_name=str(card.get("person_name") or ""),
            card_no=card_no,
        )

    def _copy_to_clip(self, text: str, tip: str = "已复制") -> None:
        """复制文本到剪贴板并在状态栏显示提示。"""
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            self._set_status_pill(True)
            self.status_text_var.set(tip)
        except Exception as exc:
            logger.error("复制到剪贴板异常: %s", exc)

    def _quick_filter_search(self, keyword: str) -> None:
        """右键快捷筛选：将搜索框设置为关键词并触发筛选。"""
        self.search_var.set(keyword)
        self._filter_and_display()

    def show_today_swipes_dialog(self) -> None:
        """打开或激活当天刷卡统计与银行明细弹窗。"""
        if self._today_dialog is not None and self._today_dialog.winfo_exists():
            self._today_dialog.lift()
            self._today_dialog.focus_set()
            self._today_dialog.refresh_data()
            return
        self._today_dialog = TodaySwipesDialog(self)


TodaySwipesDialog = SwipeQueryDialog


def enable_high_dpi_awareness() -> None:
    """Windows 系统下开启 High-DPI 缩放感知，提升高分屏清晰度。"""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                import ctypes
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def main() -> None:
    enable_high_dpi_awareness()
    log_path = setup_logging()
    try:
        app = SingleSwipeApp()
        logger.info("进入主循环 log=%s", log_path)
        app.mainloop()
    except Exception:
        logger.exception("程序致命错误")
        raise
    finally:
        logger.info("进程退出")


if __name__ == "__main__":
    main()
