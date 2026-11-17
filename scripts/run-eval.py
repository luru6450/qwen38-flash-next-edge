#!/usr/bin/env python3
"""Run the Qwen3.8 Edge quality suite against the app's HTTP server.

The suite is deliberately small and machine-scored: short multiple-choice sets
(ARC-Challenge, HellaSwag, WinoGrande, MMLU), grade-school maths (GSM8K), ten
instruction-following checks, and a determinism check. It answers one question
that speed measurements cannot: did the quantisation, the profile, or
speculative decoding change what the model says?

Cost at ~4 tok/s: about 10-15 minutes for the default set. Run it once per model
file, and again only when something that can change output changes (MTP on/off,
quant file, chat template). It is not part of the speed A/B loop.

Usage:
  python scripts/run-eval.py                          # all suites, auto API key
  python scripts/run-eval.py --suites mmlu arc wg      # subset
  python scripts/run-eval.py --tag q2_0-mtp2           # label the result file
  python scripts/run-eval.py --dry-run                 # test scoring, no server

Exit code is 0 when every request completed, 2 when the server was unusable.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "bench", "data")
RESULTS = os.path.join(ROOT, "bench", "results")
DEFAULT_ADB = r"C:\temp\opencode\platform-tools\platform-tools\adb.exe"

LETTERS = "ABCDEFGH"

DETERMINISM_PROMPTS = [
    ("det-haiku", "Write a haiku about a phone that runs a 125B model.", 64),
    ("det-colours", "Name three colours and explain in one sentence each why they are calming.", 96),
    ("det-moe", "Explain the difference between a mixture-of-experts model and a dense model in two sentences.", 96),
]


# ---------- prompts ----------

def choice_prompt(q: dict) -> str:
    lines = [q["question"].strip(), ""]
    for i, opt in enumerate(q["options"]):
        lines.append(f"{LETTERS[i]}. {opt.strip()}")
    lines += ["", "Answer with the letter of the correct option and nothing else."]
    return "\n".join(lines)


def prompt_for(q: dict) -> str:
    if q["suite"] in ("arc", "hs", "wg", "mmlu"):
        return choice_prompt(q)
    if q["suite"].startswith("gsm8k"):
        return (
            "Solve the problem. Show at most three short steps, then put the final "
            "number on the last line as: Answer: <number>\n\n" + q["question"].strip()
        )
    if q["suite"] == "instr":
        return q["prompt"]
    raise ValueError(f"no prompt builder for {q['suite']}")


def max_tokens_for(suite: str) -> int:
    if suite in ("arc", "hs", "wg", "mmlu"):
        return 8
    if suite.startswith("gsm8k"):
        return 256
    if suite == "instr":
        return 64
    return 96


# ---------- scoring ----------

def first_letter(text: str, valid: int) -> str | None:
    """The first standalone A-H in the answer, ignoring 'A.' style numbering."""
    for m in re.finditer(r"(?<![A-Za-z])([A-Ha-h])(?![A-Za-z])", text or ""):
        ch = m.group(1).upper()
        if LETTERS.index(ch) < valid:
            return ch
    return None


def numbers(text: str) -> list[str]:
    return re.findall(r"-?\d[\d,]*(?:\.\d+)?", text or "")


def score_choice(q: dict, content: str, reasoning: str) -> tuple[bool, str, str]:
    valid = len(q["options"])
    pred = first_letter(content, valid)
    if pred is None:
        # Some models answer with the option number instead of its letter.
        m = re.search(r"(?<![0-9])([1-8])(?![0-9])", content or "")
        if m and 1 <= int(m.group(1)) <= valid:
            pred = LETTERS[int(m.group(1)) - 1]
    if pred is None:
        pred = first_letter(reasoning, valid)
        if pred:
            return False, pred, "letter only in reasoning (truncated or think leaked)"
        return False, "", "no letter in answer"
    return pred == q["answer"], pred, ""


def score_numeric(q: dict, content: str, reasoning: str) -> tuple[bool, str, str]:
    text = content or ""
    m = list(re.finditer(r"(?i)answer\s*[:=]\s*\$?\s*(-?[\d,]+(?:\.\d+)?)", text))
    used_marker = bool(m)
    pred = m[-1].group(1) if m else None
    if pred is None:
        nums = numbers(text) or numbers(reasoning)
        pred = nums[-1] if nums else None
    if pred is None:
        return False, "", "no number in answer"
    try:
        ok = math.isclose(float(pred.replace(",", "")), float(q["answer"].replace(",", "")),
                          rel_tol=1e-6, abs_tol=1e-6)
    except ValueError:
        ok = pred.replace(",", "") == q["answer"].replace(",", "")
    note = "" if used_marker else "no Answer: marker; used last number"
    return ok, pred, "" if ok else (note or "wrong value")


def _clean(text: str) -> str:
    t = (text or "").strip()
    t = re.sub(r"^[\"'`]+|[\"'`]+$", "", t)
    return t.rstrip(".").strip()


def score_instr(check: dict, content: str, reasoning: str) -> tuple[bool, str, str]:
    text = _clean(content or "")
    kind = check["type"]
    if kind == "exact":
        return text.lower() == check["value"].lower(), text[:80], "" if text.lower() == check["value"].lower() else "text differs"
    if kind == "lines_start":
        lines = [l.strip() for l in (content or "").strip().splitlines() if l.strip()]
        ok = len(lines) == check["count"] and all(l.startswith(check["prefix"]) for l in lines)
        return ok, f"{len(lines)} lines", "" if ok else f"need {check['count']} lines starting '{check['prefix']}'"
    if kind == "word_count":
        n = len((content or "").split())
        return n == check["count"], f"{n} words", "" if n == check["count"] else f"need {check['count']} words"
    if kind == "json_keys":
        m = re.search(r"\{.*\}", content or "", re.S)
        if not m:
            return False, "no json", "no object"
        try:
            obj = json.loads(m.group(0))
        except Exception:
            return False, "bad json", "does not parse"
        if not isinstance(obj, dict) or not all(k in obj for k in check["keys"]):
            return False, "keys missing", "keys missing"
        blob = json.dumps(obj, ensure_ascii=False).lower()
        ok = all(s.lower() in blob for s in check.get("contains", []))
        return ok, blob[:80], "" if ok else "value not Kyoto/Japan"
    if kind == "json_array":
        m = re.search(r"\[.*\]", content or "", re.S)
        if not m:
            return False, "no array", "no array"
        try:
            arr = json.loads(m.group(0))
        except Exception:
            return False, "bad json", "does not parse"
        ok = isinstance(arr, list) and len(arr) == check["count"] and all(isinstance(x, str) for x in arr)
        return ok, str(arr)[:80], "" if ok else f"need array of {check['count']} strings"
    if kind == "upper_contains":
        letters = "".join(c for c in (content or "") if c.isalpha())
        ok = letters.isupper() and check["value"] in " ".join((content or "").upper().split())
        return ok, letters[:80], "" if ok else "not uppercase or missing expansion"
    if kind == "two_sentences_first_question":
        parts = re.findall(r"[^.!?]*[.!?]", (content or "").strip())
        ok = len(parts) == 2 and parts[0].strip().endswith("?")
        return ok, f"{len(parts)} sentences", "" if ok else "need exactly two, first a question"
    if kind == "no_letter":
        bad = check["letter"].lower() in (content or "").lower()
        nonempty = bool((content or "").strip())
        return (not bad and nonempty), (content or "")[:60], "" if not bad and nonempty else "uses the letter"
    raise ValueError(f"unknown check {kind}")


def score(q: dict, content: str, reasoning: str) -> tuple[bool, str, str]:
    s = q["suite"]
    if s in ("arc", "hs", "wg", "mmlu"):
        return score_choice(q, content, reasoning)
    if s.startswith("gsm8k"):
        return score_numeric(q, content, reasoning)
    if s == "instr":
        return score_instr(q["check"], content, reasoning)
    raise ValueError(f"no scorer for {s}")


# ---------- http ----------

def http_json(base: str, path: str, key: str, body: dict | None = None, timeout: int = 1800) -> dict:
    req = urllib.request.Request(
        base + path,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="GET" if body is None else "POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def api_key(package: str, adb: str, override: str | None) -> str:
    if override:
        return override
    try:
        out = subprocess.run([adb, "shell", "run-as", package, "cat", "no_backup/server-api-key"],
                             capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        raise SystemExit(f"adb not found at {adb}; pass --key instead")
    key = (out.stdout or "").strip()
    if not key:
        raise SystemExit("could not read the API key via adb; pass --key")
    return key


# ---------- stats ----------

def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def summarize(rows: list[dict]) -> dict:
    scored = [r for r in rows if r.get("correct") is not None]
    by: dict[str, list[dict]] = {}
    for r in scored:
        by.setdefault(r["suite"], []).append(r)
    out = {"suites": {}, "overall": {}}
    for name, rs in sorted(by.items()):
        k = sum(1 for r in rs if r["correct"])
        lo, hi = wilson(k, len(rs))
        out["suites"][name] = {
            "n": len(rs),
            "correct": k,
            "accuracy": round(k / len(rs), 4) if rs else 0.0,
            "ci95": [round(lo, 4), round(hi, 4)],
            "mean_completion_tokens": round(statistics.fmean(r["completion_tokens"] for r in rs), 1),
            "mean_prompt_tokens": round(statistics.fmean(r["prompt_tokens"] for r in rs), 1),
            "errors": sum(1 for r in rs if r["note"]),
        }
    k = sum(1 for r in scored if r["correct"])
    lo, hi = wilson(k, len(scored))
    out["overall"] = {
        "n": len(scored),
        "correct": k,
        "accuracy": round(k / len(scored), 4) if scored else 0.0,
        "ci95": [round(lo, 4), round(hi, 4)],
        "generated_tokens": sum(r["completion_tokens"] for r in scored),
        "prompt_tokens": sum(r["prompt_tokens"] for r in scored),
        "wall_s": round(sum(r["wall_s"] for r in scored), 1),
        "decode_tok_s": round(
            sum(r["completion_tokens"] for r in scored) / max(1e-9, sum(r["wall_s"] for r in scored)), 3
        ),
    }
    return out


# ---------- run ----------

def load_suite(name: str, limit: int | None) -> list[dict]:
    path = os.path.join(DATA, f"{name}.jsonl")
    if not os.path.exists(path):
        raise SystemExit(f"missing {path}; run scripts/fetch-eval-data.py first")
    items = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
    return items[:limit] if limit else items


def dry_run(suites: list[str]) -> int:
    """Score the reference answers: proves the checkers and data agree."""
    bad = 0
    for name in suites:
        if name == "determinism":
            continue
        for q in load_suite(name, None):
            if q["suite"] == "instr":
                ok, pred, note = score(q, _reference_instr(q), "")
            elif q["suite"].startswith("gsm8k"):
                ok, pred, note = score(q, f"Answer: {q['answer']}", "")
            else:
                ok, pred, note = score(q, q["answer"], "")
            if not ok:
                bad += 1
                print(f"  FAIL {q['id']}: pred={pred} note={note}")
        print(f"  {name}: {len(load_suite(name, None))} reference items checked")
    print("dry run ok" if not bad else f"{bad} checker failures")
    return 0 if not bad else 1


def _reference_instr(q: dict) -> str:
    """A hand-written answer that satisfies each instruction, used by --dry-run."""
    return {
        "instr-bullets": "- batteries heat\n- the chip works hard\n- no airflow",
        "instr-words": "The wide grey sea rolls slowly under a cold clear winter sky.",
        "instr-json": '{"city": "Kyoto", "country": "Japan"}',
        "instr-digits": "1,2,3,4,5",
        "instr-upper": "RANDOM ACCESS MEMORY",
        "instr-sentences": "Why does the sea move? The wind pushes the water.",
        "instr-repeat": "ready ready ready ready ready",
        "instr-reverse": "sat cat the",
        "instr-json-array": '["red", "yellow", "blue"]',
        "instr-no-e": "gold",
    }[q["id"]]


def compare_runs(p1: str, p2: str) -> int:
    a = json.load(open(p1, encoding="utf-8"))
    b = json.load(open(p2, encoding="utf-8"))
    print(f"A: {a['tag']:<18} {a['when']}  spec={a['config'].get('spec')} draft={a['config'].get('draft')} "
          f"model={os.path.basename(a.get('model_path') or a['model'])}")
    print(f"B: {b['tag']:<18} {b['when']}  spec={b['config'].get('spec')} draft={b['config'].get('draft')} "
          f"model={os.path.basename(b.get('model_path') or b['model'])}")

    sa, sb = a["summary"]["suites"], b["summary"]["suites"]
    print(f"\n{'suite':<12} {'n':>4} {'A acc':>7} {'B acc':>7} {'delta':>8}")
    for name in sorted(set(sa) | set(sb)):
        x, y = sa.get(name), sb.get(name)
        if not x or not y:
            print(f"{name:<12} {x or y} only in one run")
            continue
        d = 100 * (y["accuracy"] - x["accuracy"])
        print(f"{name:<12} {x['n']:>4} {100*x['accuracy']:>6.1f}% {100*y['accuracy']:>6.1f}% {d:>+7.1f}pp")

    ia = {r["id"]: r for r in a["items"] if r.get("correct") is not None}
    ib = {r["id"]: r for r in b["items"] if r.get("correct") is not None}
    flips = [i for i in sorted(set(ia) & set(ib)) if ia[i]["correct"] != ib[i]["correct"]]
    print(f"\nflipped answers: {len(flips)} of {len(set(ia) & set(ib))} shared items")
    for i in flips[:15]:
        print(f"  {i:<28} A={ia[i]['pred'] or '-':<5} B={ib[i]['pred'] or '-':<5} want={ia[i]['answer']}")
    if len(flips) > 15:
        print(f"  ... {len(flips) - 15} more")

    da, db = a.get("determinism") or {}, b.get("determinism") or {}
    if da and db:
        print("\ndeterminism across runs (MTP must be byte-identical):")
        for pid in sorted(set(da) & set(db)):
            x, y = _det_sig(da[pid]), _det_sig(db[pid])
            if x is None or y is None:
                print(f"  {pid:<14} cannot compare (old result format)")
                continue
            print(f"  {pid:<14} {'same' if x == y else 'DIFFERS'}")
        sigs = [(pid, _det_sig(da[pid]), _det_sig(db[pid])) for pid in sorted(set(da) & set(db))]
        if any(x and y and x != y for _, x, y in sigs):
            print("  NOTE: a difference here means the change altered output; it is not a speed-only change.")
            return 1
    return 0


def _det_sig(entry) -> str | None:
    if isinstance(entry, dict):
        if entry.get("sha256"):
            return entry["sha256"][0]
        if entry.get("content") is not None:
            return hashlib.sha256(entry["content"].encode("utf-8")).hexdigest()
    if isinstance(entry, list) and entry:
        return entry[0]
    return None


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
    ap.add_argument("--suites", nargs="*",
                    default=["arc", "hs", "wg", "mmlu", "gsm8k", "gsm8k-hard", "instr", "determinism"])
    ap.add_argument("--limit", type=int, help="cap items per suite (for a quick smoke run)")
    ap.add_argument("--tag", default="default")
    ap.add_argument("--out-dir", default=RESULTS)
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--compare", nargs=2, metavar=("BASELINE_JSON", "NEW_JSON"),
                    help="diff two result files (accuracy per suite, flipped items, determinism)")
    a = ap.parse_args()

    if a.compare:
        return compare_runs(a.compare[0], a.compare[1])
    if a.dry_run:
        return dry_run(a.suites)

    key = api_key(a.package, a.adb, a.key)
    try:
        info = http_json(a.base, "/api/info", key, timeout=30)
    except Exception as e:
        print(f"server unreachable at {a.base}: {e}")
        return 2
    if info.get("state") != "ready":
        print(f"no model loaded: state={info.get('state')} error={info.get('error')}")
        return 2
    cfg = http_json(a.base, "/api/config", key, timeout=30)
    vals = cfg.get("values", {})
    print(f"model : {info['model']['name']}")
    print(f"ctx   : {info['model']['n_ctx']}  backend: {info['model'].get('backend', '?')}")
    print(f"temp  : {vals.get('temp')}  spec: {vals.get('spec')}  draft: {vals.get('draft')}")
    if float(vals.get("temp") or 0) != 0:
        print("WARNING: temp is not 0; quality numbers will not be reproducible")

    started = time.time()
    rows: list[dict] = []
    det: dict[str, dict] = {}

    for suite in a.suites:
        if suite == "determinism":
            print("\n== determinism (same prompt twice, greedy)")
            for pid, prompt, mt in DETERMINISM_PROMPTS:
                outs = []
                for rep in (1, 2):
                    body = {
                        "messages": [{"role": "user", "content": prompt}],
                        "max_tokens": mt, "stream": False, "think": False,
                        "chat_template_kwargs": {"enable_thinking": False},
                    }
                    t0 = time.perf_counter()
                    r = http_json(a.base, "/v1/chat/completions", key, body, a.timeout)
                    wall = time.perf_counter() - t0
                    ch0 = (r.get("choices") or [{}])[0]
                    content = (ch0.get("message") or {}).get("content") or ""
                    outs.append(content)
                    rows.append({
                        "suite": "determinism", "id": f"{pid}-r{rep}", "correct": None,
                        "pred": "", "answer": "", "note": "",
                        "prompt_tokens": r.get("usage", {}).get("prompt_tokens", 0),
                        "completion_tokens": r.get("usage", {}).get("completion_tokens", 0),
                        "wall_s": round(wall, 2), "content": content[:200],
                    })
                same = outs[0] == outs[1] and bool(outs[0].strip())
                det[pid] = {
                    "identical": same,
                    "sha256": [hashlib.sha256(o.encode("utf-8")).hexdigest() for o in outs],
                    "chars": [len(o) for o in outs],
                    "content": outs[0][:400],
                }
                print(f"  {pid}: {'identical' if same else 'DIFFERENT or empty'} "
                      f"({len(outs[0])} chars, {det[pid]['sha256'][0][:12]})")
            continue

        items = load_suite(suite, a.limit)
        print(f"\n== {suite} ({len(items)} items)")
        k = 0
        for i, q in enumerate(items, 1):
            prompt = prompt_for(q)
            mt = max_tokens_for(q["suite"])
            body = {
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": mt, "stream": False, "think": False,
                "chat_template_kwargs": {"enable_thinking": False},
            }
            t0 = time.perf_counter()
            try:
                r = http_json(a.base, "/v1/chat/completions", key, body, a.timeout)
            except Exception as e:
                rows.append({
                    "suite": suite, "id": q["id"], "correct": False, "pred": "",
                    "answer": q.get("answer", ""), "note": f"request failed: {e}",
                    "prompt_tokens": 0, "completion_tokens": 0, "wall_s": 0.0, "content": "",
                })
                print(f"  [{i}/{len(items)}] {q['id']}: REQUEST FAILED {e}")
                continue
            wall = time.perf_counter() - t0
            ch0 = (r.get("choices") or [{}])[0]
            msg = ch0.get("message") or {}
            content = msg.get("content") or ""
            reasoning = msg.get("reasoning_content") or ""
            correct, pred, note = score(q, content, reasoning)
            k += int(correct)
            usage = r.get("usage") or {}
            rows.append({
                "suite": suite, "id": q["id"], "correct": bool(correct), "pred": pred,
                "answer": q.get("answer", ""), "note": note,
                "prompt_tokens": usage.get("prompt_tokens", 0),
                "completion_tokens": usage.get("completion_tokens", 0),
                "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
                "finish": ch0.get("finish_reason", ""),
                "wall_s": round(wall, 2), "content": content[:300],
            })
            print(f"  [{i}/{len(items)}] {q['id']}: {'ok  ' if correct else 'MISS'} "
                  f"pred={pred or '-':<4} want={q.get('answer', '-'):<4} "
                  f"{usage.get('completion_tokens', 0):>3} tok {wall:6.1f}s  acc={k}/{i}")

    summary = summarize(rows)
    out = {
        "tag": a.tag,
        "when": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "base": a.base,
        "model": info["model"]["name"],
        "model_path": info["model"].get("path", ""),
        "config": {k: vals.get(k) for k in ("temp", "spec", "draft", "mtp-head", "ctx-size",
                                            "threads", "dense-weights", "cache-ceil-mb")},
        "elapsed_s": round(time.time() - started, 1),
        "determinism": det,
        "summary": summary,
        "items": rows,
    }
    os.makedirs(a.out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = os.path.join(a.out_dir, f"eval-{a.tag}-{stamp}.json")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print("\n== summary")
    for name, s in summary["suites"].items():
        print(f"  {name:<12} {s['correct']:>3}/{s['n']:<3} = {100*s['accuracy']:5.1f}%  "
              f"ci {100*s['ci95'][0]:.0f}-{100*s['ci95'][1]:.0f}%  "
              f"{s['mean_completion_tokens']:>5.1f} tok/item")
    o = summary["overall"]
    print(f"  {'OVERALL':<12} {o['correct']:>3}/{o['n']:<3} = {100*o['accuracy']:5.1f}%  "
          f"ci {100*o['ci95'][0]:.0f}-{100*o['ci95'][1]:.0f}%  "
          f"{o['wall_s']/60:.1f} min  {o['decode_tok_s']:.2f} tok/s incl. prefill")
    if det:
        ok = sum(1 for v in det.values() if v["identical"] and v["chars"][0] > 0)
        print(f"  determinism: {ok}/{len(det)} prompts identical and non-empty")
    print(f"\nresult -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
