"""单笔消费 Form 的 UI 验收脚本（只读对接真实 API，写请求全部拦在客户端）。

为什么要类级补丁：
    `refresh_all()` 会在 `_apply_api_url()` 里重新 `ApiClient(...)`，
    实例级替换（`app.api.request = fake`）会在任何一次刷新后失效，
    假客户端消失、请求直落生产服务器（本项目曾因此误写 1 条流水）。

因此这里直接替换 `ApiClient.request` 这个类属性，并在脚本内断言
`api.ApiClient is main.ApiClient`，保证 Form 内部新建的客户端同样被拦。

用法：
    python tools/acceptance_ui.py

退出码：0 = 全部通过；1 = 有断言失败或异常。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import api  # noqa: E402
import main  # noqa: E402

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
FAKE_SWIPE = {"id": 4242, "swipe_date": "2026-12-14 12:00:00", "amount": 0}

writes: list[dict[str, Any]] = []
messages: list[tuple[str, str]] = []

_real_request = api.ApiClient.request
assert api.ApiClient is main.ApiClient, "main.ApiClient 与 api.ApiClient 不是同一个类"


def guarded_request(self, method, path, body=None, **kwargs):
    """写请求一律拦截并记录；读请求放行到真实服务器。"""
    if method.upper() in WRITE_METHODS:
        writes.append({"method": method.upper(), "path": path, "body": dict(body or {})})
        if method.upper() == "POST" and path == "/api/swipes":
            return dict(FAKE_SWIPE)
        raise RuntimeError(f"验收脚本拦到非预期写请求：{method} {path}")
    return _real_request(self, method, path, body, **kwargs)


api.ApiClient.request = guarded_request


def _fake(kind: str):
    def handler(title, message, **kwargs):  # noqa: ANN001, ANN202
        messages.append((kind, f"{title} :: {message}"))

    return handler


main.messagebox.showinfo = _fake("info")
main.messagebox.showwarning = _fake("warn")
main.messagebox.showerror = _fake("error")
main.messagebox.askokcancel = lambda title, message, **kw: messages.append(("ask", title)) or True

app = main.SingleSwipeApp()
results: dict[str, Any] = {}
checks: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: Any = "") -> None:
    checks.append((name, bool(ok), str(detail)))


def pump(seconds: float = 0.2) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.update()
        time.sleep(0.02)


def select_card(last4: str) -> dict[str, Any] | None:
    """在有检索词的情况下选中目标卡（空检索 + 无筛选会故意清空选中）。"""
    app.search_var.set(last4)
    app._apply_search_now()
    pump(0.3)
    card = next(
        (c for c in app._matched_cards() if str(c.get("card_no_last4") or "") == last4),
        None,
    )
    if card is not None:
        app.selected_bill_id = int(card["bill_id"])
        app._render_results()
        app._update_detail()
        app._update_submit_state()
        pump(0.1)
    return card


def run() -> None:
    try:
        # 窗口可能以最小化状态起来（winfo_rooty() 为 -32000），先还原再量尺寸。
        app.deiconify()
        app.lift()
        app.update()
        pump(0.5)
        if not app.cards or app.selected_pos_id is None:
            results["setup"] = f"未就绪：cards={len(app.cards)} pos={app.selected_pos_id}"
            check("setup", False, results["setup"])
            return

        # A. 空检索 + 关掉空闲筛选 => 不列全库
        app.idle_mode.set("off")
        app._on_idle_mode_changed()
        app.search_var.set("")
        app._apply_search_now()
        pump(0.3)
        check("A1 空检索 0 行", len(app._tree_iids) == 0, f"rows={len(app._tree_iids)}")

        app.idle_mode.set("30")
        app._on_idle_mode_changed()
        pump(0.4)
        default_rows = len(app._tree_iids)
        check(
            "A2 默认推荐是子集",
            0 < default_rows <= len(app.cards),
            f"rows={default_rows} total={len(app.cards)}",
        )

        # B. 尾号检索命中正确卡
        app.idle_mode.set("off")
        app._on_idle_mode_changed()
        target = next(
            (c for c in app.cards if len(str(c.get("card_no_last4") or "")) == 4),
            None,
        )
        if target is None:
            check("B 尾号检索", False, "库内没有可用的 4 位尾号卡")
            return
        last4 = str(target["card_no_last4"])
        card = select_card(last4)
        check("B 命中目标卡", card is not None and int(card["bill_id"]) == int(target["bill_id"]), last4)

        # C. 唯一命中 + Enter => 1 次 POST，带 request_id
        app.search_var.set(last4)
        app._apply_search_now()
        pump(0.3)
        app.selected_bill_id = None
        app._confirm_dialog = lambda c: True
        app.deiconify()
        app.focus_force()
        app.search_entry.focus_force()
        pump(0.2)
        before = len(writes)
        app._on_enter(None)
        pump(2.0)
        posted = writes[before:]
        body = posted[0]["body"] if posted else {}
        check("C1 Enter 只发 1 次 POST", len(posted) == 1, f"count={len(posted)}")
        check("C2 路径为 /api/swipes", posted and posted[0]["path"] == "/api/swipes", body.get("path", ""))
        check("C3 body 字段齐全", {"bill_id", "pos_id", "request_id"} <= set(body), sorted(body))
        check("C4 request_id 非空", bool(body.get("request_id")), body.get("request_id"))
        check("C5 bill_id 正确", body.get("bill_id") == int(target["bill_id"]), body.get("bill_id"))
        check("C6 检索已清空", app.search_var.get() == "", app.search_var.get())
        check("C7 POS 保留", app.selected_pos_id is not None, app.selected_pos_id)
        focus = app.focus_get()
        check("C8 焦点回检索框", focus is app.search_entry, focus)

        # D. 4 秒内同卡同 POS 重复提交被拦，且不再弹确认窗
        card = select_card(last4)
        if card is None:
            check("D 重复提交拦截", False, "目标卡未出现在结果中")
        else:
            app._last_submit = (int(card["bill_id"]), int(app.selected_pos_id))
            app._last_submit_at = time.monotonic()
            app._confirm_dialog = lambda c: True
            msg_before, write_before = len(messages), len(writes)
            app.submit_swipe()
            pump(0.5)
            new_msgs = messages[msg_before:]
            check("D1 未发请求", len(writes) == write_before, len(writes))
            check("D2 提示重复提交", any("重复提交已拦截" in m for _, m in new_msgs), new_msgs)
            check("D3 未弹确认窗", not any(k == "ask" for k, _ in new_msgs), new_msgs)

        # E. 取消确认 = 零写入
        card = select_card(last4)
        app._last_submit_at = 0.0
        app._confirm_dialog = lambda c: False
        write_before = len(writes)
        app.submit_swipe()
        pump(0.4)
        check("E 取消确认零写入", len(writes) == write_before and card is not None, len(writes))

        # F. 全程不调批量接口
        check("F 未调用 batch", all("/batch" not in w["path"] for w in writes), len(writes))

        # H. 发卡银行多选面板与右侧操作分组
        app._open_bank_picker()
        pump(0.2)
        picker = app._bank_picker
        check("H1 银行面板已打开", picker is not None and picker.winfo_exists())
        first_bank = app._bank_catalog()[0]
        app.selected_banks = {first_bank["full_names"][0]}
        app._render_bank_chips()
        app._render_results()
        pump(0.2)
        check(
            "H2 银行过滤生效",
            all(str(c.get("bank_name") or "").strip() in app.selected_banks for c in app._matched_cards()),
            first_bank["short"],
        )
        app.selected_banks = set()
        app._render_bank_chips()
        app._render_results()
        picker.destroy()
        check("H3 常用操作分组可见", bool(app._group_common.winfo_ismapped() and app.secondary_box.winfo_ismapped()))
        check("H4 危险操作独立分组", bool(app._group_danger.winfo_ismapped() and app.delete_btn.winfo_ismapped()))

        # G. 820x560 紧凑模式：列表多行、按钮不越界
        app._confirm_dialog = lambda c: True
        app.search_var.set("")
        app.idle_mode.set("30")
        app._on_idle_mode_changed()
        app.geometry("820x560+80+60")
        for _ in range(40):
            pump(0.1)
            if app._compact_mode:
                break
        app.update_idletasks()
        visible = 0
        tree_h = app.tree.winfo_height()
        for iid in list(app._tree_iids):
            bbox = app.tree.bbox(iid)
            if bbox and bbox[1] >= 0 and bbox[1] + bbox[3] <= tree_h:
                visible += 1
        check("G1 进入紧凑模式", bool(app._compact_mode), app._compact_mode)
        check("G2 可见多行", visible >= 4, f"visible={visible} rows={len(app._tree_iids)}")
        check("G4 主按钮可见", bool(app.submit_btn.winfo_ismapped()), app.submit_btn.winfo_ismapped())
        check(
            "G5 主按钮未越界",
            app.submit_btn.winfo_rooty() + app.submit_btn.winfo_height() <= app.winfo_rooty() + app.winfo_height(),
            f"btn_bottom={app.submit_btn.winfo_rooty() + app.submit_btn.winfo_height()} win_bottom={app.winfo_rooty() + app.winfo_height()}",
        )
        # 摘要 4 行需要选中一张卡后再量
        select_card(last4)
        summary = app.compact_summary_var.get()
        check("G3 摘要 4 行", summary.count("\n") + 1 == 4, summary.replace("\n", " | "))
    except Exception as exc:  # noqa: BLE001
        results["exception"] = repr(exc)
        check("无异常", False, repr(exc))
    finally:
        app.destroy()


app.after(4500, run)
app.mainloop()

failed = [c for c in checks if not c[1]]
for name, ok, detail in checks:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
print(f"\n拦截的写请求：{len(writes)} 条 -> {[w['path'] for w in writes]}")
print(f"结论：{'全部通过' if not failed else f'{len(failed)} 项失败'}")
if results.get("exception"):
    print("异常：", results["exception"])
sys.exit(1 if failed else 0)
