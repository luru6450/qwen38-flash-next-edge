# 品質スイートのデータ

`scripts/fetch-eval-data.py` が Hugging Face の datasets-server から取得した固定サンプルです。
手で編集しないでください（`python scripts/fetch-eval-data.py --check` で SHA-256 を検証できます）。

| ファイル | suite | 件数 | 出典 | ライセンス |
|---|---|---|---|---|
| `mmlu.jsonl` | MMLU（10 科目 × 5） | 50 | [cais/mmlu](https://huggingface.co/datasets/cais/mmlu) test | MIT |
| `arc.jsonl` | ARC-Challenge | 25 | [allenai/ai2_arc](https://huggingface.co/datasets/allenai/ai2_arc) test | Apache-2.0 |
| `hs.jsonl` | HellaSwag | 25 | [Rowan/hellaswag](https://huggingface.co/datasets/Rowan/hellaswag) validation | MIT |
| `wg.jsonl` | WinoGrande XL | 25 | [allenai/winogrande](https://huggingface.co/datasets/allenai/winogrande) validation | Apache-2.0 |
| `gsm8k.jsonl` | GSM8K（易） | 10 | [openai/gsm8k](https://huggingface.co/datasets/openai/gsm8k) test offset 0 | MIT |
| `gsm8k-hard.jsonl` | GSM8K（難） | 5 | 同 test offset 600 | MIT |
| `instr.jsonl` | 指示追従（自作） | 10 | このリポジトリ | このリポジトリ |

- 抽出行は `manifest.json` の `offset` / `length` に固定しています。問題を差し替えると
  過去のスコアと比較できなくなるため、変えるときは `--tag` も変えてください。
- `manifest.json` に各ファイルの SHA-256 と件数があります。
- 各レコードは `{id, suite, question|prompt, options?, answer|check, meta}` の形です。

再取得:

```powershell
python .\scripts\fetch-eval-data.py            # 全部
python .\scripts\fetch-eval-data.py --only mmlu arc
python .\scripts\fetch-eval-data.py --check
```
