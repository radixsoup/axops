# CLI

`python3 -m axops` またはインストール後の `axops` を使う。

| コマンド | 主な操作 |
|---|---|
| `doctor` | OS、依存コマンド、受信権限、CAN 設定とカウンター、記録先の空き容量と書き込みを確認 |
| `config --profile FILE` | JSON 構成の検証と表示 |
| `inspect --profile FILE` | 既定 3 秒の観測。`--interface`、`--joint`、`--duration`、`--output` |
| `monitor --profile FILE` | 継続表示。`--interval` は表示間隔。`--events FILE` はイベントの JSONL を保存 |
| `record --profile FILE --output DIR` | 連続記録。`--duration`、`--max-bytes`、`--pre-trigger`、`--post-trigger` |
| `mark DIR --label TEXT` | 動作中の recorder に手動トリガーを追加 |
| `analyze DIR`、`report DIR` | セッションまたは Bundle を検証して診断。`--start`、`--end`、`--joint`、`--timeline` |
| `replay DIR` | JSONL を出力。0 は高速処理、1 は実時間。`--start` と `--end` は記録先頭からの秒数 |
| `export DIR` | 元の candump 行をバイト列として出力。`--output FILE` で書き出し |

`inspect`、`monitor`、`record` の `--input FILE` はファイルから読む。`--synthetic` はテスト用で、用意した入力を完全な合成列として扱うことを宣言する。通常のインポートでは欠落の有無を確定できない。モーターが報告した故障や CAN エラーフレームはその場合も診断する。

`--format json` の標準出力は構造化データ。Monitor と Replay は複数レコードの JSONL。Record の進捗や CLI エラーは標準エラー。Analyze の表示に含めるイベントは先頭 100 件で、`--timeline FILE` に全件を保存できる。

| 終了 | 意味 |
|---:|---|
| 0 | 指定処理が成功。診断では確定した FAIL、WARN、主要な UNKNOWN なし |
| 1 | 診断で FAIL を検出 |
| 2 | 引数や機体プロファイルの不備 |
| 3 | 前提環境、取得、保存、整合性検証、処理のエラー |
| 4 | 診断で WARN を検出 |
| 5 | 主要な判定結果が UNKNOWN |
| 130 | Ctrl+C による中断 |

複数結果は処理エラー、FAIL、WARN、UNKNOWN の順で反映。Record、Replay、Export の 0 は操作の成否。診断結果を終了コードで評価する場合は Inspect、Analyze、Report を使う。
