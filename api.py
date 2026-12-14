#!/usr/bin/env python3
"""API 通信客户端模块：处理 HTTP 请求通信、JSON 转换与错误拦截。"""

from __future__ import annotations

import json
import socket
import http.client
import urllib.error
import urllib.request
import uuid
from typing import Any

from logger import logger


def new_request_id() -> str:
    """生成一次提交的幂等请求标识（客户端侧）。"""
    return uuid.uuid4().hex


class ApiTimeoutError(RuntimeError):
    """请求超时：服务端可能已经写入，客户端不能直接重试。"""


class ApiClient:
    """与 pos-swipe-helper API 服务通信的客户端。"""

    def __init__(self, base_url: str, timeout: float, token: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.token = str(token or "").strip()

    def request(self, method: str, path: str, body: dict | None = None) -> Any:
        url = f"{self.base_url}{path}"
        data = None
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            request_id = str(body.get("request_id") or "").strip()
            if request_id:
                headers["X-Request-ID"] = request_id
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
        except (TimeoutError, socket.timeout) as exc:
            logger.error("API 超时 %s %s（结果未知，需对账）", method, url)
            raise ApiTimeoutError(
                "请求超时：服务端可能已写入，请先点「刷新」核对当天流水，"
                "确认未记账后再重试。"
            ) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                logger.error("API 超时 %s %s（结果未知，需对账）", method, url)
                raise ApiTimeoutError(
                    "请求超时：服务端可能已写入，请先点「刷新」核对当天流水，"
                    "确认未记账后再重试。"
                ) from exc
            if isinstance(reason, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
                # 连接在请求发出后中断：服务端可能已经处理，按「结果未知」处理。
                logger.error("API 连接中断 %s %s（结果未知，需对账）: %s", method, url, reason)
                raise ApiTimeoutError(
                    "连接中断，结果未知：服务端可能已写入，请先点「刷新」核对当天流水，"
                    "确认未记账后再重试。"
                ) from exc
            logger.error("API 连接失败 %s %s → %s", method, url, reason)
            raise RuntimeError(f"无法连接 API：{reason}") from exc
        except (ConnectionError, http.client.HTTPException) as exc:
            # 对端直接断开（未返回完整响应）同样无法确认是否写入。
            logger.error("API 连接异常 %s %s（结果未知，需对账）: %s", method, url, exc)
            raise ApiTimeoutError(
                "连接中断，结果未知：服务端可能已写入，请先点「刷新」核对当天流水，"
                "确认未记账后再重试。"
            ) from exc
        except Exception:
            logger.exception("API 请求异常 %s %s", method, url)
            raise
