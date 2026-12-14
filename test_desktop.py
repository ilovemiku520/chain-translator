"""Exercise the desktop window against a loopback test server."""
import tempfile
import time
from pathlib import Path
from test_mock import Handler, ThreadingHTTPServer, threading, ct

with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
    ct.CONFIG_DIR = Path(tmp)
    ct.CONFIG_PATH = Path(tmp) / "config.json"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = ct.tk.Tk()
    app = ct.App(root)
    root.update()
    app.key.insert(0, "test-secret")
    app.provider.set("Custom")
    app.switch()
    assert app.key.get() == ""
    app.url.delete(0, "end")
    app.url.insert(0, f"http://127.0.0.1:{server.server_port}/chat/completions")
    app.src.insert("1.0", "hello world")
    app.src.tag_add("sel", "1.0", "1.5")
    app.go.invoke()
    deadline = time.monotonic() + 5
    while app.busy and time.monotonic() < deadline:
        root.update()
        time.sleep(.02)
    assert app.dst.get("1.0", "end-1c") == "EN: HELLO"
    app.swap()
    assert app.src.get("1.0", "end-1c") == "hello world"
    assert app.source.get() == "English" and app.target.get() == "Chinese"
    app.src.tag_remove("sel", "1.0", "end")
    def run_full():
        app.go.invoke()
        deadline = time.monotonic() + 5
        while app.busy and time.monotonic() < deadline:
            root.update()
            time.sleep(.02)
        assert app.dst.get("1.0", "end-1c") == "EN: HELLO WORLD"
    run_full()
    app.src.insert("end", "!")
    app.swap()
    assert app.src.get("1.0", "end-1c") == "hello world!"
    app.src.delete("end-2c", "end-1c")
    run_full()
    app.swap()
    assert app.src.get("1.0", "end-1c") == "EN: HELLO WORLD"
    assert b"source_lang=EN" in ct.build_deepl_request("k", ["a"], "ZH", "EN").data
    assert app.meter.cget("text") == "26 tokens"
    assert sum(r[2] for r in ct.metrics.history(ct.CONFIG_DIR, "custom")[1]) == 78
    assert ct.metrics.usage({"translations":[{"billed_characters":12}]}, "deepl")[2] == 12
    assert ct.metrics.usage({}, "custom")[2] is None
    app.clear()
    assert not app.src.get("1.0", "end-1c")
    app.close()
    assert "test-secret" not in ct.CONFIG_PATH.read_text()
    server.shutdown()
print("Desktop test passed")
