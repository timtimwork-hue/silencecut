# SilenceCut 手動導入版の外部ソフト

SilenceCut のソース、起動・セットアップ用スクリプトは [GNU GPL v3.0](LICENSE) で提供します。旧版の字幕見本を読み込んで保存する際に使用する [Zen Maru Gothic のライセンス文](App/ZenMaruGothic-OFL.txt) を収録しています。フォント本体は含みません。

配置用 ZIP には、以下の実行ファイル、ライブラリ、モデルを含めていません。[取得先一覧](Install.html) から利用者が各提供元で条件を確認し、必要なものを保存します。AI に取得を依頼する場合も、同じ提供元の URL を使います。手動の手順は [インストール手順.txt](インストール手順.txt)、AI 向けの実行手順は [インストール手順.md](インストール手順.md) にあります。各製品の名称と権利は各権利者に帰属します。

| 使用するもの | 用途と配布元 |
| --- | --- |
| Python 3.13.17 embeddable x64 | [Python.org](https://www.python.org/downloads/release/python-31317/) の専用実行環境 |
| PySide6 Essentials / Addons、Shiboken6 6.9.3 | [Qt for Python](https://doc.qt.io/qtforpython-6/) の画面表示とソース再生。[Essentials](https://pypi.org/project/PySide6-Essentials/6.9.3/)・[Addons](https://pypi.org/project/PySide6-Addons/6.9.3/)・[Shiboken6](https://pypi.org/project/shiboken6/6.9.3/) |
| PyAV 16.0.1 | [PyAV](https://pypi.org/project/av/16.0.1/) によるタイムラインのプレビュー |
| NumPy 2.3.5 / PyYAML 6.0.3 / OpenTimelineIO 0.18.1 | [音声・画像の演算](https://pypi.org/project/numpy/2.3.5/)・[素材情報の保存](https://pypi.org/project/PyYAML/6.0.3/)・[編集情報の受け渡し](https://pypi.org/project/opentimelineio/0.18.1/) |
| FFmpeg / ffprobe | 解析と動画出力。利用者が選択した外部コマンドを呼び出します。[公式案内](https://ffmpeg.org/download.html)・[Windows 用ビルド](https://github.com/GyanD/codexffmpeg/releases/tag/9.1)・[FFmpeg の利用条件](https://ffmpeg.org/legal.html) |
| 任意の自動字幕 | [faster-whisper](https://pypi.org/project/faster-whisper/1.2.1/)・[CTranslate2](https://pypi.org/project/ctranslate2/4.6.2/) など。[追加24件の URL と照合値](App/silencecut/asr-win-py313.json) |
| 任意の音声認識モデル | Systran の [small](https://huggingface.co/Systran/faster-whisper-small)・[large-v3](https://huggingface.co/Systran/faster-whisper-large-v3)。[使用するリビジョンと照合値](App/silencecut/asr_models.py) |

PyAV と Qt Multimedia の配布ファイルにも FFmpeg 関連ライブラリが含まれます。外部コマンドとは別に利用者が取得する構成です。これらの配布物の条件は提供元で確認してください。起動に必要な8件の版、取得先、サイズ、SHA-256 は [requirements.json](requirements.json) に記録しています。

FFmpeg の設定画面で確認できるのは技術的な動作です。コーデックに関する権利や各国での配布可否の判断は含みません。自分で追加した素材やフォントの取り扱いも、それぞれの条件を確認してください。
