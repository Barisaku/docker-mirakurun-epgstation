# CMカット shadow記録（2026-12-24）

記録のみ。カット結果・プロファイル挙動は変更しない。

## 方針（2026-12-24 ユーザー決定）

- **特報は残す**（自作品のBlu-ray告知を含む）= keep
- **提供はCM扱いで切る** = cut
- OP/ED/本編 = keep、CM/番宣 = cut

先生役AIへ判定を依頼する際のプロンプト文は解析JSONの
`shadow.policy.teacher_prompt_ja` にも埋め込む（提供ロゴがOP/本編映像に
重なる場合は提供=cut、という見落とし対策を含む）。

## 背景

- 案A（吸着・15秒周期・確定度、2026-12-24）: 縮小のみ吸着は未知7本で
  誤カット−15.8秒・悪化境界ゼロだったが、既知側の根拠が薄く本番反映は
  見送り。確定度と吸着候補を記録し、ラベル付き境界を10本分以上集めて
  再判定する提案だった。
- 案C（先生役AI shadow、2026-12-24）: 紙芝居＋字幕の側面分類一致88%
  （格子偏り疑いを除くと約96%相当）。自動カット判断にはまだ使えないが、
  shadow記録＋食い違いフラグとしては有望。特報方針が未確定だった。

今回、特報=keep の決定を受けて両案の記録部分だけを本番解析に組み込んだ。

## 実装

単一のshadow記録に統合した（同夜に並行した2実装を一本化）。

- `epgstation/config/cmcut/cmcut_shadow.py`: エンコード完了後に
  `enc_cmcut_vaapi_hevc.js` から detached で起動され、出力MP4の隣に
  `<出力>.mp4.cm.shadow.json`（schema `cmcut-shadow/1`）と
  `.cm.shadow.log` を残す。ジョブを遅らせず、失敗してもJSONを残して
  exit 0。`production_outcome`（cm_applied/encode_code）で、実際に
  カットが適用されたか・sanity棄却/フォールバック/失敗かを区別できる。
  特徴抽出は全編の無音（−50dB）＋シーンチェンジ（threads2、nice想定、
  30分素材で約129秒実測）で、案Aの凍結パラメータをそのまま使う。
- `epgstation/config/cmcut/cm_shadow.py`: 境界キューと詳細方針の
  ライブラリ。`cmcut_shadow.py` が全編特徴を渡して `boundary_queue`・
  `teacher_policy`・`candidate_confidence` を同じsidecarへ付ける。
- `cm_analyze.py` は無変更。本番判定・カット結果・プロファイル挙動は
  不変（新旧解析で候補/最終区間/本編区間/buckets完全一致を確認）。

記録内容:

1. `policy` / `teacher_policy`: 上記方針メタデータ（keep/cut分類、
   決定日、先生用プロンプト。提供ロゴがOP/本編映像に重なる場合は
   提供=cut、という見落とし対策を含む）。
2. `intervals[].conf` / `candidate_confidence`: 区間ごとの確定度
   スコア0〜1（案A式）と15秒整合 `fit15`、保護フラグ。
3. `snap_proposal`（intervals+moves）と境界ごとの `snap_proposal`:
   縮小のみ吸着（案A最終パラメータ: noise −50dB、scene 0.4、窓±4秒、
   q_min 0.35、stay_tol 1.5秒）の候補・品質・移動量・状態。
   **適用しない**。拡大方向の候補は記録に残るが提案にはならない。
4. `boundary_queue`: 先生役AI判定用キュー。最終カット境界・候補境界・
   保護区間境界を重複なく列挙し、現在判定（before/after の keep/cut）、
   確定度、吸着提案、紙芝居抽出条件（±30秒・5秒間隔・13枚）、
   カット後MP4上の対応時刻 `mp4_t`、未判定の `teacher` 欄を持つ。
   先生役AI自体はEPGStation内では実行しない。外部で紙芝居を抽出して
   判定し、`teacher` 欄を埋める運用を想定する（原本TS優先、なければ
   `mp4_t` でMP4から抽出）。

## 検証

- 単体テスト27件（保護5＋cmcut_shadow12＋cm_shadow10）:
  `python3 -m unittest discover -s epgstation/config/cmcut`
- 実素材: らんまTS・メダリスト#13 TSで新旧解析の完全一致、境界キュー
  生成（らんま: 境界6件、吸着提案2件 −3.591秒/+2.882秒、エラーなし）、
  lasboss MP4で detached 記録（確定度・吸着提案830→833.53、目視正解と
  一致）を確認。TSの入力seekは start_time 相対であることも実TSで確認。
- 未検証: 実録画ジョブ経由の初回記録（次回録画で sidecar 出力を確認。
  EPGStation再起動は不要の想定）。

## 次の判断材料

新規録画の境界キューに先生判定・目視ラベルが10本分以上たまったら、
縮小のみ吸着の本番反映と先生判定の食い違いフラグ運用を再判定する。
それまでは記録のみで、カット結果には一切反映しない。
