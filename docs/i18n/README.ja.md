# Picklimation · Pickle2api (핔동화) 日本語

[English](../../README.md) · [한국어](README.ko.md) · **日本語** | [简体中文](README.zh-CN.md)

**Picklimation (Pickle2api)** は [Pickle (`pickle.com`, `com.pickle.client`)](https://www.pickle.com/) を Python 3.10+ 標準ライブラリのみでローカル OpenAI 互換 HTTP/1.1 API およびローカル・リモート MCP サーバーとして公開するゲートウェイです。 [pickle2cli.py](../skills/pickle-cli/SKILL.md) で、端末から質問やファイルを送信できます。 Windows では PowerShell で `python3` の代わりに `python` を使います。[Windows の設定手順](../../README.md#windows-quick-start)を参照してください。Pickle.app、iPhone ミラーリング、ワークスペースのコマンド実行は macOS 専用です。

## 主な機能
- **macOS アプリ制御 (`--backend macos`)**: Accessibility (JXA stdin パイプ) により `Pickle.app` を安全に操作します。
- ブラウザー接続は実験機能です。公開サイトに入力欄はありません。チャット用の `--url` が必要です。ローカル ADB では対象端末で ADB Keyboard を選択してください。
- **Android / DroidPod (`--backend droid`)**: ローカル `adb` またはリモート `DroidPod` MCP に対応します。
- **決済・予約の自動承認禁止 (`action_approval_required`)**: 決済・予約・解約・通話の確認ダイアログは自動操作せず、必ず人による確認を求めます。

```sh
python3 -B pickle2api.py
python3 -B -m unittest discover -s tests -v
```
