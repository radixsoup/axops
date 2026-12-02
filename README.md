# AXOPS 0.1.0

OpenArm 向けの受動診断・記録ツール。AX-01 Device Inspector が観測した機体状態と診断根拠を表示し、AX-02 Flight Recorder が生通信を保存してオフラインで再解析する。プロジェクトは Python 3.9 以上で動作する。オフライン操作に外部 Python パッケージは不要。

OpenArm 1.0 の単腕用プロファイルと実行例は [OpenArm 1.0 の手順](OPENARM_V1.md)。OpenArm 2.0 の構成案も profiles にあり、両世代で同じ AXOPS を使う。

## 合成データで試す

このディレクトリで以下を実行する。例の出力先は新規ディレクトリを使う。

```sh
python3 -m axops --version
python3 -m axops config --profile fixtures/synthetic-dual.json
python3 -m axops inspect --profile fixtures/synthetic-dual.json \
  --input fixtures/synthetic-incident.log --synthetic --format json
python3 -m axops record --profile fixtures/synthetic-dual.json \
  --input fixtures/synthetic-incident.log --synthetic --output demo-capture \
  --pre-trigger 0.15s --post-trigger 0.20s
python3 -m axops analyze demo-capture/incidents/incident-0001
python3 -m axops replay demo-capture --speed 1
python3 -m axops export demo-capture --output original.candump.log
```

異常を含む例では `inspect` / `analyze` は診断結果を表示して終了コード 1 を返す。`record` の 0 は、記録と後処理の成功を表す。端末に `axops` を登録する場合は仮想環境で `python3 -m pip install .` を実行する。

## Linux で受動監視・記録

稼働側ですでに構成されている SocketCAN インターフェース、`candump`（can-utils）、`ip`（iproute2）、機体に照合したプロファイルを使う。公開資料に基づく [単腕](profiles/openarm2-single.json)・[双腕](profiles/openarm2-dual.json) の構成案から、[DATA_SCHEMA.md](DATA_SCHEMA.md) に沿って個体のプロファイルを作る。`fixtures/synthetic-dual.json` の型式・ID・期待応答時間は合成テスト用。

```sh
python3 -m axops doctor --profile asset.json --destination ./captures
python3 -m axops inspect --profile asset.json --duration 5s
python3 -m axops monitor --profile asset.json --interval 1s --events monitor.jsonl
python3 -m axops record --profile asset.json --output ./session \
  --duration 1800s
```

時間は秒指定。`--duration` を省略した連続記録は、Ctrl+C または容量上限まで続く。別の端末で `python3 -m axops mark ./session --label "グリッパーが一時停止"` を実行すると手動トリガーを記録する。自動トリガーは確定条件を満たした応答途絶、既知のモーター報告エラーおよび BUS-OFF を対象とする。既定の前後 60 秒 / 30 秒を記録範囲から取り出す。ウィンドウは重なれば結合し、Bundle は記録終了時に生成する。

## 実装と検証

- [ADR 0001](ADR/0001-passive-capture.md) と [upstream の固定版・評価](UPSTREAM.md)
- [通信仕様](PROTOCOL.md)、[記録形式とプロファイル](DATA_SCHEMA.md)、[CLI と終了コード](CLI_SPEC.md)
- [構成とデータの流れ](ARCHITECTURE.md)、[受動運用の境界](SAFETY.md)
- [CHARTER 実装原則](CHARTER.md)、[要求追跡と未完了項目](REQUIREMENTS.md)、[試験方法・実測結果](TEST_PLAN.md)

検証済みの範囲は、合成ログからの取り込み・診断・記録・欠落処理・再生・Bundle 検査と、固定版の公式デコーダーとの比較。Linux の実 SocketCAN / vcan、実機の通信・計算負荷、実機ごとのプロファイルと判定閾値は今回の環境では未検証。
