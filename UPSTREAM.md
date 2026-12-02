# Upstream 評価

## 固定したソース

| 項目 | 固定値 |
|---|---|
| OpenArm CAN release | [1.4.1](https://github.com/enactic/openarm_can/releases/tag/1.4.1) |
| Commit | [bfd4e52194aefe38389fa6e670be3738136facb9](https://github.com/enactic/openarm_can/commit/bfd4e52194aefe38389fa6e670be3738136facb9) |
| Annotated tag object | `c07486db92e1b6a85be3202b38089586a778390d` |
| License | [Apache-2.0](https://github.com/enactic/openarm_can/blob/bfd4e52194aefe38389fa6e670be3738136facb9/LICENSE.txt)。Python サブツリーの LICENSE も Apache-2.0 |
| Capture/tool format reference | [linux-can/can-utils v2025.01 candump.c](https://github.com/linux-can/can-utils/blob/v2025.01/candump.c) と [lib.c](https://github.com/linux-can/can-utils/blob/v2025.01/lib.c) |
| Kernel semantics | [Linux SocketCAN](https://www.kernel.org/doc/html/latest/networking/can.html) |

タグを実際に取得し、コミット ID を確認した。can-utils の該当ファイルは `GPL-2.0-only OR BSD-3-Clause`。実行環境の can-utils / iproute2 を外部コマンドとして利用し、そのソース・バイナリは同梱しない。OpenArm 由来部分の表示は [THIRD_PARTY.md](THIRD_PARTY.md)。

## 既存機能と採用判断

| ソース | 確認事項 | AXOPS での扱い |
|---|---|---|
| `src/openarm/damiao_motor/dm_motor_control.cpp` | パケット生成、状態・パラメータ応答解釈、状態値のスケーリング | ソースを根拠に受動解釈を実装。固定版の C++ コードを比較試験で実行 |
| `include/openarm/damiao_motor/dm_motor_constants.hpp` | 13 型式の位置・速度・トルク上限、状態コード | 出典を付けて利用。機体情報で上書き可能 |
| `src/openarm/canbus/can_socket.cpp` | SocketCAN 読み書き、CAN-FD、エラーフレーム・ポーリングのカウンター | OS の受信と can-utils に委譲 |
| `setup/cli/commands/diagnose_commands.cpp`、`monitor_motor_status_commands.cpp`、`examples/health.cpp` | 軸別・バス診断と `refresh_all()` による能動照会。診断 CLI は既定で DM4310 と ID + 0x10 の組を仮定 | 該当コマンドは起動せず、診断の観点を参考にする |
| `setup/cli/commands/motor_status_commands.cpp` | 同じ DM4310 前提。状態取得前に有効化または無効化を送信する | 受動 AXOPS から呼び出さない |
| `setup/cli/commands/discover_motor_commands.cpp` | レートを変えてアダプターを再構成し、試験後に既定で構成 | 受動 AXOPS から呼び出さない |
| `python/src/openarm_can.cpp`、`README.md` | 制御主体の Python バインディング。公開 README に API の不安定性の記載 | Runtime 依存に含めない |

`dm_motor.cpp` と `dm_motor_control.cpp` を Apple Clang でビルドして状態解釈と MIT 生成を実行した。macOS では前掲ヘッダーが参照する未使用の `linux/can.h` に対し、比較用ビルドだけに空ヘッダーを渡した。Linux 依存の OpenArm ライブラリ全体、公式 CLI、受信パスの実行試験は今回未実施。

`create_refresh_command` がコマンド ID を `uint8_t` に格納するため、0xFF を超える ID の refresh について公式送信実装を妥当とみなさない。AXOPS は観測済みサービスフレームの ID 2 バイトを読む。実機の型式、個体設定とファームウェアの互換性は機体ごとの確認項目。
