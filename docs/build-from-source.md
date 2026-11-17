# ビルドと再現手順

この APK がどう作られたか、そして同じものを作り直す手順です。**エンジン（C++）はビルドしません。**
上流 v0.42.0 の公式リリース APK に入っている arm64-v8a ライブラリを取り出して使います。

---

## 0. なぜエンジンをビルドしないのか

上流のエンジンを自分でビルドすると、次のものが必要になります。

- Android NDK（r26 以降）
- Hexagon SDK（NPU バックエンド用。Qualcomm のライセンスが必要）
- Vulkan / OpenCL のヘッダとドライバスタブ
- 上流の Docker イメージ `ghcr.io/snapdragon-toolchain/arm64-android:v0.7`

素の `build-android.ps1` で作れるのは **CPU だけ**の APK です。このモデルの decode はストレージ
律速で GPU の寄与は限定的ですが、**prefill は Hexagon NPU で 8 倍**になり、Vulkan / OpenCL も
プランナが比較します。そこで公式の `app-dev-release.apk`（v0.42.0、47.6 MB）から `.so` を
取り出しました。エンジンとアプリのプロトコルは同一バージョンで揃うので、API の食い違いも
起きません。

---

## 1. 用意するもの

| もの | 例 |
|---|---|
| JDK 17 | `C:\Program Files\Java\jdk-17` |
| Android SDK | platform-tools、`platforms;android-36`、`build-tools;36.0.0` / `35.0.0` |
| 上流ソース | v0.42.0 の source zip（`app-src` に展開） |
| 公式 APK | v0.42.0 の `app-dev-release.apk` |

`local.properties`（`examples/android/` 直下）:

```properties
sdk.dir=C\:\\temp\\opencode\\android-sdk
```

---

## 2. ネイティブライブラリを配置

APK（zip）の `lib/arm64-v8a/*.so` を、ソースの
`examples/android/app/src/main/jniLibs/arm64-v8a/` に展開します。23 個あります。

```
libbmoe-server.so             エンジン本体（アプリが子プロセスで起動）
libbmoe-cli.so                CLI（アプリは使わないが同梱）
libllama.so libllama-common.so libmtmd.so
libggml.so libggml-base.so libc++_shared.so libandroidx.graphics.path.so
libggml-cpu-android_armv8.0_1.so   … 8.2_1 / 8.2_2 / 8.6_1 / 9.0_1 / 9.2_1 / 9.2_2
libggml-vulkan.so
libggml-opencl.so
libggml-hexagon.so  libggml-htp-v73.so v75 v79 v81
```

PowerShell での展開:

```powershell
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::OpenRead('bmoe-0.42.0.apk')
$dst = 'app-src\examples\android\app\src\main\jniLibs\arm64-v8a'
New-Item -ItemType Directory -Force $dst | Out-Null
foreach ($e in $zip.Entries) {
    if ($e.FullName -like 'lib/arm64-v8a/*.so') {
        [System.IO.Compression.ZipFileExtensions]::ExtractToFile(
            $e, (Join-Path $dst (Split-Path $e.FullName -Leaf)), $true)
    }
}
$zip.Dispose()
```

`packagingOptions { jniLibs { useLegacyPackaging true } }` が既にあるので、`.so` は
圧縮されずに展開され、`libbmoe-server.so` を exec できます。

---

## 3. カタログ

`catalog/models.json` に 3 エントリを追加しました（`patches/catalog/models.json` が実物）。

| id | 内容 | 合計 |
|---|---|---|
| `qwen3.8-flash-next-q2_0` | Q2_0 本体 2 シャード + mmproj | 67.3 GB |
| `qwen3.8-flash-next-iq3_s` | IQ3_S 本体 2 シャード + mmproj | 84.5 GB |
| `qwen3.8-flash-next-mtp-head` | MTP ヘッド（Q4_K_M） | 2.8 GB |

各ファイルに `bytes` と `sha256` を入れているので、アプリはダウンロード完了時に検証します。
`url` は Hugging Face の `resolve/main/...?download=true` 形式です。

主要なハッシュ（照合済み）:

```
Q2_0 shard1  69820c02ec7d0b45ef2ebb19d6620299db749fe2aded7f39f93c6b88b199b720
Q2_0 shard2  316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113
mmproj       b1a82259702816a5330d7bd7607cd9676b11780e79ff7348c21103ff3ce49bd0
IQ3_S shard1 4c1eb2ceb4915e1192f4f386021897bde56a97f40a0bb78bb86465e0f7d2aca3
IQ3_S shard2 316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113
MTP head     8087dbb39fc73f79ac069b1debe4069a44b73ada900c8bd761569d43a5a90231
```

---

## 4. アプリ側の変更（5 ファイル）

変更前後の実物は `patches/` にあります。

### 4.1 `app/src/main/java/io/bigmoeonedge/app/data/Qwen38Profile.kt`（新規）

- `ActivityManager.MemoryInfo.totalMem`（失敗時 `/proc/meminfo`）で RAM
- `/sys/.../cpu*/cpufreq/cpuinfo_max_freq`（無ければ `scaling_max_freq`）でクラスタ
- `Build.SOC_MODEL` / `SOC_MANUFACTURER` / `HARDWARE` / `BOARD` / `DEVICE` / `MODEL` を小文字化して
  `xring`/`o1` → XRING O1、`sm8650`/`pineapple` → Snapdragon 8 Gen 3 と判定
- 設定値:
  - `cache-ceil-mb = RAM/2`（256 MiB 丸め、最低 2048）
  - `cache-floor-mb = RAM/4`（1536〜6144 にクランプ）
  - `cache-mb = (RAM − 8 GiB)` を 128 MiB 丸めして 3072〜7168 にクランプ（15.3 GB 機で 7,168）。
    `auto` は 5,059 MiB を選び、7,168 の実測 2.64 tok/s に対して 2.52 と 5% 遅い
  - `threads = 速いコア数`（2 以上、SD8G3 で 6）。10 専門家では 2 が 1.50 tok/s で最悪、
    4 が 2.64 だったが、**出荷構成の 4 専門家では 4 = 3.10 / 5 = 3.48 / 6 = 3.59 /
    8 = 1.05 tok/s** で 6 が最良（速いコア数ぴったり。8 は遅いクラスタを含み崩壊）
  - `threads-batch = 速いコア数`（SD8G3 で 6）。prefill が 4.5 → 6.1 tok/s（TTFT −26%）
  - `n-expert-used = 4`（出力が変わる値）。cache 7,168 で 10 専門家 2.57 / 6 で 2.86 /
    4 で **3.11 tok/s**。lossy 2 レバーは 6 専門家の上では効かず（2.63〜2.87）、
    6 専門家 × MTP も `none` と ±5% 以内。150 問の品質ゲートは 4 が 124、6 が 126、
    10 が 132（差は有意でない）で、**速度の 4 を出荷構成にする**
    （[docs/device-notes.md](device-notes.md) §8）
  - `dense-weights = pinned`（切替で `anon`）、`ctx-size=4096`、`release-mmap=true`
  - MTP ON のときは `cache-mb` をさらに `mtpCacheMb = (RAM − 13.1 GB)` に置き換える
    （128 MiB 丸め、1536〜2560。16 GB 機で 2048）。`auto` は head を保守的に見積もって
    1,500 MiB まで落とし、実測で 5% 遅い（[docs/device-notes.md](device-notes.md) §8）
- MTP ヘッドの検出: アプリ内 `files/models`、`/data/local/tmp/bmoe`、外部 files、Downloads
  を 1 階層だけ走査し、名前に `mtp` を含む `*.gguf` のうち最大のものを採用
- ヘッドが見つかったときだけスイッチが有効。**既定は OFF**（採用率がプロンプト依存で、ゲート
  なしの散文 draft 2 は実測 −15%、draft 1 で +5%）。ON で `spec=mtp` / `draft=1` / `mtp-head=<実パス>`
  を追加、OFF では `spec=none` と `mtp-head=""` を明示する（サーバ側に前回の値が残るため）。
  ON の既定は **ゲートなしの `draft=1`**。2026-11-16 に「`mtp-p-min 0.6` + `draft=2` で散文 +35%」
  と書きましたが、それは `n-expert-used=6` が設定に残ったままの測定で、10 専門家ではゲートを
  0.8 まで上げても `none` 2.21 に負けます（[docs/tuning.md](tuning.md) §3 の訂正）。
  合計は ON 12 値 / OFF 11 値（ヘッド無しなら 10 値）

### 4.2 `app/src/main/java/io/bigmoeonedge/app/ui/PlanScreen.kt`

- import 追加（`LocalContext`、`Qwen38Profile` ほか）
- モデル名の行の直後に `Qwen38ProfileCard(...)` を呼ぶ
- カード本体: 端末名・RAM・クラスタ・適用する値を表示し、`Engine.setConfig(values)` を実行。
  成功時に `reload_required` なら「Reload が必要」とスナックバーで知らせる
- 「Pin the dense weights」と「MTP speculative decoding」の 2 スイッチ。MTP はヘッドが
  見つからないとき無効で、代わりにダウンロードを促す

### 4.3 `app/build.gradle`

```diff
-        applicationId 'io.bigmoeonedge.example'
+        applicationId 'dev.qwen38.edge'
-        versionCode 73
-        versionName '0.42.0'
+        versionCode 100
+        versionName '1.0.0'
...
-            buildConfigField 'boolean', 'RELEASE_UPDATES', 'true'
+            buildConfigField 'boolean', 'RELEASE_UPDATES', 'false'
```

dev フレーバーが `applicationIdSuffix '.dev'` と `versionNameSuffix '-dev'` を付けるので、
最終的なパッケージは `dev.qwen38.edge.dev`、バージョンは `1.0.0-dev` になります。
上流の更新チェックは無効化しました（このフォークにはリリースフィードが無いため）。

### 4.4 `app/src/main/res/values/strings.xml`

`app_name` を `Qwen3.8 Edge` に。ランチャー名とマニフェストのラベルが変わります。

### 4.5 `catalog/models.json`

上記 3 エントリと `about` 文。

---

## 5. ビルド

```powershell
$env:JAVA_HOME = 'C:\Program Files\Java\jdk-17'
cd app-src\examples\android
.\gradlew.bat assembleDevDebug --no-daemon --console=plain
```

出力: `app\build\outputs\apk\dev\debug\app-dev-debug.apk`（55.4 MB、
SHA-256 `B85B6C276BC36B25C91E54C278C1FE545428FD0EA2F8FDA3A72FAAEE044CDE27`）。

**XRING O1 対応**: この APK 1 本を両端末で使います。`EngineService.kt` がエンジンへ渡す
`LD_LIBRARY_PATH` に `/vendor/lib64/egl` を含めることで、Mali の OpenCL ドライバ
（ARM 公式の配置）を `libOpenCL.so` が見つけられ、起動時の無限ループを回避します。
Mali 自体は llama.cpp 公式に未サポートなのでデバイスは警告付きでドロップされ、
推論は CPU / Vulkan で動きます。詳細は
[device-notes.md](device-notes.md) §XRING O1 と
[benchmarks.md](benchmarks.md) §7-16 を参照してください。
（OpenCL を除外した一時ビルド `Qwen3.8-Edge-1.0.0-xring.apk` は不要になり配布物から外しました。）

この環境での構成: Gradle 8.13 / AGP 8.13.2 / Kotlin 2.3.21 / compileSdk 36 / JDK 17。
`gitSha` は git リポジトリでないため `unknown` になります（動作に影響なし）。

### 検証

```powershell
& "$env:ANDROID_SDK\build-tools\36.0.0\aapt2.exe" dump badging `
    app\build\outputs\apk\dev\debug\app-dev-debug.apk |
  Select-String 'package:|application-label:|native-code'
```

期待:

```
package: name='dev.qwen38.edge.dev' versionCode='100' versionName='1.0.0-dev'
application-label:'Qwen3.8 Edge'
native-code: 'arm64-v8a'
```

---

## 6. 署名について

`keystore.properties` が無いので **デバッグ署名**になります。同じ PC で作り直した APK は上書き
インストールできますが、別 PC のものは `adb uninstall dev.qwen38.edge.dev` してから入れて
ください（アンインストールでダウンロード済みモデルも消えるので注意。モデルは
`/data/local/tmp/bmoe` に置いておけば残ります）。

安定した鍵で配布したい場合は、上流と同じく `keystore.properties` を用意してください。

---

## 7. 上流が更新されたら

1. 新しいバージョンの **リリース APK** と **ソース zip** を取る（バージョンを揃える）
2. 手順 2 で `.so` を入れ替える
3. このフォークの 5 ファイルを新しいソースに当て直す
   （`Qwen38Profile.kt` はそのまま、`PlanScreen.kt` はカードの挿入位置だけ確認）
4. `assembleDevDebug` して、`aapt2` と実機で確認

エンジンとアプリの API は同一バージョンでないと壊れることがあります（例: `Engine.setConfig` の
引数、`/api/config` の形）。**APK とソースのバージョンは必ず一致させてください。**
