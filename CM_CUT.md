# CMカット付き並行EPGStation（epgstation2）

2026-12-20に並行環境（pve4 LXC124）で構築・検証した内容の保全用ブランチ。
既存環境（VM102 EPGStation / VM103 Mirakurun）には触れていない。

## 含まれるもの
- `epgstation/debian.Dockerfile`: ベースを `l3tnun/epgstation:v2.10.0-debian` に固定
  （master は v3 系になっているため、v2 並行運用では固定必須）
- `epgstation/debian-ffmpeg91-v2.Dockerfile`: FFmpeg 9.1 + VAAPI/QSV(libvpl) +
  libx264/x265/libfdk-aac/libaribb24。Debian 12 同梱 intel-media-driver 23.1.1 は
  Arc A310 で VAAPI が segfault するため、libva 2.20 + gmmlib 22.3.20 +
  media-driver 24.1.0 をソースビルドして同梱（現行解。QSV は MFX セッション作成失敗で未解決）
- `epgstation/debian-ffmpeg91.Dockerfile`: 上記の前段版（ドライバ更新前、参考用）
- `epgstation/config/enc_cmcut_vaapi_hevc.js.template`: CMカットエンコードプロファイル。
  解析（進捗0-5%）→ trim/concat VAAPI HEVC（5-100%）。字幕ASS時刻シフト、
  チャプター生成、未知局・解析失敗・サニティチェック不合格時は通常エンコードへ
  フォールバック、ffmpeg失敗時も通常エンコードで1回再試行。TS削除はしない。
  検証済みパラメータ（qp21 / deinterlace_vaapi / scale 1920x1080 p010 /
  libfdk_aac 192k / mov_text）は既存プロファイルと同一。
- `epgstation/config/cmcut/cm_analyze.py`: ロゴ係数（回帰）+ 字幕パケット率で
  10秒バケット判定し CM区間を出す。強いロゴ・字幕がある区間は橋渡し禁止。
- `epgstation/config/cmcut/logos.json.example`: 局別ロゴ bbox の例（実テンプレート画像は含まない）
- `tools/verify_encode.js`: エンコード後チェック。`--expected <秒>` でCMカット後の
  期待尺を指定可能。検証不能は不合格（TS保持）扱い。
- `tools/logo_extract.py` / `tools/logo_timeline.py`: ロゴ抽出・係数タイムライン実験用

## 含まれないもの（意図的）
- 実設定 `config.yml` / `docker-compose.yml`、DBパスワード、Discord webhook
- ロゴテンプレート画像（著作権・容量のため。生成手順は下記）
- 録画ファイル、キャプチャTS、サンプル出力

## ロゴテンプレートの生成手順
1. 対象局の録画（または Mirakurun API 直接キャプチャ）から
   `tools/logo_extract.py` でフレーム中央値スタック画像を作る
   （fps=1/20、960x540、最大80枚。局ロゴが残り番組内容が消える）
2. 中央値画像からロゴ位置 bbox（960x540座標）を決め、中央値画像を
   `config/cmcut/<局>.png` として配置し `logos.json` に登録する
3. 現在放送を短時間キャプチャし `tools/logo_timeline.py` で係数が
   本編区間で高く CM区間でほぼ0になることを確認する（ロゴ変更の検知）
4. 検証済み局（2026-12-20）: 日テレ、フジ、テレ朝、TBS、テレ東、テレ玉、TOKYO MX

## 実測（2026-12-20、Arc A310、30分番組11本+通常比較1本）
- CM解析: 約20-26秒/本（69分番組で65秒）。コンテナCPU約330-440%（3.3-4.4コア）、
  メモリ約140-210MiB
- CMカットエンコード: fps約225-261、speed約7.5-8.7倍速（出力尺基準）。
  コンテナCPU約120-160%（1.2-1.6コア）、メモリ約235-310MiB、ffmpeg RSS約125-160MB
- 通常エンコード（比較）: 131秒、fps413、CPU約72%（0.72コア）
- GPU（pve4ホストで `intel_gpu_top -d drm:/dev/dri/card1`）:
  Video約42%、VideoEnhance約89%（deinterlace+scaleが律速）、周波数約1350MHz
- サンプル出力と一覧は LXC124 `/opt/cmcut-experiment/samples-out/`（summary.json）

## 注意
- CM判定は10秒バケット精度。境界の精密化・局別閾値は未導入（正解ラベル評価待ち）
- verify 合格でも CM判定自体の正しさは保証されない。TS即削除への移行は
  隔離期間と誤カット評価を経てから判断すること
