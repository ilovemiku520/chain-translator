from __future__ import annotations

import json
import metrics
import sqlite3
import os
import queue
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox, ttk

APP_NAME = "ChainTranslatorPreview"
CONFIG_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / APP_NAME
CONFIG_PATH = CONFIG_DIR / "config.json"

PROVIDERS = {
    "DeepL": "deepl",
    "OpenAI": "openai",
    "DeepSeek": "deepseek",
    "Custom": "custom",
}

DEFAULTS = {
    "deepl": {
        "endpoint": "https://api-free.deepl.com/v2/translate",
        "models": ["Automatic"],
    },
    "openai": {
        "endpoint": "https://api.openai.com/v1/chat/completions",
        "models": ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4o"],
    },
    "deepseek": {
        "endpoint": "https://api.deepseek.com/chat/completions",
        "models": ["deepseek-chat", "deepseek-reasoner"],
    },
    "custom": {
        "endpoint": "http://127.0.0.1:11434/v1/chat/completions",
        "models": ["deepseek-chat"],
    },
}

TARGETS = {"English": "EN", "Chinese": "ZH", "Japanese": "JA"}
LLM_TARGET_NAME = {"EN": "English", "ZH": "Simplified Chinese", "JA": "Japanese"}

LLM_SYSTEM = (
    "You are a precise technical translator. Translate the user's text into {target}. "
    "Rules: keep Markdown structure; keep fenced code blocks, inline code, LaTeX, URLs, "
    "numbers and technical identifiers exactly as written; keep paragraph breaks; "
    "do not add, omit, explain or summarize anything. "
    "Output only the translation, with no preface and no commentary."
)


class ProviderError(RuntimeError):
    """可读的调用失败信息。"""


# ---------------------------------------------------------------------------
# 文本切分与代码块保护
# ---------------------------------------------------------------------------

FENCE_RE = re.compile(r"```[^\n]*\n.*?```", re.S)
PH_RE = re.compile(r"\[\[\s*CODE[ _-]?\s*(\d+)\s*\]\]")


def split_blocks(text: str):
    """把文本切成 [(is_code, chunk)]，顺序与原文一致，拼接可还原。"""
    parts = []
    pos = 0
    for m in FENCE_RE.finditer(text):
        if m.start() > pos:
            parts.append((False, text[pos:m.start()]))
        parts.append((True, m.group(0)))
        pos = m.end()
    rest = text[pos:]
    if rest:
        if rest.count("```") % 2 == 1:          # 未闭合的围栏：后半段保守视为代码
            cut = rest.rfind("```")
            if cut > 0:
                parts.append((False, rest[:cut]))
            parts.append((True, rest[cut:]))
        else:
            parts.append((False, rest))
    return [(flag, chunk) for flag, chunk in parts if chunk]


def protect_blocks(text: str):
    """把代码块换成 [[CODE_n]] 占位符，返回 (新文本, 代码块列表)。"""
    codes, out = [], []
    for is_code, chunk in split_blocks(text):
        if is_code:
            # 块之间补一个换行，避免占位符与正文粘在一起
            codes.append(chunk)
            out.append("\n[[CODE_%d]]\n" % len(codes))
        else:
            out.append(chunk)
    return "".join(out), codes


def restore_blocks(text: str, codes):
    """把占位符换回代码块；返回 (文本, 丢失的块序号)。"""
    if not codes:
        return text, []

    def repl(m):
        i = int(m.group(1))
        return codes[i - 1] if 1 <= i <= len(codes) else m.group(0)

    out = PH_RE.sub(repl, text)
    missing = [i for i in range(1, len(codes) + 1)
               if not re.search(r"\[\[\s*CODE[ _-]?\s*%d\s*\]\]" % i, text)]
    return out, missing


def chunk_text(text: str, limit: int = 12000):
    """按空行贪心打包，避免单次请求过大；超长单块硬切。"""
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for block in re.split(r"(\n\s*\n)", text):
        if len(cur) + len(block) > limit and cur:
            chunks.append(cur)
            cur = ""
        cur += block
        while len(cur) > limit:
            chunks.append(cur[:limit])
            cur = cur[limit:]
    if cur:
        chunks.append(cur)
    return chunks


def restore_padding(src: str, translated: str) -> str:
    """DeepL 会吃掉首尾空白；这里按原文补回来，保证块拼接不错位。"""
    if not translated:
        return src
    lead = src[: len(src) - len(src.lstrip())]
    trail = src[len(src.rstrip()):]
    return lead + translated.strip() + trail


# ---------------------------------------------------------------------------
# HTTP 与各服务适配
# ---------------------------------------------------------------------------

def make_opener(proxy: str | None = None):
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        return urllib.request.build_opener(handler)
    return urllib.request.build_opener()


def http_error_message(exc: urllib.error.HTTPError) -> str:
    try:
        body = exc.read().decode("utf-8", "replace")
    except Exception:
        body = ""
    try:
        data = json.loads(body)
        if isinstance(data, dict):
            if isinstance(data.get("error"), dict):
                msg = data["error"].get("message")
                if msg:
                    return "HTTP %s：%s" % (exc.code, msg)
            if data.get("message"):
                return "HTTP %s：%s" % (exc.code, data["message"])
    except Exception:
        pass
    return "HTTP %s：%s" % (exc.code, (body[:300] or exc.reason))


def post_json(req, proxy, timeout):
    opener = make_opener(proxy)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ProviderError(http_error_message(exc)) from exc
    except urllib.error.URLError as exc:
        raise ProviderError(
            "Connection failed. Check your network or proxy. %s" % (exc.reason,)
        ) from exc
    except TimeoutError as exc:
        raise ProviderError("Request timed out. Try a shorter selection.") from exc
    except json.JSONDecodeError as exc:
        raise ProviderError("Expected JSON. %s" % exc) from exc


def deepl_endpoint(key: str) -> str:
    """免费档的 key 以 :fx 结尾，走 api-free 域名。"""
    return ("https://api-free.deepl.com/v2/translate"
            if key.strip().endswith(":fx")
            else "https://api.deepl.com/v2/translate")


def build_deepl_request(key: str, texts, target: str, source=None):
    form = urllib.parse.urlencode(
        {**({"source_lang": source} if source else {}), "text": list(texts), "target_lang": target, "preserve_formatting": "1", "show_billed_characters": "true"},
        doseq=True,
    ).encode("utf-8")
    return urllib.request.Request(
        deepl_endpoint(key),
        data=form,
        method="POST",
        headers={
            "Authorization": "DeepL-Auth-Key " + key.strip(),
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )


def build_llm_payload(model: str, system: str, user: str):
    return {
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }


def build_json_request(endpoint: str, payload, key: str):
    return urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            **({"Authorization": "Bearer " + key.strip()} if key.strip() else {}),
        },
    )


def extract_content(data):
    try:
        msg = data["choices"][0]["message"]
        content = msg.get("content")
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        if not content or not str(content).strip():
            raise KeyError("empty content")
        return str(content)
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ProviderError("Unexpected response. " + json.dumps(data, ensure_ascii=False)[:300])


def translate_deepl(key, text, target, protect_code=True, proxy=None, source=None, report=None):
    blocks = split_blocks(text) if protect_code else [(False, text)]
    out = [chunk for _, chunk in blocks]
    jobs = [i for i, (is_code, chunk) in enumerate(blocks)
            if not is_code and chunk.strip()]
    for start in range(0, len(jobs), 20):
        idx = jobs[start:start + 20]
        req = build_deepl_request(key, [blocks[i][1] for i in idx], target, source)
        data = post_json(req, proxy, timeout=60)
        if report:
            report(data)
        translations = data.get("translations") or []
        if len(translations) != len(idx):
            raise ProviderError("DeepL response count mismatch（%d / %d）"
                                % (len(translations), len(idx)))
        for i, item in zip(idx, translations):
            out[i] = restore_padding(blocks[i][1], item.get("text", ""))
    return "".join(out)


def translate_llm(endpoint, key, model, text, target, protect_code=True, proxy=None, source=None, report=None):
    codes = []
    if protect_code:
        text, codes = protect_blocks(text)

    pieces = chunk_text(text, 12000)
    outputs = []
    for piece in pieces:
        system = LLM_SYSTEM.format(target=LLM_TARGET_NAME.get(target, "English"))
        if source:
            system += ' Source language is ' + LLM_TARGET_NAME[source] + '.'
        payload = build_llm_payload(model, system, piece)
        req = build_json_request(endpoint, payload, key)
        data = post_json(req, proxy, timeout=180)
        if report:
            report(data)
        outputs.append(extract_content(data).strip())

    result = "\n\n".join(o for o in outputs if o) if len(outputs) > 1 else outputs[0]
    missing = []
    if codes:
        result, missing = restore_blocks(result, codes)
        for i in missing:
            result += "\n\n" + codes[i - 1]
    return result


def translate_text(kind, key, endpoint, model, text, target,
                   protect_code=True, proxy=None, source=None, report=None):
    if not text.strip():
        return ""
    if kind == "deepl":
        return translate_deepl(key, text, target, protect_code, proxy, source, report)
    return translate_llm(endpoint, key, model, text, target, protect_code, proxy, source, report)


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except OSError as exc:
        messagebox.showerror("Could not save preferences", str(exc))


# ---------------------------------------------------------------------------
# 界面
# ---------------------------------------------------------------------------

def _enable_dpi_awareness():
    """让 Tk 使用物理像素，避免 150% 缩放下文字被位图拉伸发虚。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class App:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.busy = False
        self.last = {}
        self.session = {}
        self.keep = tk.BooleanVar(value=False)
        cfg = load_config()
        root.title("Chain Translator  ·  Preview 3")
        root.geometry("%dx%d" % (min(1150, root.winfo_screenwidth()-50),
                                 min(750, root.winfo_screenheight()-95)))
        root.minsize(860, 480)
        style = ttk.Style(root)
        style.theme_use("clam")
        bg, ink, teal = "#f2f5f7", "#192e40", "#006e64"
        font = tkfont.nametofont("TkDefaultFont")
        font.configure(size=10)
        family = font.actual("family")
        style.configure(".", background=bg, foreground=ink, font=font)
        style.configure("TButton", padding=(12, 7), background="white", borderwidth=1)
        style.configure("Primary.TButton", background=teal, foreground="white",
                        font=(family, 10, "bold"))
        style.map("Primary.TButton", background=[("disabled", "#738b91"), ("active", "#00544c")])
        style.configure("TCombobox", padding=5)
        style.configure("TEntry", padding=5)
        style.configure("Sash", sashthickness=12)
        body = ttk.Frame(root, padding=18)
        body.pack(fill="both", expand=True)
        head = ttk.Frame(body)
        head.pack(fill="x")
        ttk.Label(head, text="Chain Translator", font=(family, 17, "bold")).pack(side="left")
        self.settings = ttk.Button(head, text="Connection", command=self.toggle)
        self.settings.pack(side="right")
        self.protect = tk.BooleanVar(value=cfg.get("protect_code", True))
        ttk.Checkbutton(head, text="Keep code blocks", variable=self.protect).pack(side="right", padx=14)
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=12)
        def combo(parent, values, name, width):
            ttk.Label(parent, text=name).pack(side="left", padx=(0, 6))
            box = ttk.Combobox(parent, values=list(values), width=width, state="readonly")
            box.pack(side="left", padx=(0, 14))
            box.set(cfg.get(name) if cfg.get(name) in values else next(iter(values)))
            return box
        self.provider = combo(bar, PROVIDERS, "Provider", 11)
        self.source = combo(bar, ["Chinese", "English", "Japanese"], "From", 9)
        self.swap_button = ttk.Button(bar, text="⇄  Swap", width=7, command=self.swap)
        self.swap_button.pack(side="left", padx=(0, 12))
        self.target = combo(bar, TARGETS, "To", 9)
        self.previous = (self.source.get(), self.target.get())
        self.last_pair = None
        for field in (self.source, self.target):
            field.bind("<<ComboboxSelected>>", self.language_changed)
        self.provider.bind("<<ComboboxSelected>>", self.switch)
        self.panel = ttk.Frame(body, padding=(0, 0, 0, 12))
        self.panel.columnconfigure(1, weight=1)
        self.panel.columnconfigure(3, weight=1)
        self.key = ttk.Entry(self.panel, show="•")
        self.model = ttk.Combobox(self.panel)
        self.endpoint_var = tk.StringVar()
        self.url = ttk.Entry(self.panel, textvariable=self.endpoint_var)
        self.endpoint_var.trace_add("write", self.endpoint_changed)
        self.proxy = ttk.Entry(self.panel)
        for i, (title, field) in enumerate([("API key", self.key), ("Model", self.model),
                                             ("Endpoint", self.url), ("Proxy", self.proxy)]):
            r, c = divmod(i, 2)
            ttk.Label(self.panel, text=title).grid(row=r, column=c*2, sticky="w", padx=(0 if not c else 12, 8))
            field.grid(row=r, column=c*2+1, sticky="ew", pady=3)
        options = ttk.Frame(self.panel)
        options.grid(row=2, column=0, columnspan=4, sticky="ew", pady=4)
        if sys.platform == "win32":
            ttk.Checkbutton(options, text="Remember key on this PC", variable=self.keep,
                            command=self.toggle_key).pack(side="left", padx=(0, 18))
        ttk.Label(options, text="Blank proxy uses system settings.", foreground="#506778").pack(side="left")
        self.profiles = cfg.get("profiles", {})
        self.active = None
        self.switch()
        self.panel.pack(fill="x")
        foot = ttk.Frame(body)
        foot.pack(side="bottom", fill="x", pady=(12, 0))
        self.go = ttk.Button(foot, text="Translate    " + ("⌘ ↵" if sys.platform == "darwin" else "Ctrl + Enter"),
                             command=self.translate, style="Primary.TButton")
        self.go.pack(side="right")
        self.meter = ttk.Button(foot, text="Usage", command=self.show_usage, width=-5)
        self.meter.pack(side="right")
        self.counter = ttk.Label(foot)
        self.counter.pack(side="right", padx=12)
        self.status = ttk.Label(foot, text="Ready", foreground=teal)
        self.status.pack(side="left")
        self.panes = ttk.Panedwindow(body, orient="horizontal")
        self.panes.pack(fill="both", expand=True)
        def pane(title, buttons):
            frame = ttk.Frame(self.panes)
            self.panes.add(frame, weight=1)
            row = ttk.Frame(frame)
            row.pack(fill="x", pady=(0, 8))
            ttk.Label(row, text=title, font=(family, 12, "bold")).pack(side="left")
            for label, action in buttons:
                ttk.Button(row, text=label, command=action).pack(side="right", padx=2)
            box = tk.Text(frame, wrap="word", relief="flat", padx=16, pady=12,
                          background="white", foreground=ink, insertbackground=teal,
                          highlightthickness=1, highlightbackground="#cedbe1", highlightcolor=teal,
                          spacing2=4, spacing3=5, font=(family, 12), undo=True, exportselection=False)
            scroll = ttk.Scrollbar(frame, command=box.yview)
            scroll.pack(side="right", fill="y")
            box.configure(yscrollcommand=scroll.set)
            box.pack(fill="both", expand=True)
            return box
        self.src = pane("Source", [("Paste", self.paste), ("Clear", self.clear)])
        self.dst = pane("Translation", [("Copy translation", self.copy_out)])
        self.dst.configure(state="disabled")
        self.src.bind("<<Modified>>", self.count)
        self.count()
        mod = "Command" if sys.platform == "darwin" else "Control"
        self.src.bind(f"<{mod}-Return>", lambda e: (self.translate(), "break")[1])
        root.bind(f"<{mod}-Shift-C>", lambda e: self.copy_out())
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, lambda: self.panes.sashpos(0, self.panes.winfo_width() // 2))
        root.after(100, self.poll)
        self.src.focus_set()

    def toggle(self):
        if self.panel.winfo_manager():
            self.panel.pack_forget()
        else:
            self.panel.pack(before=self.panes, fill="x")

    def show_usage(self):
        kind = self.active
        try:
            today, lifetime = metrics.history(CONFIG_DIR, kind)
        except (OSError, sqlite3.Error) as exc:
            messagebox.showerror("Usage unavailable", str(exc))
            return
        groups = [("Last translation", self.last.get(kind)), ("This session", self.session.get(kind)),
                  ("Today", today), ("All time", lifetime)]
        body = "\n\n".join(f"{name}\n{metrics.summary(rows, kind)}" for name, rows in groups)
        messagebox.showinfo(self.provider.get() + " usage", body +
                            "\n\nLocal counts from provider responses only.\n— unavailable     + partial count")

    def update_meter(self):
        rows = self.last.get(self.active)
        label = metrics.summary(rows, self.active).split("   ·")[0] if rows else "Usage"
        self.meter.configure(text=label.replace("billed characters", "billed chars"))

    def endpoint_changed(self, *_):
        if getattr(self, "active", None) == "custom" and not getattr(self, "loading", False):
            if self.keep.get() and self.key.get():
                self.key.delete(0, "end")
                self.keep.set(False)
                self.status.configure(text="Endpoint changed. Re-enter the key.")

    def toggle_key(self):
        if not self.keep.get() or self.key.get().strip():
            self.persist_key()

    def persist_key(self):
        if sys.platform != "win32":
            return
        key = self.key.get().strip() if self.keep.get() else ""
        try:
            metrics.save_key(CONFIG_DIR, self.active, key, self.url.get().strip())
        except OSError as exc:
            messagebox.showerror("Could not update saved key", str(exc))
            return False
        return True

    def remember(self):
        if self.active:
            if self.keep.get() and self.persist_key() is False:
                return False
            self.profiles[self.active] = dict(keep=self.keep.get(), model=self.model.get(), url=self.url.get(), key=self.key.get())

    def switch(self, event=None):
        if self.remember() is False:
            self.provider.set(next(k for k,v in PROVIDERS.items() if v == self.active))
            return
        kind = self.active = PROVIDERS[self.provider.get()]
        profile = self.profiles.get(kind, {})
        if sys.platform == "win32" and "key" not in profile:
            try:
                saved = metrics.read_key(CONFIG_DIR, kind)
                if saved:
                    profile.update(key=saved[0], url=saved[1], keep=True)
            except (OSError, ValueError) as exc:
                messagebox.showerror("Could not restore saved key", str(exc))
        self.keep.set(profile.get("keep", False))
        if hasattr(self, "meter"):
            self.update_meter()
        defaults = DEFAULTS[kind]
        self.key.delete(0, "end")
        self.key.insert(0, profile.get("key", ""))
        self.model.configure(values=defaults["models"], state="normal")
        self.model.set(profile.get("model") or defaults["models"][0])
        self.loading = True
        self.url.configure(state="normal")
        self.url.delete(0, "end")
        self.url.insert(0, "Automatic" if kind == "deepl" else
                        (profile.get("url") if kind == "custom" else None) or defaults["endpoint"])
        self.loading = False
        if kind != "custom":
            self.url.configure(state="readonly")
        if kind == "deepl":
            self.model.configure(state="disabled")
        if event and not self.panel.winfo_manager():
            self.toggle()

    def close(self):
        if self.remember() is False:
            return
        save_config(dict(Provider=self.provider.get(), From=self.source.get(), To=self.target.get(),
                         protect_code=self.protect.get(),
                         profiles={k: {"model": v["model"]} for k, v in self.profiles.items()}))
        self.root.destroy()

    def count(self, event=None):
        self.src.edit_modified(False)
        self.counter.configure(text=f'{len(self.src.get("1.0", "end-1c")):,} characters')

    def paste(self):
        if not self.busy:
            self.src.event_generate("<<Paste>>")
            self.src.focus_set()

    def output(self, value):
        self.dst.configure(state="normal")
        self.dst.delete("1.0", "end")
        self.dst.insert("1.0", value)
        self.dst.configure(state="disabled")

    def clear(self):
        if not self.busy:
            self.src.delete("1.0", "end")
            self.output("")
            self.status.configure(text="Ready")

    def copy_out(self):
        value = self.dst.get("1.0", "end-1c")
        if value:
            self.root.clipboard_clear()
            self.root.clipboard_append(value)
            self.status.configure(text="Translation copied")

    def language_changed(self, event):
        if self.source.get() == self.target.get():
            other = self.target if event.widget == self.source else self.source
            other.set(self.previous[0 if event.widget == self.source else 1])
        self.previous = (self.source.get(), self.target.get())
        self.last_pair = None
        self.output("")

    def swap(self):
        if self.busy:
            return
        pair = (self.source.get(), self.target.get())
        result = self.dst.get("1.0", "end-1c")
        current = self.src.get("1.0", "end-1c")
        if result and self.last_pair == (pair, current):
            self.src.edit_separator()
            self.src.replace("1.0", "end-1c", result)
            self.src.edit_separator()
        self.source.set(pair[1])
        self.target.set(pair[0])
        self.previous = pair[::-1]
        self.output("")
        self.last_pair = None
        self.status.configure(text="Direction reversed")

    def translate(self):
        if self.busy:
            return
        selected = self.src.tag_ranges("sel")
        text = self.src.get(*selected) if selected else self.src.get("1.0", "end-1c")
        if not text.strip():
            self.status.configure(text="Paste text or select a passage first.")
            return
        key, url, model = (w.get().strip() for w in (self.key, self.url, self.model))
        if not self.panel.winfo_manager():
            if self.active == "custom" or not key or not model:
                self.toggle()
        if not key and self.active != "custom":
            self.status.configure(text="Enter your provider API key.")
            self.key.focus_set()
            return
        if not model or not url:
            self.status.configure(text="Enter the endpoint and model.")
            return
        if self.keep.get() and self.persist_key() is False:
            return
        args = (self.active, key, url, model, text, TARGETS[self.target.get()],
                self.protect.get(), self.proxy.get().strip() or None, TARGETS[self.source.get()])
        self.last_pair = ((self.source.get(), self.target.get()), text)
        self.busy = True
        self.output("")
        self.status.configure(text="Translating selection…" if selected else "Translating…")
        for widget in (self.go, self.provider, self.target, self.source, self.swap_button, self.src):
            widget.configure(state="disabled")
        threading.Thread(target=self.work, args=args, daemon=True).start()

    def work(self, *args):
        rows = []
        try:
            result = translate_text(*args, report=lambda data: rows.append(metrics.usage(data, args[0])))
            ok = True
        except Exception as exc:
            ok, result = False, str(exc)
        self.q.put((ok, result, rows))

    def poll(self):
        try:
            ok, result, rows = self.q.get_nowait()
        except queue.Empty:
            pass
        else:
            if rows:
                self.last[self.active] = rows
                self.session.setdefault(self.active, []).extend(rows)
                self.update_meter()
                try:
                    metrics.history(CONFIG_DIR, self.active, rows)
                except (OSError, sqlite3.Error) as exc:
                    messagebox.showwarning("Usage history could not be saved", str(exc))
            self.busy = False
            self.go.configure(state="normal")
            self.swap_button.configure(state="normal")
            self.src.configure(state="normal")
            for box in (self.provider, self.target, self.source):
                box.configure(state="readonly")
            if ok:
                self.output(result)
                self.status.configure(text="Translation complete")
            else:
                self.status.configure(text="Translation failed")
                messagebox.showerror("Translation failed", result)
        self.root.after(100, self.poll)


def selftest():
    sample = "第一段说明\n\n```python\nx = 1\n```\n\n第二段结论"
    blocks = split_blocks(sample)
    assert [b[0] for b in blocks] == [False, True, False], blocks
    assert "".join(b[1] for b in blocks) == sample

    unclosed = split_blocks("说明\n```\nx = 1")
    assert unclosed[-1][0] is True and "x = 1" in unclosed[-1][1]

    protected, codes = protect_blocks(sample)
    assert "[[CODE_1]]" in protected and len(codes) == 1
    restored, missing = restore_blocks(protected, codes)
    assert missing == [] and codes[0] in restored

    lost, missing2 = restore_blocks("译文把占位符弄丢了", codes)
    assert missing2 == [1], missing2

    assert deepl_endpoint("abc:fx").endswith("api-free.deepl.com/v2/translate")
    assert deepl_endpoint("abc").endswith("api.deepl.com/v2/translate")

    req = build_deepl_request("k:fx", ["甲", "乙"], "EN")
    assert req.full_url.endswith("/v2/translate")
    body = req.data.decode()
    assert body.count("text=") == 2 and "target_lang=EN" in body

    payload = build_llm_payload("m", "s", "u")
    assert payload["messages"][1]["content"] == "u"
    assert payload["temperature"] == 0

    long_text = "x" * 30000
    chunks = chunk_text(long_text)
    assert sum(len(c) for c in chunks) == 30000
    assert max(len(c) for c in chunks) <= 12000

    pad = restore_padding("\n\n  内容  \n", "translated")
    assert pad == "\n\n  translated  \n", repr(pad)

    print("selftest OK")


def smoke():
    _enable_dpi_awareness()
    root = tk.Tk()
    root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
    App(root)
    root.after(600, root.destroy)
    root.mainloop()
    print("smoke OK")


def main(argv):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    if "--selftest" in argv:
        selftest()
        return 0
    if "--smoke" in argv:
        smoke()
        return 0
    _enable_dpi_awareness()
    root = tk.Tk()
    root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
