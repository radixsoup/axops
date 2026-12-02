# AXOPS 開発

- [CHARTER.md](CHARTER.md) と [REQUIREMENTS.md](REQUIREMENTS.md) を確認してからコードを変更する。
- CLI の取得処理に CAN 送信や設定変更を入れない。合成データを優先し、Linux 統合試験は独立した vcan 名前空間で行う。
- デコーダーを更新するときは固定 upstream と比較し、テスト、変換値の出典、データスキーマを更新する。
- 既存記録の解析可否を確認する。判定不能な観測、失われたデータ、原因未確認は機械可読形式で保持する。
- 実施した検証と未実施の検証を [TEST_PLAN.md](TEST_PLAN.md) に反映する。
