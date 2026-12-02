# 通信仕様

参照は [固定コミットの DaMiao コーデック](https://github.com/enactic/openarm_can/blob/bfd4e52194aefe38389fa6e670be3738136facb9/src/openarm/damiao_motor/dm_motor_control.cpp) と [型式表](https://github.com/enactic/openarm_can/blob/bfd4e52194aefe38389fa6e670be3738136facb9/include/openarm/damiao_motor/dm_motor_constants.hpp)。

- フィードバックは 8 バイト。D0 上位 4 ビットを状態コード、下位 4 ビットを ID エコーとして読む。位置は 16、速度と報告トルクは各 12 ビット。D6 と D7 はそれぞれ MOSFET 温度とモーター内部温度。
- 通信 ID と機体プロファイルが軸を特定する。下位 4 ビットの比較は機体プロファイルの echo_id 指定時のみ。特に大きな ID で下位 4 ビットの値がどう振る舞うかは実機ごとに確認する。
- MIT 指令は 8 バイト。位置、速度、Kp、Kd、トルクを解釈する。位置・速度・報告トルクはスケール上限から線形変換し、出典付きで保持する。Kp と Kd の範囲は公式実装の 0–500、0–5。
- 0x100、0x200、0x300 のオフセットはそれぞれ POS_VEL、VEL、POS_FORCE の観測用。浮動小数は little-endian。POS_FORCE は速度制限値と電流制限率を持つ。
- DaMiao サービス要求は標準 0x7FF とターゲット ID、opcode、RID を観測する。フィードバックと同じ ID を使う返信の識別は既定で無効。識別根拠を確認した機体のみ decode_register_replies を設定する。未観測の設定を推測しない。
- 既知状態は DISABLED、ENABLED、OVERVOLTAGE、UNDERVOLTAGE、OVERCURRENT、MOS_OVERHEAT、COIL_OVERHEAT、COMMUNICATION_LOST、OVERLOAD。未割当ニブルは UNKNOWN として元の値を残す。
- 指令種別とタイムアウトは観測対象に適した出典付きの機体設定を使う。応答が無い状態で対象の指令が無い、期限まで観測できていない、または取得品質が不明な場合は UNKNOWN。
- Linux CAN エラーフレームのビットマスクから BUS-OFF、再起動、ERROR-PASSIVE／ACTIVE 通知を識別する。ドライバー側の対応に応じて情報が得られる。
