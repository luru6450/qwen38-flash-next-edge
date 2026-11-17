# 測定プロトコル

「なんとなく速い」を避けて、2 台を同じ条件で比べるための手順です。アプリ内のライブ表示でも
数字は見られますが、比較には `scripts/bench.ps1`（HTTP API 経由）を使います。

> **TTFT / TPOT・10 分持続・品質の退行**は [benchmarks.md](benchmarks.md) に分けました。
> そちらは 1 コマンド（`pwsh .\scripts\bench-suite.ps1 -Tag sd8g3`）で、
> 遅延 4 形 + 持続 + 150 問の品質をまとめて記録します。このページは設定 A/B の手順です。

---

## 1. 準備

```powershell
# 端末が見えること
adb devices

# アプリを起動し、Models で Qwen3.8-Flash-Next を Load しておく
adb shell am start -n dev.qwen38.edge.dev/io.bigmoeonedge.app.MainActivity
```

スクリプトは次を自動で行います。

1. `adb forward tcp:8765 tcp:8765`（アプリのサーバは 127.0.0.1:8765）
2. API キーを `adb shell run-as dev.qwen38.edge.dev cat no_backup/server-api-key` で取得
3. `GET /api/info` でロード済みか確認（未ロードなら理由を出して終了）
4. 必要なら設定を `PUT /api/config` で適用
5. `GET /api/plan?cached=1` で現在のプランを表示
6. `/v1/chat/completions` を N 回

> デバッグビルドでないと `run-as` が使えません。この APK はデバッグ署名なので大丈夫です。
> もし `run-as` を拒否されたら、端末側で「Serve on the network」をオンにしてキーを画面から
> 読むか、`-ApiKey` で直接渡してください。

---

## 2. 使い方

```powershell
# 基本: ウォームアップ 1 回 + 本番 3 回（128 トークン）
pwsh .\scripts\bench.ps1 -Turns 3 -MaxTokens 128

# 長めの生成（熱の影響を見る）
pwsh .\scripts\bench.ps1 -Turns 5 -MaxTokens 256

# MTP を試す（spec はロード時にしか効かないので -Reload と一緒に）
pwsh .\scripts\bench.ps1 -Config @{ spec='mtp'; 'mtp-head'='/data/local/tmp/bmoe/mtp-Qwen3.8-Flash-Next-Q4_K_M.gguf' } -Reload

# 設定を 1 つだけ変えて比べる
pwsh .\scripts\bench.ps1 -Config @{ 'cache-mb'=4096 } -Reload

# 変更を戻す（サーバ既定にリセット）
pwsh .\scripts\bench.ps1 -Reset 'cache-ceil-mb','spec','mtp-head' -NoBench

# モデルを読み直してから測る（設定変更の反映）
pwsh .\scripts\bench.ps1 -Reload -Turns 3

# スクリプトから: JSON はファイルで渡す（cmd/PowerShell の引用符で壊れない）
pwsh .\scripts\bench.ps1 -ConfigFile C:\temp\cfg\none.json -Reload -Model /data/local/tmp/bmoe/...00001-of-00002.gguf
```

| パラメータ | 既定 | 意味 |
|---|---|---|
| `-Turns` | 3 | 本番のターン数（ウォームアップは別に 1 回） |
| `-MaxTokens` | 128 | 1 回の生成トークン上限 |
| `-Prompt` | 固定文 | 全ターン同じ文。prefill を揃えるため |
| `-Think` | off | `think=true`（推論テキストあり）。採用率が上がるかの検証用 |
| `-Config` | なし | `PUT /api/config` に渡す値（ハッシュテーブル） |
| `-ConfigJson` | なし | 同じものを JSON 文字列で（`-File` 呼び出し用） |
| `-ConfigFile` | なし | 同じものを JSON ファイルで（**スクリプトからはこれを使う**） |
| `-Reset` | なし | 既定に戻すキー |
| `-Reload` | off | 測定前に `POST /api/session/load` で再ロード |
| `-Model` | アプリの選択中 | `-Reload` で読み直すときの GGUF パス（シャード 1 を指定） |
| `-NoBench` | off | 設定の適用/リセットだけして終わる |
| `-Csv` | 自動 | 追記する CSV のパス（既定 `bench-YYYYMMDD.csv`） |
| `-ApiKey` | 自動 | API キーを明示（`run-as` が使えないとき） |
| `-Serial` | 自動 | 複数端末接続時の `adb -s` |

**`-Config` は `-Reload` より先に適用されます**（2026-11-16 修正）。`spec` や `dense-weights`、
`cache-mb` のようなロード時にしか効かない値は、その後のロードで初めて反映されるためです。
以前は逆順で、`-Reload -Config @{ spec='none' }` が**前の構成のまま**測っていました
（採用率 57% の run が「MTP なし」として記録された）。`-Reload` を伴わないのに
リロードが要る値を書いた場合は警告を出します。


---

## 3. 出力の読み方

1 ターンごとに:

```
turn 2/3  wall 28.1 s
  tokens         : 128 generated / 41 prompt (cached 0)
  decode         : 4.7 tok/s    (median 4.6)
  prefill        : 41.2 tok/s   (41 tokens in 1.0 s)
  cache hit      : 89.2 %       budget 7680 MiB / resident 7412 MiB
  flash read     : 68.3 MiB/token
  mtp            : drafted 87 / accepted 82 (94.3%), 2.6 tokens/decode
```

| 列 | 意味 | 見方 |
|---|---|---|
| `tok_s` | decode の実効速度 | 主指標。中央値で比べる |
| `prefill_tps` | プロンプト処理速度 | 長いプロンプトで効く。decode とは別物 |
| `cache_hit_pct` | エキスパートキャッシュのヒット率 | 85〜90% が 16 GB の実測的な天井。下がったら ceiling か他アプリを疑う |
| `read_mib` | 1 トークンあたりのフラッシュ読み出し | ヒット率の裏返し。MTP ON では**採用率が低いほど増える**（実測: 採用率 100% で ±0%、57% で +19%） |
| `mtp_drafted` / `mtp_accepted` | MTP の提案数 / 採用数 | 採用率 75% 未満なら損をしている可能性（損益分岐は約 71%） |
| `cache_budget_mib` | 実際に確保されたキャッシュ | `auto` が決めた結果 |
| `cached_tokens` | 前回から再利用したプロンプト | 同じ文を送ると prefill が消える |

### MTP の行は「実効速度」で読む

MTP は draft を decode の**間に**走らせるので、`tok_s`（decode 時間だけで計算）は
draft のコストを含みません。`mtp_drafted/mtp_accepted` と 1 検証あたりのトークン数
（`mtp_batch`）を必ず一緒に見てください。CSV では検証グループのコストが先頭行に乗るので、
**`mtp=1` の行と `mtp=0` の行を混ぜて平均しない**でください。

判定は「同じモデルファイルで `spec=none` と `spec=mtp` を交互に 3 回ずつ、中央値」。
採用率が高くても `tok_s` が負けるなら、ヘッドの 2.8 GB がキャッシュを削りすぎているか、
draft 幅が広すぎます。**`mtp_drafted` が 0 の行は計測ミス**です（設定がリロード前に
効いていない。§4 の 11 番）。

**draft 幅は `tok_s` と一緒に `read_mib_per_tok` を見て決めます。** この端末の実測:

| draft | 採用率 | tok/s | MiB/token（`none` 比） | 判定 |
|---|---:|---:|---:|---|
| 1（散文） | 83% | 2.33（+5%） | 303.5（−3%） | 読み出しも減る。安全な既定 |
| 2（散文） | 57% | 1.89（−15%） | 379.3（+21%） | 却下 draft も専門家を読むので負ける |
| 2（定型文） | 100% | 2.68（+31%） | 314（±0%） | 予測しやすい出力なら最良 |

`-Turns 3` の集計は**ウォーム 3 回の平均と中央値**。1 回目（ウォームアップ）はキャッシュ充填と
ページキャッシュのため必ず遅いので、捨てます。

---

## 4. 条件を揃える

これを守らないと、設定の差ではなく環境の差を測ってしまいます。

1. **冷却**: 前の条件から 10 分以上。できれば 25 °C 以下の部屋
2. **充電しない**: 充電中の発熱で 10〜20% 落ちることがある
3. **他アプリを閉じる**: lmkd にモデルを殺されると測定にならない
4. **画面**: 点けたまま、輝度固定。消灯すると 10 分でアンロードされる
5. **順序**: A→B の 1 回ずつでは順序効果が残る。**A→B→A→B** で交互に、各 3 回
6. **同じプロンプト**: `-Prompt` を固定。文が変わると prefill とキャッシュヒットが変わる
7. **ウォームアップを捨てる**: スクリプトが自動で 1 回捨てます
8. **ブースト状態を記録する**: `bench-suite.ps1` は `boost-<tag>.csv` を自動で残します。
   手で測るときも `pwsh .\scripts\boost.ps1 -OutFile bench\results\boost.csv`。
   REDMAGIC の Game Space「超強性能」は decode compute を 0.70 → 0.44 s/token に変えるので、
   OFF の数字と ON の数字を同じ表に混ぜると意味がなくなります（[device-notes.md](device-notes.md) 参照）
9. **MTP はキャッシュを明示して揃える**: `cache-mb=auto` は head を保守的に値付けして
   1,500 MiB まで落とすため、`none` の `auto`（3,500 MiB 前後）と比べてはいけません。
   **`cache-mb` を両方に書く**（16 GB 機なら 2,048）。`ab-matrix.ps1` は `-MtpCacheMb` で
   そうしています。
10. **MTP の行はロード前に空きを確認する**: head 2.8 GB + draft ctx 1.3 GB を足せないと、
    ロードの途中で lmkd に殺されて「応答が切れる」だけの結果が残ります。`ab-matrix.ps1` は
    `MemAvailable` が 11.5 GB 未満なら MTP の行を飛ばして理由を出します。判定は再起動後に行う
    （`am kill-all` では ZRAM が戻りません）
11. **ロード時の設定はリロードしてから測る**: `spec` / `draft` / `mtp-head` / `dense-weights` /
    `cache-*` はロード時にしか効きません。`bench.ps1` は `-Reload` を付けたときだけ再ロードし、
    付け忘れると「適用済み」の表示のまま前の構成で走ります。`drafted 0` はその典型です
12. **前の行の設定が残る**: `threads` や `io-threads` は `/api/config` の差分更新で残ります。
    掃引の最後の行が `threads=6` のまま次に入ると、次の掃引の全行が 6 スレッドで走ります
    （実例: 1.89 のはずの MTP 行が 1.57）。**各行に基準値を書く**。`ab-matrix.ps1` は
    `$common` に `threads=4` を持ち、`threads` 行列だけ行ごとに上書きします

---

## 5. 何を測れば「限界」に近づくか

優先順位は上から:

1. **`spec`**: `none` → `mtp` + **`draft 1`**（定型文なら `draft 2`）。採用率 **75% 以上**かつ
   `tok_s` 勝ちなら ON。同じモデルファイル・**同じ `cache-mb`** で交互に測る（16 GB 機では
   2,048〜2,560。ヘッド 2.8 GB + draft ctx 1.3 GB がキャッシュを削るため）。**プロンプトは
   自分の用途のものを使う** — 定型文 draft 2 が +31%、散文 draft 2 が −15% / draft 1 が +5%
   と符号が反転する。**`mtp-p-min`（確信度ゲート）は散文の負けを縮めるだけ**で、10 専門家では
   0.8 まで上げても `none` 2.21 に届かなかった（0.3 → 1.65、0.8 → 2.14）。2026-11-16 の
   「ゲートで +35%」は `n-expert-used=6` リークによる誤り（`bench/results/ab/INVALID.md`）
2. **`draft`**: 散文なら **1**（採用率 57% → 83%、読み −3%、+5%）、定型文なら **2**。
   `mtp-p-min` はゲートなしの比較を覆さないので、既定はゲートなしの 1。
   `3` はこの端末では測る価値が薄い（desktop でも悪化）。`ab-matrix.ps1 -Matrix mtp`
3. **`cache-mb`**: 16 GB 機の実測は 2,048 → 7,168 MiB で 2.21 → **2.64 tok/s（+19.5%）**、
   読み出し 314 → 82 MiB/token。**7,168 で resident が 40 MiB 追い出される＝RAM の端**なので、
   常用は 6,144〜7,168。8,192 は未測定。`auto` は 5,059 を選び、明示より 5% 遅い。
   落ちたら（lmkd）1 段戻す。**MTP ON では 2,048〜2,560 が上限**（head がキャッシュを削る）
4. **`n-expert-used`**: 10 → 6 で **2.57 → 2.96 tok/s（+15%）**。読み出しも計算も減るので、
   キャッシュを上げ切った後の本命。**出力が変わる**ため、MMLU 25 問（採るなら 150 問）で
   確認してから。`drop-cold-experts` / `expert-substitute` は単独で +9〜10% と弱く、
   まず `n-expert-used=6` だけを試す
5. **`dense-weights`**: `pinned` vs `anon`。+10〜18% の報告あり。pinned が通るかは端末次第。
   `ab-matrix.ps1 -Matrix dense`
6. **`threads` / `threads-batch`**: decode は速いコア数より少なめ（O1: 8 / SD8G3: 6 の前後）。
   多すぎると発熱と取り合いで負ける。**この端末は decode 4 が最良**（7,168 MiB で 2 は 1.50、
   6 は 1.93、4 は 2.64）。**prefill は別で、速いコア数ちょうど（6）が最良**（4.5 → 6.1 tok/s、
   +36%。8 でも同じ）。専門家を減らすと decode は計算律速に戻るので、その構成で測り直す
7. **`io-threads`**: 既定 4。UFS 4.x では 4〜8 が良いとされる。8 で頭打ちなら 4 に戻す
8. **`ctx-size`**: 用途が決まってから。4096 → 8192 でどれだけ落ちるかを知っておく

`scripts/ab-matrix.ps1 -Matrix basic|cache|dense|mtp|threads` はこの 1〜5 を自動で回し、
条件ごとにリロード・冷却・3 ターン計測を行って CSV にします。判定基準は上のとおりです。

各条件は **3 回の中央値**で比べ、差が 5% 未満なら「同じ」とみなしてください。スマホの測定は
±10% 平気でぶれます。

---

## 6. CSV

`bench-YYYYMMDD.csv` に 1 ターン 1 行で追記します（Excel でそのまま開けます）。

```
timestamp,device,soc,package,turn,wall_s,tok_s,prefill_tps,cache_hit_pct,
prompt_tokens,cached_tokens,completion_tokens,read_mib,mtp_drafted,mtp_accepted,
cache_budget_mib,cache_resident_mib,config_json
```

`config_json` にその時の `-Config` が入るので、後から条件で絞り込めます。
共有するときはこの CSV と `GET /api/plan?cached=1` の JSON を添えてください。
