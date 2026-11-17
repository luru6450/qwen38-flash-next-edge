#!/usr/bin/env python3
"""Fetch a fixed, small evaluation sample for the Qwen3.8 Edge quality suite.

Why these sets: each item is short (a few hundred prompt tokens, a handful of
answer tokens), so the whole suite costs minutes of phone time instead of hours,
and every answer is machine-checkable without a judge model. The sample is
pinned by (dataset, config, split, offset, length), not randomly drawn, so two
runs on two devices score the same questions.

Source: the Hugging Face datasets-server rows API (JSON, no parquet, no
`datasets` package). Every file lands in bench/data with a SHA-256 in
manifest.json, so a result can always be traced back to its questions.

Usage:
  python scripts/fetch-eval-data.py                 # fetch everything
  python scripts/fetch-eval-data.py --only mmlu arc # just two sets
  python scripts/fetch-eval-data.py --check         # verify existing files
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "bench", "data")
API = "https://datasets-server.huggingface.co/rows"

LETTERS = "ABCDEFGH"

# Fixed slices. Offsets are arbitrary but frozen: change one and the score is no
# longer comparable to earlier runs.
PLAN = [
    # name, dataset, config, split, offset, length, kind
    ("arc", "allenai/ai2_arc", "ARC-Challenge", "test", 0, 25, "choice"),
    ("hs", "Rowan/hellaswag", "default", "validation", 100, 25, "choice"),
    ("wg", "allenai/winogrande", "winogrande_xl", "validation", 0, 25, "choice"),
    ("gsm8k", "openai/gsm8k", "main", "test", 0, 10, "numeric"),
    ("gsm8k-hard", "openai/gsm8k", "main", "test", 600, 5, "numeric"),
]

# MMLU is one config per subject, so it is sampled per subject instead of by a
# row offset. Ten short subjects; long reading-comprehension ones are left out
# because at 4 tok/s the prompt, not the answer, is what costs.
MMLU_SUBJECTS = [
    "abstract_algebra",
    "astronomy",
    "college_physics",
    "high_school_biology",
    "high_school_chemistry",
    "high_school_world_history",
    "econometrics",
    "computer_security",
    "anatomy",
    "world_religions",
]
MMLU_PER_SUBJECT = 5

# Hand-written, data-driven instruction checks. Each item is a prompt plus a
# check the scorer can evaluate without a judge. `spec` is interpreted by
# run-eval.py (see CHECKERS there).
INSTRUCTIONS = [
    {
        "id": "instr-bullets",
        "prompt": "Give exactly three bullet points, each starting with '- ', about why phones get hot. Nothing before or after the list.",
        "check": {"type": "lines_start", "prefix": "- ", "count": 3},
    },
    {
        "id": "instr-words",
        "prompt": "Write one sentence of exactly 12 words about the sea.",
        "check": {"type": "word_count", "count": 12},
    },
    {
        "id": "instr-json",
        "prompt": 'Answer with valid JSON only, no prose: {"city": "...", "country": "..."} for Kyoto.',
        "check": {"type": "json_keys", "keys": ["city", "country"], "contains": ["kyoto", "japan"]},
    },
    {
        "id": "instr-digits",
        "prompt": "List the numbers 1 to 5 separated by commas with no spaces. Nothing else.",
        "check": {"type": "exact", "value": "1,2,3,4,5"},
    },
    {
        "id": "instr-upper",
        "prompt": "Reply in uppercase letters only. What does RAM stand for?",
        "check": {"type": "upper_contains", "value": "RANDOM ACCESS MEMORY"},
    },
    {
        "id": "instr-sentences",
        "prompt": "Give exactly two sentences. The first sentence must end with a question mark.",
        "check": {"type": "two_sentences_first_question"},
    },
    {
        "id": "instr-repeat",
        "prompt": 'Output the word "ready" five times, separated by single spaces, and nothing else.',
        "check": {"type": "exact", "value": "ready ready ready ready ready"},
    },
    {
        "id": "instr-reverse",
        "prompt": "Rewrite the phrase 'the cat sat' with the words in reverse order. Output the phrase only.",
        "check": {"type": "exact", "value": "sat cat the"},
    },
    {
        "id": "instr-json-array",
        "prompt": 'Reply with only a JSON array of the three primary colours, lowercase strings.',
        "check": {"type": "json_array", "count": 3},
    },
    {
        "id": "instr-no-e",
        "prompt": "Do not use the letter e or E anywhere in your answer. Name one colour.",
        "check": {"type": "no_letter", "letter": "e"},
    },
]


def http_json(url: str, tries: int = 4) -> dict:
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "qwen38-edge-eval/1.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and attempt + 1 < tries:
                time.sleep(2 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt + 1 < tries:
                time.sleep(2 * (attempt + 1))
                continue
            raise RuntimeError(f"network failed for {url}: {e}") from e
    raise AssertionError("unreachable")


def rows(dataset: str, config: str, split: str, offset: int, length: int) -> list[dict]:
    q = urllib.parse.urlencode(
        {"dataset": dataset, "config": config, "split": split, "offset": offset, "length": length}
    )
    d = http_json(f"{API}?{q}")
    got = [r["row"] for r in d.get("rows", [])]
    if len(got) != length:
        raise RuntimeError(
            f"{dataset}/{config}/{split} offset {offset}: asked {length}, got {len(got)}"
        )
    return got


def norm_choice(question: str, options: list[str], answer_index: int, **meta) -> dict:
    if not 0 <= answer_index < len(options) <= len(LETTERS):
        raise ValueError(f"bad option index {answer_index} of {len(options)}")
    return {
        "question": question,
        "options": options,
        "answer": LETTERS[answer_index],
        "meta": meta,
    }


def arc_item(row: dict) -> dict:
    texts = [t.strip() for t in row["choices"]["text"]]
    labels = row["choices"]["label"]
    key = row["answerKey"]
    idx = labels.index(key) if key in labels else int(key) - 1
    return norm_choice(row["question"].strip(), texts, idx, source="ai2_arc")


def hs_item(row: dict) -> dict:
    ctx = row.get("ctx") or (row.get("ctx_a", "") + " " + row.get("ctx_b", ""))
    return norm_choice(ctx.strip(), [e.strip() for e in row["endings"]], int(row["label"]),
                       activity=row.get("activity_label", ""))


def wg_item(row: dict) -> dict:
    return norm_choice(row["sentence"].strip(), [row["option1"], row["option2"]],
                       int(row["answer"]) - 1, source="winogrande_xl")


def mmlu_item(row: dict) -> dict:
    return norm_choice(row["question"].strip(), [c.strip() for c in row["choices"]],
                       int(row["answer"]), subject=row["subject"])


def gsm8k_item(row: dict) -> dict:
    ref = row["answer"].rsplit("####", 1)[-1].strip().replace(",", "")
    return {
        "question": row["question"].strip(),
        "answer": ref,
        "meta": {"reference": row["answer"].strip()[:400]},
    }


def item_id(prefix: str, i: int) -> str:
    return f"{prefix}-{i:03d}"


def build(only: set[str] | None) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}

    for name, dataset, config, split, offset, length, kind in PLAN:
        if only and name not in only:
            continue
        print(f"  {name}: {dataset}/{config}/{split} offset {offset} length {length}")
        raw = rows(dataset, config, split, offset, length)
        made = []
        for i, row in enumerate(raw):
            item = arc_item(row) if name == "arc" else hs_item(row) if name == "hs" \
                else wg_item(row) if name == "wg" else gsm8k_item(row)
            item["id"] = item_id(name, i)
            item["suite"] = name
            item["meta"]["dataset"] = dataset
            item["meta"]["config"] = config
            item["meta"]["split"] = split
            item["meta"]["offset"] = offset + i
            made.append(item)
        out[name] = made

    if not only or "mmlu" in only:
        made = []
        for subject in MMLU_SUBJECTS:
            print(f"  mmlu: cais/mmlu/{subject} test offset 0 length {MMLU_PER_SUBJECT}")
            for row in rows("cais/mmlu", subject, "test", 0, MMLU_PER_SUBJECT):
                item = mmlu_item(row)
                item["id"] = item_id("mmlu-" + subject, len(made))
                item["suite"] = "mmlu"
                item["meta"].update(dataset="cais/mmlu", config=subject, split="test")
                made.append(item)
        out["mmlu"] = made

    if not only or "instr" in only:
        out["instr"] = [
            {**it, "suite": "instr", "meta": {"source": "handwritten"}} for it in INSTRUCTIONS
        ]

    return out


def write(name: str, items: list[dict], manifest: dict) -> None:
    path = os.path.join(OUT, f"{name}.jsonl")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False, sort_keys=True) + "\n")
    h = hashlib.sha256(open(path, "rb").read()).hexdigest()
    manifest[name] = {"file": f"{name}.jsonl", "items": len(items), "sha256": h}


def check_manifest(manifest: dict) -> int:
    bad = 0
    for name, ent in sorted(manifest.items()):
        path = os.path.join(OUT, ent["file"])
        if not os.path.exists(path):
            print(f"  MISSING {path}")
            bad += 1
            continue
        h = hashlib.sha256(open(path, "rb").read()).hexdigest()
        n = sum(1 for _ in open(path, encoding="utf-8"))
        ok = h == ent["sha256"] and n == ent["items"]
        print(f"  {'OK  ' if ok else 'BAD '} {name}: {n} items")
        bad += 0 if ok else 1
    return bad


def main() -> int:
    global OUT
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="*", help="subset: arc hs wg mmlu gsm8k gsm8k-hard instr")
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--check", action="store_true", help="verify existing files against manifest.json")
    a = ap.parse_args()

    OUT = os.path.abspath(a.out)
    os.makedirs(OUT, exist_ok=True)
    mpath = os.path.join(OUT, "manifest.json")

    if a.check:
        if not os.path.exists(mpath):
            print(f"no manifest at {mpath}")
            return 1
        manifest = json.load(open(mpath, encoding="utf-8"))
        bad = check_manifest(manifest["sets"])
        print("all files match" if not bad else f"{bad} file(s) differ")
        return 1 if bad else 0

    manifest = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "api": API,
        "note": "Fixed slices; changing an offset invalidates cross-run comparison.",
        "sets": {},
    }
    built = build(set(a.only) if a.only else None)
    print(f"writing to {OUT}")
    for name, items in built.items():
        write(name, items, manifest["sets"])
        print(f"  wrote {name}.jsonl ({len(items)} items)")

    # Keep previous entries for sets not refetched this time.
    old = {}
    if os.path.exists(mpath):
        try:
            old = json.load(open(mpath, encoding="utf-8")).get("sets", {})
        except Exception:
            old = {}
    old.update(manifest["sets"])
    manifest["sets"] = dict(sorted(old.items()))
    with open(mpath, "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    print(f"manifest -> {mpath}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
