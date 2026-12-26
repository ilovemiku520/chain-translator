# Chain Translator

自用的小型桌面翻译器，用于将codex英文推理链摘要外部翻译成中文。可将所选内容或整篇文档翻译为英语、中文或日语。未制作监控剪贴板跟codex界面功能，也没内置翻译模型，需要自己选择翻译源模型并添加其apikey，配置好后点击勾选下面的保存api至本地pc，以便于再次运行不重新配置apikey。下方有token用量统计，点击查看。

使用方式：把链接给ai，让它帮你下。

## Download

[Windows x64 portable ZIP](https://github.com/ilovemiku520/chain-translator/releases/download/v0.1.0/ChainTranslator-v0.1.0-Windows-x64.zip) · [Release notes and checksum](https://github.com/ilovemiku520/chain-translator/releases/tag/v0.1.0)

The Windows build is unsigned and includes the Python runtime. Windows users can run it without installing Python. For macOS and Linux, see [Run from source](#run-from-source). No API credentials are included.

## Getting started

On Windows, extract the entire portable ZIP and launch ChainTranslator.exe. Keep the _internal folder beside the executable. The app loads its runtime from this folder without extracting it on each launch.

Choose DeepL, OpenAI, DeepSeek or Custom. Enter your own API key and choose a model available to your account. Custom accepts an OpenAI-compatible chat completions URL and supports a blank key for local servers. Only use a trusted endpoint. For a local server, enter the name of a model installed there.

Choose From and To. Swap reverses the languages. After a full translation, it also moves the result into the source editor unless you edited the original. After a partial translation it keeps the full original. Press Translate to submit another request.

Paste text on the left. Press Ctrl+Enter (Command+Return on Mac) in the editor or choose Translate. Copy translation copies the entire result. Keep code blocks protects triple-backtick fenced blocks. Review the output because models can move placeholders. A selection that cuts through a fence can expose code to the provider.

Translation sends the chosen text to the configured service and may incur provider charges. A blank proxy uses system defaults. The preview saves provider, model names, language and code preferences in ChainTranslatorPreview/config.json under LOCALAPPDATA or the home directory. On Windows, select Remember key on this PC to save the current provider key and endpoint with Windows DPAPI under your user account. Clear the checkbox to remove that saved credential immediately. Keys otherwise stay in memory. Proxy and document contents are session-only.

Click Usage or the last count in the footer for the current provider’s last translation, session, day and lifetime figures. Local usage.sqlite records date, provider and counts for each returned request, including individual chunks. It excludes documents and keys. Missing counts are marked with a dash and partial totals with a plus. DeepL reports billed characters. Counts cover this app only. Closing during a request can leave that request uncounted.

## Run from source

Use Python 3.10 or newer with Tk. No third-party runtime packages are required. On Debian or Ubuntu install python3-tk if needed. Run python chain_translator.py on Windows or python3 chain_translator.py on macOS and Linux.

## Local verification

    python chain_translator.py --selftest
    python chain_translator.py --smoke
    python -X utf8 test_mock.py
    python test_desktop.py
    python test_storage.py

The window tests require a display. The mock tests use loopback only.

## Build

Use Python 3.13 in a clean virtual environment. Install PyInstaller with python -m pip install pyinstaller==6.22.3 and run the platform command in .github/workflows/preview.yml on the target OS. The manual workflow tests and uploads unsigned preview artifacts only. It does not publish releases. Test each artifact on its target before distribution.

## 许可

本项目原创内容采用 [MIT + NO CLAUDE（MITNC-1.0）](LICENSE)。
