# -*- coding: utf-8 -*-
"""离线联调：用本地 HTTP 假服务跑通 translate_llm / translate_deepl 全链路。

不联网、不需要任何 API key。运行：
    python test_mock.py
"""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import chain_translator as ct

STATE = {"lose_placeholder": False}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)

        if self.path.endswith("/chat/completions"):
            req = json.loads(raw or b"{}")
            user = req["messages"][1]["content"]
            content = "EN: " + user.upper()
            if STATE["lose_placeholder"]:
                content = content.replace("[[CODE_1]]", "").replace("[[CODE_1]]".upper(), "")
            return self._json(200, {"usage": {"prompt_tokens": 17, "completion_tokens": 9, "total_tokens": 26}, "choices": [{"message": {"content": content}}]})

        if self.path.endswith("/v2/translate"):
            form = parse_qs(raw.decode("utf-8"))
            texts = form.get("text", [])
            if form.get("target_lang") == ["BAD"]:
                return self._json(400, {"message": "bad key"})
            return self._json(200, {"translations": [{"text": t.upper()} for t in texts]})

        return self._json(404, {"message": "not found"})


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = "http://127.0.0.1:%d" % server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()

    original_endpoint = ct.deepl_endpoint
    ct.deepl_endpoint = lambda key: base + "/v2/translate"
    try:
        # 1. LLM 全链路 + 代码块保护
        text = "先看这段：\n\n```python\nx = 1\n```\n\n结论。"
        out = ct.translate_llm(base + "/v1/chat/completions", "k", "m", text, "EN", True)
        assert "```python\nx = 1\n```" in out, out
        assert "[[CODE" not in out.upper(), out
        print("1 ok  LLM 链路 + 代码块还原")

        # 2. 模型丢掉占位符时：保留代码块并追加到末尾，不崩
        STATE["lose_placeholder"] = True
        out = ct.translate_llm(base + "/v1/chat/completions", "k", "m", text, "EN", True)
        assert "```python\nx = 1\n```" in out, out
        print("2 ok  占位符丢失时兜底")

        # 3. DeepL 链路（多段、代码块跳过、空白补齐）
        dtext = "第一段\n\n```py\ny = 2\n```\n\n第二段  "
        out = ct.translate_deepl("k:fx", dtext, "EN", True)
        assert "```py\ny = 2\n```" in out, out
        assert out.endswith("  "), repr(out[-5:])
        print("3 ok  DeepL 链路 + 块拼接")

        # 4. 错误信息可读
        try:
            ct.translate_deepl("k:fx", "你好", "BAD", True)
        except ct.ProviderError as exc:
            assert "HTTP 400" in str(exc) and "bad key" in str(exc), str(exc)
            print("4 ok  错误信息：%s" % exc)
        else:
            raise AssertionError("应当抛出 ProviderError")
    finally:
        ct.deepl_endpoint = original_endpoint
        server.shutdown()

    print("mock test OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
