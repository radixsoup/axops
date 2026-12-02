# データスキーマ v1

## 機体プロファイル

トップレベルに schema_version（1）、asset_id、model、revision、interfaces、motors を持つ。単腕は 1 インターフェース、双腕や周辺装置は複数のインターフェースと subsystem で表す。各行のサンプルは [fixtures/synthetic-dual.json](fixtures/synthetic-dual.json) にある。

| モーター項目 | 意味 |
|---|---|
| interface, subsystem, joint, topology_order | 軸の識別、同一インターフェース／サブシステム内の軸の順序 |
| model, protocol | 型式、既定の damiao。未知のプロトコル名は情報として保持 |
| command_id, response_id, extended | 受信フレームの照合。ID は数値または 0x を先頭に付けた十六進文字列。拡張 ID は明示 |
| modes | mit、posvel、vel、posforce のうち確認済みのもの |
| echo_id | 検証した場合のみ設定する 0～15 のペイロード ID |
| limits | 個体用の position、velocity、torque の上限と source |
| expectation | commands、response_ms、stale_ms、source。根拠が無い項目は省略 |
| decode_register_replies | 返信識別が確認できた機体向けの明示設定 |

単腕・双腕の構成案は LeRobot の型式／ID マッピングと OpenArm のインターフェース例に基づく。形態を表す軸順序は論理順であり、現物の配線順と照合する。構成案をコピーして個体情報と版を更新し、`axops config --profile …` で検証する。タイプの変換定数が未登録で、上書きもない場合、物理量は null。報告トルクはモーターの通信値であり、外部計測器の測定値と区別する。

## セッションおよび Incident Bundle

| ファイル | 内容 |
|---|---|
| manifest.json | スキーマ・ソフト・ルールの版、取得方式、セッション ID、件数と範囲、品質状態、SHA-256。Bundle では各トリガーと前後の範囲も保持 |
| profile.json | 取得時の機体プロファイル |
| capture.sqlite3 | samples テーブルの seq, elapsed_ns, wall_ns, kind, raw。元の candump 行は BLOB。seq は取得順かつ Bundle 内で親の番号を維持 |
| events.jsonl | 既知異常・回復・品質・手動イベントの一覧 |
| findings.json | 診断結果、使用パラメーター・根拠、軸別集計、品質情報 |
| summary.md, checksums.sha256 | Bundle 専用。概要と同梱ファイルの SHA-256 |

kind は frame、drop、input_issue、clock_issue、bus_snapshot、tick、manual。フレーム構造（DLC、送受信方向、FD フラグ等）は replay の frame で提供する。`export` は元のログ行を出力する。

wall_ns は記録元の実時間。elapsed_ns はライブならパイプ読み出し側の単調時計、インポートならログ先頭の時刻基準で非減少。ライブの複数フレームが同じ読み出し時刻を共有する場合も seq で順序を保持する。replay_wall_ns は実際の再生時刻。診断の時刻は記録上の時間を指す。

SQLite の記録状態は開始時に recording、正常終了で complete、Ctrl+C で interrupted、保存障害で failed。電源断などで最終ハッシュがない場合、元データを保全し、作業コピーを SQLite で回復できる範囲まで扱う。その場合は最終整合性が未確定なので応答途絶の断定に使わない。Bundle のハッシュは破損検出用。
