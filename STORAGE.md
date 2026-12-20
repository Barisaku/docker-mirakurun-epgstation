# 録画の保存とNASへの転送

Linux、Python 3.11以上。標準ライブラリのみ。LXC側で実行する。
録画、エンコード、転送は独立させる。NASに同期的に依存する処理を録画開始や終了の待ち条件にしない。
録画先とエンコード出力をローカルHDDに指定し、完了後に別ワーカーから呼ぶ設計。
この追加だけでは自動実行されない。未完了・書込中・別プロセスで差し替え得るファイルは渡さない。

## 使い方

以下は例。送信先は事前に管理者が作成する。verifyはシェルを介さず最後に絶対パスを追加し、終了0のみ合格。
期待尺は作品別に設定し、CMカットの正しさは別途確認する。

```sh
python3 tools/storage_move.py /stage/show.mp4 /mnt/nas/Record/test --dry-run
python3 tools/storage_move.py /stage/show.mp4 /mnt/nas/Record/test \
  --verify 'node /opt/epgstation-storage/verify_encode.js /stage/show.ts' --leave-symlink
python3 tools/storage_move.py /stage/show.ts /mnt/nas/Record/archive
python3 tools/storage_move.py --retry /stage/ready /mnt/nas/Record/test --verify /opt/local/check-by-path
```

最後の例は各入力から元TSと期待尺を引く自前ラッパーが必要。対応不明なら失敗させる。
再試行対象は専用ディレクトリ直下の非隠し通常ファイル mp4/mkv/webm/m4v のみ。リンク、TS、サイドカーは除外。
単発・再試行ともverify指定なしでは上記動画を移動するため、実運用のワーカーには必ず検査を指定する。
他の拡張子はコピーのみ。TS削除機能は現時点で運用禁止。単発のts/mts/m2tsで
明示的な --delete-ts と --verify 成功の両方が必要。検査コマンドにはTSが渡るので対応するエンコード済み動画との照合が必要。
保護TSの再送は個別に行う。自動削除や保持期限は設定しない。

## 失敗処理

- /run/lock/epgstation-storage.lock の非待機flockで同一LXC内を直列化。dry-runは検査・転送・削除なしで計画を表示。
- /mnt/nas/Record のNFS/CIFSマウントと宛先デバイスを確認。専用の信頼できるディレクトリで使用する。
  一意な .partial にコピーしfsync、SHA-256一致と元の変更有無を確認。
  renameat2(RENAME_NOREPLACE)で公開。非対応のNFS等では同一ディレクトリ内のlinkとunlinkで代替し、
  どちらも不可なら失敗。ディレクトリfsync、公開先再照合の後にのみ元を削除またはリンクへ原子的に置換。
  出力は原則0600。NASのUIDマッピングと再生サービスの読取権限を事前確認する。
- 終了0は成功、1は失敗、引数エラーは2。標準出力はJSON行。失敗時は環境変数 STORAGE_NOTIFY の
  コマンドにJSONを標準入力で送る。例は `export STORAGE_NOTIFY='logger -t storage-move'`。
  認証情報は外部で管理する。強制停止時のpartialや正式名公開後の二重残存は人手で照合し、自動上書きしない。
  hardマウントのNFS応答停止時はI/Oが待ち続ける可能性がある。ワーカーの最終成功時刻とHDD残量を別監視する。

## EPGStationの保存先（2026-12-20 適用済み）

既存の recorded、encorded とそのbindを先頭から順に維持し、HDDの保存先を2件追加した。
既定の録画先は従来の recorded。新規分でHDDを使う場合は録画先と出力先を明示選択する。
自動転送フックは無効。NAS停止時の起動・復旧は未検証。

[storage.example.yml](storage.example.yml) と同じ内容を storage.yml として配置した。
HDDとNASのマウントを確認し、以後の再作成でも両ファイルを指定する。

```sh
docker compose -f docker-compose.yml -f storage.yml up -d --no-deps epgstation
```

config.yml の recorded 配列末尾に以下を追加した。GET /api/config の recorded でも4件の順序を確認した。

```yaml
    - name: record-hdd
      path: '%ROOT%/record-hdd'
    - name: encode-hdd
      path: '%ROOT%/encode-hdd'
```

CMカットの一時ファイルはOUTPUTに隣接する。
DB登録ファイルを単純移動すると再生パスが切れる。NASはLXCと同じ絶対パス /mnt/nas/Record で読取専用公開済み。
リンク運用の開始前に対象ファイルの読取、アプリのリンク許可、再生・削除時の挙動を検証する。リンク削除後のNAS実体の管理は別途必要。
NAS非公開時はDB登録済みファイルの移動を行わない。
