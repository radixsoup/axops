# 構成

    SocketCAN → candump ─┬→ sources → diagnostics → inspect / monitor
    candump ログ ────────┘
                         └→ SQLite sessions → diagnostics → analyze / report
                                            ├→ timed JSONL replay
                                            └→ trigger windows → Incident Bundle
    iproute2 (read-only) → doctor and capture-start bus snapshot
    operator mark        → atomic inbox → samples → trigger windows

- sources.py が固定の外部受動コマンドとファイルを共通の Sample ストリームへ変換する。
- frames.py は candump のフレーム表記を構造化する。protocol.py は受動解釈を行い、機体に固有の識別や期待値は profile.py が管理する。
- diagnostics.py が観測、根拠、状態遷移を生成する。タイムアウトは候補コマンドの観測と、設定済み期限およびデータ品質から判定する。
- storage.py は元の行をバッチで保存する。容量不足時はコミット済み部分を保持する。workflows.py は書き込み完了後に時系列と診断を構築し、必要な区間を複製して配布できる形にする。
- Monitor は最新スナップショットの表示を別スレッドに渡す。端末が遅ければ途中の表示更新を省略し、イベント出力は取得経路で処理する。連続記録中の標準エラーへの進捗出力は間欠。
