#!/usr/bin/env python3
"""UI 主题与样式设置模块：提供 macOS 风格配色常量与统一字体配置。"""

from __future__ import annotations

# macOS 风格色板（接近 Apple HIG 浅色）
MAC = {
    "bg": "#F5F5F7",
    "card": "#FFFFFF",
    "border": "#D2D2D7",
    "border_soft": "#E8E8ED",
    "text": "#1D1D1F",
    "text_secondary": "#6E6E73",
    "text_tertiary": "#86868B",
    "accent": "#007AFF",
    "accent_soft": "#E8F2FF",
    "accent_pressed": "#0066D6",
    "success": "#34C759",
    "success_soft": "#E8F8EC",
    "warning": "#FF9500",
    "warning_soft": "#FFF4E5",
    "danger": "#FF3B30",
    "fill": "#E5E5EA",
    "fill_hover": "#DCDCE0",
    "selected_row": "#D6E9FF",
    "tree_head": "#F5F5F7",
}

# 字体：优先雅黑 UI（Win 中文清晰），回退 Segoe UI
UI_FAMILY = "Microsoft YaHei UI"
UI_FAMILY_FALLBACK = "Segoe UI"


def ui_font(size: int = 10, weight: str = "normal") -> tuple:
    """生成统一规范的 Tkinter 字体元组。"""
    if weight == "bold":
        return (UI_FAMILY, size, "bold")
    return (UI_FAMILY, size)


# 空闲筛选模式：从未在该 POS 消费，或距上次该机消费 >= N 天
IDLE_MODES = (
    ("off", "不限（卡号检索）"),
    ("30", "该机 ≥1 个月未消费"),
    ("60", "该机 ≥2 个月未消费"),
)

# 与 pos-form-system docs/14-status-labels.md 对齐（align 分支）
STATUS_LABELS = {
    "ready": "可刷",
    "repaid": "已还",
    "swiped": "已刷",
}
