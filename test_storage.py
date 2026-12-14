"""Check opt-in, provider separation and removal across clean launches."""
import sys
import tempfile
from pathlib import Path
import chain_translator as ct

if sys.platform == "win32":
    with tempfile.TemporaryDirectory() as tmp:
        ct.CONFIG_DIR = Path(tmp)
        ct.CONFIG_PATH = Path(tmp) / "config.json"
        def launch():
            root = ct.tk.Tk()
            root.withdraw()
            return ct.App(root)
        app = launch()
        app.provider.set("DeepSeek")
        app.switch()
        app.key.insert(0, "dummy-credential")
        app.keep.set(True)
        app.close()
        assert all(b"dummy-credential" not in file.read_bytes() for file in Path(tmp).iterdir())
        app = launch()
        assert app.key.get() == "dummy-credential" and app.keep.get()
        app.provider.set("DeepL")
        app.switch()
        assert not app.key.get() and not app.keep.get()
        app.provider.set("DeepSeek")
        app.switch()
        app.keep.set(False)
        app.toggle_key()
        assert not (Path(tmp) / "deepseek.dpapi").exists()
        app.close()
        app = launch()
        assert not app.key.get()
        app.close()
        print("Remember, reopen, switch, forget and reopen passed")
