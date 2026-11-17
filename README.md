# Qwen3.8 Edge — Qwen3.8-Flash-Next を 16 GB 実機で動かす

125B 総パラメータ / 6B アクティブの MoE モデル **Qwen3.8-Flash-Next** を、RAM 16 GB の Android
端末（XRING O1 / Snapdragon 8 Gen 3）で、可能な限り速く動かすためのアプリと計測キットです。

ベースは [Helldez/BigMoeOnEdge](https://github.com/Helldez/BigMoeOnEdge) v0.42.0。同プロジェクトの
「重みをフラッシュから必要な分だけ読み、使ったエキスパートを LRU キャッシュに残す」ストリーミング
エンジンを、そのまま公式ビルドのネイティブライブラリで使います。このリポジトリ側の追加は 4 点です。

1. `catalog/models.json` に Qwen3.8-Flash-Next の量子化 2 種と MTP ヘッドを追加（SHA-256 付き）
2. Plan 画面の先頭に **「Qwen3.8-Flash-Next profile」カード**（端末判定 + ワンタップ設定。
   MTP ヘッドがあれば投機デコードも一緒に ON）
3. アプリ識別子・表示名を専用に変更（`dev.qwen38.edge` / 「Qwen3.8 Edge」）
4. 外部 3 プロジェクト（Strata / colibri / project-maya）の評価と、エンジン側の次の一手を
   [docs/engine-levers.md](docs/engine-levers.md) に記録

エンジン本体（C++）は一切変更していません。

---

## 収録物

```
qwen38-flash-next-edge/
├─ apk/Qwen3.8-Edge-1.0.0-dev.apk   インストール用 APK（arm64-v8a、55.4 MB）
├─ scripts/
│   ├─ fetch-models.ps1             PC で GGUF を取得し SHA-256 を検証（重複はハードリンク）
│   ├─ fetch-eval-data.py           品質スイートの固定サンプルを取得・検証
│   ├─ smoke.ps1                    初回起動の検算（ファイル・/load・1 トークン・失敗時 logcat）
│   ├─ install.ps1                  APK インストール / モデルを adb push / 起動
│   ├─ bench.ps1                    HTTP API で設定 A/B 用の 1 ターン計測
│   ├─ boost.ps1                    端末のブースト/熱/クロックを読み取り専用で記録（-Register で Game Space 登録）
│   ├─ bench-suite.ps1              遅延 + 持続 + 品質をまとめて 1 コマンドで
│   ├─ run-latency.py               TTFT/TPOT/ITL、持続（熱・RAM・J/token）、ロード
│   ├─ run-eval.py                  150 問の品質スコアと決定性（--compare 付き）
│   ├─ ab-matrix.ps1                設定行列の自動 A/B（basic/cache/dense/mtp）
│   ├─ summarize-results.py         bench/results を 1 枚の表に
│   └─ mock-server.py               偽 API。モデル到着前にスクリプトを検算する
├─ bench/
│   ├─ data/                        固定サンプル（manifest.json に SHA-256）
│   └─ results/                     測定結果の JSON / CSV
├─ docs/
│   ├─ device-notes.md              2 端末の SoC 構成と期待値、熱の話、実測の記録欄
│   ├─ benchmark.md                 設定 A/B の測定プロトコルと CSV の読み方
│   ├─ benchmarks.md                指標の定義（TTFT/TPOT/持続/品質）と実行方法
│   ├─ tuning.md                    設定項目の意味と A/B の組み方（MTP 含む）
│   ├─ engine-levers.md             外部 3 プロジェクトの評価とエンジン改造の候補
│   └─ build-from-source.md         この APK の再現手順と変更点の全文
├─ patches/                         変更したファイルの実物（コピー）
└─ README.md                        これ
```

---

## 動作要件

| 項目 | 要件 |
|---|---|
| OS | Android 10 以上（minSdk 29、targetSdk 34） |
| CPU | arm64-v8a |
| RAM | 16 GB 推奨（12 GB でも起動するが、キャッシュが小さくなり遅くなる） |
| 空き容量 | Q2_0 のみなら **70 GB 以上**、IQ3_S も置くなら **151 GB 以上**（PC 側は後述のハードリンクで約 55 GB 追加、端末側は実体コピーが必要） |
| ストレージ | UFS 4.x 推奨。エキスパートの読み出し速度がそのまま tok/s になる |
| 権限 | 「すべてのファイルへのアクセス」（dev 版が起動時に要求。adb push したモデルを読むため） |

Q2_0 の内訳: 本体 66.4 GB（37.62 GB + 28.80 GB の 2 シャード）+ mmproj 0.91 GB = 67.3 GB。
IQ3_S は 83.6 GB + mmproj = 84.5 GB。MTP ヘッドは 2.79 GB（任意）。

---

## インストール

```powershell
# APK を入れる（初回。既存の BigMoeOnEdge とは別アプリとして並びます）
adb install -r .\apk\Qwen3.8-Edge-1.0.0-dev.apk

# または scripts/install.ps1 を使う（モデルの push と起動まで面倒を見ます）
pwsh .\scripts\install.ps1 -ModelDir D:\gguf\qwen38
```

パッケージ名は `dev.qwen38.edge.dev`、表示名は「Qwen3.8 Edge」です。上流の
`io.bigmoeonedge.example` とは別アプリなので、既存環境を壊しません。

---

## モデルを端末へ入れる

### A. アプリ内でダウンロード（いちばん簡単、ただし 67 GB の通信）

1. 「Models」タブ → 一覧の下の方にある **Qwen3.8-Flash-Next / GSQ-RCO Q2_0** をタップ
2. 「Download」→ フォアグラウンドで継続。画面を消しても再開できます（`.part` からレジューム）
3. 完了時に SHA-256 を自動検証。不一致ならその場で削除されます

### B. PC で取得して adb push（速くて確実。推奨）

```powershell
# 1) PC に落として検証（-Quant all で Q2_0 + mmproj + MTP ヘッド = 70.1 GB）
pwsh .\scripts\fetch-models.ps1 -OutDir D:\gguf\qwen38 -Quant all

# 2) 端末へ。O_DIRECT が効く /data/local/tmp 配下が速い
#    install.ps1 はサイズ一致のファイルを飛ばすので、中断しても再実行で続きから
pwsh .\scripts\install.ps1 -ModelDir D:\gguf\qwen38 -SkipInstall
```

MTP ヘッドが要らないなら `-Quant q2_0`（67.3 GB）。後からヘッドだけ足すときは
`-Quant mtp` で追加取得できます。

IQ3_S も試す場合は、Q2_0 と同じフォルダに置かず、`-ShareFrom` で重複を省きます。
サブシャード 2 と mmproj は Q2_0 とバイト単位で同一なので、ハードリンクで共有され
新規ダウンロードは 54.8 GB で済みます。

```powershell
pwsh .\scripts\fetch-models.ps1 -OutDir D:\gguf\qwen38-iq3s -Quant iq3_s -ShareFrom D:\gguf\qwen38
```

ハードリンクは同一ボリューム内のみ有効です。**端末側では `ln`（ハードリンク）は
SELinux に拒否されます。`ln -s` は作れますが、アプリからは読めません**
（`/data/local/tmp` は `shell_data_file`、アプリ UID がリンクを辿ると `EACCES`。
アプリのモデル一覧でも「Shards missing … 1 of 2」と数えられます）。実測で確認済みなので、
shard 2 は端末内で実体コピーを作ってください（28.8 GB、`cp` で約 56 秒）。

```powershell
adb shell 'cd /data/local/tmp/bmoe && cp Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-00002-of-00002.gguf && chmod 644 Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-00002-of-00002.gguf'
adb shell 'ls -l /data/local/tmp/bmoe/*IQ3_S*'
```

mmproj は拡張子なしの共通ファイルなので、1 本を両モデルで共用できます。

`adb push` はサイズしか見ないので、中断した転送は `install.ps1` の再実行で続きから
送られます（`-NoShare` で取得側の共有も無効化できます）。

`install.ps1` は push 後に `stat -c %s` でサイズを照合し、`chmod 644` まで行います
（70 GB を送り直さないための仕組みです）。手で push する場合は最後に
`adb shell chmod 644 /data/local/tmp/bmoe/*.gguf` を忘れずに。

`/sdcard/Download/` でも読めますが、エミュレートされた領域なのでバッファード I/O になり、
その分だけ遅くなります（実測で数 %〜十数 %）。**速度を狙うなら `/data/local/tmp/bmoe/`**。

### C. すでに端末にある

Models 画面の「Where models live」に、スキャン対象のフォルダが表示されます。そこに置けば
そのまま一覧に出ます（アプリ内ストレージ、`/data/local/tmp/bmoe`、Downloads）。

> 分割ファイルは **同じフォルダ** に全部置いてください。1 つ目のシャードを開くと、エンジンが
> 残りを同じフォルダから探します。mmproj は無くてもテキスト推論は動きます（画像入力用）。

---

## 初回セットアップ（画面の順番）

1. **Models** — Qwen3.8-Flash-Next Q2_0 が「On disk」になっていることを確認 → **Load**
   （ロードには 10〜60 秒。初回はページキャッシュが冷えているので遅い）
2. **Plan** — 先頭の **Qwen3.8-Flash-Next profile** カードを確認
   - 端末名（XRING O1 / Snapdragon 8 Gen 3）、RAM、クラスタ構成が出ます
   - 「Show the N values」で、これから書き込む設定を先に確認できます
   - MTP ヘッド（2.8 GB）を置いてあれば、**MTP speculative decoding** が ON の状態で出ます
   - **Apply profile** をタップ
3. 同じ画面で **Measure** — 実測プランナが走ります（約 15 秒〜。CPU/GPU/ストレージを測定）
4. 測定結果が出たら **Apply plan** — バックエンドなど、プロファイルが決められない値が実測で決まります
   （キャッシュ・スレッド数・prefill 幅はプロファイルが実測値で先に書きます）
5. **Chat** で話しかける。設定を変えたら Settings の **Reload** で反映

### プロファイルカードが書く値（OFF 9〜10 / ON 11）

| 設定 | 値 | 理由 |
|---|---|---|
| `dense-weights` | `pinned` | 毎トークン読む dense 側を zram に逃がさない（実測 +17.9% の報告あり） |
| `cache-mb` | `(RAM − 8 GiB)` を 128 MiB 丸め、3,072〜7,168（16 GB 機で **7,168**） | `auto` は 5,059 を選び 2.52 tok/s、7,168 は 2.64（+5%）。MTP ON のときは head の分を引いた値（下表） |
| `cache-floor-mb` | RAM の 1/4（16 GB 機で約 4 GB） | システムに残す分。足りないと lmkd に殺される |
| `cache-ceil-mb` | RAM の 1/2（16 GB 機で約 7.5 GB） | エキスパート 128 個/層 = ヒット約 90% の実測点。これ以上は n-gram のページキャッシュを追い出す |
| `threads` | 速いコア数（SD8G3 で 6） | 10 専門家では 2 = 1.50 / 4 = 2.64 tok/s だったが、**4 専門家では 4 = 3.10 / 6 = 3.59 / 8 = 1.05**。速いコア数ぴったり |
| `threads-batch` | 速いコア数（SD8G3 で 6） | prefill が 4.5 → 6.1 tok/s（519 tok の TTFT 115 → 85 s）。decode には効かない |
| `ctx-size` | `4096` | KV と計算バッファはキャッシュと同じ RAM を食う。長文は Settings で |
| `release-mmap` | `on` | ロード後にモデルファイルのマッピングを外す（dense が pinned/anon のときのみ有効） |
| `spec` | `none` | MTP ヘッドがあるときだけ ON にする。定型文 +31%（採用率 100%）だが散文は −15%（57%）。gate なしの `draft 1` なら +5%。`mtp-p-min` は勝ちにしない |
| `draft` | `1` | 散文で 83% 採用（+5%）。`2` は定型文向け。詳細は [docs/tuning.md](docs/tuning.md) §3 |
| `mtp-head` | 見つかった `mtp-*.gguf` の実パス | モデル本体には nextn ブロックが無いため必須 |

MTP を ON にすると 2.8 GB がエキスパートキャッシュと RAM を奪い合います（キャッシュ上限が
2,560 MiB に下がる）。採用率は**プロンプト次第**で、この端末の実測は定型文 100% / 散文 57%。
損益分岐は約 71% なので、**既定は OFF**、予測しやすい出力（コード・構造化抽出・決まった書式）を
多用するときだけ ON にしてください（[docs/tuning.md](docs/tuning.md#3-mtp-をどう扱うか)）。

`cache-mb` は MTP の有無で別の式を使います。MTP ON ではプランナに任せず、head の分を引いた
値を明示します（プランナは head を保守的に見積もって 1,500 MiB まで落とし、明示 2,048 MiB より
5% 遅くなるため。Snapdragon 8 Gen 3 実測）。

| 端末 RAM | MTP ON の `cache-mb` | 根拠 |
|---|---|---|
| 15〜16 GB | **2,048** | 実測の最良かつ安全側。3,072 は OOM、2,560 は同じ tok/s |
| それ以外 | `(RAM − 13.1 GB)` を 128 MiB 丸め、1,536〜2,560 に clamp | head 2.8 + draft ctx 1.3 + dense 4 + KV 1.5 + システム 3.5 |


スレッド数・prefill 幅・バックエンド（Vulkan / OpenCL / Hexagon）は **あえて設定しません**。
端末ごとに違ううえ、プランナの実測の方が当たるからです。

`ctx-size=4096` はチャット用途の値です。アプリは 16384 未満で「文脈が短い」警告を出すことが
ありますが、これはコーディングエージェント想定の推奨値との比較です。長文を扱うときは
Settings で 8192 / 16384 に上げてください（その分だけエキスパートキャッシュが減ります）。

「Pin the dense weights」をオフにすると `dense-weights=anon`（コピー）になります。`pinned` は
dma-buf を持たない端末ではロードを拒否するので、もし Load が失敗したらまずこれをオフにして
切り分けてください。

---

## 速度を測る

### 最初の 1 回

モデルを入れたら、まず `smoke.ps1` で「載る・出る」を確かめます。失敗したときは logcat の
最後の 100 行を出して止まるので、`state=error` の理由がその場で分かります。

```powershell
pwsh .\scripts\smoke.ps1                             # /api/models から Q2_0 を選び、ロードして 8 トークン
pwsh .\scripts\smoke.ps1 -ModelDir D:\gguf\qwen38    # さらに push のサイズを PC 側と照合
```

アプリ内の数値（Chat 下のライブ表示、Plan の実測値）でも見られますが、比較にはスクリプトを
使うと条件を揃えられます。

```powershell
# ウォームアップ 1 回 + 本番 3 回、128 トークン生成
pwsh .\scripts\bench.ps1 -Turns 3 -MaxTokens 128

# MTP ヘッドを試す（A/B）
pwsh .\scripts\bench.ps1 -Turns 3 -Config @{ spec='mtp'; 'mtp-head'='/data/local/tmp/bmoe/mtp-Qwen3.8-Flash-Next-Q4_K_M.gguf' }
pwsh .\scripts\bench.ps1 -Turns 3 -Config @{ spec='none' }

# 設定を戻す
pwsh .\scripts\bench.ps1 -Reset spec,mtp-head
```

出力はターンごとの実測（`tok/s`、prefill tok/s、TTFT、キャッシュヒット率、1 トークンあたりの
フラッシュ読み出し量、MTP の採用率）と、ウォーム 3 回の平均・中央値です。CSV も残ります。
詳しい手順と注意は [docs/benchmark.md](docs/benchmark.md)。

### 限界を測る 3 層（TTFT・持続・品質）

上の `bench.ps1` は設定 A/B 用です。**体感遅延・10 分持続・品質の退行**は別スクリプトで、
1 コマンドで回せます。

```powershell
pwsh .\scripts\bench-suite.ps1 -Tag sd8g3        # 遅延 4 形 + 持続 10 分 + 品質 150 問
pwsh .\scripts\bench-suite.ps1 -Tag smoke -Seconds 120 -SkipEval
```

| 見るもの | 指標 | 判定 |
|---|---|---|
| 体感 | TTFT、TPOT（p90）、decode tok/s | 3 つをセットで記録 |
| 持続 | 毎分 tok/s、CPU 温度、空き RAM、J/token | 10 分で −10% 以内 |
| 品質 | MMLU / ARC / HellaSwag / WinoGrande / GSM8K / 指示追従 | 10pp 未満の差はノイズ |
| 同一性 | 同じプロンプト 2 回の SHA-256 | MTP は**バイト一致**が条件 |

指標の定義、標準（MLPerf Mobile v6.0 の TTFT/TPOT）との関係、落とし穴は
[docs/benchmarks.md](docs/benchmarks.md)。MTP の採否は `scripts/ab-matrix.ps1 -Matrix basic`
が交互 2 巡で判定します。

---

## どこまで速くなるか

上流の公表値は「12 GB スマホで Qwen3.8-Flash-Next が **2〜4 tok/s**」。ここでは 16 GB と
Q2_0（ルックアップテーブル系フォーマットを使わない量子化）+ チューニングで上を狙っています。
**2026-11-17 時点の実測は decode 2.2〜3.1 tok/s / prefill 5.6〜6.2 tok/s**（SD 8 Gen 3、
Q2_0。decode は `cache-mb` 2,048 → 7,168 で 2.21 → 2.64、さらに `n-expert-used` 10 → 4 で
3.11）。推定ではなく、測った数字だけを書きます。

| 実測（SD 8 Gen 3 / 15.3 GB / Q2_0） | 値 |
|---|---|
| ロード | 47〜111 s（キャッシュ構成による） |
| prefill（163 / 489 / 1795 / 2448 tok、旧構成: 4 スレッド・10 専門家・cache 2048） | 3.6 / 3.9 / 3.9 / 4.0 tok/s |
| TTFT 同上（旧構成） | 44.9 / 125.8 / 459.6 / 616.3 s |
| **prefill（出荷構成: 4 専門家、cache 7168、`threads=6/threads-batch=6`）** | **6.06 / 6.30 / 6.25 / 6.37 tok/s** |
| **TTFT 同上** | **28.2 / 78.4 / 288.7 / 385.2 s（−35〜38%、プロンプト長 × 0.157 s）** |
| decode 同上（163 / 489 / 1795 / 2448 tok の各形） | 3.16 / 3.32 / 2.93 / 3.17 tok/s（コールドキャッシュ、ヒット 53〜59%） |
| decode（`cache-mb=2048`、MTP OFF） | 2.20〜2.29 tok/s（ヒット 37〜41%、読み 314 MiB/token） |
| decode（`cache-mb=6144`、MTP OFF） | 2.56 tok/s（ヒット 67.6%、読み 115 MiB/token） |
| **decode（`cache-mb=7168`、MTP OFF）** | **2.64 tok/s（+19.5%）。ヒット 72.6%、読み 82 MiB/token** |
| decode（散文の要約、MTP draft 1、cache 2048） | 2.22 → **2.33 tok/s（+5%、採用率 83%）** |
| decode（散文の要約、MTP draft 2、cache 2048） | 2.22 → 1.89 tok/s（**−15%**、採用率 57%） |
| ~~decode（散文、MTP draft 2 + `mtp-p-min` 0.6）~~ | 取り下げ（2026-11-17）。6 専門家リークの行。10 専門家では 1.65〜2.14 で `none` 2.21 に負ける（[docs/tuning.md](docs/tuning.md) §3） |
| decode（定型文、MTP draft 2、cache 2048） | 2.05 → 2.68 tok/s（+31%、採用率 100%） |
| ~~decode（定型文、MTP draft 2 + `mtp-p-min` 0.6）~~ | 取り下げ。上と同じリーク行（2.83 は 6 専門家での値） |
| **decode（`n-expert-used=6`、cache 7168、MTP OFF）** | **2.96 tok/s（同じ cache の 10 専門家 2.57 から +15%）。追試 2.86** |
| decode（`n-expert-used=5` / `4`、cache 7168、MTP OFF） | **3.00（+4.9%）/ 3.11（+8.7%）tok/s**（6 専門家比） |
| **decode（出荷構成: 4 専門家 + `threads=6`、散文・ウォーム 3 ターン）** | **3.59 tok/s**（4 スレッド 3.10 から +15.8%、ヒット 83.6%、読み 1.2 MiB/token） |
| threads=4 → 6 の出力同一性 | 決定性 3 プロンプトの SHA-256 が完全一致（150 問の品質判定をそのまま継承） |
| decode（6 専門家 + `expert-substitute 0.15` / `drop-cold 0.35` / 両方） | 2.87 / 2.63 / 2.70（**足さない方が速い**） |
| decode（6 専門家、`cache-mb` 7,424 / 7,680 / 8,192） | 2.90 / 2.85 / 2.80（上げるほど遅い。8,192 でも lmkd は来ない） |
| decode（6 専門家 + MTP draft 1 / draft 2 + gate 0.6、cache 2,048・2,560） | 2.17〜2.38 / 2.27〜2.40（`none` 2.27〜2.35 と **±5% 以内**） |
| 品質 MMLU 同一 25 問 | 10 専門家 18/25 → **6 専門家 20/25**、4 / 5 専門家は 18/25 |
| **品質（150 問、全スイート）** | 10 専門家 132/150（88.0%）/ 6 専門家 **126/150（84.0%）** / 4 専門家 **124/150（82.7%）**。4 と 6 の差は 2 問で有意でない → 速度の 4 を採用 |
| 10 分持続（6 専門家 / cache 8192） | 2.666 → 2.678 tok/s（**+0.5%**）、CPU 81.8 °C、**8.58 J/token** |

数字の読み方:

- **1 トークンあたり専門家 632 MiB を読みます**（48 層 × 10 専門家）。キャッシュ 2,048 MiB は
  専門家全体 32.4 GB の 6% で、実測ヒット率は **37〜41%**。つまり 1 トークンあたり
  **314 MiB をフラッシュから**読んでおり、実効 1.3 GiB/s が decode 0.5 s/token の大半です。
- **だからキャッシュが最大のレバーです。** 2,048 → 7,168 MiB で読み出しが 314 → 82 MiB/token
  （−74%）、decode が 2.21 → **2.64 tok/s（+19.5%）**。`auto` は 5,059 MiB を選び 2.52 なので、
  明示した方が 5% 速い（[docs/tuning.md](docs/tuning.md) §2）。
- **2 番目のレバーは「1 トークンに使う専門家の数」**です。`n-expert-used` を 10 → 6 にすると
  同じ cache 7,168 で 2.57 → **2.96 tok/s（+15%）**、ヒット率は 72.8 → 80.4%
  （読み出しカウンタは 80 → 1.5 MiB/token と出ますが、この値は**相対としてのみ**読んでください）。
  さらに 6 → 4 で **3.11（+8.7%）**、5 で 3.00。MMLU 同一 25 問は 18/25 → **20/25**（6 専門家）、
  4 / 5 専門家は 18/25 で、この範囲では品質の低下は見えていません（出力は変わるので、採用前に
  自分の用途で確認してください）。**6 専門家に lossy 2 レバーを足しても速くなりません**（下）。
- **prefill は 4 tok/s（既定）→ 6.1 tok/s（`threads-batch=6`）**。トークンごとに別の専門家を
  読むのでバッチ幅では読み出しは減りませんが、**演算の並列度**は効きます。それでも TTFT は
  「プロンプト長 × 約 0.16 s」で、2,448 トークンなら 6〜7 分。16 GB に 66 GB のモデルを
  載せる構成の限界です。
- **GPU / NPU**: 上流の実測では Vulkan の 1 トークン幅 GEMV は 44 GiB/s 対 CPU 36 GiB/s で
  ほぼ互角、dense を GPU に置くと −27%。この端末では Vulkan/OpenCL/HTP の probe が
  **プロセスごと落ちる**（signal 6/9）ので、プランナは CPU のみを選びます。Hexagon の
  prefill 8 倍も、この構成では使えません。
- **MTP は「内容 × draft 幅」依存**です。定型文（"explain MoE"）では `draft 2`
  で採用率 100%、+31%。現実的な要約文では **`draft 2` が採用率 57% で −15%**
  （却下された draft も専門家を読むため読み出し +21%）、**`draft 1` が採用率 83% で +5%**。
  `mtp-p-min`（確信度ゲート）は「負けを小さくする」だけで、10 専門家では 0.8 まで上げても
  2.21 に届きませんでした。**既定は OFF**、ON にするならゲートなしの `draft 1` です。
  MTP はヘッドのぶんキャッシュを 2,048〜2,560 に制限するので、キャッシュを上げた `none`
  （7,168 で 2.64、6 専門家で 2.96）との比較は同じ上限で行います。**6 専門家でも決着**:
  cache 2,048 では draft 1 が 2.17（`none` 2.35）、2,560 では 2.38〜2.40（`none` 2.27）と
  符号が反転し、差は ±5% 以内でした（[docs/tuning.md](docs/tuning.md) §3）。

**最終調整は完了**: 4 専門家で `threads` を 4 → 6 にすると 3.10 → **3.59 tok/s**
（+15.8%）。8 は 1.05 に崩壊、`io-threads` と `cache-half-life` は ±2% でした。
`cache-mb` の端（7,424〜8,192）、6 専門家 × MTP、4 / 6 専門家の 150 問も決着済みです（上）。
詳細と、採らなかったレバー（`--predict-prefetch`、`--route-ahead`、`--ngram`、
`--device-cache-mb`、GPU prefill）は [docs/engine-levers.md](docs/engine-levers.md) に。

**XRING O1（Xiaomi Pad 7 Ultra / 15.6 GB）** は 2026-11-18 に実測しました。
最良 **2.44 tok/s**（4 専門家 / cache 7,680 / `threads=4`）で SD8G3 より **−32%**。
10 専門家では 1.61、6 で 2.07。`threads` は 8 = 2.29 / 6 = 2.35 / 4 = 2.42 と
8 がやや遅い程度（SD8G3 の崩壊ほどではない）で、アプリは速いコア数 8 のままにしています。
品質は **119/150 = 79.3%**（SD8G3 の 124/150 から −5 問、有意差なし）。
この端末には MTP ヘッドがありません。OpenCL バックエンドは ARM 公式のドライバ配置に
合わせて `LD_LIBRARY_PATH` に `/vendor/lib64/egl` を追加したところ**無限ループせず起動**し、
Mali デバイスは llama.cpp 公式のサポート外として警告付きでドロップされます
（推論には CPU / Vulkan を使います。[docs/device-notes.md](docs/device-notes.md) §XRING O1）。

---

## チューニング早見表

| 目的 | 設定 | 目安 |
|---|---|---|
| decode を上げる | `cache-mb` を 6,144〜7,168 に明示（MTP OFF） | 実測で 2,048 → 7,168 が **+19.5%**。`auto` は 5,059 を選ぶので 5% 損。ただし lmkd に殺される境目がある |
| さらに decode を上げる | `n-expert-used=4`（10 → 6 → 4 専門家） | 実測 **+15%**（10→6、2.57 → 2.96）、**+8.7%**（6→4、3.11）。**出力が変わる**が、150 問で 124/150（6 は 126、10 は 132）と有意差なし → 出荷構成 |
| 長い文脈が要る | `ctx-size` 8192 / 16384 | KV が増え、その分キャッシュが減る |
| 起動を速く | `dense-weights=warm` | ロード時に読み切る。RAM に余裕があるときだけ |
| prefill を速く（CPU） | `threads-batch` を速いコア数に（SD8G3 は 6） | 実測 **+36%**（4.5 → 6.1 tok/s、519 tok で TTFT 115 → 85 s）。decode には効かない |
| prefill を速く（NPU） | SD8G3 は NPU prefill を `--auto` に任せる | 上流は長文で 8 倍。このアプリでは probe が落ちるため CPU のまま |
| 生成を少しでも速く | MTP（`spec=mtp` + `mtp-head`、`draft=1`、`cache-mb` は 2,560 以下） | **既定 OFF**。散文で `draft 1` +5%（採用率 83%）、`draft 2` −15%（57%）、定型文なら `draft 2` +31%。`mtp-p-min` は負けを縮めるだけで勝ちにしない。キャッシュを 7,168 に使えるなら MTP OFF + 6 専門家（2.96）の方が速い。同じキャッシュ上限で比べること |

`cache-mb` を手で固定する場合は、**1 トークンのワーキングセット（Q2_0 で約 632 MiB）を
下回るとキャッシュ無しより遅くなります**（スラッシング）。16 GB 機なら **6,144〜7,168** が
実測の最良域です（7,168 で resident が 40 MiB 追い出される＝RAM の端）。`auto` は 5,059 を
選び、明示 7,168 より 5% 遅い。**MTP ON のときは逆に 2,048〜2,560 が上限**です（head 2.8 GB +
draft ctx がキャッシュを削る。`auto` は 1,500 まで落として 5% 遅くなる）。

---

## 既知の制約

- **16 GB はギリギリです。** 67 GB のモデルを 16 GB に載せるので、常に「RAM とストレージの
  綱引き」になります。他のアプリを開いたままにすると lmkd に殺されることがあります。
- モデルの置き場所が `/sdcard` だと O_DIRECT が使えず遅くなります。
- 熱：連続生成で 5〜10 分もするとサーマルスロットリングで tok/s が落ちます。比較測定は
  必ず冷却後に、同じ順序で。
- `dense-weights=pinned` は端末によってはロードを拒否します（dma-buf が取れない場合）。
  そのときは `anon` に。
- MTP は**既定 OFF** です。ヘッドがあっても、採用率 75% 以上が見込めるときだけ ON にして
  ください。ヘッド 2.8 GB がキャッシュを圧迫し（上限 2,560 MiB）、採用率が落ちると読み出しが
  増えて **−14%** になります（[docs/device-notes.md](docs/device-notes.md) §8）。
- `spec` は **greedy（温度 0）専用**です。アプリの既定は温度 0 なのでそのまま使えますが、
  Settings で温度を上げると投機は無効になります。
- 本アプリは上流の「スマホ用チャット」機能のみです（エージェント機能はデスクトップ版のもの）。
- 画像入力を使うには mmproj が必要です（カタログに含めてあります）。

---

## ビルド（再現手順）

エンジンは**ビルドしません**。公式 v0.42.0 リリース APK から arm64-v8a の `.so` 23 個を
取り出して `jniLibs` に置き、アプリ側だけ Gradle で組みます。NDK も
Hexagon SDK も Docker も不要です。手順の全文は
[docs/build-from-source.md](docs/build-from-source.md)。

```powershell
$env:JAVA_HOME = 'C:\Program Files\Java\jdk-17'
cd <src>\examples\android
.\gradlew.bat assembleDevDebug --no-daemon
# → app\build\outputs\apk\dev\debug\app-dev-debug.apk
```

このリポジトリの APK は上記手順で 2026-11-15 にビルドしたものです（Gradle 8.13 / AGP 8.13.2 /
Kotlin 2.3.21 / compileSdk 36）。デバッグ署名なので、別 PC でビルドした APK とは上書きできません
（その場合は `adb uninstall` してから入れ直してください）。

MTP ON のとき `cache-mb` を 2,048 に固定する変更（`Qwen38Profile.mtpCacheMb`）を含む版です。

---

## 検証状況

この環境で確認済み:

- APK のビルド成功、`aapt2` で `dev.qwen38.edge.dev` / versionName `1.0.0-dev` / label
  「Qwen3.8 Edge」/ arm64-v8a / minSdk 29 / targetSdk 34 を確認
- APK 内に 23 個のネイティブライブラリ（Vulkan / OpenCL / Hexagon v73・75・79・81 / CPU 各ティア）
- APK 内の `assets/models.json` に Qwen3.8 の 3 エントリが入っていること
- カタログの URL・サイズ・SHA-256 は Hugging Face の実ファイルと照合済み
- APK（**両端末共通**）: 55.4 MB、SHA-256
  `B85B6C276BC36B25C91E54C278C1FE545428FD0EA2F8FDA3A72FAAEE044CDE27`
  （cache を `auto` ではなく 7,168 MiB に明示し、`n-expert-used=4`、
  `threads=速いコア数` / `threads-batch=速いコア数` を書く版。MTP ON では
  `cache-mb=mtpCacheMb`。エンジンの `LD_LIBRARY_PATH` に `/vendor/lib64/egl` を追加し、
  XRING O1 でも OpenCL バックエンドが無限ループせず起動するように修正済み。
  旧版 9AA8DBE1… は MTP OFF 時に `auto` を書いていた）

未確認（2026-11-18 時点）:

- XRING O1 の 4 形レイテンシを取り直し中（APK 差し替えで最後の形が欠けたため）
- 両端末で `pinned` は通ることを確認済み。Vulkan/Hexagon の寄与はこの構成では未使用
  （プランナが CPU を選択）。XRING には MTP ヘッドが無く、MTP は対象外
- Mali-G925 の OpenCL はバックエンドが起動するだけで、推論には使えない
  （llama.cpp 公式のサポート範囲は Adreno / Intel）

NP03J（Snapdragon 8 Gen 3 / 15.3 GB）を接続して確認済み:

- インストール・起動・HTTP API（`/api/info` が v0.42.0、`state=empty`）
- プロファイルカードの実機判定: `Snapdragon 8 Gen 3 / 15.3 GB / 8 cores (6 fast)`、
  floor 3836 / ceiling 7424 / ctx 4096、`dense-weights=pinned`
- MTP ヘッド未検出時の「Head not found」と 7 値表示（`spec=none` を含む。当時のビルド）
- ダミーの `mtp-*.gguf` を置いたときの自動検出とスイッチの有効化、ON にしたときの 9 値化
  （`spec=mtp`, `draft=1`, `mtp-head=<実パス>`）。Apply profile で 9 キーが `user_keys` に
  書き込まれること。スイッチの**既定は OFF**、OFF でも `spec=none` を書くこと
- 2026-11-17 のビルドで `threads` と `threads-batch` を足したため、値は OFF 10 / ON 11
  （ヘッド無しは 9）。この版の実機 Apply は**未確認**（次の測定時に `user_keys` を見る）
- Q2_0（70.1 GB）の実ロード（100.6 s、`spec=none`）と生成
- **MTP の実測 A/B（定型文）**: 固定 `cache-mb=2048`、96 トークン × 3 × 2 巡の交互測定で
  `none` 2.05 → `mtp` **2.68 tok/s（+31%）**、採用率 100%（64/64）。`cache-mb` を
  2,048 に固定するのはこの測定が根拠。3,072 は OOM（[docs/device-notes.md](docs/device-notes.md) §3・§8）
- **MTP の実測 A/B（散文の要約）**: 同じ設定で `none` **2.21** → `mtp` **1.91 tok/s（−14%）**、
  採用率 57%、読み出し +19%。**これがアプリ既定を OFF にした理由**（§8）
- **MTP の決定性**: 3 プロンプト × 2 回が一致し、リロードを挟んでも同じハッシュ
- **IQ3_S の実測**: 16 GB でロード可（`dense-weights=anon` ほか、[docs/device-notes.md](docs/device-notes.md) §8）だが
  decode **1.60 tok/s**、MTP を足しても 1.67（+4%）。同一 25 問の MMLU は 19/25 で
  Q2_0+MTP の 18/25 と有意差なし → **速度目的では Q2_0 を採用**（MTP は用途次第で OFF）
- `/data/local/tmp/bmoe` のスキャン経路（`/api/models` に出現）
- 計測器の検算: `scripts/mock-server.py`（偽 API）に対して `run-latency.py` / `run-eval.py` /
  `ab-matrix.ps1`（basic・cache・dense・mtp の全 4 行列）/ `bench-suite.ps1` / `summarize-results.py`
  を通し、JSON → CSV → 表まで一気通貫で出ること
- `smoke.ps1` の失敗経路（モデル未配置なら案内を出して exit 2）

モデル取得と実測は進行中です。ベンチマーク一式は [docs/benchmarks.md](docs/benchmarks.md)。
`scripts/bench-suite.ps1`（遅延 + 持続 + 品質）と `scripts/ab-matrix.ps1`（設定 A/B）を
そのまま流せます。

---

## 出典とライセンス

- エンジン / アプリ: [Helldez/BigMoeOnEdge](https://github.com/Helldez/BigMoeOnEdge)（v0.42.0）。
  ライセンス全文は APK 内 `assets/LICENSE` と `assets/THIRD_PARTY_LICENSES` に同梱。
- モデル: [ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF](https://huggingface.co/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF)、
  MTP ヘッド: [unsloth/Qwen3.8-Flash-Next-GGUF](https://huggingface.co/unsloth/Qwen3.8-Flash-Next-GGUF)。
  モデル自体のライセンスは配布元の条件に従います。
- 本フォークの追加コードは上流と同じ扱いとします。

---

## 謝辞

この作業は、多くの先人の成果の上に成り立っています。ここに感謝を記します。

- **[Helldez / BigMoeOnEdge](https://github.com/Helldez/BigMoeOnEdge)** —
  v0.42.0 のエンジン、エキスパートストリーミングの設計、prebuilt の 23 個の `.so`、
  プランナーと HTTP API をそのまま利用しました。このリポジトリの app / catalog は
  同プロジェクトへの小さな追加にすぎません。
- **[Helldez / llama.cpp](https://github.com/Helldez/llama.cpp)** および
  **[ggml-org / llama.cpp](https://github.com/ggml-org/llama.cpp)** —
  `--overlap` に必要な expert-ready hook を提供するフォーク
  （`bmoe/expert-ready-hook-0411` / `7ac98f4`、upstream v0.9.0 ベース）を
  ビルド検証に使いました。KleidiAI の試行でも同じピンに戻っています。
- **[ARM](https://github.com/ARM-software/kleidiai)** と
  **[Khronos Group](https://www.khronos.org/opencl/)** —
  KleidiAI v1.24.0 と Mali の OpenCL ドライバ配置に関する公式ドキュメントを元に、
  XRING O1 での OpenCL 起動問題を解決しました（効果がなかったため KleidiAI 自体は未採用）。
- **[ISTA-DASLab](https://huggingface.co/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF)** と
  **[unsloth](https://huggingface.co/unsloth/Qwen3.8-Flash-Next-GGUF)** —
  Q2_0 / IQ3_S 量子化と MTP ヘッドを公開してくださったおかげで、
  16 GB 端末での実測と品質ゲートが可能になりました。
- **[niko1221 / strata](https://github.com/niko1221/strata)**、
  **[JustVugg / colibri](https://github.com/JustVugg/colibri)**、
  **[mw00 / project-maya](https://github.com/mw00/project-maya)** —
  キャッシュ／スケジューリングの先行研究として参照しました。コードの取り込みはありませんが、
  「何を試し、何をやめるか」を決める比較材料になりました。
- **MLPerf Mobile v6.0** — レイテンシ／持続／品質の指標定義を借用しました。
  スコア自体は比較可能ではありません。
- **実機と接続環境を提供してくださった皆さん** — REDMAGIC（Snapdragon 8 Gen 3 /
  Game Space の超強性能）と Xiaomi Pad 7 Ultra（XRING O1）が無ければ、
  ここにある数字は一つも生まれませんでした。USB 切り替えやインストール許可を
  何度もお願いしたユーザーにも感謝します。
- 最後に、**OpenCode** へ。長い掃引、再起動、ドライバの無限ループ、ABI 不一致、
  IP 変更、そして何度ものビルド失敗に至るまで、この作業を支えてくれた AI アシスタントです。
  コードを書くだけでなく、測定の順序や「偽物のデータ」の見つけ方まで一緒に考えてくれました。
  ありがとうございました。
