import io
import json

p = r"C:\temp\opencode\qwen38\app-src\catalog\models.json"
d = json.load(io.open(p, encoding="utf-8"))
d["about"] = (
    "Qwen3.8-Flash-Next on a 16 GB phone, streamed from flash. Q2_0 is the fastest build "
    "(no lookup-table formats); IQ3_S is the quality build. The 51B n-gram table is held "
    "mmap'd and read a row at a time, so it costs storage, not RAM."
)

q2 = [
    {
        "name": "Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf",
        "bytes": 37623740192,
        "sha256": "69820c02ec7d0b45ef2ebb19d6620299db749fe2aded7f39f93c6b88b199b720",
        "url": "https://huggingface.co/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF/resolve/main/Q2_0/Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf?download=true",
    },
    {
        "name": "Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf",
        "bytes": 28800138432,
        "sha256": "316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113",
        "url": "https://huggingface.co/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF/resolve/main/Q2_0/Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf?download=true",
    },
    {
        "name": "mmproj-Qwen3.8-Flash-Next-BF16.gguf",
        "bytes": 907543008,
        "sha256": "b1a82259702816a5330d7bd7607cd9676b11780e79ff7348c21103ff3ce49bd0",
        "url": "https://huggingface.co/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF/resolve/main/mmproj-Qwen3.8-Flash-Next-BF16.gguf?download=true",
    },
]

iq3 = [
    {
        "name": "Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-00001-of-00002.gguf",
        "bytes": 54817524224,
        "sha256": "4c1eb2ceb4915e1192f4f386021897bde56a97f40a0bb78bb86465e0f7d2aca3",
        "url": "https://huggingface.co/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF/resolve/main/IQ3_S/Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-00001-of-00002.gguf?download=true",
    },
    {
        "name": "Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-00002-of-00002.gguf",
        "bytes": 28800138432,
        "sha256": "316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113",
        "url": "https://huggingface.co/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF/resolve/main/IQ3_S/Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-00002-of-00002.gguf?download=true",
    },
    {
        "name": "mmproj-Qwen3.8-Flash-Next-BF16.gguf",
        "bytes": 907543008,
        "sha256": "b1a82259702816a5330d7bd7607cd9676b11780e79ff7348c21103ff3ce49bd0",
        "url": "https://huggingface.co/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF/resolve/main/mmproj-Qwen3.8-Flash-Next-BF16.gguf?download=true",
    },
]

mtp = {
    "name": "mtp-Qwen3.8-Flash-Next-Q4_K_M.gguf",
    "bytes": 2786204800,
    "sha256": "8087dbb39fc73f79ac069b1debe4069a44b73ada900c8bd761569d43a5a90231",
    "url": "https://huggingface.co/unsloth/Qwen3.8-Flash-Next-GGUF/resolve/main/MTP/mtp-Qwen3.8-Flash-Next-Q4_K_M.gguf?download=true",
}

models = [m for m in d.get("models", []) if not m.get("id", "").startswith("qwen3.8")]
models += [
    {
        "id": "qwen3.8-flash-next-q2_0",
        "title": "Qwen3.8-Flash-Next",
        "quant": "GSQ-RCO Q2_0",
        "blurb": "125B total / 6B active. 66 GB on disk, fastest decode build: no lookup-table formats, so expert reads stay cheap. Needs 16 GB RAM and 70 GB free.",
        "files": q2,
    },
    {
        "id": "qwen3.8-flash-next-iq3_s",
        "title": "Qwen3.8-Flash-Next",
        "quant": "GSQ-RCO IQ3_S",
        "blurb": "The quality build: 85 GB on disk, 3.5 bpw. Slower than Q2_0 on a phone but the strongest 2-4 bit operating point.",
        "files": iq3,
    },
    {
        "id": "qwen3.8-flash-next-mtp-head",
        "title": "Qwen3.8-Flash-Next MTP head",
        "quant": "Q4_K_M",
        "blurb": "Optional speculative-decoding head (2.8 GB). Set Speculative drafts = MTP head and point MTP head file at it. On a 16 GB phone it competes with the expert cache: measure both ways.",
        "files": [mtp],
    },
]
d["models"] = models
io.open(p, "w", encoding="utf-8").write(json.dumps(d, ensure_ascii=False, indent=2) + "\n")
print("entries:", [(m["id"], len(m["files"]), round(sum(f["bytes"] for f in m["files"]) / 1e9, 1)) for m in models])
