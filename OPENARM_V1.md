# AXOPS for OpenArm 1.0

OpenArm 1.0 単腕向けの受動診断手順。リポジトリのルートから実行する。Python 3.9 以上。オフライン利用に追加の Python パッケージは不要。

## 1. 使う機体プロファイルを選ぶ

| 機体の構成 | プロファイル |
|---|---|
| 単腕 J1–J7。リーダーやグリッパーモーターのない機体 | [openarm-v1-arm-only.json](profiles/openarm-v1-arm-only.json) |
| 単腕 J1–J7 と DaMiao 製グリッパーモーター | [openarm-v1-follower.json](profiles/openarm-v1-follower.json) |

公開資料の型式と ID を構成案に反映した。J3 の実モーター型式は DM-J4340P-2EC、J4 は DM-J4340-2EC。どちらも今回の AXOPS プロファイルでは公式デコーダーの `DM4340` として扱う。実機の個体設定と異なる場合は、現場の構成情報を使う。 [OpenArm 1.0 の部品表](https://docs.openarm.dev/1.0/hardware/bill-of-materials/procuring-components/) · [公式 CAN ID 構成例](https://docs.openarm.dev/setup/openarm-setup/run-demo/#configure-the-demo)

複製して `asset.json` を作る。下の例はグリッパー付き。

```sh
cp -n profiles/openarm-v1-follower.json asset.json
python3 -m axops config --profile asset.json
```

`asset.json` の `asset_id` に現場の機体識別子を記入する。構成案の `can0` は単腕例。実機がつながっている Linux PC で `ip -br link` を使い、既存の制御ソフトが参照するバス名と照合する。たとえば実機が `can2` なら、`asset.json` の `interfaces` と各軸の `interface` をすべて `can2` に置き換える。左右・リーダー／フォロワーの割り当ては配線と既存設定を基準にする。 [OpenArm 1.0 の配線例](https://docs.openarm.dev/1.0/hardware/wiring-and-casing-guide/power-can/#communication)

`command_id` は指令 ID、`response_id` は受信 ID（公式資料の Master ID）。ID、モーター型式、観測対象の制御モード、CAN／CAN-FD の実際の構成は既存の記録や構成ファイルで確かめる。構成案には応答期限・鮮度の閾値、ペイロード内 ID の照合値を設定していない。

## 2. Linux の既存 CAN バスを短時間観測する

ライブ取得は、実機がつながっている Linux PC で行う。Mac では下記のオフライン試験・事後解析を実行できる。Linux 側では `ip`（iproute2）と `candump`（can-utils）が必要。`command -v ip candump` で確認できる。Ubuntu／Debian で不足している場合のパッケージ名は `iproute2` と `can-utils`。

```sh
python3 -m axops doctor --profile asset.json
python3 -m axops inspect --profile asset.json --duration 5s --output v1-inspect.json
```

Doctor で対象インターフェースが存在して UP であることと、受信権限を確認する。Inspect は通常運用で既存の通信が流れている時間帯に実行する。AXOPS は受信のみ行い、モーターの有効化・動作指令や CAN インターフェースの設定変更を行わない。

- `OBSERVED` と軸ごとの `rx` が出たら、応答を観測できている。表示位置はモーターの報告角度で、グリッパーの開口幅は直接表さない。
- 通信が無い時間帯は `UNOBSERVED`／`UNKNOWN`。観測された軸と ID を確認するところから始める。
- `DR-102` は未登録の ID。既存ソフトの設定と観測したバス・ID を照合する。
- `DR-103` はモーターが報告した既知エラー。JSON に報告コードと根拠を保持する。

## 3. 30 秒を記録して解析する

```sh
python3 -m axops record --profile asset.json --duration 30s \
  --pre-trigger 5s --post-trigger 5s --output first-v1
python3 -m axops analyze first-v1
```

`first-v1` は新規のディレクトリ名。記録中に手動マークを試す場合は、別の端末で同じディレクトリから次を実行する。前後 5 秒をそろえる場合は記録開始から 5 秒以上待ち、終了まで 5 秒以上ある時点で行う。

```sh
python3 -m axops mark first-v1 --label '初回記録の目印'
```

既知のモーターエラー、BUS-OFF、または手動マークが記録されると、終了時に `first-v1/incidents/` 以下に Incident Bundle ができる。今回の構成案では応答途絶を自動確定するための閾値は未設定。記録はディレクトリごと Mac に移して、展開した AXOPS から `analyze` と `replay` を実行できる。Ctrl+C でもその時点までを保存する。診断の終了コード 1／4／5 はそれぞれ FAIL／WARN／UNKNOWN。

## Mac で先に試す

```sh
python3 -m axops inspect --profile profiles/openarm-v1-follower.json \
  --input fixtures/openarm-v1-normal.log
python3 -m unittest discover -s tests -v
```

合成ログで各軸の型式別デコード、CAN／CAN-FD 取り込み、グリッパーの低電圧報告、記録・Bundle 検査を検証した。実機での ID・ファームウェア・通信、および Linux でのライブ受信は未検証。
