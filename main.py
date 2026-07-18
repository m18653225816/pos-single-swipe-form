#!/usr/bin/env python3
"""POS 批量消费 Form（独立项目）：选 POS → 多选卡 → 一次确认 → POST /api/swipes/batch。"""

from __future__ import annotations

import json
import sys
import threading
import tkinter as tk
import urllib.error
import urllib.request
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "api_base_url": "http://127.0.0.1:8767",
    "batch_limit": 50,
    "window_title": "批量消费 Form · POS",
    "request_timeout_sec": 30,
    "auto_refresh_sec": 0,
    "last_pos_id": None,
    "last_filter": "all",
    "window_geometry": "1000x680",
}

APP_DISPLAY_NAME = "POS 批量消费 Form"
DEFAULT_APP_VERSION = "1.0.0"
DEFAULT_RELEASE_SUMMARY = "独立 Form 项目：选 POS、多选卡、一次确认批量记消费"

STATUS_LABELS = {
    "ready": "可刷",
    "repaid": "已还",
    "swiped": "已刷",
}

FILTERS = [
    ("all", "全部"),
    ("ready", "可刷"),
    ("recommended", "推荐"),
    ("repaid", "已还"),
    ("swiped", "已刷"),
]


def app_dir() -> Path:
    """配置与数据目录：源码旁，或打包后的 exe 同目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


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
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                payload = json.loads(exc.read().decode("utf-8"))
                detail = payload.get("detail") or payload.get("message") or str(payload)
            except Exception:
                detail = exc.reason
            raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"无法连接 API：{exc.reason}") from exc


class BatchConsumeApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.config_data = load_config()
        self.app_version = read_app_version()
        self.release_summary = read_release_summary()
        self.api = ApiClient(
            str(self.config_data.get("api_base_url") or DEFAULT_CONFIG["api_base_url"]),
            float(self.config_data.get("request_timeout_sec") or 30),
        )
        self.batch_limit = int(self.config_data.get("batch_limit") or 50)
        base_title = str(self.config_data.get("window_title") or DEFAULT_CONFIG["window_title"])
        self.title(f"{base_title}  v{self.app_version}")
        geometry = str(self.config_data.get("window_geometry") or DEFAULT_CONFIG["window_geometry"])
        self.geometry(geometry)
        self.minsize(860, 540)

        self.pos_machines: list[dict[str, Any]] = []
        self.cards: list[dict[str, Any]] = []
        last_pos = self.config_data.get("last_pos_id")
        self.selected_pos_id: int | None = int(last_pos) if last_pos is not None else None
        last_filter = str(self.config_data.get("last_filter") or "all")
        if last_filter not in {k for k, _ in FILTERS}:
            last_filter = "all"
        self.filter_key = tk.StringVar(value=last_filter)
        self.search_var = tk.StringVar()
        self.status_var = tk.StringVar(value="未连接")
        self.version_line_var = tk.StringVar(
            value=f"v{self.app_version}  ·  {self.release_summary}"
        )
        self.summary_var = tk.StringVar(value="请选择 POS")
        self.list_title_var = tk.StringVar(value="③ 银行卡列表（单击行切换勾选）")
        self.auto_refresh_var = tk.IntVar(value=int(self.config_data.get("auto_refresh_sec") or 0))
        self.busy = False
        self._pos_by_label: dict[str, int] = {}
        self._tree_iids: dict[str, int] = {}
        self._filter_buttons: dict[str, ttk.Radiobutton] = {}
        self._auto_job: str | None = None
        self._connected = False

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(80, self.refresh_all)
        self._schedule_auto_refresh()

    # ── UI ──────────────────────────────────────────────
    def _build_ui(self) -> None:
        pad = {"padx": 10, "pady": 6}
        style = ttk.Style(self)
        try:
            style.configure("Treeview", rowheight=28)
            style.configure("Primary.TButton", padding=(12, 6))
            style.configure("Version.TLabel", foreground="#64748b", font=("Segoe UI", 9))
            style.configure("VersionStrong.TLabel", foreground="#334155", font=("Segoe UI", 9, "bold"))
        except tk.TclError:
            pass

        # 顶部小行：本机 Form 版本号 + 更新概览（对齐刷卡助手 3 主面板）
        version_row = ttk.Frame(self)
        version_row.pack(fill="x", padx=10, pady=(8, 0))
        ttk.Label(
            version_row,
            text=f"v{self.app_version}",
            style="VersionStrong.TLabel",
        ).pack(side="left")
        ttk.Label(version_row, text="·", style="Version.TLabel").pack(side="left", padx=6)
        ttk.Label(
            version_row,
            textvariable=self.version_line_var,
            style="Version.TLabel",
        ).pack(side="left", fill="x", expand=True)
        # version_line_var 完整展示「更新概览」；左侧单独再标一次版本会重复，改为仅 summary
        self.version_line_var.set(self.release_summary)

        top = ttk.Frame(self)
        top.pack(fill="x", **pad)
        ttk.Label(top, text="API").pack(side="left")
        self.api_entry = ttk.Entry(top, width=34)
        self.api_entry.insert(0, self.api.base_url)
        self.api_entry.pack(side="left", padx=(6, 6))
        ttk.Button(top, text="刷新 F5", command=self.refresh_all).pack(side="left")
        ttk.Button(top, text="保存配置", command=self._save_prefs_clicked).pack(side="left", padx=(6, 0))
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
        auto.bind("<<ComboboxSelected>>", lambda e: self._on_auto_refresh_changed(auto.get()))
        self.auto_combo = auto
        ttk.Label(top, textvariable=self.status_var).pack(side="left", padx=(12, 0))

        pos_row = ttk.LabelFrame(self, text="① 选择 POS")
        pos_row.pack(fill="x", **pad)
        inner = ttk.Frame(pos_row)
        inner.pack(fill="x", padx=8, pady=6)
        ttk.Label(inner, text="POS").pack(side="left")
        self.pos_combo = ttk.Combobox(inner, state="readonly", width=48)
        self.pos_combo.pack(side="left", padx=(6, 12))
        self.pos_combo.bind("<<ComboboxSelected>>", self._on_pos_selected)
        self.pos_meta_var = tk.StringVar(value="")
        ttk.Label(inner, textvariable=self.pos_meta_var).pack(side="left")

        filter_row = ttk.LabelFrame(self, text="② 筛选 / 勾选")
        filter_row.pack(fill="x", **pad)
        f_inner = ttk.Frame(filter_row)
        f_inner.pack(fill="x", padx=8, pady=6)
        for key, label in FILTERS:
            btn = ttk.Radiobutton(
                f_inner,
                text=label,
                value=key,
                variable=self.filter_key,
                command=self._on_filter_changed,
            )
            btn.pack(side="left", padx=(0, 8))
            self._filter_buttons[key] = btn
        ttk.Label(f_inner, text="搜索").pack(side="left", padx=(8, 4))
        search = ttk.Entry(f_inner, textvariable=self.search_var, width=16)
        search.pack(side="left")
        self.search_var.trace_add("write", lambda *_: self._render_cards())
        ttk.Button(f_inner, text="全选当前", command=self._select_all_visible).pack(side="left", padx=(10, 4))
        ttk.Button(f_inner, text="全选可刷", command=self._select_all_ready).pack(side="left", padx=(0, 4))
        ttk.Button(f_inner, text="清空勾选", command=self._clear_checks).pack(side="left")

        list_frame = ttk.LabelFrame(self, textvariable=self.list_title_var)
        list_frame.pack(fill="both", expand=True, **pad)
        columns = ("check", "bank", "card", "person", "group", "status", "repay", "advice")
        self.tree = ttk.Treeview(
            list_frame,
            columns=columns,
            show="headings",
            selectmode="browse",
        )
        headings = {
            "check": "选",
            "bank": "银行",
            "card": "卡名",
            "person": "持卡人",
            "group": "分组",
            "status": "状态",
            "repay": "还款提示",
            "advice": "建议",
        }
        widths = {
            "check": 40,
            "bank": 130,
            "card": 110,
            "person": 80,
            "group": 48,
            "status": 56,
            "repay": 110,
            "advice": 120,
        }
        for col in columns:
            self.tree.heading(col, text=headings[col])
            anchor = "center" if col in ("check", "group", "status") else "w"
            self.tree.column(col, width=widths[col], anchor=anchor, minwidth=36)
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=6)
        scroll.pack(side="right", fill="y", padx=(0, 8), pady=6)
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<space>", self._on_tree_space)
        self.tree.bind("<Double-1>", self._on_tree_click)
        self.tree.tag_configure("repaid", foreground="#b45309")
        self.tree.tag_configure("swiped", foreground="#6b7280")
        self.tree.tag_configure("ready", foreground="#047857")

        bottom = ttk.Frame(self)
        bottom.pack(fill="x", **pad)
        ttk.Label(bottom, textvariable=self.summary_var).pack(side="left")
        self.submit_btn = ttk.Button(
            bottom,
            text="确认批量记消费 (Enter)",
            style="Primary.TButton",
            command=self.submit_batch,
        )
        self.submit_btn.pack(side="right", padx=(8, 0))
        ttk.Button(bottom, text="取消勾选", command=self._clear_checks).pack(side="right")

        hint = ttk.Label(
            self,
            text="快捷键：F5 刷新 · Ctrl+A 全选当前 · Space 切换勾选 · Enter 提交 · Esc 清空搜索",
            foreground="#6b7280",
        )
        hint.pack(fill="x", padx=10, pady=(0, 8))

        self.bind("<F5>", lambda _e: self.refresh_all())
        self.bind("<Control-a>", self._on_ctrl_a)
        self.bind("<Control-A>", self._on_ctrl_a)
        self.bind("<Return>", self._on_enter)
        self.bind("<Escape>", self._on_escape)

    # ── prefs / auto refresh ────────────────────────────
    def _persist_prefs(self) -> None:
        self.config_data["api_base_url"] = self.api_entry.get().strip() or DEFAULT_CONFIG["api_base_url"]
        self.config_data["last_pos_id"] = self.selected_pos_id
        self.config_data["last_filter"] = self.filter_key.get()
        self.config_data["auto_refresh_sec"] = int(self.auto_refresh_var.get() or 0)
        try:
            self.config_data["window_geometry"] = self.geometry()
        except tk.TclError:
            pass
        save_config(self.config_data)

    def _save_prefs_clicked(self) -> None:
        self._apply_api_url()
        self._persist_prefs()
        messagebox.showinfo("配置", f"已保存到\n{config_path()}", parent=self)

    def _on_close(self) -> None:
        self._persist_prefs()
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
        if not self.busy and self._connected:
            if self.selected_pos_id is not None:
                self.load_dashboard()
            else:
                self.refresh_all()
        self._schedule_auto_refresh()

    def _on_filter_changed(self) -> None:
        self._render_cards()
        self._persist_prefs()

    # ── data ────────────────────────────────────────────
    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.submit_btn.configure(state=state)

    def _apply_api_url(self) -> None:
        url = self.api_entry.get().strip() or DEFAULT_CONFIG["api_base_url"]
        self.api = ApiClient(url, float(self.config_data.get("request_timeout_sec") or 30))

    def refresh_all(self) -> None:
        if self.busy:
            return
        self._apply_api_url()
        self.status_var.set("连接中…")

        def work() -> None:
            try:
                version = self.api.request("GET", "/api/version")
                pos_list = self.api.request("GET", "/api/pos-machines")
                self.after(0, lambda: self._on_refresh_ok(version, pos_list))
            except Exception as exc:
                self.after(0, lambda: self._on_refresh_fail(str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def _on_refresh_ok(self, version: dict, pos_list: list) -> None:
        self._connected = True
        self.pos_machines = list(pos_list or [])
        name = version.get("name") or "API"
        ver = version.get("version") or "?"
        port = version.get("port") or ""
        api_summary = (version.get("summary") or "").strip()
        self.status_var.set(f"已连接 · {name} v{ver}" + (f" · :{port}" if port else ""))
        # 顶部：Form 本机版本 + 概览；若 API 有 summary 则附在状态栏即可，概览仍以本项目 RELEASE_SUMMARY 为准
        if api_summary and api_summary != self.release_summary:
            self.status_var.set(
                f"已连接 · {name} v{ver}"
                + (f" · :{port}" if port else "")
                + f" · {api_summary}"
            )
        labels = []
        self._pos_by_label = {}
        for pos in self.pos_machines:
            label = f"{pos.get('name') or 'POS'}  (#{pos.get('id')})"
            labels.append(label)
            self._pos_by_label[label] = int(pos["id"])
        self.pos_combo["values"] = labels

        # 优先恢复上次 POS
        target_id = self.selected_pos_id
        match = None
        if target_id is not None:
            match = next((lb for lb, pid in self._pos_by_label.items() if pid == target_id), None)
        if match:
            self.pos_combo.set(match)
            self.load_dashboard()
            return
        if labels:
            self.pos_combo.current(0)
            self._on_pos_selected()
        else:
            self.summary_var.set("无可用 POS")

    def _on_refresh_fail(self, message: str) -> None:
        self._connected = False
        self.status_var.set(f"未连接 · {message}")
        self.pos_machines = []
        self.cards = []
        self.pos_combo["values"] = []
        self.pos_combo.set("")
        self._render_cards()

    def _on_pos_selected(self, _event: Any = None) -> None:
        label = self.pos_combo.get()
        pos_id = self._pos_by_label.get(label)
        if pos_id is None:
            return
        self.selected_pos_id = pos_id
        pos = next((p for p in self.pos_machines if int(p["id"]) == pos_id), None)
        if pos:
            brand = pos.get("brand") or "-"
            holder = pos.get("holder_name") or "-"
            bank = pos.get("settlement_bank") or pos.get("account") or "-"
            self.pos_meta_var.set(f"品牌:{brand}  持有人:{holder}  结算:{bank}")
        self._persist_prefs()
        # 切换 / 重选 POS 均清空勾选，避免跨机误记
        self.load_dashboard(clear_checks=True)

    def load_dashboard(
        self,
        *,
        clear_checks: bool = False,
        restore_checks: set[int] | None = None,
    ) -> None:
        if self.selected_pos_id is None or self.busy:
            return
        pos_id = self.selected_pos_id
        if clear_checks:
            previous_checks: set[int] = set()
        elif restore_checks is not None:
            previous_checks = set(restore_checks)
        else:
            previous_checks = self._checked_bill_ids()

        def work() -> None:
            try:
                data = self.api.request("GET", f"/api/dashboard?pos_id={pos_id}")
                self.after(0, lambda: self._on_dashboard(data, previous_checks))
            except Exception as exc:
                self.after(0, lambda: messagebox.showerror("加载失败", str(exc), parent=self))

        threading.Thread(target=work, daemon=True).start()

    def _on_dashboard(self, data: dict, previous_checks: set[int]) -> None:
        cards = list(data.get("cards") or [])
        if not cards:
            for group in data.get("groups") or []:
                cards.extend(group.get("items") or [])
        self.cards = cards
        stats = data.get("stats") or {}
        ready = stats.get("ready", sum(1 for c in cards if c.get("status") == "ready"))
        pos = next((p for p in self.pos_machines if int(p["id"]) == self.selected_pos_id), None)
        if pos:
            brand = pos.get("brand") or "-"
            holder = pos.get("holder_name") or "-"
            bank = pos.get("settlement_bank") or pos.get("account") or "-"
            self.pos_meta_var.set(f"品牌:{brand}  持有人:{holder}  结算:{bank}  可刷约:{ready}")
        else:
            self.pos_meta_var.set(f"可刷约:{ready}")
        self._update_filter_labels()
        self._render_cards(restore_checks=previous_checks)

    def _count_for_filter(self, key: str) -> int:
        n = 0
        for card in self.cards:
            status = card.get("status") or "ready"
            if key == "all":
                n += 1
            elif key == "recommended":
                if status == "ready" and card.get("advice_kind") == "recommended":
                    n += 1
            elif key == status:
                n += 1
        return n

    def _update_filter_labels(self) -> None:
        for key, base in FILTERS:
            btn = self._filter_buttons.get(key)
            if not btn:
                continue
            count = self._count_for_filter(key)
            btn.configure(text=f"{base}({count})")

    # ── list / check ────────────────────────────────────
    def _card_matches_filter(self, card: dict[str, Any]) -> bool:
        key = self.filter_key.get()
        status = card.get("status") or "ready"
        if key == "all":
            pass
        elif key == "recommended":
            if not (status == "ready" and card.get("advice_kind") == "recommended"):
                return False
        elif key != status:
            return False
        q = (self.search_var.get() or "").strip().lower()
        if not q:
            return True
        hay = " ".join(
            str(card.get(k) or "")
            for k in ("bank_name", "card_name", "person_name", "person_company", "bill_id", "advice")
        ).lower()
        return q in hay

    def _visible_cards(self) -> list[dict[str, Any]]:
        return [c for c in self.cards if self._card_matches_filter(c)]

    def _checked_bill_ids(self) -> set[int]:
        ids: set[int] = set()
        for iid, bill_id in self._tree_iids.items():
            vals = self.tree.item(iid, "values")
            if vals and vals[0] == "☑":
                ids.add(bill_id)
        return ids

    def _render_cards(self, restore_checks: set[int] | None = None) -> None:
        if restore_checks is None:
            restore_checks = self._checked_bill_ids()
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self._tree_iids.clear()
        visible = self._visible_cards()
        for card in visible:
            bill_id = int(card["bill_id"])
            status = card.get("status") or "ready"
            checked = "☑" if bill_id in restore_checks else "☐"
            group = card.get("bill_group") or 1
            repay = card.get("repayment_left_label") or card.get("repayment_date_label") or ""
            advice = card.get("advice") or ""
            iid = self.tree.insert(
                "",
                "end",
                values=(
                    checked,
                    card.get("bank_name") or "",
                    card.get("card_name") or bill_id,
                    card.get("person_name") or "",
                    f"G{group}",
                    STATUS_LABELS.get(status, status),
                    repay,
                    advice,
                ),
                tags=(status,),
            )
            self._tree_iids[iid] = bill_id
        self.list_title_var.set(
            f"③ 银行卡列表（单击行切换勾选） · 显示 {len(visible)} / 共 {len(self.cards)}"
        )
        self._update_summary()

    def _toggle_iid(self, iid: str) -> None:
        vals = list(self.tree.item(iid, "values"))
        if not vals:
            return
        vals[0] = "☐" if vals[0] == "☑" else "☑"
        self.tree.item(iid, values=vals)
        self.tree.selection_set(iid)
        self.tree.focus(iid)
        self._update_summary()

    def _on_tree_click(self, event: tk.Event) -> str | None:
        row = self.tree.identify_row(event.y)
        if not row:
            return None
        self._toggle_iid(row)
        return "break"

    def _on_tree_space(self, _event: tk.Event) -> str | None:
        focus = self.tree.focus() or (self.tree.selection()[0] if self.tree.selection() else "")
        if focus:
            self._toggle_iid(focus)
        return "break"

    def _on_ctrl_a(self, _event: tk.Event) -> str | None:
        self._select_all_visible()
        return "break"

    def _on_enter(self, _event: tk.Event) -> str | None:
        # 搜索框内回车不提交
        if self.focus_get() is self.api_entry:
            self.refresh_all()
            return "break"
        widget = self.focus_get()
        if isinstance(widget, ttk.Entry) and widget is not self.api_entry:
            return None
        self.submit_batch()
        return "break"

    def _on_escape(self, _event: tk.Event) -> str | None:
        if self.search_var.get():
            self.search_var.set("")
            return "break"
        return None

    def _select_all_visible(self) -> None:
        for iid in self.tree.get_children():
            vals = list(self.tree.item(iid, "values"))
            vals[0] = "☑"
            self.tree.item(iid, values=vals)
        self._update_summary()

    def _select_all_ready(self) -> None:
        """勾选全部 ready 卡（不受当前筛选限制，但会显示在当前筛选中）。"""
        ready_ids = {int(c["bill_id"]) for c in self.cards if (c.get("status") or "ready") == "ready"}
        current = self._checked_bill_ids() | ready_ids
        # 若当前不在可刷筛选，自动切到全部以便看到勾选
        if self.filter_key.get() not in ("all", "ready", "recommended"):
            self.filter_key.set("all")
        self._render_cards(restore_checks=current)
        # 对当前可见行强制勾选 ready
        for iid, bill_id in self._tree_iids.items():
            if bill_id in ready_ids:
                vals = list(self.tree.item(iid, "values"))
                vals[0] = "☑"
                self.tree.item(iid, values=vals)
        self._update_summary()

    def _clear_checks(self) -> None:
        for iid in self.tree.get_children():
            vals = list(self.tree.item(iid, "values"))
            vals[0] = "☐"
            self.tree.item(iid, values=vals)
        self._update_summary()

    def _selected_cards(self) -> list[dict[str, Any]]:
        checked = self._checked_bill_ids()
        by_id = {int(c["bill_id"]): c for c in self.cards}
        # 保持 cards 原有顺序
        return [c for c in self.cards if int(c["bill_id"]) in checked]

    def _update_summary(self) -> None:
        selected = self._selected_cards()
        n = len(selected)
        if self.selected_pos_id is None:
            self.summary_var.set("请选择 POS")
            self.submit_btn.configure(state="disabled")
            return
        pos_label = self.pos_combo.get() or f"#{self.selected_pos_id}"
        repaid_n = sum(1 for c in selected if c.get("status") == "repaid")
        swiped_n = sum(1 for c in selected if c.get("status") == "swiped")
        ready_n = sum(1 for c in selected if c.get("status") == "ready")
        self.summary_var.set(
            f"已选 {n} 张（可刷 {ready_n} · 已还 {repaid_n} · 已刷 {swiped_n}） · POS：{pos_label}"
        )
        if not self.busy:
            self.submit_btn.configure(state="normal" if n > 0 else "disabled")

    # ── submit ──────────────────────────────────────────
    def submit_batch(self) -> None:
        if self.busy:
            return
        if self.selected_pos_id is None:
            messagebox.showwarning("提示", "请先选择 POS", parent=self)
            return
        selected = self._selected_cards()
        if not selected:
            messagebox.showwarning("提示", "请先勾选要记消费的银行卡", parent=self)
            return
        if len(selected) > self.batch_limit:
            messagebox.showwarning("提示", f"单批最多 {self.batch_limit} 张", parent=self)
            return

        if not self._confirm_dialog(selected):
            return

        bill_ids = [int(c["bill_id"]) for c in selected]
        pos_id = int(self.selected_pos_id)
        self._set_busy(True)
        self.status_var.set("提交中…")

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
                self.after(0, lambda: self._on_submit_ok(result))
            except Exception as exc:
                self.after(0, lambda: self._on_submit_fail(str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def _confirm_dialog(self, selected: list[dict[str, Any]]) -> bool:
        special = [c for c in selected if c.get("status") in ("repaid", "swiped")]
        normal = [c for c in selected if c.get("status") not in ("repaid", "swiped")]
        pos_label = self.pos_combo.get() or str(self.selected_pos_id)
        lines = [
            f"将使用 POS「{pos_label}」写入 {len(selected)} 笔消费记录。",
            "",
        ]
        if special:
            lines.append("【需特别确认】")
            for c in special:
                tag = STATUS_LABELS.get(c.get("status") or "", c.get("status"))
                extra = "（本周期该 POS 已记过）" if c.get("status") == "swiped" else ""
                lines.append(
                    f"· [{tag}] {c.get('bank_name')} · {c.get('person_name')} · "
                    f"{c.get('card_name') or c.get('bill_id')}{extra}"
                )
            lines.append("")
        if normal:
            lines.append("【普通可刷】")
            # 清单过长时折叠
            show = normal[:20]
            for c in show:
                lines.append(
                    f"· {c.get('bank_name')} · {c.get('person_name')} · "
                    f"{c.get('card_name') or c.get('bill_id')}"
                )
            if len(normal) > 20:
                lines.append(f"· … 另有 {len(normal) - 20} 张可刷卡")
            lines.append("")
        lines.append("金额均为 0（与看板一致，仅记消费关系）。")
        lines.append("确认后立即写入，本程序不提供一键撤销。")

        return messagebox.askokcancel(
            "确认批量记消费",
            "\n".join(lines),
            parent=self,
            default=messagebox.CANCEL,
        )

    def _on_submit_ok(self, result: dict) -> None:
        self._set_busy(False)
        summary = result.get("summary") or {}
        ok = summary.get("ok", len(result.get("succeeded") or []))
        fail = summary.get("fail", len(result.get("failed") or []))
        lines = [f"成功 {ok} 笔，失败 {fail} 笔。", ""]
        for item in result.get("failed") or []:
            lines.append(
                f"· bill_id={item.get('bill_id')} [{item.get('code')}] {item.get('message')}"
            )
        if fail:
            messagebox.showwarning("批量结果", "\n".join(lines), parent=self)
        else:
            messagebox.showinfo("批量结果", "\n".join(lines), parent=self)
        self.status_var.set(f"完成 · 成功 {ok} / 失败 {fail}")
        succeeded_ids = {
            int(x["bill_id"]) for x in (result.get("succeeded") or []) if x.get("bill_id") is not None
        }
        remain = self._checked_bill_ids() - succeeded_ids
        self.load_dashboard(restore_checks=remain)

    def _on_submit_fail(self, message: str) -> None:
        self._set_busy(False)
        self.status_var.set("提交失败")
        messagebox.showerror("提交失败", message, parent=self)


def main() -> None:
    app = BatchConsumeApp()
    app.mainloop()


if __name__ == "__main__":
    main()
