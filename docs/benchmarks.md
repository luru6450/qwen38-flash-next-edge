# 指標とベンチマーク

「限界まで速くする」には、速さを 3 つの層に分けて測る必要があります。このページは
**何を・どう測り・どこで判定するか**の一覧です。実行は 1 コマンドです。

```powershell
pwsh .\scripts\bench-suite.ps1 -Tag sd8g3
```

| 層 | 問い | 主な指標 | スクリプト |
|---|---|---|---|
| 1. 体感遅延 | 押してから最初の文字まで、その後は滑らかか | TTFT、TPOT、prefill tok/s | `run-latency.py --modes latency` |
| 2. 持続性能 | 10 分回して落ちないか、熱いか、電池を食うか | 毎分 tok/s、熱、空き RAM、J/token | `run-latency.py --modes sustained` |
| 3. 品質 | 速くした代償に答えが変わっていないか | 正答率、決定性（greedy で同一出力） | `run-eval.py` |

`scripts/bench.ps1`（既存）は **設定 A/B 用の 1 ターン計測**、`scripts/ab-matrix.ps1` は
その自動行列です。役割が違うので混ぜません。

---

## 1. 指標の定義

### 1.1 遅延（クライアントが感じる時間）

| 指標 | 定義 | 単位 | 目安（16 GB / Q2_0） |
|---|---|---|---|
| `ttft_s` | リクエスト送信 → 最初の本文トークン到着。プロンプト処理を含む | s | 163 tok: 29 s / 2.4k tok: 396 s。**≒ プロンプト長 × 0.162 s** |
| `prefill_tok_s` | `prompt_tokens / ttft`（最初の 1 トークン分だけ過大） | tok/s | 5.6〜6.2（CPU, `threads-batch=6`）。4 スレッドだと 3.6〜4.5 |
| `tpot_ms` | 2 トークン目以降の平均間隔 | ms | 350〜390（＝2.6〜2.9 tok/s） |
| `itl_p90_ms` | トークン間隔の 90 パーセンタイル。体感の「詰まり」 | ms | TPOT の 1.2〜1.5 倍まで（実測 394〜446 ms） |
| `decode_tok_s` | `(n-1) / (最終トークン - 最初のトークン)`。prefill を含まない | tok/s | 2.6〜3.0（6 専門家 + cache 7,168） |

`tok_s` はベンチごとに定義が揺れるので、**この 3 つ（TTFT / TPOT / decode tok/s）を
必ずセットで**記録します。`bmoe.summary.tok_s` は decode 時間だけで計算され、MTP の
draft コストを含みません（[tuning.md](tuning.md#3-mtp-をどう扱うか)）。

### 1.2 エンジン内部（ボトルネックの特定）

`POST /v1/chat/completions` の `bmoe.summary` から取ります（[server-api.md](../..) は
アプリ同梱の `docs/server-api.md`）。

| 指標 | 意味 | 判定 |
|---|---|---|
| `cache_hit_pct` | 必要なエキスパートがキャッシュにあった割合 | この端末は 62〜80%（cache 7,168 + 6 専門家で 80.4%）。下がる＝ceiling 不足か他アプリ |
| `read_mib` | 1 トークンあたりのフラッシュ読み出し | ヒット率の裏返し。MTP ON で増えるのは正常 |
| `stall_s_tok` | 1 トークンあたり I/O 待ち | 0.1 s を超えたらストレージが律速 |
| `io_s_tok` / `compute_s_tok` | 読み出し時間 / 計算時間 | 合計が `1/tok_s` に近いか確認 |
| `majflt_tok` | メジャーフォールト（ページ回収） | 0.5 超はメモリ不足。lmkd の前兆 |
| `mtp_drafted` / `mtp_accepted` | 提案数 / 採用数 | 採用率 80% 未満は損失。`accepted/drafted` |
| `mtp_batch` | 1 検証あたりの確定トークン（`tokens / mtp_decodes`） | 2.4 以上なら効いている |
| `mtp_draft_s_tok` | draft 自体にかかった 1 トークンあたりの時間 | 大きいと提案が重い。`+10%` の壁に効く |
| `cache_budget_mib` / `cache_resident_mib` | 確保 / 常駐 | budget が ceiling に張り付くか |
| `cache_evictions` / `cache_rereads` | 追い出し / 読み直し回数 | 増えるとヒット率の割に遅い |
| `flash_wait_s_tok` | TPOT のうちフラッシュ待ちに消えた分 | TPOT の 50% 超なら I/O 律速 |
| `token_demand_mib` | 1 トークンで要求される MiB | キャッシュ予算との比でヒット率が決まる |

`run-latency.py` はこれらを `engine` ブロックにまとめて JSON へ入れ、画面にも
「flash wait が TPOT の何 % か」「MTP 採用率と tok/pass」を出します。

### 1.3 持続性能

| 指標 | 定義 | 判定 |
|---|---|---|
| `throttle_pct` | 最初の 1/3 と最後の 1/3 の tok/s 中央値の差 | −10% 以内なら実用。−25% は熱設計の限界 |
| `max_cpu_c` | 実行中の CPU センサ最高値 | 80 °C 超が続くなら冷却が必要 |
| `min_mem_available_mib` | `MemAvailable` の最小値 | 500 MiB を切ると lmkd が殺しに来る |
| `pss_mib` | アプリの合計 PSS | モデル + キャッシュ + KV の実占用 |
| `mj_per_token` | 充電なし時の電荷消費 × 電圧 ÷ 生成トークン | 比較用。絶対値は端末で変わる |
| `W` | 実行区間の平均消費電力 | 発熱とバッテリー持ちの目安 |

エネルギーは **充電を外した状態**でのみ有効です。`charge_counter`（µAh）と
`voltage_now`（µV）を実行前後で読み、`ΔµAh × 3.6e-3 × V` でジュールにします。
充電中は `energy_valid=false` になり、値は出しません。

### 1.4 起動

| 指標 | 定義 | 目安 |
|---|---|---|
| `wall_s` | unload → load → `state=ready` まで | 30〜90 s（UFS 4.x） |
| `engine_load_s` | エンジン自身が報告するロード時間 | 上とほぼ一致するか |
| `cold_ttft_s` | ロード直後の 1 回目の TTFT | ページキャッシュが冷えている状態 |

---

## 2. 標準ベンチマークとの関係

**MLPerf Mobile v6.0（2026-06）** が on-device LLM の標準を定義しています。

- モデル: Llama 3.2 1B / 3B Instruct、Llama 3.1 8B Instruct
- データ: TinyMMLU（知識）と IFEval（指示追従）
- 指標: **TTFT** と **TPOT**（本ページと同じ定義）
- Snapdragon 8 系では 8B の NPU 実行もサポート

このアプリのスコアを MLPerf の数値と直接比べることはできません。

1. モデルが 125B-A6B（Q2_0）で、1B〜8B とは桁が違う
2. エキスパートを UFS から流す「streaming MoE」で、RAM 常駐モデルではない
3. エンジンは CPU + Hexagon（SD8G3）で、Adreno/Immortalix の NPU 経路ではない

借りるのは **指標の定義だけ**です。TTFT / TPOT で報告しておけば、他の測定と読み比べられます。
MLPerf アプリ自体はこの GGUF・このエンジンを読み込めないので、実行はしません。

---

## 3. 品質スイート

`scripts/run-eval.py` は 150 問を機械採点します。判定モデル不要、各問のプロンプトは
数百トークン、答えは数トークンなので、**全部で 10〜20 分**です。

| suite | n | 出典 | ライセンス | 何を検出するか |
|---|---|---|---|---|
| `mmlu` | 50（10 科目 × 5） | cais/mmlu test | MIT | 知識。量子化の劣化が最初に出る |
| `arc` | 25 | allenai/ai2_arc ARC-Challenge test | Apache-2.0 | 理科の推論。4 択 |
| `hs` | 25 | Rowan/hellaswag validation | MIT | 常識的な続きの選択 |
| `wg` | 25 | allenai/winogrande_xl validation | Apache-2.0 | 代名詞・照応 |
| `gsm8k` | 10 + 5 | openai/gsm8k test（易 + offset 600 の難） | MIT | 算数。最終数値の一致 |
| `instr` | 10 | 自作（箇条書き数・語数・JSON・禁止文字など） | このリポジトリ | 指示追従。テンプレート/量子化の破損 |
| `determinism` | 3 × 2 | 自作 | このリポジトリ | greedy で同一出力か |

- サンプルは **offset 固定**（`bench/data/manifest.json` に SHA-256）。問題を差し替えると
  過去のスコアと比較できなくなるので、変えるときは tag も変えます。
- 正答率には Wilson 95% 信頼区間を付けます。**n=150 では ±8pp 程度**あるので、
  「10pp 未満の差はノイズ」とみなします。品質はリーダーボードではなく**退行検知**です。
- `determinism` は同じプロンプトを 2 回投げ、本文の SHA-256 を比べます。MTP は
  **同一構成なら決定的**（この端末で 3/3、リロードを挟んでも同じハッシュ）ですが、
  `spec=none` と `spec=mtp` の出力は**バイト一致しません**。検証バッチの幅が変わると
  最後の桁が変わるためで、これは異常ではありません。判定は
  「同一構成内の再現性」＋「`--compare` の品質差 ≤2pp」で行います（実測 −0.7pp）。

### 品質の使いどころ

| 場面 | 実行 |
|---|---|
| モデルファイルを初めて置いた | 全 suite（基準値） |
| `spec=none` → `mtp` | `--suites determinism` を両方で実行し `--compare` |
| 量子化を Q2_0 → IQ3_S | 全 suite。知識系の差を見る |
| プロファイル値だけ変更（キャッシュ等） | 不要（出力に影響しない） |

```powershell
python .\scripts\run-eval.py --tag q2_0-none --suites determinism
# spec=mtp に切り替えてリロード後
python .\scripts\run-eval.py --tag q2_0-mtp2 --suites determinism
python .\scripts\run-eval.py --compare bench\results\eval-q2_0-none-*.json bench\results\eval-q2_0-mtp2-*.json
```

`--compare` は suite ごとの正答率差、反転した問題、determinism の一致を出します。
`determinism` の行が DIFFERS になるのは、**spec 間の比較では正常**です（バッチ幅が違う）。
同じ spec を 2 回測って DIFFERS になったときだけ異常として扱ってください。

---

## 4. 遅延・持続スイート

### 4.1 形（shape）

```
128/64   512/64   2048/64   2816/32      # prompt_tokens / max_tokens
```

各プロンプトの先頭に**毎回違う nonce** を入れます。同じ文を投げると KV が再利用され、
prefill が 0 になって「TTFT が速い」という嘘の数字が出るためです。`cached_tokens` が
0 でない行は警告します。

`ctx-size=4096` なので 2816 が上限側です。4096 を測りたいときは `ctx-size=8192` に
上げてから `--shapes 4096/32` を追加してください（キャッシュが減るので decode は落ちます）。

### 4.2 持続（sustained）

- 画面 ON・輝度固定・充電 OFF・他アプリ終了
- 96 トークンのプロンプト + 512 トークン生成を、指定秒数だけ連続実行
- 各リクエスト後に CPU/GPU/電池温度、`MemAvailable`、PSS を採取
- 最初の 1/3 と最後の 1/3 の tok/s 中央値から `throttle_pct` を出す

10 分回すと、冷却設計と lmkd の挙動がはっきり出ます。**A/B の前に必ず 1 回**。

### 4.3 起動（load）

`POST /api/session/unload` → `POST /api/session/load` → `state=ready` 待ち。
ロード時間は UFS とページキャッシュに強く依存するので、**再起動直後**と**2 回目**を
別々に記録すると差が見えます。

---

## 5. 速度 A/B 行列（`ab-matrix.ps1`）

設定を 1 つだけ変え、**リロードして**測ります。モデルの再ロードが必要なのは、
`spec`・`mtp-head`・`dense-weights`・`cache-*` がロード時に効くためです。

| 行列 | 行 | 目的 |
|---|---|---|
| `basic` | `nomtp` ↔ `mtp` を交互 2 巡 | MTP の採否 |
| `cache` | 2048 / 4096 / 5120 / 6144 / 7168（**MTP OFF**） | ヒット率と lmkd の境界。MTP ON では 2,560 が上限 |
| `dense` | `pinned` / `anon` | dma-buf が通る端末か |
| `mtp` | draft 1 / 2 / 3、draft 2 + `mtp-p-min=0.5` / 0.8 | 提案幅の最適値（MTP が勝った場合だけ）。ゲートは負けを縮めるだけで、10 専門家では `none` に届かない（0.3 → 1.65、0.8 → 2.14 対 2.21） |
| `threads` | 2 / 4 / 6（MTP ON では 4/5/6）。**`threads-batch` は別の行列**（4 / 6 / 8） | decode は計算律速のときだけ効く。prefill はバッチスレッドで 4.5 → 6.1 tok/s（+36%）。プランナの掃引は量子化 matmul で 2 を選ぶ |
| `lossy` | `n-expert-used` 0 / 8 / 6、`drop-cold-experts` 0.3 / 0.5、`expert-substitute` 0.15 | 読み出し量を減らす。**出力が変わる**ので、勝った行を `run-eval.py --suites mmlu --limit 25` で品質確認してから採る。この端末は 6 で +15%（2.57 → 2.96）、MMLU 25 問は 18 → 20。併用と MTP は `combo-sweep.ps1` |

CSV は `read_mib_tok`（**1 トークンあたり**の読み出し）、`io_s_tok`（フラッシュ待ち）、
`compute_s_tok`（計算）も持つので、**その行が I/O 律速か計算律速か**が表から読めます。
`read_mib`（ターン合計）を per-token と取り違えないこと（§7 item 9）。

判定（[tuning.md](tuning.md) と同一）:

1. `spec`: 採用率 ≥75% かつ decode tok/s が **+10% 以上**なら ON。5% 未満は据え置き。
   **散文は `draft 1`、定型文は `draft 2` を 1 行ずつ**入れる（散文 draft 2 は 1.89 で
   `none` 2.21 に負け、draft 1 は 2.33 で +5%）。`mtp-p-min` の行は「負けが縮むか」を
   見るためで、既定 ON の根拠にはしない。採用率はプロンプト依存（定型文 draft 2 で 100% /
   散文 draft 2 で 57%、draft 1 で 83%）なので、用途のプロンプトで測る
2. `cache-mb`: 落ちる（lmkd）1 段手前まで。この端末の実測は 2,048 → 7,168 MiB で
   2.21 → 2.96 tok/s（`n-expert-used=6` 併用時）。**ヒット率 85% は 16 GB では
   届きません**。`auto` は 5,059 を選ぶので、明示した方が 5% 速い
3. `dense-weights`: `pinned` が `anon` より +10% 以上なら pinned
4. `n-expert-used`: **+10% 以上**かつ MMLU 25 問が baseline から **10pp 以内**なら採用。
   25 問では信頼区間が ±16pp と広いので、採るなら**全 150 問スイート**で確認する
   （`run-eval.py --tag q2-k6-q150`。約 50 分。10 専門家の基準は 132/150 = 88.0%）。

各条件 3 ターンの中央値、条件間は 45 秒の冷却。**A→B→A→B** で順序効果を消します。

---

## 6. 実行と出力

```powershell
# 全部（遅延 4 形 + 持続 10 分 + 品質 150 問）
pwsh .\scripts\bench-suite.ps1 -Tag sd8g3-cold

# 短縮（まず動作確認）
pwsh .\scripts\bench-suite.ps1 -Tag smoke -Seconds 120 -SkipEval

# 個別
python .\scripts\run-latency.py --modes latency --tag x
python .\scripts\run-latency.py --modes sustained --seconds 600 --tag x
python .\scripts\run-latency.py --modes load --tag x
python .\scripts\run-eval.py --tag x
pwsh .\scripts\ab-matrix.ps1 -Matrix basic
```

出力は `bench/results/` に JSON（全行）で残ります。

| ファイル | 中身 |
|---|---|
| `latency-<tag>-<時刻>.json` | 形ごとの TTFT/TPOT/ITL、`bmoe.summary`（`engine` ブロック）、端末サンプル |
| `eval-<tag>-<時刻>.json` | 問題ごとの正答/予測/トークン数、suite 集計、determinism |
| `ab/ab-<matrix>-<時刻>.csv` | A/B の 1 行 1 条件（設定値も同じ行に入ります） |
| `bench/data/manifest.json` | 品質データの出典と SHA-256 |

2 回の測定を比べる:

```powershell
# 同じ設定で 2 回（冷却後）→ 再現性
python .\scripts\run-latency.py --compare bench\results\latency-a.json bench\results\latency-b.json

# MTP ON/OFF の出力同一性と正答率
python .\scripts\run-eval.py --compare bench\results\eval-none.json bench\results\eval-mtp.json
```

`run-latency.py --compare` は形ごとの decode tok/s・TTFT・ヒット率の差と、持続の
throttle・mJ/token を並べます。

### 結果を 1 枚の表にする

```powershell
python .\scripts\summarize-results.py                  # 全種類、古い順
python .\scripts\summarize-results.py --kind latency
python .\scripts\summarize-results.py --markdown       # docs に貼れる形
python .\scripts\summarize-results.py --tag sd8g3      # tag で絞る
```

同じ tag で複数回流した場合は、表の下に「中央値とばらつき」が出ます。**同じ条件の
ばらつきが ±10% を超えるなら、その日の測定は使えません**（熱が抜けていない）。

共有するときは、この JSON と `GET /api/plan?cached=1` の結果、端末名（NP03J / XRING O1）を
添えてください。

---

## 7. 測定の落とし穴

1. **1 回目は必ず遅い**。キャッシュ充填とページキャッシュのため。ウォームアップを捨てる
   （`run-eval.py` は各問が独立なので該当しないが、A/B は `bench.ps1` が捨てる）
2. **同じプロンプトは prefill が消える**。KV 再利用。nonce が必要
3. **充電しながら測らない**。10〜20% 落ちる。エネルギーも取れない
4. **熱が抜けるまで待つ**。前の条件から最低 10 分。部屋は 25 °C 以下が望ましい
5. **画面を消さない**。消灯するとアプリがアンロードされる
6. **他アプリを閉じる**。lmkd に殺されると測定にならない
7. **`tok_s` の定義を確認**。`bmoe.summary.tok_s` は decode のみ。MTP の draft は含まない
8. **ばらつきは ±10%**。5% 未満の差は「同じ」とみなす
9. **`read_mib` はターン合計**。`bmoe.summary.read_mib`（= `moe_read_mib`）は decode 中の
   フラッシュ読み出し**合計**で、per-token ではない。per-token は `tokens` で割る
   （`bench.ps1` は 2026-11-15 以降 `MiB/token` とターン合計を併記し、CSV に
   `read_mib_per_tok` 列を持つ）。この取り違えは「1 token で 18 GB 読んだ」という
   ありえない数字になって気づく
10. **ロード時に効く設定は、測る前に適用してリロードする。** `spec` / `mtp-head` / `draft` /
    `dense-weights` / `cache-*` はロード時の値で決まる。`-Reload` を付け忘れると、設定は
    「適用済み」と表示されるのに、そのターンは前の構成で走る。実例: MTP の A/B で
    `think=true` の行だけ `-Reload` を落とし、`drafted 0 / accepted 0` のまま
    「MTP は think で効かない」と読みかけた（`; mtp` 行の `drafted` が 0 なら疑う）。
11. **前の行の設定が残る**（`threads`・`io-threads`・`n-expert-used`・`spec`・`draft`・
    `mtp-p-min`・`drop-cold-experts`・`expert-substitute` など）。`/api/config` は
    差分更新なので、掃引の最後の行が `threads=6` のまま次の掃引に入ると、その掃引の全行が
    6 スレッドで走る。実例: キャッシュ掃引の `threads` 行の後、MTP の行が 1.57 tok/s
    （同じ構成の 4 スレッドは 1.89）。
    
    いちばん危ないのは**出力を変える鍵**です。`lossy-sweep` が最後の行の
    `drop-cold-experts=0.35` / `expert-substitute=0.15` を残したまま次の掃引に入り、
    その `none` 行（本来 314 MiB/token・2.21 tok/s）が **115 MiB/token・2.42 tok/s** に
    見えました。速く見えるので気づきにくく、しかも別のモデルを測っています。
    同じことが `n-expert-used` でも起きました。`lossy-sweep` の `restore` がこの鍵を
    書き戻しておらず、02:44 の `pmin-ab` 全行が **6 専門家**で走りました。このとき
    `config_json` に `n-expert-used` が無く、読み出しが **46〜85 MiB/token** でした。
    10 専門家・cache 2,048 では 314 が下限なので、この 1 列だけで偽物と分かります。
    `config_json` 列にその鍵が無い行は、その掃引のものとして読まないでください
    （`bench/results/ab/INVALID.md`）。**掃引スクリプトは基準値を全部書く**
    （`ab-matrix.ps1` は `$common` に `threads=4` と両方の lossy 鍵、各 `*.ps1` も同様。
    `threads` を振る行列だけ行ごとに上書き）。**判定に使う前に `read_mib_per_tok` を
    一度見る**のが最後の砦です。
12. **無線デバッグが落ちる**。落ちると以降の行は `No device attached.` で即死し、
    スクリプトは exit=1 で先に進むので、**ログだけ見ると「失敗した」ように見えます**。
    掃引の前に `adb get-state` を確かめ、行ごとに `adb connect` をやり直す
    （`work1.ps1` の `Ensure-Device`）。`adb devices` が空でも、数十秒後に
    `adb connect <ip>:<port>` で戻ることが多い（**ポートも IP も**トグルで変わります。
    2026-11-18 のレイテンシ実行中に `.178` → `.100` へ変わり、2 形が `WinError 10061`
    で落ちました。mDNS は新しい IP を広告しても TCP が届かないことがあるので、
    そのときは USB に切り替えて全形を取り直してください）
13. **再起動は掃引を静かに無効化する**。夜間の掃引中に端末が再起動すると、(1) TCP の
    デバッグ端点が消える、(2) REDMAGIC の「超強性能」（`game super = 1`）が **0 に戻る**、
    (3) ページキャッシュが空になる、(4) エンジンが落ちる。`work1.ps1` は 04:05 の再起動で
    以降の行が全部 `No device attached.` になり、同じログの中でブースト ON と OFF の行が
    混ざりました。**掃引の前後に `cat /proc/uptime` と `getprop persist.*`/`game super` を
    記録**し、uptime が掃引時間より短ければその掃引は捨ててください。復旧は
    `adb -s <usb-serial> ...`（USB なら端点が変わらない）→ Game Space で超強性能を入れ直す
14. **UI の自動操作は横向きでタップが落ちる**。`uiautomator dump` の `bounds` は回転後の
    座標（横向き 2880×1800）で返るのに、その中央を `input tap` してもタブバーが反応しません
    （`clickable=true` の親が `[1450,1600][2155,1800]` でも `1802,1740` のタップが無視された）。
    縦向きに固定してから取り直すと通ります:
    `settings put system accelerometer_rotation 0; settings put system user_rotation 0`。
    プロファイルカードの検証（`check-profile.ps1`）はこの順で自動化しました。
    なお**USB ケーブルを抜いた瞬間に adb の経路も消えます**（無線デバッグが前提）。
    ポートはトグル・再起動で変わるので、mDNS（`adb mdns services`）から拾い直してください。
15. **`run-eval.py --compare` の `determinism ... DIFFERS` は設定を変えたときの正常な出力**。
    compare は A と B の同じ prompt のハッシュを突き合わせるので、`n-expert-used` のように
    **出力を変える**ノブを比べると 3/3 が `DIFFERS` になります。同じ構成内の再現性は
    各評価 JSON 自身の `determinism`（例: 4 専門家の 150 問は 3/3 identical）で見てください。
    compare の注記も「差が出たのは速度だけではない」という意味です。また `--compare` は
    **差が 1 問でもあると exit=1 を返します**（エラーではないので、呼び出し側のログで
    `compare exit=1` を見て失敗と読まないでください）。
16. **SoC によっては GPU バックエンドが起動時に無限ループする**。XRING O1 では
    `libggml-opencl.so` が `libGLES_mali.so` を開けず、エンジンはソケットを bind したまま
    シングルスレッド 100% で回り続け、HTTP が一切応答しません（UI は「Engine not running」）。
    切り分けはバックエンドを 1 つずつ足して手動起動するのが早いです（CPU のみ → Vulkan
    追加 → OpenCL 追加で再現）。修正は ARM 公式のドライバ配置に従い
    `LD_LIBRARY_PATH` に **`/vendor/lib64/egl`** を追加すること（`EngineService.kt`）。
    Mali は llama.cpp 公式に未サポートなので、バックエンドは起動してもデバイスは
    警告付きでドロップされます。**「port が LISTEN している＝エンジンが動いている」ではない**
    ことにも注意してください。

---

## 8. 「指標にならない」もの（と、その理由）

| 候補 | 却下理由 |
|---|---|
| perplexity | このサーバは `logprobs` を返さない。計算できない |
| MMLU 全 14k 問 | 4 tok/s では 30 時間。n=50 の退行検知で十分 |
| HumanEval / LiveCodeBench | 1 問 200〜500 トークン。20 問で 1 時間。コーディング用途が主目的になってから |
| MLPerf Mobile アプリ | Llama 3.2 専用で、この GGUF を読めない |
| Antutu / Geekbench | SoC のピーク性能で、メモリ律速の MoE decode と相関が薄い |
| `n-gram` / `predict-prefetch` の単発測定 | すでに実測で負け（[engine-levers.md](engine-levers.md)）。再測定は A/B 行列に組み込むときだけ |

---

## 9. 最初に回す順番

0. `pwsh .\scripts\smoke.ps1` → モデルが載るか、1 トークン出るか（失敗したら logcat を出す）
1. `run-latency.py --modes load` → ロード時間（異常に遅ければ UFS / ページキャッシュを疑う）
2. `run-latency.py --modes latency` → 4 形の TTFT/TPOT（基準値）
3. `run-latency.py --modes sustained --seconds 600` → 熱と lmkd
4. `run-eval.py` → 品質の基準値（`spec=none` の状態で）
5. `ab-matrix.ps1 -Matrix basic` → MTP の採否
6. `ab-matrix.ps1 -Matrix cache` → ceiling の最適値
7. `ab-matrix.ps1 -Matrix dense` → pinned / anon
8. もう一度 2〜3 を回して、熱が抜けた状態で再現するか確認

基準値が揃えば、以後の変更は**同じ tag の JSON を `--compare` で差分を見る**だけです。

---

## 10. モデルが届く前に計測器を検算する

70 GB を落とし終えてから「スクリプトが壊れていた」と気づくのが一番高くつきます。
`scripts/mock-server.py` はアプリの HTTP API を模した**偽サーバ**で、応答の形
（ストリーミングの 1 トークン 1 チャンク、最後のチャンクに `bmoe.summary`、`/api/config`
の読み書き）だけを本物に合わせています。**数値は全部でたらめです**（`spec=mtp` にすると
+18% になる、などと手で書いてあります）。測るためではなく、**配管が通っているか**を
確かめるためのものです。

```powershell
# 別ウィンドウで偽サーバを起動（キーは testkey）
python .\scripts\mock-server.py --port 8799

# 3 つのスクリプトを全部通す
python .\scripts\run-latency.py --base http://127.0.0.1:8799 --key testkey --tag mock `
    --modes latency sustained --seconds 15 --out-dir C:\temp\qwen-mock
python .\scripts\run-eval.py --base http://127.0.0.1:8799 --key testkey --tag mock `
    --out-dir C:\temp\qwen-mock
pwsh .\scripts\ab-matrix.ps1 -Base http://127.0.0.1:8799 -ApiKey testkey `
    -Matrix basic -CooldownS 0 -Turns 1 -OutDir C:\temp\qwen-mock\ab
python .\scripts\summarize-results.py --dir C:\temp\qwen-mock
```

通れば「読み取り → 集計 → JSON/CSV → 表」の経路は健全で、実機で残る失敗は
**端末側（API キー、adb forward、モデルのパス）だけ**になります。`-Base` / `-ApiKey` を
渡したときの `ab-matrix.ps1` は adb を一切触りません（`dumpsys` の熱も読みません）。

1 コマンド版も同じ抜き方で通せます（adb の探索も `dumpsys` も飛ばします）:

```powershell
pwsh .\scripts\bench-suite.ps1 -Tag mock -Base http://127.0.0.1:8799 -ApiKey testkey `
    -Seconds 15 -Matrix basic -OutDir C:\temp\qwen-mock
```

偽サーバの数字を `docs/device-notes.md` に転記してはいけません。tag を `mock` にしておくと
`summarize-results.py --tag` で本番の表から外せます。
