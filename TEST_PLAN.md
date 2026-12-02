# 試験方法と実績

実施日 2026-12-01。環境は macOS / arm64、Python 3.9.6、Apple Clang。

## 実施済み

| 試験 | 結果 |
|---|---|
| Python 単体・CLI 統合 | 19 件通過。Classic CAN、CAN-FD、拡張 ID、RTR、エラーフレーム、個体定数、複数インターフェース、未知型式、期限境界、時計逆行、欠落、レジスター観測、手動マーク、Ctrl+C、容量上限、破損検出、同一データの等速／高速再生、オフライン時のソケット不使用 |
| 受信アダプター | 合成フレームを出す子プロセスで読み込み、終了期限、子プロセス異常終了を検証 |
| 公式 C++ 比較 | 13 型式。状態応答 6,240 ベクトルで物理量・温度・全 16 ニブルの状態名を比較して一致。MIT は 91 ベクトルを公式エンコーダーで作り、量子化 1 刻み以内で一致 |
| インストール | 仮想環境に wheel をビルドしてインストールし、axops CLI の起動を確認 |
| 異常時系列・Bundle | 合成の低電圧、グリッパー応答途絶、BUS-OFF、回復。3 契機を 1 Bundle にまとめ、前後不足を標識。別の合成入力では欠落がある区間を UNKNOWN と判定 |

## 合成負荷

二つのバスの Classic CAN と CAN-FD を交互に含むログを実 CLI に投入し、SQLite 内の件数を照合した。取得区間は起動から DB への最終コミットまで。総所要はハッシュ確認、事後診断と結果ファイルの生成を含む。

| 入力 | 件数 | 記録時の棄却 | 取得区間 | 総所要 | 子プロセス最大 RSS |
|---|---:|---:|---:|---:|---:|
| 20,000 frames/s × 10 秒、入力を等速に調整 | 200,000 | 0 | 10.022 秒 | 15.041 秒 | 29.7 MiB |
| 40,000 frames/s 相当 × 5 秒のログ、高速投入 | 200,000 | 0 | 1.521 秒 | 6.622 秒 | 29.6 MiB |
| 80,000 frames/s 相当 × 5 秒のログ、高速投入 | 400,000 | 0 | 2.986 秒 | 13.072 秒 | 30.8 MiB |

高密度ログの総所要は事後診断を含む。上表から推定できる性能は合成ログ入力での値。継続する実 SocketCAN 受信と、同一 PC の制御ソフトウェアに対する影響は未検証。

## 再現

```sh
python3 -m unittest discover -s tests -v
git clone --depth 1 --branch 1.4.1 https://github.com/enactic/openarm_can.git ../openarm_can
python3 tools/upstream_parity.py ../openarm_can
python3 tools/benchmark.py --rate 20000 --seconds 10 --paced
python3 tools/benchmark.py --rate 40000 --seconds 5
python3 tools/benchmark.py --rate 80000 --seconds 5
```

## Linux 統合と現場での受入

- `tools/vcan-test.sh` は Linux の隔離された vcan で二つの受信経路と別ソケットへの複製を確認する。Linux の user/network namespace、vcan、iproute2 と can-utils が利用できる環境を想定。今回の Mac ではスクリプトの構文確認まで。
- Linux 実機環境では OS・ドライバーのエラー状態、CAN-FD、欠落通知、制御プロセスのレイテンシーと負荷、長時間運用、容量上限と電源断からの回復を確認する。
- 現物構成、ファームウェア、通信モード、温度、実測値の単位や閾値を照合する。合成用の時間閾値に実機での根拠は無い。
- 公式 Linux CLI はソース評価まで。実機への送信・設定変更を伴う公式コマンドは今回の試験範囲外。
