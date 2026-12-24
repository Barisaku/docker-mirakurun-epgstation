# EPGStation 再構築手順

サーバーが失われても、コード（このリポジトリ）＋私的保管（Obsidian Vault）＋NASのDBダンプから
EPGStation環境を再構築するための手順。秘密情報（DBパスワード・Discord webhook）は
どこにも保存しない。再構築時に新規生成・再発行する。

## 分担

| もの | 保管場所 |
|---|---|
| コード、Dockerfile、エンコードスクリプト、設定雛形 | このリポジトリ（作業ブランチ `epgstation2-cmcut`） |
| ロゴテンプレート画像、実configの値（秘密情報を除く）、構成記録 | Obsidian Vault `90_AI共有メモリ/録画環境/` |
| DBダンプ（予約・ルール・録画済み情報） | NAS `Record/epgstation-db-backup/` |
| 録画データ | NAS `Record/Library/` ほか |
| パスワード・webhook | 保存しない。再生成・再発行 |

## 1. LXC作成（Proxmox）

本番仕様（2026-12-24切り替え時点）:

- Debian 12、8コア、8GiB RAM、2GiB swap、rootfs 48GB
- features: nesting=1, keyctl=1、unprivileged、timezone Asia/Tokyo
- デバイス: `/dev/dri/renderD128`（Intel Arc A310）のみ共有。AMD iGPUは渡さない
- 録画用HDDボリューム 900GiB を `/srv/record-hdd` にマウント
- NAS Record を `/mnt/nas/Record` にマウント（過去録画は読み取り専用参照）
- IPは旧本番を引き継ぐ（IP管理記録に従い、DHCP帯のアドレスを固定に使わない）
- onboot=1（本番化後）

## 2. ビルド

```sh
git clone -b epgstation2-cmcut https://github.com/Barisaku/docker-mirakurun-epgstation.git
cd docker-mirakurun-epgstation
cp docker-compose-sample.yml docker-compose.yml
# docker-compose.yml のパスワードプレースホルダを新規生成した値に置き換える
docker compose build
```

- ベースは `l3tnun/epgstation:v2.10.0-debian` に固定（masterはv3系なので使わない）
- FFmpeg 9.1、VAAPIドライバ media-driver 24.1.0 ソースビルド込み（Dockerfile参照）
- MariaDB 11.4

## 3. 設定

1. `epgstation/config/config.yml.template` を `config.yml` にコピーし、
   Obsidianの実config値記録を見て値を戻す。DBパスワードは compose と同じ新規値。
2. エンコードスクリプト雛形（`enc*.js.template`）を `.template` を外して配置。
   プロファイル: H.264 / H.265 / H.265(archive) / H.264(vaapi) / H.265(vaapi) / H.265(vaapi)-CMカット
3. `notify_discord.sh.template` を配置し、webhook URLを再発行して設定。
4. MirakurunのURL（`mirakurunPath`）を実環境に合わせる。

## 4. ロゴ（CMカット用）

Obsidian Vault `90_AI共有メモリ/録画環境/` のロゴ画像7局分を
`epgstation/config/cmcut/` に配置する（`logos.json` 含む）。
Vaultが使えない場合は `CM_CUT.md` の生成手順で録画・キャプチャから再生成し、
新しい放送キャプチャと照合してから使う。

## 5. DB復元

NAS `Record/epgstation-db-backup/` の最新ダンプを MariaDB へ復元する。

```sh
docker compose up -d mysql
# ダンプを流し込む（パスワードは再生成した値）
docker compose exec -T mysql mariadb -u epgstation -p epgstation < dump.sql
docker compose up -d epgstation
```

復元後、予約・ルール・録画済み件数をダンプ時点の記録と照合する。

## 6. 動作確認

- Web UI（8888）が開き、EPGが取得できる
- 短時間のテスト録画→HDD保存→H.265(vaapi)エンコード完了
- CMカットプロファイルでエンコードでき、チャプターが付く
- Discord通知が届く
- 過去録画（NAS参照）が再生できる

## 注意

- 検証済みエンコードパラメータは比較検証なしに変更しない
- CMカット失敗時は通常エンコードへフォールバックする。TSは即時削除しない
- 既存環境と並行稼働させてから切り替える。IP引継ぎは旧停止確認後に行い、逆順禁止
