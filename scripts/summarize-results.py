#!/usr/bin/env python3
"""Turn the JSON files in bench/results into one comparable table.

The measurement scripts each write a self-describing JSON, which is right for
debugging and wrong for "which config won". This reads them all and prints one
row per run, so a device's history is a table instead of a directory listing.

  python scripts/summarize-results.py                    # everything, newest first
  python scripts/summarize-results.py --kind latency      # one kind
  python scripts/summarize-results.py --markdown          # paste into docs
  python scripts/summarize-results.py --tag sd8g3         # runs whose tag contains this

Kinds: latency (per-shape rows), sustained, load, eval, ab (the CSV matrices).
Nothing is inferred: a blank cell means that run did not measure that metric.
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = os.path.join(ROOT, "bench", "results")


def load_runs(pattern: str) -> list[dict]:
    out = []
    for path in glob.glob(os.path.join(RESULTS, pattern)):
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            print(f"skip {os.path.basename(path)}: {e}", file=sys.stderr)
            continue
        d["_file"] = os.path.basename(path)
        out.append(d)
    return out


def fmt(v, digits: int = 2) -> str:
    if v is None or v == "":
        return "-"
    if isinstance(v, float):
        return f"{v:,.{digits}f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


# ---------- latency / load ----------

def kind_of(d: dict) -> str:
    """What wrote this file: eval and latency share the results directory."""
    if "items" in d and "summary" in d:
        return "eval"
    if any(str(r.get("mode", "")).startswith(("latency", "load", "sustained"))
           for r in d.get("rows", [])):
        return "latency"
    return "other"


def latency_rows(runs: list[dict]) -> list[list[str]]:
    rows = []
    for d in sorted(runs, key=lambda r: r.get("when", "")):
        for r in d.get("rows", []):
            if r.get("mode") != "latency":
                continue
            e = r.get("engine") or {}
            rows.append([
                d.get("tag", "?"), r.get("shape", "?"),
                fmt(r.get("prompt_tokens")), fmt(r.get("ttft_s"), 1),
                fmt(r.get("prefill_tok_s"), 1), fmt(r.get("decode_tok_s"), 2),
                fmt(r.get("tpot_ms"), 0), fmt(r.get("itl_p90_ms"), 0),
                fmt(r.get("cache_hit_pct"), 0), fmt(r.get("read_mib"), 1),
                fmt(e.get("mtp_accept_pct"), 0) if e.get("mtp_accept_pct") is not None else "-",
                fmt(r.get("cached_tokens")),
                d.get("when", ""),
            ])
    return rows


LATENCY_HEAD = ["tag", "shape", "prompt", "ttft_s", "prefill_t/s", "decode_t/s",
                "tpot_ms", "p90_ms", "hit%", "read_MiB/turn", "mtp%", "reused_tok", "when"]


def sustained_rows(runs: list[dict]) -> list[list[str]]:
    rows = []
    for d in sorted(runs, key=lambda r: r.get("when", "")):
        summary = [r for r in d.get("rows", []) if r.get("mode") == "sustained-summary"]
        if not summary:
            continue
        s = summary[0]
        rows.append([
            d.get("tag", "?"),
            fmt(s.get("first_third_tok_s"), 2), fmt(s.get("last_third_tok_s"), 2),
            fmt(s.get("throttle_pct"), 1), fmt(s.get("max_cpu_c"), 1),
            fmt(s.get("min_mem_available_mib")), fmt(s.get("mj_per_token"), 1),
            "yes" if s.get("energy_valid") is True else "no" if s.get("energy_valid") is False else "?",
            d.get("when", ""),
        ])
    return rows


SUSTAINED_HEAD = ["tag", "tok/s first", "tok/s last", "throttle%", "max CPU C",
                  "min free MiB", "mJ/tok", "energy valid", "when"]


def load_rows(runs: list[dict]) -> list[list[str]]:
    rows = []
    for d in sorted(runs, key=lambda r: r.get("when", "")):
        for r in d.get("rows", []):
            if r.get("mode") != "load":
                continue
            rows.append([
                d.get("tag", "?"), fmt(r.get("wall_s"), 1), fmt(r.get("engine_load_s"), 1),
                fmt(r.get("cold_ttft_s"), 1), fmt(r.get("compute_threads")),
                fmt(r.get("busy_threads")), r.get("backend", "-"),
                os.path.basename(r.get("model") or "") or "-", d.get("when", ""),
            ])
    return rows


LOAD_HEAD = ["tag", "ready_s", "engine_load_s", "cold TTFT s", "threads", "busy",
             "backend", "model", "when"]


# ---------- eval ----------

def eval_rows(runs: list[dict]) -> list[list[str]]:
    rows = []
    for d in sorted(runs, key=lambda r: r.get("when", "")):
        if kind_of(d) != "eval":
            continue
        s = (d.get("summary") or {}).get("suites") or {}
        o = (d.get("summary") or {}).get("overall") or {}
        det = d.get("determinism") or {}
        det_ok = sum(1 for v in det.values() if isinstance(v, dict) and v.get("identical")
                     and (v.get("chars") or [0])[0] > 0)
        cfg = d.get("config") or {}
        # A determinism-only run has no scored item: 0.0% there would read as "answered everything
        # wrong", so an empty suite prints "-" instead.
        def pct(suite):
            v = None if not s else (s.get(suite) or {}).get("accuracy")
            return "-" if v is None else fmt(v * 100, 0)
        rows.append([
            d.get("tag", "?"),
            "-" if not o.get("n") else fmt(o.get("accuracy", 0) * 100, 1),
            pct("mmlu"), pct("arc"), pct("hs"), pct("wg"), pct("gsm8k"),
            fmt(o.get("n")),
            f"{det_ok}/{len(det)}" if det else "-",
            str(cfg.get("spec", "-")),
            d.get("when", ""),
        ])
    return rows


EVAL_HEAD = ["tag", "overall%", "mmlu%", "arc%", "hs%", "wg%", "gsm8k%", "n",
             "determinism", "spec", "when"]


# ---------- ab matrices ----------

def ab_rows() -> list[list[str]]:
    rows = []
    for path in sorted(glob.glob(os.path.join(RESULTS, "ab", "*.csv"))):
        matrix = os.path.basename(path).split("-")[1] if "-" in os.path.basename(path) else "?"
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                rows.append([matrix,
                             r.get("tag", "-"), r.get("tok_s", "-"), r.get("prefill_tps", "-"),
                             r.get("hit_pct", "-"), r.get("read_mib_tok", "-") or r.get("read_mib", "-"),
                             r.get("io_s_tok", "-"), r.get("compute_s_tok", "-"),
                             r.get("mtp_pct", "-"),
                             r.get("spec", "-"), r.get("draft", "-"),
                             r.get("dense", "-"), r.get("ceil_mb", "-"),
                             r.get("thermal_c", "-"), os.path.basename(path)])
    return rows


AB_HEAD = ["matrix", "tag", "tok/s", "prefill t/s", "hit%", "read MiB/tok", "io s/tok", "cpu s/tok",
           "mtp%", "spec", "draft", "dense", "ceil MiB", "CPU C", "file"]


# ---------- printing ----------

def print_table(head: list[str], rows: list[list[str]], markdown: bool) -> None:
    if not rows:
        print("  (no matching runs)")
        return
    widths = [len(h) for h in head]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    if markdown:
        print("| " + " | ".join(h.ljust(w) for h, w in zip(head, widths)) + " |")
        print("|" + "|".join("-" * (w + 2) for w in widths) + "|")
        for r in rows:
            print("| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |")
        return
    print("  ".join(h.ljust(w) for h, w in zip(head, widths)))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)))


def median_note(runs: list[dict]) -> None:
    """Repeat runs of the same tag: is the spread inside the noise floor?"""
    by_tag: dict[str, list[float]] = {}
    for d in runs:
        for r in d.get("rows", []):
            if r.get("mode") == "latency" and r.get("decode_tok_s"):
                by_tag.setdefault(f"{d.get('tag')} {r.get('shape')}", []).append(r["decode_tok_s"])
    repeats = {k: v for k, v in by_tag.items() if len(v) > 1}
    if not repeats:
        return
    print("\nrepeated runs (spread inside a tag):")
    for k, v in sorted(repeats.items()):
        lo, hi = min(v), max(v)
        spread = 100 * (hi / lo - 1) if lo else 0
        print(f"  {k:<28} n={len(v)} median {statistics.median(v):.2f} tok/s "
              f"spread {spread:.1f}%")


def main() -> int:
    global RESULTS
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kind", choices=["latency", "sustained", "load", "eval", "ab", "all"],
                    default="all")
    ap.add_argument("--tag", help="keep runs whose tag contains this substring")
    ap.add_argument("--dir", default=RESULTS)
    ap.add_argument("--markdown", action="store_true", help="emit markdown tables")
    a = ap.parse_args()

    RESULTS = os.path.abspath(a.dir)
    if not os.path.isdir(RESULTS):
        print(f"no results directory at {RESULTS}")
        return 1

    runs = load_runs("*.json")
    if a.tag:
        runs = [r for r in runs if a.tag in str(r.get("tag", ""))]
    print(f"{len(runs)} run file(s) in {RESULTS}"
          + (f" matching tag '{a.tag}'" if a.tag else ""))

    want = a.kind
    if want in ("latency", "all"):
        print("\n== latency")
        print_table(LATENCY_HEAD, latency_rows(runs), a.markdown)
    if want in ("sustained", "all"):
        print("\n== sustained")
        print_table(SUSTAINED_HEAD, sustained_rows(runs), a.markdown)
    if want in ("load", "all"):
        print("\n== load")
        print_table(LOAD_HEAD, load_rows(runs), a.markdown)
    if want in ("eval", "all"):
        print("\n== quality")
        print_table(EVAL_HEAD, eval_rows(runs), a.markdown)
    if want in ("ab", "all"):
        print("\n== A/B matrices")
        print_table(AB_HEAD, ab_rows(), a.markdown)
    if want in ("latency", "all") and not a.markdown:
        median_note(runs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
