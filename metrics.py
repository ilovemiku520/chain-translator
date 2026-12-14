"""Windows user-scoped key storage and provider-reported usage."""
import ctypes
import json
import os
import sqlite3
from contextlib import closing
from datetime import date


class Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]


def crypt(raw, decrypt=False):
    buf = ctypes.create_string_buffer(raw)
    src = Blob(len(raw), ctypes.addressof(buf))
    dst = Blob()
    api = ctypes.windll.crypt32
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(dst.data, dst.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dst.data))


def save_key(folder, kind, key, url):
    path = folder / (kind + ".dpapi")
    if not key:
        path.unlink(missing_ok=True)
        return
    folder.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_bytes(crypt(json.dumps([key, url]).encode()))
    tmp.replace(path)


def read_key(folder, kind):
    path = folder / (kind + ".dpapi")
    return json.loads(crypt(path.read_bytes(), True)) if path.exists() else None


def amount(value):
    return value if type(value) is int and value >= 0 else None


def usage(data, kind):
    if kind == "deepl":
        values = [amount(t.get("billed_characters")) for t in data.get("translations", [])]
        return (None, None, sum(values) if values and None not in values else None)
    info = data.get("usage") or {}
    if not isinstance(info, dict):
        info = {}
    inp = amount(info.get("prompt_tokens", info.get("input_tokens")))
    out = amount(info.get("completion_tokens", info.get("output_tokens")))
    total = amount(info.get("total_tokens"))
    if total is None and inp is not None and out is not None:
        total = inp + out
    return inp, out, total


def summary(rows, kind):
    if not rows:
        return "No requests"
    def count(i):
        vals = [r[i] for r in rows if r[i] is not None]
        if not vals:
            return "—"
        return f"{sum(vals):,}" + ("+" if len(vals) < len(rows) else "")
    if kind == "deepl":
        return count(2) + " billed characters"
    return f"{count(2)} tokens   ·   {count(0)} in / {count(1)} out"


def history(folder, kind, rows=()):
    folder.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()
    with closing(sqlite3.connect(folder / "usage.sqlite")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS usage(day, provider, input, output, total)")
        db.executemany("INSERT INTO usage VALUES(?,?,?,?,?)",
                       [(today, kind, *row) for row in rows])
        if not rows:
            records = db.execute("SELECT day,input,output,total FROM usage WHERE provider=?", (kind,)).fetchall()
            return ([r[1:] for r in records if r[0] == today], [r[1:] for r in records])
