#!/usr/bin/env python3
"""POS 单卡消费 Form：选 POS → 卡号/卡名简易检索 → 确认单笔记消费（POST /api/swipes）。"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import traceback
import tkinter as tk
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "api_base_url": "http://127.0.0.1:8767",
    "window_title": "单卡消费 Form · POS",
    "request_timeout_sec": 30,
    "auto_refresh_sec": 0,
    "last_pos_id": None,
    "last_idle_mode": "off",
    "window_geometry": "1000x680",
    "batch_limit": 50,
}

APP_DISPLAY_NAME = "POS 单卡消费 Form"
DEFAULT_APP_VERSION = "2.1.0"
DEFAULT_RELEASE_SUMMARY = "支持该机 1/2 个月未消费检索 + 结果批量记消费"

# 空闲筛选：从未在该 POS 消费，或距上次该机消费 >= N 天
IDLE_MODES = (
    ("off", "不限（卡号检索）"),
    ("30", "该机 ≥1 个月未消费"),
    ("60", "该机 ≥2 个月未消费"),
)

STATUS_LABELS = {
    "ready": "可刷",
    "repaid": "已还",
    "swiped": "已刷",
}

# 当前会话日志路径（每次启动新建一个文件）
SESSION_LOG_PATH: Path | None = None
logger = logging.getLogger("pos_single_swipe")


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def logs_dir() -> Path:
    path = app_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def setup_logging() -> Path:
    """每次启动写一份独立日志，并同步写 latest.log 方便查看。"""
    global SESSION_LOG_PATH
    logs = logs_dir()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    session_path = logs / f"session-{stamp}.log"
    latest_path = logs / "latest.log"

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG)

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    session_handler = logging.FileHandler(session_path, encoding="utf-8")
    session_handler.setLevel(logging.DEBUG)
    session_handler.setFormatter(fmt)
    root.addHandler(session_handler)

    latest_handler = logging.FileHandler(latest_path, mode="w", encoding="utf-8")
    latest_handler.setLevel(logging.DEBUG)
    latest_handler.setFormatter(fmt)
    root.addHandler(latest_handler)

    console = logging.StreamHandler(sys.stderr)
    console.setLevel(logging.INFO)
    console.setFormatter(fmt)
    root.addHandler(console)

    SESSION_LOG_PATH = session_path
    logger.info("==== 会话开始 ====")
    logger.info("日志文件: %s", session_path)
    logger.info("快捷查看: %s", latest_path)
    logger.info("工作目录: %s", app_dir())
    logger.info("Python: %s", sys.version.replace("\n", " "))
    logger.info("frozen=%s", getattr(sys, "frozen", False))
    return session_path


def open_path_in_explorer(path: Path) -> None:
    """Windows 下打开文件/目录。"""
    try:
        if path.is_file():
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            os.startfile(str(path if path.is_dir() else path.parent))  # type: ignore[attr-defined]
    except OSError as exc:
        logger.exception("打开路径失败: %s", path)
        raise RuntimeError(f"无法打开：{path}\n{exc}") from exc


def _read_first_line(path: Path, fallback: str = "") -> str:
    try:
        if path.is_file():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text.splitlines()[0].strip()
    except OSError:
        pass
    return fallback


def read_app_version() -> str:
    return _read_first_line(app_dir() / "VERSION", DEFAULT_APP_VERSION) or DEFAULT_APP_VERSION


def read_release_summary() -> str:
    return _read_first_line(app_dir() / "RELEASE_SUMMARY", DEFAULT_RELEASE_SUMMARY) or DEFAULT_RELEASE_SUMMARY


def config_path() -> Path:
    return app_dir() / "config.json"


def load_config() -> dict[str, Any]:
    data = dict(DEFAULT_CONFIG)
    path = config_path()
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data.update(raw)
        except (OSError, json.JSONDecodeError):
            pass
    return data


def save_config(data: dict[str, Any]) -> None:
    path = config_path()
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def digits_only(value: Any) -> str:
    return re.sub(r"\D+", "", str(value or ""))


def normalize_query(value: str) -> str:
    return (value or "").strip().lower()


class ApiClient:
    def __init__(self, base_url: str, timeout: float) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def request(self, method: str, path: str, body: dict | None = None) -> Any:
        url = f"{self.base_url}{path}"
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        body_preview = ""
        if body is not None:
            try:
                body_preview = json.dumps(body, ensure_ascii=False)
            except (TypeError, ValueError):
                body_preview = str(body)
        logger.info("API → %s %s body=%s", method, url, body_preview or "-")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                logger.debug("API ← %s %s status=%s bytes=%s", method, path, resp.status, len(raw))
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                payload = json.loads(exc.read().decode("utf-8"))
                detail = payload.get("detail") or payload.get("message") or str(payload)
            except Exception:
                detail = str(exc.reason)
            logger.error("API HTTP 错误 %s %s → %s: %s", method, path, exc.code, detail)
            raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            logger.error("API 连接失败 %s %s → %s", method, url, exc.reason)
            raise RuntimeError(f"无法连接 API：{exc.reason}") from exc
        except Exception:
            logger.exception("API 请求异常 %s %s", method, url)
            raise


class SingleSwipeApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.config_data = load_config()
        self.app_version = read_app_version()
        self.release_summary = read_release_summary()
        self.api = ApiClient(
            str(self.config_data.get("api_base_url") or DEFAULT_CONFIG["api_base_url"]),
            float(self.config_data.get("request_timeout_sec") or 30),
        )
        base_title = str(self.config_data.get("window_title") or DEFAULT_CONFIG["window_title"])
        self.title(f"{base_title}  v{self.app_version}")
        self.geometry(str(self.config_data.get("window_geometry") or DEFAULT_CONFIG["window_geometry"]))
        self.minsize(820, 560)

        self.pos_machines: list[dict[str, Any]] = []
        self.cards: list[dict[str, Any]] = []
        last_pos = self.config_data.get("last_pos_id")
        self.selected_pos_id: int | None = int(last_pos) if last_pos is not None else None
        self.selected_bill_id: int | None = None
        self.checked_bill_ids: set[int] = set()
        self.batch_limit = int(self.config_data.get("batch_limit") or 50)
        self._pos_tile_buttons: dict[int, Any] = {}
        self._tree_iids: dict[str, int] = {}  # card leaf iid -> bill_id
        self._auto_job: str | None = None
        self._connected = False
        self.busy = False
        self._search_job: str | None = None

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
        self.pos_meta_var = tk.StringVar(value="点击磁贴选择 POS")
        self.result_title_var = tk.StringVar(value="③ 检索结果")
        self.detail_var = tk.StringVar(value="请选择 POS，并输入卡号/卡名检索")
        self.summary_var = tk.StringVar(value="未选中卡片")
        self.auto_refresh_var = tk.IntVar(value=int(self.config_data.get("auto_refresh_sec") or 0))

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

    # ── UI ──────────────────────────────────────────────
    def _build_ui(self) -> None:
        pad = {"padx": 10, "pady": 6}
        style = ttk.Style(self)
        try:
            style.configure("Treeview", rowheight=32)
            style.configure("Primary.TButton", padding=(14, 8))
            style.configure("Version.TLabel", foreground="#64748b", font=("Segoe UI", 9))
            style.configure("VersionStrong.TLabel", foreground="#334155", font=("Segoe UI", 9, "bold"))
            style.configure("Detail.TLabel", foreground="#0f172a", font=("Segoe UI", 11))
            style.configure("Search.TEntry", padding=6)
        except tk.TclError:
            pass

        version_row = ttk.Frame(self)
        version_row.pack(fill="x", padx=10, pady=(8, 0))
        ttk.Label(version_row, text=f"v{self.app_version}", style="VersionStrong.TLabel").pack(side="left")
        ttk.Label(version_row, text="·", style="Version.TLabel").pack(side="left", padx=6)
        ttk.Label(version_row, text=self.release_summary, style="Version.TLabel").pack(
            side="left", fill="x", expand=True
        )

        top = ttk.Frame(self)
        top.pack(fill="x", **pad)
        ttk.Label(top, text="API").pack(side="left")
        self.api_entry = ttk.Entry(top, width=34)
        self.api_entry.insert(0, self.api.base_url)
        self.api_entry.pack(side="left", padx=(6, 6))
        ttk.Button(top, text="刷新 F5", command=self.refresh_all).pack(side="left")
        ttk.Button(top, text="保存配置", command=self._save_prefs_clicked).pack(side="left", padx=(6, 0))
        ttk.Button(top, text="打开日志", command=self._open_log_clicked).pack(side="left", padx=(6, 0))
        ttk.Label(top, text="自动刷新").pack(side="left", padx=(12, 4))
        auto = ttk.Combobox(
            top,
            width=8,
            state="readonly",
            values=["关", "30秒", "60秒", "120秒"],
        )
        auto.pack(side="left")
        sec = int(self.auto_refresh_var.get() or 0)
        auto.set({0: "关", 30: "30秒", 60: "60秒", 120: "120秒"}.get(sec, "关"))
        auto.bind("<<ComboboxSelected>>", lambda _e: self._on_auto_refresh_changed(auto.get()))
        self.auto_combo = auto
        ttk.Label(top, textvariable=self.status_var).pack(side="left", padx=(12, 0))

        # ① POS 看板：对齐 Web「按品牌分区 + 彩色磁贴」（非列表）
        pos_panel = ttk.LabelFrame(self, text="① 按机器查询 · POS 看板（品牌分区 / 磁贴）")
        pos_panel.pack(fill="x", padx=10, pady=(6, 0))
        pos_head = ttk.Frame(pos_panel)
        pos_head.pack(fill="x", padx=10, pady=(8, 4))
        ttk.Label(pos_head, text="按机器查询", font=("Segoe UI", 10, "bold")).pack(side="left")
        ttk.Label(pos_head, textvariable=self.pos_meta_var, foreground="#64748b").pack(side="left", padx=(12, 0))
        ttk.Label(pos_head, text="品牌").pack(side="right", padx=(8, 0))
        self.brand_filter = tk.StringVar(value="全部品牌")
        self.brand_combo = ttk.Combobox(pos_head, textvariable=self.brand_filter, state="readonly", width=14)
        self.brand_combo.pack(side="right")
        self.brand_combo.bind("<<ComboboxSelected>>", lambda _e: self._render_pos_board())

        # 可滚动磁贴区
        pos_canvas_wrap = ttk.Frame(pos_panel)
        pos_canvas_wrap.pack(fill="x", padx=6, pady=(0, 8))
        self.pos_canvas = tk.Canvas(pos_canvas_wrap, height=168, highlightthickness=0, bg="#f8fafc")
        self.pos_hscroll = ttk.Scrollbar(pos_canvas_wrap, orient="horizontal", command=self.pos_canvas.xview)
        self.pos_canvas.configure(xscrollcommand=self.pos_hscroll.set)
        self.pos_hscroll.pack(side="bottom", fill="x")
        self.pos_canvas.pack(side="top", fill="x")
        self.pos_board = ttk.Frame(self.pos_canvas)
        self._pos_board_window = self.pos_canvas.create_window((0, 0), window=self.pos_board, anchor="nw")
        self.pos_board.bind(
            "<Configure>",
            lambda _e: self.pos_canvas.configure(scrollregion=self.pos_canvas.bbox("all")),
        )
        self._pos_tile_buttons: dict[int, tk.Button] = {}

        # 下方：筛选 + 卡列表 + 操作
        right_wrap = ttk.Frame(self)
        right_wrap.pack(fill="both", expand=True, padx=10, pady=6)

        search_row = ttk.LabelFrame(right_wrap, text="② 检索 / 该机未消费 / 分组")
        search_row.pack(fill="x", **pad)
        idle_inner = ttk.Frame(search_row)
        idle_inner.pack(fill="x", padx=8, pady=(8, 0))
        ttk.Label(idle_inner, text="空闲").pack(side="left")
        for key, label in IDLE_MODES:
            ttk.Radiobutton(
                idle_inner,
                text=label,
                value=key,
                variable=self.idle_mode,
                command=self._on_idle_mode_changed,
            ).pack(side="left", padx=(6, 0))
        group_inner = ttk.Frame(search_row)
        group_inner.pack(fill="x", padx=8, pady=(4, 0))
        ttk.Label(group_inner, text="账单组").pack(side="left")
        for key, label in (("all", "全部"), ("1", "G1"), ("2", "G2"), ("3", "G3")):
            ttk.Radiobutton(
                group_inner,
                text=label,
                value=key,
                variable=self.bill_group_filter,
                command=self._on_group_filter_changed,
            ).pack(side="left", padx=(6, 0))
        ttk.Label(group_inner, text="  展示分组").pack(side="left", padx=(12, 0))
        self.group_by_combo = ttk.Combobox(
            group_inner,
            state="readonly",
            width=12,
            values=["账单组 G1-3", "按银行", "按持卡人", "不分组"],
        )
        self.group_by_combo.pack(side="left", padx=(6, 0))
        _gmap = {"bill_group": "账单组 G1-3", "bank": "按银行", "person": "按持卡人", "none": "不分组"}
        self.group_by_combo.set(_gmap.get(self.card_group_by.get(), "账单组 G1-3"))
        self.group_by_combo.bind("<<ComboboxSelected>>", self._on_group_by_changed)
        s_inner = ttk.Frame(search_row)
        s_inner.pack(fill="x", padx=8, pady=8)
        ttk.Label(s_inner, text="关键字").pack(side="left")
        self.search_entry = ttk.Entry(s_inner, textvariable=self.search_var, width=22, style="Search.TEntry")
        self.search_entry.pack(side="left", padx=(8, 8), ipady=4)
        ttk.Button(s_inner, text="搜索", command=self._apply_search_now).pack(side="left")
        ttk.Button(s_inner, text="清空", command=self._clear_search).pack(side="left", padx=(6, 0))
        ttk.Button(s_inner, text="全选当前组", command=self._select_all_visible).pack(side="left", padx=(10, 0))
        ttk.Button(s_inner, text="清空勾选", command=self._clear_checks).pack(side="left", padx=(6, 0))
        self.search_var.trace_add("write", lambda *_: self._schedule_search())

        body = ttk.Frame(right_wrap)
        body.pack(fill="both", expand=True, **pad)

        list_frame = ttk.LabelFrame(body, text=self.result_title_var.get())
        self.list_frame = list_frame
        list_frame.pack(side="left", fill="both", expand=True)
        columns = ("check", "bank", "card", "last4", "idle", "person", "status", "bill")
        self.tree = ttk.Treeview(list_frame, columns=columns, show="tree headings", selectmode="browse")
        headings = {
            "check": "选",
            "bank": "银行",
            "card": "卡名",
            "last4": "尾号",
            "idle": "该机空闲",
            "person": "持卡人",
            "status": "状态",
            "bill": "BillID",
        }
        widths = {
            "check": 36,
            "bank": 90,
            "card": 110,
            "last4": 56,
            "idle": 80,
            "person": 64,
            "status": 48,
            "bill": 54,
        }
        self.tree.heading("#0", text="分组")
        self.tree.column("#0", width=88, minwidth=60)
        for col in columns:
            self.tree.heading(col, text=headings[col])
            self.tree.column(
                col,
                width=widths[col],
                anchor="center" if col in ("check", "status", "bill", "last4", "idle") else "w",
                minwidth=32,
            )
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        scroll.pack(side="right", fill="y", padx=(0, 8), pady=8)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<Double-1>", self._on_tree_double)
        self.tree.bind("<space>", self._on_tree_space)
        self.tree.tag_configure("repaid", foreground="#b45309")
        self.tree.tag_configure("swiped", foreground="#6b7280")
        self.tree.tag_configure("ready", foreground="#047857")
        self.tree.tag_configure("group", foreground="#475569")

        detail_frame = ttk.LabelFrame(body, text="④ 操作")
        detail_frame.pack(side="right", fill="y", padx=(10, 0))
        detail_frame.configure(width=280)
        detail_inner = ttk.Frame(detail_frame)
        detail_inner.pack(fill="both", expand=True, padx=12, pady=12)
        ttk.Label(detail_inner, textvariable=self.detail_var, style="Detail.TLabel", wraplength=260, justify="left").pack(
            anchor="nw", fill="x"
        )
        ttk.Separator(detail_inner, orient="horizontal").pack(fill="x", pady=12)
        self.submit_btn = ttk.Button(
            detail_inner,
            text="确认记消费 (Enter)",
            style="Primary.TButton",
            command=self.submit_swipe,
            state="disabled",
        )
        self.submit_btn.pack(fill="x", pady=(0, 8))
        self.batch_btn = ttk.Button(
            detail_inner,
            text="批量记消费（勾选）",
            style="Primary.TButton",
            command=self.submit_batch,
            state="disabled",
        )
        self.batch_btn.pack(fill="x", pady=(0, 8))
        ttk.Button(detail_inner, text="取消选中/勾选", command=self._clear_selection).pack(fill="x")

        bottom = ttk.Frame(self)
        bottom.pack(fill="x", **pad)
        ttk.Label(bottom, textvariable=self.summary_var).pack(side="left")
        hint = ttk.Label(
            bottom,
            text="F5 刷新 · 空格勾选 · Ctrl+A 全选 · Enter 提交 · Esc 清空",
            foreground="#6b7280",
        )
        hint.pack(side="right")

        self.bind("<F5>", lambda _e: self.refresh_all())
        self.bind("<Return>", self._on_enter)
        self.bind("<Escape>", self._on_escape)
        self.bind("<Control-a>", self._on_ctrl_a)
        self.bind("<Control-A>", self._on_ctrl_a)
        self.search_entry.focus_set()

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
            self.batch_btn.configure(state="disabled")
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
        self.checked_bill_ids.clear()
        self.selected_bill_id = None
        self._persist_prefs()
        self._render_results(auto_select_first=False)
        self._update_detail()

    def _on_group_filter_changed(self) -> None:
        logger.info("账单组筛选 g=%s", self.bill_group_filter.get())
        self.checked_bill_ids.clear()
        self._persist_prefs()
        self._render_results(auto_select_first=False)

    def _on_group_by_changed(self, _event: Any = None) -> None:
        label = self.group_by_combo.get()
        mapping = {
            "账单组 G1-3": "bill_group",
            "按银行": "bank",
            "按持卡人": "person",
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

    def _render_pos_board(self) -> None:
        """Web 风格：品牌 lane + 彩色 POS 磁贴。"""
        for child in self.pos_board.winfo_children():
            child.destroy()
        self._pos_tile_buttons.clear()

        brand_filter = self.brand_filter.get() or "全部品牌"
        groups = self._group_pos_by_brand()
        brands = ["全部品牌"] + [b for b, _ in groups]
        self.brand_combo["values"] = brands
        if brand_filter not in brands:
            self.brand_filter.set("全部品牌")
            brand_filter = "全部品牌"

        if not groups:
            ttk.Label(self.pos_board, text="没有启用的 POS 机", foreground="#94a3b8").pack(padx=12, pady=24)
            self.pos_canvas.configure(scrollregion=self.pos_canvas.bbox("all") or (0, 0, 0, 0))
            return

        # 横向排列各品牌分区（对齐 Web pos-brand-lanes）
        lane_row = ttk.Frame(self.pos_board)
        lane_row.pack(fill="x", padx=4, pady=4)

        col = 0
        for brand, machines in groups:
            if brand_filter != "全部品牌" and brand != brand_filter:
                continue
            lane = tk.Frame(
                lane_row,
                bg="#ffffff",
                highlightbackground="#e2e8f0",
                highlightthickness=1,
                padx=8,
                pady=6,
            )
            lane.grid(row=0, column=col, sticky="n", padx=6, pady=2)
            col += 1

            head = tk.Frame(lane, bg="#ffffff")
            head.pack(fill="x")
            tk.Label(
                head,
                text=brand,
                font=("Segoe UI", 10, "bold"),
                fg="#0f172a",
                bg="#ffffff",
            ).pack(side="left")
            tk.Label(
                head,
                text=f"{len(machines)} 台",
                font=("Segoe UI", 9),
                fg="#64748b",
                bg="#ffffff",
            ).pack(side="right")

            mosaic = tk.Frame(lane, bg="#ffffff")
            mosaic.pack(fill="x", pady=(6, 0))

            # 每行最多 3 个磁贴，类似 Web mosaic
            for idx, pos in enumerate(machines):
                r, c = divmod(idx, 3)
                self._build_pos_tile(mosaic, pos, r, c)

        self.pos_board.update_idletasks()
        self.pos_canvas.configure(scrollregion=self.pos_canvas.bbox("all") or (0, 0, 0, 0))

    def _build_pos_tile(self, parent: tk.Misc, pos: dict[str, Any], row: int, col: int) -> None:
        pos_id = int(pos["id"])
        selected = self.selected_pos_id == pos_id
        bg, border = self._machine_colors(pos.get("appearance"))
        if selected:
            border = "#047857"
            relief = "solid"
            bd = 3
        else:
            relief = "solid"
            bd = 1

        name = str(pos.get("name") or f"POS#{pos_id}")
        brand = self._brand_name(pos)
        holder = self._holder_name(pos)
        settle = str(pos.get("settlement_bank") or pos.get("account") or "未填结算")
        digits = re.sub(r"\D+", "", str(pos.get("account") or pos.get("holder_phone") or ""))
        tail = digits[-4:] if len(digits) >= 4 else ""
        account_label = f"{settle}" + (f" · {tail}" if tail else "")

        # 磁贴：三行文字，外观色底（对齐 Web tile）
        tile = tk.Frame(parent, bg=bg, highlightbackground=border, highlightthickness=bd, padx=8, pady=6)
        tile.grid(row=row, column=col, padx=4, pady=4, sticky="nsew")
        parent.grid_columnconfigure(col, weight=1, minsize=148)

        lbl_name = tk.Label(
            tile,
            text=name[:16],
            font=("Segoe UI", 10, "bold"),
            fg="#0f172a",
            bg=bg,
            anchor="w",
            justify="left",
        )
        lbl_name.pack(fill="x")
        lbl_meta = tk.Label(
            tile,
            text=f"{brand} · {holder}"[:22],
            font=("Segoe UI", 8),
            fg="#475569",
            bg=bg,
            anchor="w",
        )
        lbl_meta.pack(fill="x")
        lbl_acc = tk.Label(
            tile,
            text=account_label[:24],
            font=("Segoe UI", 8),
            fg="#64748b",
            bg=bg,
            anchor="w",
        )
        lbl_acc.pack(fill="x")

        def on_click(_e: Any = None, pid: int = pos_id) -> None:
            self._select_pos(pid)

        for w in (tile, lbl_name, lbl_meta, lbl_acc):
            w.bind("<Button-1>", on_click)
            w.configure(cursor="hand2")
        self._pos_tile_buttons[pos_id] = tile  # type: ignore[assignment]

    def _select_pos(self, pos_id: int) -> None:
        if self.selected_pos_id == pos_id:
            return
        self.selected_pos_id = pos_id
        self.selected_bill_id = None
        self.checked_bill_ids.clear()
        logger.info("选择 POS id=%s (tile)", pos_id)
        self._update_pos_meta()
        self._highlight_pos_tiles()
        self._persist_prefs()
        self.load_dashboard()

    def _highlight_pos_tiles(self) -> None:
        """只更新边框高亮，不重建看板（避免闪烁/重入）。"""
        for pos_id, tile in list(self._pos_tile_buttons.items()):
            try:
                selected = self.selected_pos_id == pos_id
                pos = next((p for p in self.pos_machines if int(p["id"]) == pos_id), None)
                bg, border = self._machine_colors(pos.get("appearance") if pos else None)
                tile.configure(
                    highlightbackground="#047857" if selected else border,
                    highlightthickness=3 if selected else 1,
                    bg=bg,
                )
                for child in tile.winfo_children():
                    if isinstance(child, tk.Label):
                        child.configure(bg=bg)
            except tk.TclError:
                pass

    def _render_pos_tree(self) -> None:
        """兼容旧调用名 → 磁贴看板。"""
        self._render_pos_board()

    def _update_pos_meta(self) -> None:
        pos = next((p for p in self.pos_machines if int(p["id"]) == self.selected_pos_id), None)
        if not pos:
            self.pos_meta_var.set("点击下方磁贴选择 POS")
            return
        brand = self._brand_name(pos)
        holder = self._holder_name(pos)
        bank = pos.get("settlement_bank") or pos.get("account") or "-"
        self.pos_meta_var.set(f"当前：{pos.get('name')} · {brand} · {holder} · 结算 {bank}")

    def _selected_pos_label(self) -> str:
        pos = next((p for p in self.pos_machines if int(p["id"]) == self.selected_pos_id), None)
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
        self.pos_machines = list(pos_list or [])
        name = version.get("name") or "API"
        ver = version.get("version") or "?"
        port = version.get("port") or ""
        api_summary = (version.get("summary") or "").strip()
        status = f"已连接 · {name} v{ver}" + (f" · :{port}" if port else "")
        if api_summary:
            status = f"{status} · {api_summary}"
        self.status_var.set(status)
        logger.info(
            "连接成功 name=%s version=%s port=%s pos_count=%s summary=%s",
            name,
            ver,
            port,
            len(self.pos_machines),
            api_summary or "-",
        )

        self._render_pos_tree()
        target_id = self.selected_pos_id
        exists = target_id is not None and any(int(p["id"]) == int(target_id) for p in self.pos_machines)
        if exists:
            self._update_pos_meta()
            self.load_dashboard(restore_bill_id=self.selected_bill_id)
            return
        if self.pos_machines:
            # 默认选第一台（按品牌排序后第一台）
            first = self._group_pos_by_brand()[0][1][0]
            self.selected_pos_id = int(first["id"])
            self._update_pos_meta()
            self._render_pos_tree()
            self._persist_prefs()
            self.load_dashboard()
        else:
            self.pos_meta_var.set("无可用 POS")
            self.summary_var.set("无可用 POS")

    def _on_refresh_fail(self, message: str) -> None:
        self._connected = False
        self.status_var.set(f"未连接 · {message}")
        logger.warning("连接失败展示: %s", message)
        self.pos_machines = []
        self.cards = []
        self._render_pos_tree()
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
                self.after(0, lambda d=data, b=restore_bill_id: self._on_dashboard(d, b))
            except Exception as exc:
                msg = str(exc)
                logger.error("加载看板失败: %s\n%s", msg, traceback.format_exc())
                self.after(0, lambda m=msg: messagebox.showerror("加载失败", m, parent=self))

        threading.Thread(target=work, daemon=True).start()

    def _on_dashboard(self, data: dict, restore_bill_id: int | None) -> None:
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
        pos = next((p for p in self.pos_machines if int(p["id"]) == self.selected_pos_id), None)
        if pos:
            self.pos_meta_var.set(
                f"当前：{pos.get('name')} · {self._brand_name(pos)} · {self._holder_name(pos)} · "
                f"可刷约 {ready}"
            )
        else:
            self.pos_meta_var.set(f"可刷约 {ready}")

        if restore_bill_id is not None and any(int(c["bill_id"]) == int(restore_bill_id) for c in self.cards):
            self.selected_bill_id = int(restore_bill_id)
        elif self.selected_bill_id is not None and not any(
            int(c["bill_id"]) == int(self.selected_bill_id) for c in self.cards
        ):
            self.selected_bill_id = None

        self._render_results()
        self._update_detail()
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
        if getattr(self, 'list_frame', None) is not None:
            try:
                self.list_frame.configure(text=text)
            except tk.TclError:
                pass

    def _apply_search_now(self) -> None:
        self._search_job = None
        self._render_results(auto_select_first=True)

    def _clear_search(self) -> None:
        self.search_var.set("")
        self.selected_bill_id = None
        self._render_results()
        self._update_detail()
        self.search_entry.focus_set()

    def _card_idle_ok(self, card: dict[str, Any]) -> bool:
        """该机未消费筛选：从未刷过该 POS，或空闲天数 >= 阈值。"""
        threshold = self._idle_days_threshold()
        if threshold is None:
            return True
        idle = card.get("pos_idle_days")
        if idle is None:
            return True  # 从未在该机消费
        try:
            return int(idle) >= threshold
        except (TypeError, ValueError):
            return True

    def _format_idle(self, card: dict[str, Any]) -> str:
        idle = card.get("pos_idle_days")
        last = card.get("pos_last_swipe_at")
        if idle is None and not last:
            return "从未"
        if idle is None:
            return "-"
        days = int(idle)
        if days >= 60:
            return f"{days}天(~{days // 30}月)"
        return f"{days}天"

    def _card_search_score(self, card: dict[str, Any], query: str) -> int | None:
        """返回匹配分（越大越靠前）；不匹配返回 None。无查询时返回 0。

        卡号说明：
        - Bill.CardName 多为产品名（如「大莱白金卡」），不一定含数字
        - 真实卡号来自 API 的 card_no / card_nos / card_no_last4(s)（CreditCard 表）
        """
        q = normalize_query(query)
        if not q:
            return 0

        card_name = str(card.get("card_name") or "")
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

        name_l = card_name.lower()
        bank_l = bank.lower()
        person_l = person.lower()
        company_l = company.lower()
        q_digits = digits_only(q)
        name_digits = digits_only(card_name)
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
                if q_digits == last4 or (len(q_digits) == 4 and q_digits == last4):
                    score = max(score, 1040)
                elif last4.endswith(q_digits) and len(q_digits) >= 3:
                    score = max(score, 900)

        # 卡名 CardName
        if q == name_l:
            score = max(score, 1000)
        elif q_digits and name_digits and name_digits == q_digits:
            pure = name_digits == card_name.strip() or name_l == q_digits
            score = max(score, 980 if pure else 860)
        if name_l.startswith(q) and q:
            score = max(score, 920)
        if q_digits and name_digits.startswith(q_digits) and len(q_digits) >= 2:
            score = max(score, 900 if name_digits == q_digits else 880)
        if q and q in name_l:
            score = max(score, 800)
        if q_digits and len(q_digits) >= 2 and q_digits in name_digits:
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
        hay = f"{bank_l} {name_l} {person_l} {bill_id} {company_l} {best_last4}"
        if score == 0 and q in hay:
            score = 200

        return score if score > 0 else None

    def _card_group_ok(self, card: dict[str, Any]) -> bool:
        g_filter = self.bill_group_filter.get()
        if g_filter == "all":
            return True
        try:
            return int(card.get("bill_group") or 1) == int(g_filter)
        except (TypeError, ValueError):
            return g_filter == "1"

    def _matched_cards(self) -> list[dict[str, Any]]:
        q = self.search_var.get()
        scored: list[tuple[int, dict[str, Any]]] = []
        for card in self.cards:
            if not self._card_idle_ok(card):
                continue
            if not self._card_group_ok(card):
                continue
            score = self._card_search_score(card, q)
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

        if self.selected_pos_id is None:
            self._set_result_title("③ 检索结果 · 请先选择 POS")
            self.summary_var.set("请选择 POS")
            self._update_submit_state()
            return

        query = (self.search_var.get() or "").strip()
        idle_on = self._is_idle_filter_on()
        threshold = self._idle_days_threshold()
        matched = self._matched_cards()

        # 无空闲筛选时：无关键字不刷全表，防误点
        if not idle_on and not query:
            self._set_result_title(f"③ 检索结果 · 输入卡号/卡名开始检索（库内 {len(self.cards)} 张）")
            self.summary_var.set("请输入卡号/卡名，或切换「该机未消费」筛选")
            self.selected_bill_id = None
            self._update_detail()
            self._update_submit_state()
            return

        # 勾选集只保留仍可见的
        visible_ids = {int(c["bill_id"]) for c in matched}
        self.checked_bill_ids = {i for i in self.checked_bill_ids if i in visible_ids}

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
                checked = "☑" if bill_id in self.checked_bill_ids else "☐"
                gtag = f"G{int(card.get('bill_group') or 1)}"
                iid = self.tree.insert(
                    parent,
                    "end",
                    text=gtag if self.card_group_by.get() == "none" else "",
                    values=(
                        checked,
                        card.get("bank_name") or "",
                        card.get("card_name") or f"#{bill_id}",
                        last4 or "-",
                        self._format_idle(card),
                        card.get("person_name") or "",
                        STATUS_LABELS.get(status, status),
                        bill_id,
                    ),
                    tags=(status,),
                )
                self._tree_iids[iid] = bill_id

        g_label = self.bill_group_filter.get()
        g_txt = f"· 组{g_label.upper()}" if g_label != "all" else ""
        if idle_on:
            self._set_result_title(
                f"③ 该机≥{threshold}天未消费{g_txt} · 命中 {len(matched)} / 库内 {len(self.cards)}"
            )
            self.summary_var.set(
                f"命中 {len(matched)} 张 · 已勾选 {len(self.checked_bill_ids)} · 可批量记消费"
            )
        else:
            self._set_result_title(f"③ 检索结果{g_txt} · 命中 {len(matched)} 张（库内 {len(self.cards)}）")
            self.summary_var.set(
                f"命中 {len(matched)} 张 · 已勾选 {len(self.checked_bill_ids)} · 可单笔或批量"
            )
        logger.debug(
            "检索 q=%r idle=%s matched=%s checked=%s cards=%s",
            query,
            threshold,
            len(matched),
            len(self.checked_bill_ids),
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
            # 点到分组节点：可选中该组全部叶子用于批量
            return
        self.selected_bill_id = bill_id
        self._update_detail()
        self._update_submit_state()

    def _toggle_check(self, iid: str) -> None:
        # 分组节点：切换组内全部
        if iid not in self._tree_iids:
            children = self.tree.get_children(iid)
            leaf_ids = [self._tree_iids[c] for c in children if c in self._tree_iids]
            if not leaf_ids:
                return
            all_on = all(b in self.checked_bill_ids for b in leaf_ids)
            if all_on:
                for b in leaf_ids:
                    self.checked_bill_ids.discard(b)
            else:
                for b in leaf_ids:
                    if len(self.checked_bill_ids) >= self.batch_limit:
                        break
                    self.checked_bill_ids.add(b)
            self._render_results()
            return
        bill_id = self._tree_iids.get(iid)
        if bill_id is None:
            return
        if bill_id in self.checked_bill_ids:
            self.checked_bill_ids.discard(bill_id)
        else:
            if len(self.checked_bill_ids) >= self.batch_limit:
                messagebox.showwarning("提示", f"单批最多勾选 {self.batch_limit} 张", parent=self)
                return
            self.checked_bill_ids.add(bill_id)
        vals = list(self.tree.item(iid, "values"))
        if vals:
            vals[0] = "☑" if bill_id in self.checked_bill_ids else "☐"
            self.tree.item(iid, values=vals)
        self.tree.selection_set(iid)
        self.tree.focus(iid)
        self.selected_bill_id = bill_id
        self._update_detail()
        self._update_submit_state()
        n = len(self.checked_bill_ids)
        self.summary_var.set(f"已勾选 {n} 张 · 上限 {self.batch_limit}")

    def _on_tree_click(self, event: tk.Event) -> str | None:
        row = self.tree.identify_row(event.y)
        col = self.tree.identify_column(event.x)
        if not row:
            return None
        # tree 列 #0=分组, #1=选 ...
        if col in ("#1",):
            self._toggle_check(row)
            return "break"
        # 点分组标题的「选」也可：点 group 行任意处 shift 不处理
        if row not in self._tree_iids and col == "#0":
            return None
        return None

    def _on_tree_double(self, _event: tk.Event) -> str | None:
        if self._is_idle_filter_on() and self.checked_bill_ids:
            self.submit_batch()
        else:
            self.submit_swipe()
        return "break"

    def _on_tree_space(self, _event: tk.Event) -> str | None:
        focus = self.tree.focus() or (self.tree.selection()[0] if self.tree.selection() else "")
        if focus:
            self._toggle_check(focus)
        return "break"

    def _select_all_visible(self) -> None:
        visible = self._matched_cards()
        if not self._is_idle_filter_on() and not (self.search_var.get() or "").strip():
            messagebox.showinfo("提示", "请先检索或开启「该机未消费」筛选", parent=self)
            return
        ids = [int(c["bill_id"]) for c in visible][: self.batch_limit]
        self.checked_bill_ids = set(ids)
        self._render_results()
        logger.info("全选当前 %s 张", len(self.checked_bill_ids))

    def _clear_checks(self) -> None:
        self.checked_bill_ids.clear()
        self._render_results()

    def _selected_card(self) -> dict[str, Any] | None:
        if self.selected_bill_id is None:
            return None
        return next((c for c in self.cards if int(c["bill_id"]) == int(self.selected_bill_id)), None)

    def _update_detail(self) -> None:
        card = self._selected_card()
        if not card:
            self.detail_var.set(
                "请检索并点选一张卡\n\n"
                "· 卡号尾号 / 卡名检索\n"
                "· 或选「该机 1/2 个月未消费」\n"
                "· 勾选多张可批量记消费"
            )
            return
        status = card.get("status") or "ready"
        last4s = card.get("card_no_last4s") or []
        last4_text = card.get("card_no_last4") or (", ".join(last4s[:6]) if last4s else "-")
        lines = [
            f"{card.get('bank_name') or '-'}",
            f"卡名：{card.get('card_name') or '-'}",
            f"卡号：{card.get('card_no_masked') or '-'}",
            f"尾号：{last4_text}",
            f"持卡人：{card.get('person_name') or '-'}",
            f"BillID：{card.get('bill_id')}",
            f"状态：{STATUS_LABELS.get(status, status)}",
            f"该机空闲：{self._format_idle(card)}",
            f"该机上次：{card.get('pos_last_swipe_at') or '从未'}",
            f"账单日：{card.get('bill_day') or '-'}",
            f"周期：{card.get('bill_cycle_label') or '-'}",
            f"还款：{card.get('repayment_left_label') or card.get('repayment_date_label') or '-'}",
            f"建议：{card.get('advice') or '-'}",
        ]
        if self.checked_bill_ids:
            lines.append("")
            lines.append(f"已勾选批量：{len(self.checked_bill_ids)} 张")
        if self.selected_pos_id is not None:
            lines.append("")
            lines.append(f"目标 POS：{self._selected_pos_label()}")
        self.detail_var.set("\n".join(lines))

    def _update_submit_state(self) -> None:
        if self.busy:
            self.submit_btn.configure(state="disabled")
            self.batch_btn.configure(state="disabled")
            return
        single_ok = self._connected and self.selected_pos_id is not None and self._selected_card() is not None
        batch_ok = self._connected and self.selected_pos_id is not None and len(self.checked_bill_ids) > 0
        self.submit_btn.configure(state="normal" if single_ok else "disabled")
        self.batch_btn.configure(state="normal" if batch_ok else "disabled")

    def _clear_selection(self) -> None:
        self.selected_bill_id = None
        self.checked_bill_ids.clear()
        self.tree.selection_remove(self.tree.selection())
        self._render_results()
        self._update_detail()
        self._update_submit_state()
        self.search_entry.focus_set()

    # ── keyboard ────────────────────────────────────────
    def _on_ctrl_a(self, _event: tk.Event) -> str | None:
        self._select_all_visible()
        return "break"

    def _on_enter(self, _event: tk.Event) -> str | None:
        focus = self.focus_get()
        if focus is self.api_entry:
            self.refresh_all()
            return "break"
        if self.checked_bill_ids and (self._is_idle_filter_on() or focus is not self.search_entry):
            # 有勾选时优先批量（空闲模式或非搜索框焦点）
            if focus is not self.search_entry or self._is_idle_filter_on():
                if focus is not self.search_entry:
                    self.submit_batch()
                    return "break"
        if focus is self.search_entry:
            query = (self.search_var.get() or "").strip()
            matched = self._matched_cards() if (query or self._is_idle_filter_on()) else []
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
            if self.checked_bill_ids:
                self.submit_batch()
                return "break"
            if self._selected_card() is not None:
                self.submit_swipe()
                return "break"
            self._apply_search_now()
            return "break"
        if self.checked_bill_ids:
            self.submit_batch()
            return "break"
        if self._selected_card() is not None:
            self.submit_swipe()
            return "break"
        return None

    def _on_escape(self, _event: tk.Event) -> str | None:
        if self.checked_bill_ids:
            self._clear_checks()
            return "break"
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
        if not self._confirm_dialog(card):
            return

        bill_id = int(card["bill_id"])
        pos_id = int(self.selected_pos_id)
        logger.info(
            "提交记消费 bill_id=%s pos_id=%s card=%s bank=%s person=%s status=%s",
            bill_id,
            pos_id,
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
                    {"bill_id": bill_id, "pos_id": pos_id},
                )
                self.after(0, lambda r=result, c=card: self._on_submit_ok(r, c))
            except Exception as exc:
                msg = str(exc)
                logger.error("提交失败: %s\n%s", msg, traceback.format_exc())
                self.after(0, lambda m=msg: self._on_submit_fail(m))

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
        lines.append("金额为 0（与看板一致，仅记消费关系）。")
        lines.append("确认后立即写入，本程序不提供一键撤销。")

        title = "确认记消费"
        if status in ("repaid", "swiped"):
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

    def _on_submit_ok(self, result: dict, card: dict[str, Any]) -> None:
        self._set_busy(False)
        swipe_id = result.get("id") or result.get("swipe_id") or "-"
        when = result.get("swipe_date") or "-"
        logger.info(
            "记消费成功 bill_id=%s swipe_id=%s when=%s result=%s",
            card.get("bill_id"),
            swipe_id,
            when,
            result,
        )
        messagebox.showinfo(
            "成功",
            "已记 1 笔消费\n\n"
            f"银行：{card.get('bank_name') or '-'}\n"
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
        self.checked_bill_ids.discard(int(card["bill_id"]))
        self.load_dashboard(restore_bill_id=None)
        self.search_entry.focus_set()

    def _on_submit_fail(self, message: str) -> None:
        self._set_busy(False)
        self.status_var.set("提交失败")
        logger.error("提交失败展示: %s", message)
        messagebox.showerror("提交失败", message, parent=self)

    # ── batch submit ────────────────────────────────────
    def _checked_cards(self) -> list[dict[str, Any]]:
        by_id = {int(c["bill_id"]): c for c in self.cards}
        return [by_id[i] for i in self.checked_bill_ids if i in by_id]

    def submit_batch(self) -> None:
        if self.busy:
            return
        if self.selected_pos_id is None:
            messagebox.showwarning("提示", "请先选择 POS", parent=self)
            return
        selected = self._checked_cards()
        if not selected:
            messagebox.showwarning("提示", "请先勾选要记消费的卡（点「选」列或空格）", parent=self)
            return
        if len(selected) > self.batch_limit:
            messagebox.showwarning("提示", f"单批最多 {self.batch_limit} 张", parent=self)
            return
        if not self._confirm_batch_dialog(selected):
            return

        bill_ids = [int(c["bill_id"]) for c in selected]
        pos_id = int(self.selected_pos_id)
        logger.info("批量记消费 pos_id=%s count=%s bill_ids=%s", pos_id, len(bill_ids), bill_ids)
        self._set_busy(True)
        self.status_var.set(f"批量提交中… {len(bill_ids)} 张")

        def work() -> None:
            try:
                result = self.api.request(
                    "POST",
                    "/api/swipes/batch",
                    {
                        "pos_id": pos_id,
                        "bill_ids": bill_ids,
                        "allow_repaid": True,
                        "allow_repeat": True,
                    },
                )
                self.after(0, lambda r=result: self._on_batch_ok(r))
            except Exception as exc:
                msg = str(exc)
                logger.error("批量提交失败: %s\n%s", msg, traceback.format_exc())
                self.after(0, lambda m=msg: self._on_submit_fail(m))

        threading.Thread(target=work, daemon=True).start()

    def _confirm_batch_dialog(self, selected: list[dict[str, Any]]) -> bool:
        pos_label = self._selected_pos_label()
        special = [c for c in selected if c.get("status") in ("repaid", "swiped")]
        lines = [
            f"将使用 POS「{pos_label}」批量记 {len(selected)} 笔消费。",
            "",
        ]
        if special:
            lines.append(f"【需特别确认】已还/已刷 {len(special)} 张：")
            for c in special[:12]:
                tag = STATUS_LABELS.get(c.get("status") or "", c.get("status"))
                lines.append(
                    f"· [{tag}] {c.get('bank_name')} · {c.get('person_name')} · "
                    f"{c.get('card_name') or c.get('bill_id')} · 空闲{self._format_idle(c)}"
                )
            if len(special) > 12:
                lines.append(f"· …另有 {len(special) - 12} 张")
            lines.append("")
        lines.append("【清单预览】")
        for c in selected[:15]:
            lines.append(
                f"· {c.get('bank_name')} · {c.get('card_name') or c.get('bill_id')} · "
                f"尾号{c.get('card_no_last4') or '-'} · 空闲{self._format_idle(c)}"
            )
        if len(selected) > 15:
            lines.append(f"· …另有 {len(selected) - 15} 张")
        lines.append("")
        lines.append("金额均为 0。确认后立即写入，不支持一键撤销。")
        ok = messagebox.askokcancel(
            f"确认批量记消费（{len(selected)} 笔）",
            "\n".join(lines),
            parent=self,
            default=messagebox.CANCEL,
        )
        logger.info("批量确认 ok=%s n=%s special=%s", ok, len(selected), len(special))
        return ok

    def _on_batch_ok(self, result: dict) -> None:
        self._set_busy(False)
        summary = result.get("summary") or {}
        ok_n = int(summary.get("ok") or len(result.get("succeeded") or []))
        fail_n = int(summary.get("fail") or len(result.get("failed") or []))
        failed = result.get("failed") or []
        lines = [f"成功 {ok_n} 笔 · 失败 {fail_n} 笔", ""]
        for item in failed[:20]:
            lines.append(f"· BillID {item.get('bill_id')}: {item.get('message') or item.get('code')}")
        if len(failed) > 20:
            lines.append(f"· …另有 {len(failed) - 20} 条失败")
        logger.info("批量完成 ok=%s fail=%s result=%s", ok_n, fail_n, result)
        messagebox.showinfo("批量结果", "\n".join(lines), parent=self)
        self.status_var.set(f"批量完成 · 成功 {ok_n} / 失败 {fail_n}")
        # 去掉成功的勾选
        for item in result.get("succeeded") or []:
            try:
                self.checked_bill_ids.discard(int(item.get("bill_id")))
            except (TypeError, ValueError):
                pass
        self.selected_bill_id = None
        self.load_dashboard()


def main() -> None:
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
