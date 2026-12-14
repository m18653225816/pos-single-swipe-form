#!/usr/bin/env python3
"""同名同行信用卡换绑弹窗模块：支持查看同人同行的所有信用卡并执行换绑。"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Any

from db_helper import execute_rebind_cards, execute_swap_cards, execute_update_card_name, fetch_bill_rebind_info
from logger import logger

if TYPE_CHECKING:
    from main import SingleSwipeApp


MAC = {
    "bg": "#F5F5F7",
    "card": "#FFFFFF",
    "text": "#1D1D1F",
    "text_secondary": "#6E6E73",
    "text_tertiary": "#86868B",
    "border": "#D2D2D7",
    "border_soft": "#E5E5EA",
    "accent": "#0071E3",
    "accent_hover": "#0077ED",
    "accent_soft": "#E8F2FE",
    "fill": "#F5F5F7",
    "fill_hover": "#E8E8ED",
    "warning": "#FF9F0A",
    "warning_soft": "#FFF4E5",
    "danger": "#FF3B30",
    "success": "#34C759",
    "success_soft": "#E8F8ED",
    "tree_head": "#F5F5F7",
    "selected_row": "#E8F2FE",
}


def ui_font(size: int, weight: str = "normal") -> tuple[str, int, str]:
    return ("Microsoft YaHei UI", size, weight)


class SwapChoiceDialog(tk.Toplevel):
    """跨账单换绑选择弹窗：支持选择【互换卡片】或【单向移入】。"""

    def __init__(
        self,
        parent: tk.Widget,
        bill_id_a: int,
        label_a: str,
        bill_id_b: int,
        label_b: str,
        card_names: list[str],
    ) -> None:
        super().__init__(parent)
        self.result: str | None = None  # "swap", "move", or None

        self.title("换绑确认 · 检测到跨账单卡片")
        self.geometry("520x360")
        self.resizable(False, False)
        self.configure(bg=MAC["bg"])
        self.transient(parent)
        self.grab_set()

        cards_str = "、".join([f"【{name}】" for name in card_names])

        body = tk.Frame(self, bg=MAC["bg"], padx=20, pady=18)
        body.pack(fill="both", expand=True)

        # 顶部提示区
        tk.Label(
            body,
            text="💡 检测到跨账单卡片更换",
            font=ui_font(12, "bold"),
            fg=MAC["text"],
            bg=MAC["bg"],
        ).pack(anchor="w")

        desc_text = (
            f"您选择的卡片 {cards_str}\n"
            f"当前正绑定在【账单 #{bill_id_b}】({label_b})。\n\n"
            f"您希望如何处理与【账单 #{bill_id_b}】的卡片归属？"
        )
        tk.Label(
            body,
            text=desc_text,
            font=ui_font(10),
            fg=MAC["text_secondary"],
            bg=MAC["bg"],
            justify="left",
            wraplength=480,
        ).pack(anchor="w", pady=(8, 16))

        # 选项 A: 互换卡片
        btn_swap = tk.Button(
            body,
            text=f"🔄  卡片互换 (Swap) · 推荐\n与【账单 #{bill_id_b}】卡片互换，双方无缝对调",
            font=ui_font(10, "bold"),
            fg="#FFFFFF",
            bg=MAC["accent"],
            activebackground=MAC["accent_hover"],
            activeforeground="#FFFFFF",
            relief="flat",
            padx=14,
            pady=8,
            cursor="hand2",
            justify="left",
            command=self._choose_swap,
        )
        btn_swap.pack(fill="x", pady=(0, 10))

        # 选项 B: 单向移入
        btn_move = tk.Button(
            body,
            text=f"➡️  单向移入本账单\n仅将卡片移入本账单，【账单 #{bill_id_b}】将变更为未绑定卡片",
            font=ui_font(10),
            fg=MAC["text"],
            bg=MAC["card"],
            activebackground=MAC["fill_hover"],
            activeforeground=MAC["text"],
            relief="flat",
            highlightbackground=MAC["border"],
            highlightthickness=1,
            padx=14,
            pady=8,
            cursor="hand2",
            justify="left",
            command=self._choose_move,
        )
        btn_move.pack(fill="x", pady=(0, 12))

        # 取消按钮
        btn_cancel = tk.Button(
            body,
            text="取消操作",
            font=ui_font(9),
            fg=MAC["text_secondary"],
            bg=MAC["bg"],
            activebackground=MAC["fill_hover"],
            relief="flat",
            cursor="hand2",
            command=self._choose_cancel,
        )
        btn_cancel.pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._choose_cancel)
        self.bind("<Escape>", lambda _: self._choose_cancel())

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

    def _choose_swap(self) -> None:
        self.result = "swap"
        self.destroy()

    def _choose_move(self) -> None:
        self.result = "move"
        self.destroy()

    def _choose_cancel(self) -> None:
        self.result = None
        self.destroy()


class EditCardNameDialog(tk.Toplevel):
    """修改信用卡名称弹窗。"""

    def __init__(
        self,
        master: SingleSwipeApp,
        credit_card_id: int,
        current_name: str,
        bank_name: str = "",
        person_name: str = "",
        card_no: str = "",
    ) -> None:
        super().__init__(master)
        self.app = master
        self.credit_card_id = credit_card_id
        self.current_name = current_name

        self.title("✏️ 修改卡名")
        self.geometry("440x260")
        self.resizable(False, False)
        self.configure(bg=MAC["bg"])
        self.transient(master)
        self.grab_set()

        body = tk.Frame(self, bg=MAC["bg"], padx=20, pady=16)
        body.pack(fill="both", expand=True)

        # 标题与元信息
        tk.Label(
            body,
            text=f"{bank_name} · {person_name}" if (bank_name or person_name) else "修改信用卡名称",
            font=ui_font(12, "bold"),
            fg=MAC["text"],
            bg=MAC["bg"],
        ).pack(anchor="w")

        info_sub = f"卡号：{card_no}" if card_no else f"卡片 #{credit_card_id}"
        tk.Label(
            body,
            text=info_sub,
            font=ui_font(9),
            fg=MAC["text_secondary"],
            bg=MAC["bg"],
        ).pack(anchor="w", pady=(2, 12))

        # 输入卡片
        input_card = tk.Frame(
            body,
            bg=MAC["card"],
            highlightbackground=MAC["border"],
            highlightthickness=1,
            padx=14,
            pady=12,
        )
        input_card.pack(fill="x", pady=(0, 16))

        tk.Label(
            input_card,
            text="新卡片名称：",
            font=ui_font(10, "bold"),
            fg=MAC["text"],
            bg=MAC["card"],
        ).pack(anchor="w", pady=(0, 6))

        self.name_var = tk.StringVar(value=current_name)
        self.entry = ttk.Entry(input_card, textvariable=self.name_var, font=ui_font(11))
        self.entry.pack(fill="x")
        self.entry.focus_set()
        self.entry.selection_range(0, tk.END)

        # 底部按钮
        btn_box = tk.Frame(body, bg=MAC["bg"])
        btn_box.pack(fill="x")

        ttk.Button(
            btn_box,
            text="确认保存",
            style="Primary.TButton",
            command=self._on_save,
        ).pack(side="right", padx=(8, 0))

        ttk.Button(
            btn_box,
            text="取消",
            style="Ghost.TButton",
            command=self.destroy,
        ).pack(side="right")

        self.bind("<Return>", lambda _: self._on_save())
        self.bind("<Escape>", lambda _: self.destroy())

        # 居中
        self.update_idletasks()
        try:
            pw = master.winfo_width()
            ph = master.winfo_height()
            px = master.winfo_rootx()
            py = master.winfo_rooty()
            w = self.winfo_width()
            h = self.winfo_height()
            x = px + max(0, (pw - w) // 2)
            y = py + max(0, (ph - h) // 2)
            self.geometry(f"+{x}+{y}")
        except Exception:
            pass

    def _on_save(self) -> None:
        new_name = self.name_var.get().strip()
        if not new_name:
            messagebox.showwarning("提示", "卡片名称不能为空", parent=self)
            self.entry.focus_set()
            return

        if new_name == self.current_name.strip():
            self.destroy()
            return

        ok, msg = execute_update_card_name(self.credit_card_id, new_name, self.app.config_data)
        if ok:
            messagebox.showinfo("修改成功", msg, parent=self)
            self.destroy()
            self.app.refresh_all()
        else:
            messagebox.showerror("修改失败", msg, parent=self)


class RebindCardDialog(tk.Toplevel):
    """同名同行信用卡换绑弹窗。"""

    def __init__(self, master: SingleSwipeApp, bill_id: int) -> None:
        super().__init__(master)
        self.app = master
        self.bill_id = bill_id

        self.title("换绑卡片 (同名同行)")
        self.geometry("740x600")
        self.minsize(680, 500)
        self.configure(bg=MAC["bg"])
        self.transient(master)
        self.grab_set()

        self.bill_info: dict[str, Any] = {}
        self.candidates: list[dict[str, Any]] = []
        self.selected_card_ids: set[int] = set()
        self._tree_item_map: dict[str, int] = {}  # iid -> credit_card_id

        self.summary_var = tk.StringVar(value="正在加载同名同行卡片...")
        self.meta_title_var = tk.StringVar(value="加载中...")
        self.meta_sub_var = tk.StringVar(value="")

        self._build_ui()
        self._load_data()

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda _: self.destroy())

    def _build_ui(self) -> None:
        # 1. 顶部账单信息卡片
        header_card = tk.Frame(
            self,
            bg=MAC["card"],
            highlightbackground=MAC["border"],
            highlightthickness=1,
        )
        header_card.pack(fill="x", padx=16, pady=(16, 10))

        h_inner = tk.Frame(header_card, bg=MAC["card"], padx=16, pady=12)
        h_inner.pack(fill="x")

        top_line = tk.Frame(h_inner, bg=MAC["card"])
        top_line.pack(fill="x")

        # 账单 Badge
        tk.Label(
            top_line,
            text=f"Bill #{self.bill_id}",
            font=ui_font(10, "bold"),
            fg="#FFFFFF",
            bg=MAC["accent"],
            padx=6,
            pady=2,
        ).pack(side="left")

        tk.Label(
            top_line,
            textvariable=self.meta_title_var,
            font=ui_font(13, "bold"),
            fg=MAC["text"],
            bg=MAC["card"],
        ).pack(side="left", padx=(10, 0))

        # 账单副标题 (账单日、分组、当前绑定卡数)
        tk.Label(
            h_inner,
            textvariable=self.meta_sub_var,
            font=ui_font(9),
            fg=MAC["text_secondary"],
            bg=MAC["card"],
        ).pack(anchor="w", pady=(6, 0))

        # 2. 提示栏
        tip_frame = tk.Frame(self, bg=MAC["accent_soft"], padx=14, pady=8)
        tip_frame.pack(fill="x", padx=16, pady=(0, 10))
        tk.Label(
            tip_frame,
            text="💡 操作说明：勾选的卡片将绑定到本账单；取消勾选的卡片将从本账单解绑。双击某张卡可快速「单卡换绑」。",
            font=ui_font(9),
            fg=MAC["accent"],
            bg=MAC["accent_soft"],
        ).pack(anchor="w")

        # 3. 候选卡片列表
        list_card = tk.Frame(
            self,
            bg=MAC["card"],
            highlightbackground=MAC["border"],
            highlightthickness=1,
        )
        list_card.pack(fill="both", expand=True, padx=16, pady=(0, 12))

        list_head = tk.Frame(list_card, bg=MAC["card"], padx=14, pady=10)
        list_head.pack(fill="x")
        tk.Label(
            list_head,
            text="同名同行名下信用卡列表",
            font=ui_font(11, "bold"),
            fg=MAC["text"],
            bg=MAC["card"],
        ).pack(side="left")
        tk.Label(
            list_head,
            textvariable=self.summary_var,
            font=ui_font(9),
            fg=MAC["text_secondary"],
            bg=MAC["card"],
        ).pack(side="right")

        tree_wrap = tk.Frame(list_card, bg=MAC["card"])
        tree_wrap.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        columns = ("check", "card_name", "card_no", "last4", "flag", "status")
        self.tree = ttk.Treeview(tree_wrap, columns=columns, show="headings", selectmode="browse")
        headings = {
            "check": "选",
            "card_name": "卡名",
            "card_no": "卡号",
            "last4": "尾号",
            "flag": "主附",
            "status": "当前归属",
        }
        widths = {
            "check": 36,
            "card_name": 180,
            "card_no": 185,
            "last4": 55,
            "flag": 50,
            "status": 170,
        }
        for col in columns:
            align = "center" if col in ("check", "card_no", "last4", "flag") else "w"
            self.tree.heading(col, text=headings[col], anchor=align)
            self.tree.column(
                col,
                width=widths[col],
                minwidth=widths[col],
                anchor=align,
                stretch=(col in ("card_name", "status")),
            )

        yscroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")

        self.tree.tag_configure("current", foreground=MAC["success"], font=ui_font(10, "bold"))
        self.tree.tag_configure("other", foreground=MAC["text_secondary"])
        self.tree.tag_configure("unbound", foreground=MAC["warning"])

        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<space>", self._on_tree_space)
        self.tree.bind("<Double-1>", self._on_tree_double)

        # 4. 底部操作栏
        bottom_bar = tk.Frame(self, bg=MAC["bg"])
        bottom_bar.pack(fill="x", padx=16, pady=(0, 16))

        ttk.Button(
            bottom_bar,
            text="设为仅绑定选定卡",
            style="Secondary.TButton",
            command=self._set_single_bind_selected,
        ).pack(side="left")

        ttk.Button(
            bottom_bar,
            text="🔄 与选中卡互换",
            style="Secondary.TButton",
            command=self._swap_with_selected,
        ).pack(side="left", padx=(8, 0))

        ttk.Button(
            bottom_bar,
            text="全选",
            style="Ghost.TButton",
            command=self._select_all,
        ).pack(side="left", padx=(8, 0))

        ttk.Button(
            bottom_bar,
            text="清空选择",
            style="Ghost.TButton",
            command=self._clear_all,
        ).pack(side="left", padx=(4, 0))

        ttk.Button(
            bottom_bar,
            text="确认换绑生效",
            style="Primary.TButton",
            command=self._on_save,
        ).pack(side="right", padx=(8, 0))

        ttk.Button(
            bottom_bar,
            text="取消",
            style="Ghost.TButton",
            command=self.destroy,
        ).pack(side="right")

    def _load_data(self) -> None:
        try:
            data = fetch_bill_rebind_info(self.bill_id, self.app.config_data)
            self.bill_info = data["bill"]
            self.candidates = data["candidates"]

            b_name = self.bill_info.get("bank_name") or "-"
            p_name = self.bill_info.get("person_name") or "-"
            b_day = self.bill_info.get("bill_day") or "-"
            b_grp = self.bill_info.get("bill_group") or 1
            b_lbl = self.bill_info.get("bill_label") or "-"

            self.title(f"换绑卡片 (同名同行) · {b_name} · {p_name}")
            self.meta_title_var.set(f"{b_name} · {p_name}")

            cur_cards = [c for c in self.candidates if c["is_current"]]
            cur_last4s = ", ".join([c["last4"] for c in cur_cards]) if cur_cards else "暂无"
            self.meta_sub_var.set(
                f"账单日: {b_day}日  |  账单组: G{b_grp}  |  当前账单名: {b_lbl}  |  当前绑定: {len(cur_cards)} 张卡 (尾号: {cur_last4s})"
            )

            # 默认勾选当前账单已绑定的卡片
            self.selected_card_ids = {c["credit_card_id"] for c in cur_cards}
            self._render_tree()
        except Exception as exc:
            logger.exception("加载换绑数据失败: bill_id=%s", self.bill_id)
            messagebox.showerror("加载失败", f"无法加载同名同行卡片信息：\n{exc}", parent=self)
            self.destroy()

    def _render_tree(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._tree_item_map.clear()

        for c in self.candidates:
            cid = c["credit_card_id"]
            checked = "☑" if cid in self.selected_card_ids else "☐"
            flag_str = "主卡" if c["is_primary"] else "副卡"

            if c["is_current"]:
                status_str = "✓ 当前本账单"
                tag = "current"
            elif c["current_bill_id"]:
                status_str = f"已绑 #{c['current_bill_id']} ({c['other_bill_label'] or '其他'})"
                tag = "other"
            else:
                status_str = "未绑定任何账单"
                tag = "unbound"

            iid = self.tree.insert(
                "",
                "end",
                values=(
                    checked,
                    c["card_name"],
                    c["card_no_formatted"] or "-",
                    c["last4"],
                    flag_str,
                    status_str,
                ),
                tags=(tag,),
            )
            self._tree_item_map[iid] = cid

        n = len(self.selected_card_ids)
        self.summary_var.set(f"已勾选 {n} 张卡作为本账单绑定卡")

    def _on_tree_click(self, event: tk.Event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        cid = self._tree_item_map.get(row)
        if cid is None:
            return

        if cid in self.selected_card_ids:
            self.selected_card_ids.discard(cid)
        else:
            self.selected_card_ids.add(cid)

        vals = list(self.tree.item(row, "values"))
        if vals:
            vals[0] = "☑" if cid in self.selected_card_ids else "☐"
            self.tree.item(row, values=vals)

        n = len(self.selected_card_ids)
        self.summary_var.set(f"已勾选 {n} 张卡作为本账单绑定卡")

    def _on_tree_space(self, _event: tk.Event) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        row = sel[0]
        cid = self._tree_item_map.get(row)
        if cid is None:
            return

        if cid in self.selected_card_ids:
            self.selected_card_ids.discard(cid)
        else:
            self.selected_card_ids.add(cid)

        vals = list(self.tree.item(row, "values"))
        if vals:
            vals[0] = "☑" if cid in self.selected_card_ids else "☐"
            self.tree.item(row, values=vals)

        n = len(self.selected_card_ids)
        self.summary_var.set(f"已勾选 {n} 张卡作为本账单绑定卡")

    def _on_tree_double(self, event: tk.Event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        cid = self._tree_item_map.get(row)
        if cid is None:
            return

        target_card = next((c for c in self.candidates if c["credit_card_id"] == cid), None)
        if not target_card:
            return

        cname = target_card["card_name"]
        other_bid = target_card.get("current_bill_id")

        # 若双击属于其他账单的卡片，且本账单当前也有绑卡，优先唤起【互换 vs 移入】选择
        if other_bid and not target_card["is_current"]:
            other_lbl = target_card.get("other_bill_label") or f"账单 #{other_bid}"
            my_lbl = self.bill_info.get("bill_label") or f"账单 #{self.bill_id}"
            cur_cards = [c for c in self.candidates if c["is_current"]]

            if cur_cards:
                dlg = SwapChoiceDialog(
                    self,
                    bill_id_a=self.bill_id,
                    label_a=my_lbl,
                    bill_id_b=int(other_bid),
                    label_b=other_lbl,
                    card_names=[cname],
                )
                self.wait_window(dlg)
                if dlg.result == "swap":
                    ok, msg = execute_swap_cards(self.bill_id, int(other_bid), self.app.config_data)
                    if ok:
                        messagebox.showinfo("互换成功", msg, parent=self)
                        self.destroy()
                        self.app.refresh_all()
                    else:
                        messagebox.showerror("互换失败", msg, parent=self)
                    return
                elif dlg.result == "move":
                    self.selected_card_ids = {cid}
                    self._render_tree()
                    self._execute_save()
                return

        # 否则：标准单卡换绑
        if messagebox.askyesno(
            "单卡快捷换绑",
            f"是否确认将本账单快速换绑为仅绑定此卡？\n\n卡名：{cname}\n卡号：{target_card.get('card_no_formatted') or '-'}",
            parent=self,
        ):
            self.selected_card_ids = {cid}
            self._render_tree()
            self._execute_save()

    def _swap_with_selected(self) -> None:
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在列表中选中一张其他账单绑定的卡片", parent=self)
            return
        cid = self._tree_item_map.get(sel[0])
        if cid is None:
            return
        target_card = next((c for c in self.candidates if c["credit_card_id"] == cid), None)
        if not target_card:
            return

        other_bid = target_card.get("current_bill_id")
        if not other_bid or target_card["is_current"]:
            messagebox.showinfo(
                "无需对调",
                f"卡片【{target_card['card_name']}】未绑定在其他账单，无需执行账单间卡片互换。\n\n如需绑定到本账单，请直接勾选并点击「确认换绑生效」。",
                parent=self,
            )
            return

        other_lbl = target_card.get("other_bill_label") or f"账单 #{other_bid}"
        my_lbl = self.bill_info.get("bill_label") or f"账单 #{self.bill_id}"

        if not messagebox.askyesno(
            "确认卡片互换 (Swap)",
            f"确定将【本账单 #{self.bill_id}】与【账单 #{other_bid}】的卡片互换吗？\n\n"
            f"• 本账单 (#{self.bill_id} {my_lbl}) 将接收：【{target_card['card_name']}】\n"
            f"• 账单 (#{other_bid} {other_lbl}) 将接收本账单原绑定的卡片\n\n"
            f"互换将在单个事务中原子完成，双方无缝对调。",
            parent=self,
        ):
            return

        ok, msg = execute_swap_cards(self.bill_id, int(other_bid), self.app.config_data)
        if ok:
            messagebox.showinfo("互换成功", msg, parent=self)
            self.destroy()
            self.app.refresh_all()
        else:
            messagebox.showerror("互换失败", msg, parent=self)

    def _set_single_bind_selected(self) -> None:
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在列表中选中一张卡片", parent=self)
            return
        cid = self._tree_item_map.get(sel[0])
        if cid is None:
            return
        self.selected_card_ids = {cid}
        self._render_tree()

    def _select_all(self) -> None:
        self.selected_card_ids = {c["credit_card_id"] for c in self.candidates}
        self._render_tree()

    def _clear_all(self) -> None:
        self.selected_card_ids.clear()
        self._render_tree()

    def _on_save(self) -> None:
        if not self.selected_card_ids:
            if not messagebox.askyesno(
                "确认清空绑定",
                f"当前未勾选任何卡片，保存将解绑本账单 (#{self.bill_id}) 的所有卡片！\n\n是否确认清空？",
                parent=self,
            ):
                return
            self._execute_save()
            return

        # 检查是否有从其他账单抢过来的卡片
        other_bind_cards = [
            c for c in self.candidates
            if c["credit_card_id"] in self.selected_card_ids
            and not c["is_current"]
            and c["current_bill_id"]
        ]

        if other_bind_cards:
            other_bids = {int(c["current_bill_id"]) for c in other_bind_cards}
            cur_cards = [c for c in self.candidates if c["is_current"]]

            # 如果选中的跨账单卡片全部来自同一个其他账单，且本账单原先也有卡片，提供【互换】或【单向移入】选择
            if len(other_bids) == 1 and cur_cards and len(self.selected_card_ids) == len(other_bind_cards):
                other_bid = list(other_bids)[0]
                other_lbl = other_bind_cards[0].get("other_bill_label") or f"账单 #{other_bid}"
                my_lbl = self.bill_info.get("bill_label") or f"账单 #{self.bill_id}"
                card_names = [c["card_name"] for c in other_bind_cards]

                dlg = SwapChoiceDialog(
                    self,
                    bill_id_a=self.bill_id,
                    label_a=my_lbl,
                    bill_id_b=other_bid,
                    label_b=other_lbl,
                    card_names=card_names,
                )
                self.wait_window(dlg)
                if dlg.result == "swap":
                    ok, msg = execute_swap_cards(self.bill_id, other_bid, self.app.config_data)
                    if ok:
                        messagebox.showinfo("互换成功", msg, parent=self)
                        self.destroy()
                        self.app.refresh_all()
                    else:
                        messagebox.showerror("互换失败", msg, parent=self)
                    return
                elif dlg.result == "move":
                    self._execute_save()
                return

            # 多卡混合或者包含本账单原有卡片的复杂换绑：确认单向转移
            names = "、".join([f"【{c['card_name']}】(原账单#{c['current_bill_id']})" for c in other_bind_cards])
            if not messagebox.askyesno(
                "确认转移卡片",
                f"以下卡片此前已绑定在其他账单：\n{names}\n\n换绑后将从原账单移至本账单（原账单变更为未绑定状态），是否确认继续？",
                parent=self,
            ):
                return

        self._execute_save()

    def _execute_save(self) -> None:
        ok, msg = execute_rebind_cards(
            self.bill_id,
            sorted(self.selected_card_ids),
            self.app.config_data,
        )
        if ok:
            messagebox.showinfo("换绑成功", msg, parent=self)
            self.destroy()
            self.app.refresh_all()
        else:
            messagebox.showerror("换绑失败", msg, parent=self)
