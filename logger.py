#!/usr/bin/env python3
"""日志与路径工具模块：负责日志流初始化、版本文件读取与系统文件管理。"""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from config import DEFAULT_APP_VERSION, DEFAULT_RELEASE_SUMMARY, app_dir

# 当前会话日志路径（每次启动新建一个文件）
SESSION_LOG_PATH: Path | None = None
logger = logging.getLogger("pos_single_swipe")


def logs_dir() -> Path:
    """获取日志存储目录。"""
    path = app_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _prune_session_logs(logs: Path, keep: int) -> None:
    """只保留最近 N 个会话日志，避免 logs 目录无限增长。"""
    if keep <= 0:
        return
    try:
        files = sorted(
            logs.glob("session-*.log"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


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
    try:
        keep = int(os.environ.get("POS_LOG_KEEP") or 60)
    except ValueError:
        keep = 60
    _prune_session_logs(logs, keep)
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
            text = path.read_text(encoding="utf-8-sig").strip()
            if text:
                return text.splitlines()[0].strip()
    except OSError:
        pass
    return fallback


def read_app_version() -> str:
    """读取 VERSION 文件中的首行版本号。"""
    return _read_first_line(app_dir() / "VERSION", DEFAULT_APP_VERSION) or DEFAULT_APP_VERSION


def read_release_summary() -> str:
    """读取 RELEASE_SUMMARY 文件中的更新概要。"""
    return _read_first_line(app_dir() / "RELEASE_SUMMARY", DEFAULT_RELEASE_SUMMARY) or DEFAULT_RELEASE_SUMMARY
