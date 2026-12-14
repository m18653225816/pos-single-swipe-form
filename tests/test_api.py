#!/usr/bin/env python3
"""API 客户端契约测试：鉴权头、request_id 与超时错误映射。"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api import ApiClient, ApiTimeoutError  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    received: dict = {}

    def log_message(self, *_args) -> None:  # 静默测试日志
        pass

    def _send(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # 客户端超时后会主动断开，测试服务器无需报错。
            pass

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8") if length else ""
        type(self).received = {
            "path": self.path,
            "authorization": self.headers.get("Authorization"),
            "request_id": self.headers.get("X-Request-ID"),
            "body": json.loads(body) if body else None,
        }
        if self.path == "/slow":
            time.sleep(0.5)
            self._send(200, {"ok": True})
            return
        if self.path == "/bad":
            self._send(400, {"detail": "账单不存在"})
            return
        if self.path == "/drop":
            # 模拟请求发出后对端直接断开：客户端无法判断是否写入。
            self.close_connection = True
            try:
                self.connection.close()
            except OSError:
                pass
            return
        self._send(200, {"ok": True})


class ApiClientContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self) -> None:
        _Handler.received = {}

    def test_posts_request_id_and_bearer_token(self) -> None:
        client = ApiClient(f"http://127.0.0.1:{self.port}", 5, token="test-token")
        client.request(
            "POST",
            "/api/swipes",
            {"bill_id": 4, "pos_id": 5, "request_id": "abc123"},
        )
        got = _Handler.received
        self.assertEqual(got["path"], "/api/swipes")
        self.assertEqual(got["authorization"], "Bearer test-token")
        self.assertEqual(got["request_id"], "abc123")
        self.assertEqual(got["body"]["bill_id"], 4)
        self.assertEqual(got["body"]["pos_id"], 5)

    def test_http_error_contains_detail(self) -> None:
        client = ApiClient(f"http://127.0.0.1:{self.port}", 5)
        with self.assertRaises(RuntimeError) as ctx:
            client.request("POST", "/bad", {"bill_id": 999, "pos_id": 5})
        self.assertIn("HTTP 400", str(ctx.exception))
        self.assertIn("账单不存在", str(ctx.exception))

    def test_timeout_maps_to_result_unknown(self) -> None:
        client = ApiClient(f"http://127.0.0.1:{self.port}", 0.05)
        with self.assertRaises(ApiTimeoutError) as ctx:
            client.request("POST", "/slow", {"bill_id": 4, "pos_id": 5})
        self.assertIn("请求超时", str(ctx.exception))
        self.assertIn("刷新", str(ctx.exception))

    def test_dropped_connection_maps_to_result_unknown(self) -> None:
        client = ApiClient(f"http://127.0.0.1:{self.port}", 5)
        with self.assertRaises(ApiTimeoutError) as ctx:
            client.request("POST", "/drop", {"bill_id": 4, "pos_id": 5})
        self.assertIn("结果未知", str(ctx.exception))
        self.assertIn("刷新", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
