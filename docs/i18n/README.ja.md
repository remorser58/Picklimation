# Picklimation · Pickle2api (日本語)

[English](../../README.md) · [한국어](README.ko.md) · **日本語** | [简体中文](README.zh-CN.md)

**Picklimation (Pickle2api)** は [Pickle (`pickle.com`, `com.pickle.client`)](https://www.pickle.com/) を Python 3.10+ 標準ライブラリのみでローカル OpenAI 互換 HTTP/1.1 API およびローカル・リモート MCP サーバーとして公開するゲートウェイです。

## 主な機能
- **macOS アプリ制御 (`--backend macos`)**: Accessibility (JXA stdin パイプ) により `Pickle.app` を安全に操作します。
- **Aside / Chrome CDP ブラウザ連携 (`--backend aside` / `--backend cdp`)**: ログイン済みの Aside プロファイルまたはローカル CDP セッション経由で `pickle.com` にアクセスします。
- **Android / DroidPod (`--backend droid`)**: ローカル `adb` またはリモート `DroidPod` MCP に対応します。
- **決済・予約の自動承認禁止 (`action_approval_required`)**: 決済・予約・解約・通話の確認ダイアログは自動操作せず、必ず人による確認を求めます。

```sh
python3 -B pickle2api.py
python3 -B -m unittest discover -s tests -v
```
