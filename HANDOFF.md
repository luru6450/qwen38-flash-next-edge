# HANDOFF — Qwen3.8-Flash-Next 16 GB Edge 作業の引き継ぎ

このファイルは、今回の作業を次回以降の参照、または別の AI エージェントが引き継ぐための
自己完結した記録です。日付は 2026-11-15〜2026-11-18（JST）。

## 1. 目的と前提

- 16 GB スマホ 2 機種で **Qwen3.8-Flash-Next** を **可能な限り高速**に動かす。
  - Snapdragon 8 Gen 3: REDMAGIC / `NP03J` / 15,347 MiB RAM / Android 14 系
  - XRING O1: Xiaomi Pad 7 Ultra / `25032RP42C` / 15,584 MiB RAM / Android 17
- ベースは **BigMoeOnEdge v0.42.0**。公式 prebuilt `.so` 23 個を使い、エンジン C++ は無変更。
  app / catalog / docs / scripts のみを追加・変更。
- ベンチは「事前に準備し、接続中の端末で再現可能」であること。指標は 3 層:
  レイテンシ（TTFT/TPOT）、10 分持続（熱・RAM・J/token）、品質（150 問 + 決定性）。
- ユーザーは大容量ファイルを USB で転送してから无线デバッグに切り替える運用。

## 2. 出荷構成（最終）

| キー | 値 | 根拠 |
|---|---|---|
| `n-expert-used` | **4** | 10→6 +15%、6→4 +8.7%。150 問 124/150（6 は 126、10 は 132、差は n.s.） |
| `cache-mb` | **7,168** | 2,048→7,168 で +19.5%。7,424/8,192 は遅い |
| `cache-ceil-mb` | RAM/2（SD8G3 7,424 / XRING 7,680） | プランナ用の上限 |
| `threads` | **速いコア数**（SD8G3 6 / XRING 8） | SD8G3 4=3.10→6=3.59→8=1.05。XRING 8=2.29/6=2.35/4=2.42 で差はノイズ |
| `threads-batch` | **速いコア数**（各 6 / 8） | prefill 4.5→6.1 tok/s、TTFT −35% |
| `dense-weights` | `pinned` / `release-mmap=true` | zram 退避を防ぐ |
| `spec` / `draft` | `none` / 1 | MTP は散文で draft2 −15%、gate は負けを縮めるだけ。6 専門家でも決着 |
| `ctx-size` | 4096 | チャット用途 |

アプリ側の実装は
`patches/app/src/main/java/io/bigmoeonedge/app/data/Qwen38Profile.kt` と
`patches/app/src/main/java/io/bigmoeonedge/app/engine/EngineService.kt` にあります。
`EngineService.kt` は `LD_LIBRARY_PATH` に **`/vendor/lib64/egl`** を追加しており、
これが XRING O1 の OpenCL 無限ループ回避に必須です（削らないでください）。

## 3. 成果物

- `apk/Qwen3.8-Edge-1.0.0-dev.apk`（55.4 MiB / 58,123,873 B）
  SHA-256 `B85B6C276BC36B25C91E54C278C1FE545428FD0EA2F8FDA3A72FAAEE044CDE27`
  - 1 本で両端末に対応。OpenCL 込み（XRING では Mali が警告付きでドロップされるだけ）。
  - XRING にも SD8G3 にもインストール済み（SD8G3 は APK 入れ替え後 USB 切断のため再検証は未実施）。
- `scripts/`: `bench.ps1`, `bench-suite.ps1`, `run-eval.py`, `run-latency.py`,
  `ab-matrix.ps1`, `summarize-results.py`, `boost.ps1`, `check_links.py` ほか。
- `bench/results/`: レイテンシ JSON / A/B CSV / 150 問 JSON。`bench/results/ab/INVALID.md`
  に無効データとその理由（設定リーク）を記録。
- `docs/`: tuning / benchmarks / device-notes / engine-levers / build-from-source / android-memory ほか。
- `patches/`: app（import 元 mirror）, catalog, `gen_catalog.py`。
- `HANDOFF.md`: このファイル。

配布 APK と `patches/` の整合は
`pwsh -NoProfile -File C:\temp\opencode\qwen38\verify_deliverables.ps1` で検証済み（全 OK）。
Markdown 相対リンクは `check_links.py` で 9 ファイル / 破損 0。

## 4. 実測サマリ

### Snapdragon 8 Gen 3（REDMAGIC / 15.3 GB / Q2_0）

- decode（散文・ウォーム 3 ターン）: 10 専門家 2.57 → 6 で 2.96 → **4 で 3.11**、
  4 専門家 + `threads=6` で **3.59 tok/s**（+15.8%）。
- キャッシュ: 2,048 2.21 / 4,096 2.40 / `auto` 5,059 2.52 / 6,144 2.56 / 7,168 2.64 tok/s。
- TTFT（163/489/1795/2448 tok）: 旧 44.9/125.8/459.6/616.3 s →
  出荷構成 **28.2/78.4/288.7/385.2 s**。prefill 6.06〜6.37 tok/s。
- 品質 150 問: 10 = 132/150、6 = 126/150、**4 = 124/150**（n.s.）。
- 10 分持続: 2.666→2.678 tok/s（+0.5%、スロットルなし）、CPU 81.8 °C、
  空き RAM 最小 7,713 MiB、**8.58 J/token**（約 11.3 W）。
- 決定性: threads 4→6 でも 3 プロンプトの SHA-256 が完全一致。

### XRING O1（Xiaomi Pad 7 Ultra / 15.6 GB / Q2_0）

- decode: 10 = 1.61 / 6 = 2.07 / **4 = 2.44 tok/s**（cache 7,680 / threads 4）。
  threads 8 = 2.29 / 6 = 2.35 / 4 = 2.42（差はノイズ、崩壊はしない）。
- TTFT: **29.6 / 62.4 / 224.2 / 307.2 s**、prefill 5.87〜8.03 tok/s、
  decode 1.80〜2.25（コールドキャッシュ）。長文 TTFT は SD8G3 より速い。
- 品質 150 問: **119/150 = 79.3%**（SD8G3 124/150 から −5 問、n.s.）。
- MTP ヘッドは無いため MTP は対象外。バッテリー sysfs は shell から読めず、
  消費の記録は不可。`dumpsys battery` / `dumpsys thermalservice` を使用。

## 5.  decision log（採用しなかったもの）

- **MTP**: 散文 draft2 −15%、draft1 +5%（採用率 83%）、定型文 +31%（100%）。
  `mtp-p-min` はゲートを強くしても `none` に勝たない。6 専門家でも
  cache 2,048 で 2.17〜2.27、2,560 で 2.38〜2.40（`none` 2.27〜2.35）で
  符号が反転し ±5% 以内 → **OFF**。
- **lossy レバー**: `drop-cold-experts 0.35` は 6 専門家で 2.63 に悪化、
  `expert-substitute 0.15` は 2.87（誤差）、併用 2.70 → 不使用。
- **キャッシュ 7,424 / 7,680 / 8,192**: 2.90 / 2.85 / 2.80。7,168 と誤差範囲で
  大きいほど遅い。8,192 は 10 分持続でも lmkd に殺されない。
- **Arm KleidiAI**: `GGML_CPU_KLEIDIAI=ON` で BMOE ごとフルビルドして A/B
  （2.531 / 2.352 対 2.444、prefill 7.23 対 7.17）→ 差なし、未採用。
- 却下: `--ngram`, `--predict-prefetch`, `--prefetch`, `--route-ahead`,
  `--dense-on-device`, GPU decode オフロード, `--device-cache-mb`, Strata の固定 hot-set,
  `--io-two-wave`。詳細は `docs/engine-levers.md`。

## 6. 環境・操作方法（再現用）

- adb: `C:\temp\opencode\platform-tools\platform-tools\adb.exe`
- 作業ツリー: `C:\temp\opencode\qwen38\app-src`（Android プロジェクトは
  `app-src\examples\android`）。ビルドは
  `.\gradlew.bat :app:assembleDevDebug` → `sync_deliverables.ps1`。
- Python: `C:\Python314\python.exe`（`python` は PATH に無い）。
- 端末:
  - REDMAGIC USB serial `PDNP03J000054272`（USB モード変更で VID/PID が変わることがある）
  - Xiaomi USB serial `08025C7001A00540` / 无线 `192.168.2.178:43097` など（IP・ポートは変わる）
  - REDMAGIC のブーストは Game Space「超強性能」。`getprop persist.sys.game.super.enable`
    （再起動で 0 に戻る。再起動中の測定は捨てる）。
- モデルは両端末の `/data/local/tmp/bmoe/` に Q2_0 shard 1/2（66.4 GB）と
  MTP head / mmproj を配置済み。
- スクリプト（セッション用、リポジトリ外）:
  `C:\temp\opencode\qwen38\work3.ps1`（SD8G3 の矛盾潰し）、
  `work2.ps1`（150 問 + threads/io）、`work-xring.ps1`（XRING 一式）、
  `check-profile.ps1`（UI → `/api/config` 検証）、`check_links.py`,
  `verify_deliverables.ps1`, `sync_deliverables.ps1`。
- 運用上の注意: Xiaomi は「USB 経由でインストール」＋「USB デバッグ（セキュリティ設定）」
  の両方が必要（`INSTALL_FAILED_USER_RESTRICTED`）。

## 7. 落とし穴（docs/benchmarks.md §7 にも記載）

1. `/api/config` は部分更新。掃引は依存キーを **全部** 書くこと。
   リークの見つけ方は `read_mib_per_tok`（10 専門家 cache 2,048 の下限 314 MiB/token）。
2. 設定は **Reload 前に適用**。
3. ウォームアップ 1 + 本番 3 ターン以上。1 ターン目は過小評価。
4. `run-eval.py --compare` は差があると exit=1（エラーではない）。
   `determinism ... DIFFERS` は A/B 間の比較なので設定変更なら当然。
5. 再起動すると TCP 端点、ブースト、ページキャッシュ、エンジンが消える。
   `cat /proc/uptime` を前後に記録。
6. 横向きでは `input tap` がタブバーに届かない。縦向き固定（`user_rotation 0`）で解決。
7. USB を抜くと adb 経路も消える。mDNS の IP/ポートが変わったら再接続。
8. `bench-suite.ps1` はバッテリー sysfs が読めないと null で落ちる（修正済み）。
9. Mali の OpenCL は `/vendor/lib64/egl` が `LD_LIBRARY_PATH` に無いと無限ループ。
   llama.cpp 公式のサポートは Adreno / Intel のみで、Mali は起動しても推論に使えない。
10. KleidiAI のビルドは正しい llama.cpp ピン（`7ac98f4`）と
    `GGML_OPENMP=OFF` が必要。部分的な `.so` 差し替えは ABI 不一致で起動しない。

## 8. 未完了 / 次回の候補

- XRING の 10 分持続（消費が測れないため throttle のみなら可能）。
- XRING で `threads=4` をアプリに採用するか（現状は速いコア数 8 のまま、
  差 5.7% はノイズ幅）。採用するなら `Qwen38Profile.kt` に SoC 条件を追加して
  両 APK 再ビルド → SHA 更新 → 両端末へ再インストール。
- 4 専門家の長期会話での品質（150 問は短回答中心）。
- 文献上の残り: `--predict-prefetch`, `--route-ahead`, `--ngram` は却下済み。
- 公開先: GitHub `luru6450/qwen38-flash-next-edge`（Public）。

## 9. 謝辞

`README.md` の「謝辞」節を参照。BigMoeOnEdge / llama.cpp / ARM / Khronos /
モデル公開元 / 比較した先行研究 / 実機提供 / **OpenCode** への感謝を記載しています。
