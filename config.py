#!/usr/bin/env python3
"""配置管理模块：处理默认配置、路径定位与 JSON 配置读写。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

# 注意：这里不保存任何真实密码。数据库密码请通过环境变量 POS_DB_PASSWORD
# 或本机 config.json 提供；config.json 已被 .gitignore 排除。
DEFAULT_CONFIG: dict[str, Any] = {
    "api_base_url": "http://127.0.0.1:8767",
    "api_token": "",
    "db_host": "192.168.1.111",
    "db_port": 3306,
    "db_name": "AccountManagerV2",
    "db_user": "root",
    "db_password": "",
    "window_title": "单卡消费 Form · POS",
    "request_timeout_sec": 30,
    "auto_refresh_sec": 0,
    "last_pos_id": None,
    "last_idle_mode": "off",
    "window_geometry": "1180x760",
    # 批次功能已按产品定位从现场入口移除；保留字段仅用于旧配置兼容。
    "batch_limit": 50,
    # 流水线工具默认只规划，现场登记必须显式开启（或 POS_ENABLE_PIPELINE=1）。
    "pipeline_execute_enabled": False,
    "log_keep_sessions": 60,
}

# 环境变量优先于 config.json，便于现场用系统环境变量注入凭据，避免把密码写进配置文件。
_ENV_OVERRIDES: dict[str, tuple[str, type]] = {
    "POS_API_BASE_URL": ("api_base_url", str),
    "POS_API_TOKEN": ("api_token", str),
    "POS_DB_HOST": ("db_host", str),
    "POS_DB_PORT": ("db_port", int),
    "POS_DB_NAME": ("db_name", str),
    "POS_DB_USER": ("db_user", str),
    "POS_DB_PASSWORD": ("db_password", str),
    "POS_LOG_KEEP": ("log_keep_sessions", int),
    "POS_REQUEST_TIMEOUT": ("request_timeout_sec", float),
}

APP_DISPLAY_NAME = "POS 单卡消费 Form"
DEFAULT_APP_VERSION = "2.9.0"
DEFAULT_RELEASE_SUMMARY = "单笔安全加固：测试隔离、幂等请求标识、自适应排版"


def app_dir() -> Path:
    """获取应用程序运行的主目录（支持 PyInstaller 单文件打包与脚本直接运行）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def config_path() -> Path:
    """配置文件 config.json 的存放路径。"""
    return app_dir() / "config.json"


def _apply_env_overrides(data: dict[str, Any]) -> dict[str, Any]:
    """环境变量优先，避免现场把明文密码长期留在 config.json。"""
    for env_name, (key, cast) in _ENV_OVERRIDES.items():
        raw = os.environ.get(env_name)
        if raw is None or raw == "":
            continue
        try:
            data[key] = cast(raw)
        except (TypeError, ValueError):
            continue
    return data


def load_config() -> dict[str, Any]:
    """从 config.json 加载配置，并应用环境变量覆盖。"""
    data = dict(DEFAULT_CONFIG)
    path = config_path()
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                data.update(raw)
        except (OSError, json.JSONDecodeError):
            pass
    return _apply_env_overrides(data)


def save_config(data: dict[str, Any]) -> None:
    """保存配置到 config.json。"""
    path = config_path()
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
