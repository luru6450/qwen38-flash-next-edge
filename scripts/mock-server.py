#!/usr/bin/env python3
"""A stand-in for the app's HTTP server, so the bench scripts can be tested without a model.

**It fabricates every number.** Nothing here measures anything: the tok/s "improves"
18% when spec=mtp and 10% when dense-weights=anon because those lines were written
by hand. What it does prove is that the scripts parse the real response shapes,
aggregate them, and write files a human can read -- before 70 GB of model exists.

  python scripts/mock-server.py --port 8799 &
  python scripts/run-latency.py --base http://127.0.0.1:8799 --key testkey --tag mock
  python scripts/run-eval.py    --base http://127.0.0.1:8799 --key testkey --tag mock
  pwsh ./scripts/ab-matrix.ps1  -Base http://127.0.0.1:8799 -ApiKey testkey -Matrix basic

Streaming sends one SSE chunk per token, like the real server, so TTFT/ITL and the
"summary arrives in the last chunk" path are exercised. The config is stateful
because ab-matrix writes a value and reads it back to label its row.
"""
import argparse
import json
import random
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "testkey"
CONFIG = {"temp": 0, "spec": "none", "draft": 2, "ctx-size": 4096,
          "threads": 6, "dense-weights": "pinned", "cache-ceil-mb": 7424, "ubatch": 0}


def _speedup() -> float:
    """A made-up but monotone response, so an A/B run has a winner to show."""
    f = 1.0
    if CONFIG.get("spec") == "mtp":
        draft = int(CONFIG.get("draft") or 2)
        f *= {1: 1.10, 2: 1.18, 3: 1.13}.get(draft, 1.15)
    ceil = int(CONFIG.get("cache-ceil-mb") or 7424)
    f *= 1.0 + (ceil - 7424) / 7424 * 0.10
    if CONFIG.get("dense-weights") == "anon":
        f *= 0.90
    return f


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _auth(self):
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            self._send(401, {"error": "unauthorized"})
            return False
        return True

    def _send(self, code, obj, ctype="application/json"):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._auth():
            return
        if self.path.startswith("/api/info"):
            self._send(200, {
                "version": "0.42.0-mock", "planner_available": True, "state": "ready",
                "error": "", "generating": False,
                "host": {"ram_total_mib": 15347, "ram_available_mib": 9000, "cpu_threads": 8},
                "model": {"name": "mock-Qwen3.8.gguf", "path": "/data/local/tmp/bmoe/mock.gguf",
                          "arch": "qwen3moe", "n_ctx": 4096, "n_expert_used": 10,
                          "load_s": 12.3, "streaming": True, "compute_threads": 6,
                          "busy_threads": 6, "backend": "cpu"},
            })
        elif self.path.startswith("/api/config"):
            self._send(200, {"values": CONFIG, "user_keys": [], "reload_required": False,
                             "rejected": {}})
        elif self.path.startswith("/api/models"):
            self._send(200, {"models_dir": "/x", "scan_dirs": [], "local": [], "catalog": []})
        elif self.path.startswith("/api/plan"):
            self._send(200, {
                "available": True,
                "summary": {"sentence": "mock plan: 6 threads, 7424 MiB cache"},
                "decisions": [{"group": "set", "knob": "threads", "value_text": "6", "source": "probe"},
                              {"group": "set", "knob": "ubatch", "value_text": "0", "source": "probe"}],
                "values": {"threads": 6},
            })
        else:
            self._send(404, {"error": "not found"})

    def do_PUT(self):
        if not self._auth():
            return
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        for k in (body.get("reset") or []):
            CONFIG.pop(k, None)
        for k, v in (body.get("values") or {}).items():
            CONFIG[k] = v
        self._send(200, {"values": CONFIG, "user_keys": list(CONFIG), "reload_required": True,
                         "rejected": {}})

    def do_POST(self):
        if not self._auth():
            return
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path.startswith("/api/session/load"):
            self._send(200, {"ok": True})
        elif self.path.startswith("/api/session/unload"):
            self._send(200, {"ok": True})
        elif self.path.startswith("/api/plan/apply"):
            self._send(200, {"ok": True, "values": CONFIG})
        elif self.path.startswith("/v1/chat/completions"):
            self._chat(body)
        else:
            self._send(404, {"error": "not found"})

    def _answer(self, body):
        msgs = body.get("messages") or []
        prompt = msgs[-1].get("content", "") if msgs else ""
        # Deterministic, and varies by prompt so the determinism check is real.
        h = sum(ord(c) for c in prompt)
        if "Reply with the single word ready" in prompt:
            return "ready"
        if "Answer with the letter" in prompt:
            return "ABCD"[h % 4]
        if "final number on the last line" in prompt:
            return "Answer: 18" if "Janet" in prompt else "Answer: 42"
        if "bullet points" in prompt:
            return "- a\n- b\n- c"
        if "uppercase" in prompt:
            return "RANDOM ACCESS MEMORY"
        if "JSON" in prompt or "json" in prompt:
            return '{"city": "Kyoto", "country": "Japan"}'
        return "The archive records a winter of repairs and the parts that failed. " * 3

    def _chat(self, body):
        text = self._answer(body)
        toks = text.split(" ")
        mt = int(body.get("max_tokens") or 64)
        toks = toks[:max(1, min(mt, len(toks)))]
        summary = {"tok_s": round(4.1 * _speedup(), 3), "tokens": len(toks), "n_prompt": 100,
                   "prefill_tps": 40.0,
                   "prefill_s": 2.5, "cache_hit_pct": 88.0, "read_mib": 70.0,
                   "stall_s_tok": 0.01, "io_s_tok": 0.05, "compute_s_tok": 0.18,
                   "flash_wait_s_tok": 0.05, "mgmt_s_tok": 0.002, "cpu_s_tok": 0.23,
                   "loop_overhead_s_tok": 0.001, "majflt_tok": 0.2,
                   "mtp_drafted": 30, "mtp_accepted": 28, "mtp_decodes": 14, "drafted_steps": 28,
                   "mtp_draft_s_tok": 0.004, "token_demand_mib": 632.0, "cache_evictions": 120,
                   "cache_budget_mib": int(CONFIG.get("cache-ceil-mb") or 7424),
                   "cache_resident_mib": 7300}
        if CONFIG.get("spec") != "mtp":
            for k in ("mtp_drafted", "mtp_accepted", "mtp_decodes", "drafted_steps",
                      "mtp_draft_s_tok"):
                summary.pop(k, None)
        if not body.get("stream"):
            self._send(200, {
                "id": "mock", "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": len(toks),
                          "prompt_tokens_details": {"cached_tokens": 0}},
                "bmoe": {"summary": summary},
            })
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(obj):
            self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
            self.wfile.flush()

        emit({"choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]})
        for t in toks:
            time.sleep(0.02 + random.random() * 0.01)
            emit({"choices": [{"index": 0, "delta": {"content": t + " "}, "finish_reason": None}]})
        emit({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop",
                           "bmoe": {"summary": summary}}]})
        emit({"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": len(toks),
                                       "prompt_tokens_details": {"cached_tokens": 0}}})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8799)
    a = ap.parse_args()
    print(f"mock on http://127.0.0.1:{a.port} key={KEY}")
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
