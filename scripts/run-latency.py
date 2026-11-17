#!/usr/bin/env python3
"""Latency, prefill-scaling, cold-load and sustained-load meters for Qwen3.8 Edge.

Everything is measured from the streaming API, so the numbers are what a client
actually feels. Tokens arrive one SSE chunk at a time (docs/server-api.md), which
gives a per-token timestamp and therefore TTFT, inter-token latency and its
tail - not just an average.

Modes
  latency     four prompt shapes (128 / 512 / 2048 / 3072 tokens), 64-128 out.
              Each prompt starts with a fresh nonce, so nothing is KV-cached and
              the prefill is real.
  load        unload, reload, time to ready, then the first token afterwards.
  sustained   generate continuously for N seconds with the screen on, sampling
              CPU temperature, free RAM and charge; reports tok/s per minute,
              the throttle ratio and joules per token (unplugged only).
  all         latency, then sustained.

Usage
  python scripts/run-latency.py                        # latency + sustained 10 min
  python scripts/run-latency.py --modes latency
  python scripts/run-latency.py --modes sustained --seconds 900 --tag hot-room
  python scripts/run-latency.py --modes load

Comparability: the shapes match MLPerf Mobile's TTFT / TPOT vocabulary. That
suite runs 1B-8B models on CPU/NPU, so no score is directly comparable; the
definitions are, and we report both so the numbers can be read by others.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import statistics
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = os.path.join(ROOT, "bench", "results")
DEFAULT_ADB = r"C:\temp\opencode\platform-tools\platform-tools\adb.exe"

FILLER = (
    "The archive records how a small team kept a machine running through a long winter. "
    "Each entry describes the weather, the work done that day, and the parts that failed. "
    "The notes are plain and repeat often, because the same tasks came back every week. "
)


# ---------- transport ----------

def read_key(package: str, adb: str, override: str | None) -> str:
    if override:
        return override
    out = subprocess.run([adb, "shell", "run-as", package, "cat", "no_backup/server-api-key"],
                         capture_output=True, text=True, timeout=60)
    key = (out.stdout or "").strip()
    if not key:
        raise SystemExit("could not read the API key via adb; pass --key")
    return key


def get_json(base: str, key: str, path: str, timeout: int = 60) -> dict:
    req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def post_json(base: str, key: str, path: str, body: dict, timeout: int = 120) -> dict:
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def stream_chat(base: str, key: str, body: dict, max_seconds: float = 1800) -> dict:
    """Run one streaming completion; return token timestamps and the summary."""
    u = urlparse(base)
    conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=max_seconds)
    payload = dict(body, stream=True, stream_options={"include_usage": True})
    started = time.perf_counter()
    conn.request("POST", "/v1/chat/completions", body=json.dumps(payload),
                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    resp = conn.getresponse()
    if resp.status != 200:
        detail = resp.read().decode("utf-8", "replace")[:400]
        conn.close()
        raise RuntimeError(f"HTTP {resp.status}: {detail}")

    times: list[float] = []
    summary: dict = {}
    usage: dict = {}
    finish = ""
    first_text = ""
    while True:
        line = resp.readline()
        if not line:
            break
        if not line.startswith(b"data:"):
            continue
        raw = line[5:].strip()
        if raw == b"[DONE]":
            break
        try:
            chunk = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if chunk.get("usage"):
            usage = chunk["usage"]
        # The server puts the run's telemetry on the chunk itself (http_server.cpp writes
        # `bmoe` beside `choices`), not inside a choice. Reading it from the choice silently
        # produced empty summaries, which is how the engine columns went blank once.
        if (chunk.get("bmoe") or {}).get("summary"):
            summary = chunk["bmoe"]["summary"]
        for ch in chunk.get("choices") or []:
            if ch.get("finish_reason"):
                finish = ch["finish_reason"]
            d = ch.get("delta") or {}
            text = d.get("content") or d.get("reasoning_content") or ""
            if text and not (chunk.get("bmoe") or {}).get("reset"):
                times.append(time.perf_counter())
                if not first_text:
                    first_text = text[:20]
    conn.close()
    end = time.perf_counter()

    n = len(times)
    ttft = (times[0] - started) if n else None
    gaps = [b - a for a, b in zip(times, times[1:])]
    res = {
        "started": started,
        "wall_s": round(end - started, 3),
        "tokens_streamed": n,
        "usage": usage,
        "summary": summary,
        "finish": finish,
        "first_text": first_text,
    }
    if n >= 2:
        res.update({
            "ttft_s": round(ttft, 3),
            "decode_s": round(times[-1] - times[0], 3),
            "decode_tok_s": round((n - 1) / (times[-1] - times[0]), 3),
            "tpot_ms": round(1000 * statistics.fmean(gaps), 1),
            "itl_p50_ms": round(1000 * statistics.median(gaps), 1),
            "itl_p90_ms": round(1000 * _pct(gaps, 90), 1),
            "itl_max_ms": round(1000 * max(gaps), 1),
        })
    elif n == 1:
        res.update({"ttft_s": round(ttft, 3), "decode_s": 0.0, "decode_tok_s": None,
                    "tpot_ms": None, "itl_p50_ms": None, "itl_p90_ms": None, "itl_max_ms": None})
    return res


# Keys of bmoe.summary worth keeping (docs/telemetry.md names them; server/json_util.cpp
# summary_json is the authority). Kept as a list so a result file stays readable.
SUMMARY_KEYS = (
    "tok_s", "ttft_s", "prefill_s", "prefill_tps", "prefill_read_mib",
    "cache_hit_pct", "cache_budget_mib", "cache_resident_mib", "cache_evictions", "cache_rereads",
    "read_mib", "token_demand_mib",
    "io_s_tok", "compute_s_tok", "stall_s_tok", "flash_wait_s_tok", "mgmt_s_tok",
    "majflt_tok", "cpu_s_tok", "loop_overhead_s_tok",
    "mtp_drafted", "mtp_accepted", "mtp_decodes", "drafted_steps", "mtp_draft_s_tok",
    "n_prompt", "n_past", "tokens",
)


def engine_row(s: dict) -> dict:
    row = {k: s.get(k) for k in SUMMARY_KEYS}
    drafted, accepted = s.get("mtp_drafted") or 0, s.get("mtp_accepted") or 0
    row["mtp_accept_pct"] = round(100.0 * accepted / drafted, 1) if drafted else None
    # Tokens confirmed per verification pass: 1 accepted draft + the bonus token when drafts land.
    decodes = s.get("mtp_decodes") or 0
    row["mtp_batch"] = round((s.get("tokens") or 0) / decodes, 2) if decodes else None
    return row


def _pct(xs: list[float], p: float) -> float:
    s = sorted(xs)
    if not s:
        return 0.0
    i = min(len(s) - 1, max(0, int(round((p / 100) * (len(s) - 1)))))
    return s[i]


# ---------- prompts ----------

def long_prompt(target_tokens: int, nonce: str, ask: str) -> str:
    # ~0.75 words per token for English prose; the reported prompt_tokens is the
    # authority, this only aims at the right ballpark.
    words = int(target_tokens * 0.75)
    filler = FILLER.split()
    body = " ".join(filler[i % len(filler)] for i in range(words))
    return f"[run {nonce}]\n\n{body}\n\n{ask}"


ASK = ("Summarise what the archive is about in two sentences, then list three "
       "things the team had to repair. Be specific.")


# ---------- device sampling ----------

def sh(adb: str, cmd: str, timeout: int = 20) -> str:
    try:
        p = subprocess.run([adb, "shell", cmd], capture_output=True, text=True, timeout=timeout,
                           errors="replace")
        return p.stdout or ""
    except Exception:
        return ""


def sample_device(adb: str, package: str) -> dict:
    out = sh(adb, 'dumpsys thermalservice | grep Temperature ; '
                  'grep MemAvailable /proc/meminfo ; '
                  f'dumpsys meminfo {package} | grep -E "^ *TOTAL|Native Heap"')
    temps: dict[str, float] = {}
    for line in out.splitlines():
        if "mName=" not in line:
            continue
        name = line.split("mName=")[1].split(",")[0].split()[0]
        m = re.search(r"mValue=([0-9.]+)", line)
        if not m:
            continue
        for kind in ("CPU", "GPU", "battery"):
            if name.startswith(kind):
                temps[kind] = max(temps.get(kind, 0.0), float(m.group(1)))
    mem_avail = None
    total_pss = None
    for line in out.splitlines():
        if "MemAvailable" in line:
            mem_avail = int(line.split()[1]) // 1024
        elif line.strip().startswith("TOTAL"):
            nums = [int(x) for x in line.split() if x.isdigit()]
            if nums:
                total_pss = nums[0] // 1024
    return {"cpu_c": temps.get("CPU"), "gpu_c": temps.get("GPU"), "battery_c": temps.get("battery"),
            "mem_available_mib": mem_avail, "pss_mib": total_pss}


def battery(adb: str) -> dict:
    out = sh(adb, 'for f in charge_counter voltage_now current_now status capacity; do '
                  'echo -n "$f="; cat /sys/class/power_supply/battery/$f 2>/dev/null || echo NA; done')
    d = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            try:
                d[k] = int(v)
            except ValueError:
                d[k] = v.strip()
    return d


# ---------- modes ----------

def mode_latency(base: str, key: str, adb: str, package: str, shapes: list[tuple[int, int]],
                 tag: str) -> list[dict]:
    rows = []
    print("\n== latency (fresh nonce per prompt, so prefill is not cached)")
    print("  target  prompt  ttft_s  prefill_tok/s  decode_tok/s  tpot_ms  p90_ms  hit%  read_MiB/tok")
    run_id = str(int(time.time()))
    for i, (ptok, mtok) in enumerate(shapes):
        prompt = long_prompt(ptok, f"{run_id}-{i}", ASK)
        body = {"messages": [{"role": "user", "content": prompt}],
                "max_tokens": mtok, "think": False,
                "chat_template_kwargs": {"enable_thinking": False}}
        try:
            r = stream_chat(base, key, body)
        except Exception as e:
            print(f"  {ptok:>6}  shape failed: {e}")
            rows.append({"mode": "latency", "tag": tag, "shape": f"{ptok}/{mtok}",
                         "target_prompt_tokens": ptok, "max_tokens": mtok, "error": str(e)})
            continue
        s = r["summary"]
        prompt_tokens = r["usage"].get("prompt_tokens", 0)
        cached = (r["usage"].get("prompt_tokens_details") or {}).get("cached_tokens", 0)
        prefill_tps = round(prompt_tokens / r["ttft_s"], 1) if r.get("ttft_s") else None
        row = {
            "mode": "latency", "tag": tag, "shape": f"{ptok}/{mtok}",
            "target_prompt_tokens": ptok, "max_tokens": mtok,
            "prompt_tokens": prompt_tokens, "cached_tokens": cached,
            "ttft_s": r.get("ttft_s"), "prefill_tok_s": prefill_tps,
            "decode_tok_s": r.get("decode_tok_s"), "tpot_ms": r.get("tpot_ms"),
            "itl_p50_ms": r.get("itl_p50_ms"), "itl_p90_ms": r.get("itl_p90_ms"),
            "itl_max_ms": r.get("itl_max_ms"),
            "tokens": r["tokens_streamed"], "wall_s": r["wall_s"],
            "cache_hit_pct": s.get("cache_hit_pct"), "read_mib": s.get("read_mib"),
            "stall_s_tok": s.get("stall_s_tok"), "io_s_tok": s.get("io_s_tok"),
            "compute_s_tok": s.get("compute_s_tok"), "majflt_tok": s.get("majflt_tok"),
            "mtp_drafted": s.get("mtp_drafted"), "mtp_accepted": s.get("mtp_accepted"),
            "cache_budget_mib": s.get("cache_budget_mib"), "cache_resident_mib": s.get("cache_resident_mib"),
            "engine": engine_row(s),
            "device": sample_device(adb, package),
        }
        rows.append(row)
        print(f"  {ptok:>6}  {prompt_tokens:>6}  {_f(row['ttft_s'],6,1)}  {_f(row['prefill_tok_s'],13,1)}  "
              f"{_f(row['decode_tok_s'],12,2)}  {_f(row['tpot_ms'],7,0)}  {_f(row['itl_p90_ms'],7,0)}  "
              f"{_f(row['cache_hit_pct'],4,0)}  {_f(row['read_mib'],11,1)}")
        e = row["engine"]
        if e["mtp_accept_pct"] is not None:
            print(f"         mtp: {e['mtp_accepted']}/{e['mtp_drafted']} accepted "
                  f"({e['mtp_accept_pct']:.0f}%), {e['mtp_batch']} tok/pass, "
                  f"draft {_f(e['mtp_draft_s_tok']*1000 if e['mtp_draft_s_tok'] else None, 5, 0)} ms/tok")
        if e["flash_wait_s_tok"] is not None and row["tpot_ms"]:
            share = 100.0 * e["flash_wait_s_tok"] / (row["tpot_ms"] / 1000)
            note = "" if share <= 100 else "  (inconsistent: flash wait cannot exceed TPOT)"
            print(f"         flash wait {e['flash_wait_s_tok']*1000:.1f} ms/tok ({share:.0f}% of TPOT), "
                  f"demand {e['token_demand_mib']} MiB/tok, evictions {e['cache_evictions']}{note}")
        if cached:
            print(f"         WARNING: {cached} prompt tokens were reused; the shape is not a cold prefill")
    return rows


def mode_load(base: str, key: str, adb: str, package: str, tag: str) -> list[dict]:
    info = get_json(base, key, "/api/info")
    path = (info.get("model") or {}).get("path")
    print(f"\n== cold load ({path})")
    if info.get("generating"):
        raise SystemExit("a generation is running; wait for it")
    post_json(base, key, "/api/session/unload", {}, timeout=120)
    t0 = time.perf_counter()
    post_json(base, key, "/api/session/load", {"model": path} if path else {}, timeout=120)
    state = ""
    while True:
        time.sleep(2)
        i = get_json(base, key, "/api/info", timeout=30)
        if i.get("state") != state:
            state = i["state"]
            print(f"  state={state} at {time.perf_counter()-t0:.0f}s")
        if state == "ready":
            break
        if state == "error":
            raise SystemExit(f"load failed: {i.get('error')}")
        if time.perf_counter() - t0 > 1800:
            raise SystemExit("load did not finish in 30 minutes")
    wall = time.perf_counter() - t0
    m = i.get("model") or {}
    body = {"messages": [{"role": "user", "content": "Reply with the single word ready."}],
            "max_tokens": 8, "think": False,
            "chat_template_kwargs": {"enable_thinking": False}}
    first = stream_chat(base, key, body)
    row = {
        "mode": "load", "tag": tag, "wall_s": round(wall, 1),
        "engine_load_s": m.get("load_s"), "n_ctx": m.get("n_ctx"),
        "compute_threads": m.get("compute_threads"), "busy_threads": m.get("busy_threads"),
        "streaming": m.get("streaming"), "backend": m.get("backend"),
        "cold_ttft_s": first.get("ttft_s"), "cold_tpot_ms": first.get("tpot_ms"),
        "libs": m.get("backend"),
    }
    print(f"  ready in {wall:.1f}s (engine reports {m.get('load_s')}s), "
          f"cold TTFT {_f(row['cold_ttft_s'],0,2)}s")
    return [row]


def mode_sustained(base: str, key: str, adb: str, package: str, seconds: int, max_tokens: int,
                   tag: str) -> list[dict]:
    print(f"\n== sustained ({seconds}s, {max_tokens} tokens per request, screen on)")
    b0 = battery(adb)
    if str(b0.get("status", "")).lower() not in ("discharging", "not charging"):
        print(f"  NOTE: battery status is {b0.get('status')}; unplug for a valid energy figure")
    started = time.perf_counter()
    run_id = str(int(started))
    rows = []
    i = 0
    while time.perf_counter() - started < seconds:
        i += 1
        prompt = long_prompt(96, f"{run_id}-s{i}", "Continue with three more sentences.")
        body = {"messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_tokens, "think": False,
                "chat_template_kwargs": {"enable_thinking": False}}
        try:
            r = stream_chat(base, key, body, max_seconds=max(120, seconds))
        except Exception as e:
            print(f"  request {i} failed: {e}")
            rows.append({"mode": "sustained", "tag": tag, "elapsed_s": round(time.perf_counter() - started, 1),
                         "error": str(e)})
            break
        s = r["summary"]
        dev = sample_device(adb, package)
        row = {
            "mode": "sustained", "tag": tag, "req": i,
            "elapsed_s": round(time.perf_counter() - started, 1),
            "tokens": r["tokens_streamed"], "wall_s": r["wall_s"],
            "decode_tok_s": r.get("decode_tok_s"), "ttft_s": r.get("ttft_s"),
            "tpot_ms": r.get("tpot_ms"), "itl_p90_ms": r.get("itl_p90_ms"),
            "cache_hit_pct": s.get("cache_hit_pct"), "read_mib": s.get("read_mib"),
            "mtp_drafted": s.get("mtp_drafted"), "mtp_accepted": s.get("mtp_accepted"),
            "engine": engine_row(s),
            "device": dev,
        }
        rows.append(row)
        acc = row["engine"]["mtp_accept_pct"]
        print(f"  {row['elapsed_s']:>6.0f}s  {_f(row['decode_tok_s'],5,2)} tok/s  "
              f"hit {_f(row['cache_hit_pct'],4,0)}%  "
              f"cpu {_f(dev['cpu_c'],5,1)}C  bat {_f(dev['battery_c'],4,1)}C  "
              f"free {dev['mem_available_mib']} MiB  pss {dev['pss_mib']} MiB"
              + (f"  mtp {acc:.0f}%" if acc is not None else ""))

    ok = [r for r in rows if r.get("decode_tok_s")]
    if ok:
        n = max(1, len(ok) // 3)
        first = statistics.median(r["decode_tok_s"] for r in ok[:n])
        last = statistics.median(r["decode_tok_s"] for r in ok[-n:])
        b1 = battery(adb)
        volts = statistics.fmean([v for v in (b0.get("voltage_now"), b1.get("voltage_now")) if isinstance(v, int)]) if any(
            isinstance(v, int) for v in (b0.get("voltage_now"), b1.get("voltage_now"))) else 4.2e6
        tokens = sum(r["tokens"] for r in ok)
        unplugged = str(b0.get("status", "")).lower() in ("discharging", "not charging")
        energy = None
        if unplugged and isinstance(b0.get("charge_counter"), int) and isinstance(b1.get("charge_counter"), int):
            duah = b0["charge_counter"] - b1["charge_counter"]
            energy = duah * 3.6e-3 * (volts / 1e6)  # J
        print(f"\n  median tok/s first third {first:.2f} -> last third {last:.2f} "
              f"({100*(last/first-1):+.1f}%)")
        cpus = [r["device"]["cpu_c"] for r in ok if r["device"]["cpu_c"] is not None]
        free = [r["device"]["mem_available_mib"] for r in ok if r["device"]["mem_available_mib"]]
        print(f"  max CPU {max(cpus):.1f} C  min free RAM {min(free)} MiB" if cpus and free
              else f"  max CPU n/a  min free RAM {min(free) if free else 'n/a'} MiB")
        if energy and tokens:
            print(f"  energy {energy:.0f} J for {tokens} tokens = {energy/tokens*1000:.1f} mJ/token "
                  f"({energy/(time.perf_counter()-started):.2f} W)")
        else:
            print(f"  energy not measured: battery status is {b0.get('status')} (unplug to measure)")
        rows.append({
            "mode": "sustained-summary", "tag": tag,
            "first_third_tok_s": round(first, 3), "last_third_tok_s": round(last, 3),
            "throttle_pct": round(100 * (last / first - 1), 1),
            "max_cpu_c": max(cpus) if cpus else None,
            "min_mem_available_mib": min(free) if free else None,
            "energy_valid": unplugged,
            "energy_j": round(energy, 1) if energy else None,
            "mj_per_token": round(energy / tokens * 1000, 2) if energy and tokens else None,
        })
    return rows


def _f(v, width: int, digits: int) -> str:
    if v is None:
        return " " * width
    return f"{v:>{width}.{digits}f}"


def _key(row: dict) -> str:
    if row["mode"] == "latency":
        return "latency " + row.get("shape", "?")
    if row["mode"] == "load":
        return "load"
    return "sustained"


def compare_files(p1: str, p2: str) -> int:
    """Two latency files: per-shape deltas, so reproducibility is a number, not an opinion."""
    runs = []
    for p in (p1, p2):
        d = json.load(open(p, encoding="utf-8"))
        runs.append((d, {_key(r): r for r in d["rows"]}))
    (da, ra), (db, rb) = runs
    print(f"A: {da['tag']:<18} {da['when']}  {da['model']}")
    print(f"B: {db['tag']:<18} {db['when']}  {db['model']}")
    print(f"\n{'row':<18} {'A tok/s':>8} {'B tok/s':>8} {'delta':>8} "
          f"{'A ttft':>7} {'B ttft':>7} {'A hit%':>7} {'B hit%':>7}")
    for k in sorted(set(ra) & set(rb)):
        x, y = ra[k], rb[k]
        if x.get("error") or y.get("error"):
            print(f"{k:<18} one run failed")
            continue
        ax, bx = x.get("decode_tok_s"), y.get("decode_tok_s")
        d = 100 * (bx / ax - 1) if ax and bx else None
        print(f"{k:<18} {_f(ax,8,2)} {_f(bx,8,2)} "
              f"{(f'{d:+.1f}%' if d is not None else '       -'):>8} "
              f"{_f(x.get('ttft_s'),7,1)} {_f(y.get('ttft_s'),7,1)} "
              f"{_f(x.get('cache_hit_pct'),7,0)} {_f(y.get('cache_hit_pct'),7,0)}")
    sa = [r for r in da["rows"] if r["mode"] == "sustained-summary"]
    sb = [r for r in db["rows"] if r["mode"] == "sustained-summary"]
    if sa and sb:
        x, y = sa[0], sb[0]
        print(f"\nsustained  A {x['first_third_tok_s']:.2f}->{x['last_third_tok_s']:.2f} tok/s "
              f"(throttle {x['throttle_pct']:+.1f}%), B {y['first_third_tok_s']:.2f}->"
              f"{y['last_third_tok_s']:.2f} tok/s (throttle {y['throttle_pct']:+.1f}%)")
        if x.get("mj_per_token") and y.get("mj_per_token"):
            print(f"energy     A {x['mj_per_token']:.1f} mJ/tok, B {y['mj_per_token']:.1f} mJ/tok")
    print("\n+/-10% is the noise floor on this hardware; a smaller delta is 'the same'.")
    return 0


def main() -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--key")
    ap.add_argument("--package", default="dev.qwen38.edge.dev")
    ap.add_argument("--adb", default=DEFAULT_ADB)
    ap.add_argument("--modes", nargs="*", default=["all"], help="latency load sustained all")
    ap.add_argument("--shapes", default="128/64,512/64,2048/64,2816/32",
                    help="prompt/output token pairs for --modes latency")
    ap.add_argument("--seconds", type=int, default=600, help="sustained duration")
    ap.add_argument("--sustained-tokens", type=int, default=512)
    ap.add_argument("--tag", default="default")
    ap.add_argument("--out-dir", default=RESULTS)
    ap.add_argument("--compare", nargs=2, metavar=("BASELINE_JSON", "NEW_JSON"),
                    help="diff two result files instead of measuring")
    a = ap.parse_args()

    if a.compare:
        return compare_files(a.compare[0], a.compare[1])

    key = read_key(a.package, a.adb, a.key)
    try:
        info = get_json(a.base, key, "/api/info")
    except Exception as e:
        print(f"server unreachable at {a.base}: {e}")
        return 2
    if info.get("state") != "ready":
        print(f"no model loaded: state={info.get('state')} error={info.get('error')}")
        return 2
    print(f"model: {info['model']['name']}  ctx {info['model']['n_ctx']}  "
          f"threads {info['model'].get('compute_threads')}  streaming {info['model'].get('streaming')}")
    print(f"start temps: {sample_device(a.adb, a.package)}")

    modes = a.modes
    if "all" in modes:
        modes = ["latency", "sustained"]
    shapes = []
    for part in a.shapes.split(","):
        p, m = part.split("/")
        shapes.append((int(p), int(m)))

    rows: list[dict] = []
    for mode in modes:
        if mode == "latency":
            rows += mode_latency(a.base, key, a.adb, a.package, shapes, a.tag)
        elif mode == "load":
            rows += mode_load(a.base, key, a.adb, a.package, a.tag)
        elif mode == "sustained":
            rows += mode_sustained(a.base, key, a.adb, a.package, a.seconds, a.sustained_tokens, a.tag)
        else:
            raise SystemExit(f"unknown mode {mode}")

    os.makedirs(a.out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = os.path.join(a.out_dir, f"latency-{a.tag}-{stamp}.json")
    out = {"tag": a.tag, "model": info["model"]["name"], "modes": modes,
           "when": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "rows": rows}
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"\nresult -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
