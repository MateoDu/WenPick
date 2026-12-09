"""拾文（WenPick）— 公众号文章提取器 v1.2

一页十篇，拾文成集。

功能：
  1. 从微信 PC 版本地文件自动提取接口凭证（uin / key / pass_ticket）
  2. 解析公众号文章链接，获取 __biz
  3. 分页抓取公众号全部历史文章列表
  4. 文章列表工作台：搜索 / 排序 / 勾选
  5. 勾选下载文章正文（HTML / Markdown / TXT）
  6. 本地 SQLite 存储，支持增量抓取与断点续传
  7. 导出 Excel / CSV / JSON（按发布时间倒序 / 正序）

用法：
  GUI:  python gzh_extractor.py
  CLI:  python gzh_extractor.py --cli --url <文章链接> --out <输出文件> [--delay 2] [--max-pages 500]
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import random
import re
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from urllib.parse import parse_qs, urlparse

import requests

import downloader
import exporters
import store as store_mod
import wxapi
import wxkey

# 兼容源码运行与 PyInstaller 打包后的运行目录
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")
DB_PATH = os.path.join(DATA_DIR, "articles.db")

APP_NAME = "拾文"
APP_VERSION = "1.3.0"


# ---------------------------------------------------------------- settings
def load_settings() -> dict:
    defaults = {
        "out_dir": os.path.join(BASE_DIR, "exports"),
        "download_dir": os.path.join(BASE_DIR, "downloads"),
        "delay": 2.0,
        "max_pages": 500,
        "incremental": True,
    }
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            defaults.update(json.load(f))
    except Exception:  # noqa: BLE001
        pass
    return defaults


def save_settings(cfg: dict) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)


def log_line(msg: str) -> str:
    return f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"


def mask(s: str, n: int = 8) -> str:
    return (s[:n] + "…") if len(s) > n else s


# ---------------------------------------------------------------- core ops
def resolve_biz(link: str) -> str:
    """从文章链接解析 __biz。"""
    link = link.strip()
    if not link:
        raise ValueError("请输入公众号文章链接")
    q = parse_qs(urlparse(link).query)
    biz = (q.get("__biz") or [""])[0]
    if not biz:
        biz = wxapi.extract_biz_from_url(requests.Session(), link)
    if not re.fullmatch(r"[A-Za-z0-9+/=]{8,}", biz or ""):
        raise ValueError(f"解析到的 __biz 不合法：{biz!r}")
    return biz


def acquire_client(biz: str, since_hours: float = 48, log=print,
                   attempts: int = 12) -> wxapi.WxClient:
    """扫描微信本地文件获取凭证，并验证可用性。"""
    creds = wxkey.harvest_credentials(target_biz=biz, since_hours=since_hours)
    if not creds:
        raise RuntimeError(
            "没有在微信本地文件中找到凭证。\n"
            "请先在微信里打开该公众号的任意一篇文章（点开阅读几秒即可），再重试。"
        )
    attempts = max(1, min(attempts, len(creds)))
    log(f"发现 {len(creds)} 组候选凭证，开始验证…")
    last_err = ""
    for i, c in enumerate(creds[:attempts], 1):
        client = wxapi.WxClient(c.uin, c.key, c.pass_ticket, biz)
        if client.verify():
            src = os.path.basename(c.source)
            log(f"密钥验证成功（候选 {i}/{attempts}，来源 {src}，"
                f"密钥 {mask(c.key)}，获取于 "
                f"{datetime.fromtimestamp(c.clicktime).strftime('%H:%M:%S') if c.clicktime else '未知'}）")
            return client
        last_err = "验证失败（no session / 已过期）"
        time.sleep(0.6)
    raise RuntimeError(
        f"候选密钥均不可用（{last_err}）。\n"
        "请在微信里重新打开该公众号的一篇文章后，再点『获取密钥』。"
    )


def run_fetch(client: wxapi.WxClient, st: store_mod.Store, biz: str,
              delay: float, max_pages: int, incremental: bool,
              log=print, progress=None, should_stop=None) -> int:
    """分页抓取全部文章列表。返回页数。

    注意：部分公众号的 can_msg_continue 字段恒为 0（即使后面仍有文章），
    因此不能用它判断结束。改为：本页无文章 / 本页无任何新内容（本轮内重复）
    / next_offset 不前进，三者任一成立才停止。
    """
    known = st.known_mids(biz)
    seen_run: set[tuple[str, str]] = set()
    start_total = st.count(biz)
    # 只有"曾经完整抓到过末尾"的公众号，才允许首页全旧时提前结束；
    # 否则可能只抓过前几页，后面的页会被误判为没有新内容。
    can_early_stop = incremental and st.is_complete(biz)
    offset, page, new_total, finished = 0, 0, 0, False
    while page < max_pages:
        if should_stop and should_stop():
            log("已停止抓取")
            break
        rows, _can_continue, next_offset = wxapi.fetch_page(client, offset)
        if not rows:
            log("没有更多文章，已到达历史末尾")
            finished = True
            break
        fresh = [r for r in rows if (r.get("mid"), r.get("idx")) not in known]
        new_in_run = [r for r in rows if (r.get("mid"), r.get("idx")) not in seen_run]
        st.upsert_articles(biz, rows)
        for r in rows:
            known.add((r.get("mid"), r.get("idx")))
            seen_run.add((r.get("mid"), r.get("idx")))
        new_total += len(fresh)
        page += 1
        log(f"第 {page} 页：{len(rows)} 篇（新增 {len(fresh)}）")
        if progress:
            progress(page, st.count(biz))
        if not new_in_run:
            log("本页没有新内容，判定已到末尾")
            finished = True
            break
        if can_early_stop and not fresh:
            log("增量模式：首页无新文章，提前结束")
            finished = True
            break
        if next_offset <= offset:
            log("分页位置未前进，结束")
            finished = True
            break
        offset = next_offset
        time.sleep(delay + random.random() * 0.8)
    if finished:
        st.set_complete(biz, True)
    total = st.count(biz)
    log(f"抓取完成：共 {page} 页，本次新增 {new_total} 篇，库内共 {total} 篇（开工前 {start_total} 篇）")
    return page


# ---------------------------------------------------------------- CLI
def cli_main(args) -> int:
    log = print

    if args.scan_only:
        creds = wxkey.harvest_credentials(target_biz=args.biz, since_hours=args.since_hours)
        if not creds:
            log("未发现任何凭证候选。请先在微信中打开一篇公众号文章。")
            return 1
        for i, c in enumerate(creds, 1):
            ok = ""
            if args.biz:
                ok = "可用" if wxapi.WxClient(c.uin, c.key, c.pass_ticket, args.biz).verify() else "不可用"
            when = datetime.fromtimestamp(c.clicktime).strftime("%m-%d %H:%M:%S") if c.clicktime else \
                datetime.fromtimestamp(c.file_mtime).strftime("%m-%d %H:%M:%S")
            log(f"{i:2d}. {when}  biz={c.biz or '-':24s} key={mask(c.key, 16)} "
                f"来源={os.path.basename(c.source)} {' ' + ok if ok else ''}")
        return 0

    st = store_mod.Store(DB_PATH)
    biz = args.biz
    if not biz and args.url:
        biz = resolve_biz(args.url)
        log(f"公众号 __biz = {biz}")
    if not biz:
        log("请用 --url 或 --biz 指定公众号")
        return 2

    if args.import_json:
        with open(args.import_json, "r", encoding="utf-8") as f:
            rows = json.load(f)
        converted = [{
            "mid": _mid_from_url(r.get("链接", "")),
            "idx": r.get("多图文序号", "1"),
            "title": r.get("标题", ""),
            "url": r.get("链接", ""),
            "author": r.get("作者", ""),
            "digest": r.get("摘要", ""),
            "ts": _ts_from_text(r.get("发布时间", "")),
        } for r in rows]
        st.upsert_articles(biz, converted)
        log(f"已导入 {len(converted)} 篇，库内共 {st.count(biz)} 篇")

    if args.fetch or not args.import_json:
        client = acquire_client(biz, since_hours=args.since_hours, log=log)
        name = client.nickname()
        if name:
            st.set_account(biz, name)
            log(f"公众号昵称：{name}")
        run_fetch(client, st, biz, delay=args.delay, max_pages=args.max_pages,
                  incremental=not args.no_incremental, log=log)

    if args.out:
        rows = st.export_rows(biz, "desc")
        out_dir = os.path.dirname(os.path.abspath(args.out))
        os.makedirs(out_dir, exist_ok=True)
        ext = os.path.splitext(args.out)[1].lower().lstrip(".")
        if ext == "csv":
            exporters.export_csv(rows, args.out)
        elif ext == "json":
            exporters.export_json(rows, args.out)
        else:
            exporters.export_xlsx(rows, args.out)
        log(f"已导出 {len(rows)} 篇 -> {args.out}")

    st.close()
    return 0


def _mid_from_url(url: str) -> str:
    try:
        q = parse_qs(urlparse(url).query)
        return (q.get("mid") or [""])[0] or url
    except Exception:  # noqa: BLE001
        return url


def _mid_idx_from_url(url: str) -> tuple[str, str]:
    try:
        q = parse_qs(urlparse(url).query)
        return (q.get("mid") or [""])[0], (q.get("idx") or [""])[0]
    except Exception:  # noqa: BLE001
        return "", ""


def _ts_from_text(text: str) -> int:
    try:
        return int(datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timestamp())
    except Exception:  # noqa: BLE001
        return 0


# ---------------------------------------------------------------- GUI
class App(tk.Tk):
    CHECKED = "☑"
    UNCHECKED = "☐"

    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} v{APP_VERSION} · 公众号文章提取器")
        self.geometry("1180x880")
        self.minsize(1000, 720)
        self._apply_icon()
        try:
            self.tk.call("tk", "scaling", 1.2)
        except tk.TclError:
            pass

        self.cfg = load_settings()
        self.st = store_mod.Store(DB_PATH)
        self.client: wxapi.WxClient | None = None
        self.biz: str = ""
        self.nickname: str = ""
        self.worker: threading.Thread | None = None
        self.stop_flag = threading.Event()
        self.q: queue.Queue = queue.Queue()

        self.rows: list[dict] = []          # 全部文章
        self.filtered: list[dict] = []      # 当前显示
        self.checked: set[str] = set()      # "mid|idx"
        self.sort_field = "time"
        self.sort_desc = True

        self._build_ui()
        self.after(120, self._poll_queue)

    # ---------- UI ----------
    def _apply_icon(self) -> None:
        """设置窗口/任务栏图标（源码运行与 PyInstaller 打包后都可用）。"""
        base = getattr(sys, "_MEIPASS", BASE_DIR)
        ico = os.path.join(base, "assets", "icon.ico")
        try:
            if os.path.exists(ico):
                self.iconbitmap(ico)
        except tk.TclError:
            pass

    def _build_ui(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass

        pad = {"padx": 10, "pady": 4}

        # 公众号 + 密钥（同一行，省空间）
        top = ttk.Frame(self)
        top.pack(fill="x", **pad)

        f1 = ttk.LabelFrame(top, text=" ① 公众号 ")
        f1.pack(side="left", fill="x", expand=True, padx=(0, 6))
        row = ttk.Frame(f1)
        row.pack(fill="x", padx=10, pady=6)
        ttk.Label(row, text="文章链接：").pack(side="left")
        self.url_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.url_var).pack(side="left", fill="x", expand=True, padx=6)
        self.btn_single = ttk.Button(row, text="仅下载此篇", command=self.on_download_single)
        self.btn_single.pack(side="left", padx=2)
        self.btn_fetch_account = ttk.Button(row, text="抓取该号文章", command=self.on_fetch_account)
        self.btn_fetch_account.pack(side="left", padx=2)
        self.biz_var = tk.StringVar(value="未解析（粘贴文章链接后选择下载方式）")
        ttk.Label(f1, textvariable=self.biz_var, foreground="#0a6").pack(anchor="w", padx=12, pady=(0, 4))

        f2 = ttk.LabelFrame(top, text=" ② 接口密钥 ")
        f2.pack(side="left", fill="x")
        row2 = ttk.Frame(f2)
        row2.pack(fill="x", padx=10, pady=6)
        ttk.Button(row2, text="获取密钥", command=self.on_get_key).pack(side="left")
        self.key_var = tk.StringVar(value="未获取")
        ttk.Label(row2, textvariable=self.key_var, foreground="#a60").pack(side="left", padx=10)

        # 抓取
        f3 = ttk.LabelFrame(self, text=" ③ 抓取列表 ")
        f3.pack(fill="x", **pad)
        row3 = ttk.Frame(f3)
        row3.pack(fill="x", padx=10, pady=6)
        ttk.Label(row3, text="间隔(秒)：").pack(side="left")
        self.delay_var = tk.StringVar(value=str(self.cfg.get("delay", 2.0)))
        ttk.Spinbox(row3, from_=0.5, to=10.0, increment=0.5, width=5,
                    textvariable=self.delay_var).pack(side="left", padx=3)
        ttk.Label(row3, text="最大页数：").pack(side="left", padx=(12, 0))
        self.pages_var = tk.StringVar(value=str(self.cfg.get("max_pages", 500)))
        ttk.Spinbox(row3, from_=1, to=2000, increment=10, width=6,
                    textvariable=self.pages_var).pack(side="left", padx=3)
        self.incremental_var = tk.BooleanVar(value=bool(self.cfg.get("incremental", True)))
        ttk.Checkbutton(row3, text="增量", variable=self.incremental_var).pack(side="left", padx=10)
        self.btn_fetch = ttk.Button(row3, text="开始抓取列表", command=self.on_fetch)
        self.btn_fetch.pack(side="left", padx=4)
        self.btn_stop = ttk.Button(row3, text="停止", command=self.on_stop, state="disabled")
        self.btn_stop.pack(side="left")
        self.progress = ttk.Progressbar(row3, mode="indeterminate", length=180)
        self.progress.pack(side="left", padx=10)
        self.fetch_var = tk.StringVar(value="就绪")
        ttk.Label(row3, textvariable=self.fetch_var).pack(side="left", padx=6)

        # 文章列表
        f_list = ttk.LabelFrame(self, text=" 文章列表（点击表头排序；点最左侧方框勾选） ")
        f_list.pack(fill="both", expand=True, **pad)

        bar = ttk.Frame(f_list)
        bar.pack(fill="x", padx=8, pady=6)
        ttk.Label(bar, text="搜索：").pack(side="left")
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(bar, textvariable=self.search_var, width=28)
        self.search_entry.pack(side="left", padx=4)
        ttk.Button(bar, text="清空", width=6, command=lambda: self.search_var.set("")).pack(side="left")
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=10)
        ttk.Button(bar, text="全选", width=7, command=lambda: self.check_visible(True)).pack(side="left")
        ttk.Button(bar, text="反选", width=7, command=self.invert_visible).pack(side="left", padx=3)
        ttk.Button(bar, text="清空选择", width=9, command=self.clear_checked).pack(side="left")
        self.sel_var = tk.StringVar(value="已选 0 / 共 0")
        ttk.Label(bar, textvariable=self.sel_var, foreground="#0a6").pack(side="left", padx=12)

        ttk.Label(bar, text="下载格式：").pack(side="left", padx=(10, 0))
        self.fmt_html = tk.BooleanVar(value=True)
        self.fmt_md = tk.BooleanVar(value=True)
        self.fmt_txt = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="HTML", variable=self.fmt_html).pack(side="left")
        ttk.Checkbutton(bar, text="Markdown", variable=self.fmt_md).pack(side="left")
        ttk.Checkbutton(bar, text="TXT", variable=self.fmt_txt).pack(side="left")
        self.btn_download = ttk.Button(bar, text="下载选中", command=self.on_download)
        self.btn_download.pack(side="left", padx=(8, 2))
        self.btn_download_all = ttk.Button(bar, text="下载全部", command=self.on_download_all)
        self.btn_download_all.pack(side="left", padx=2)
        ttk.Button(bar, text="打开下载目录", command=self.on_open_download_dir).pack(side="left", padx=(6, 0))

        # 表格
        table_frame = ttk.Frame(f_list)
        table_frame.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        columns = ("sel", "time", "title", "author", "status")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings",
                                 selectmode="extended", height=14)
        headings = {"sel": "选", "time": "发布时间", "title": "标题", "author": "作者", "status": "状态"}
        widths = {"sel": 40, "time": 150, "title": 620, "author": 110, "status": 90}
        for c in columns:
            self.tree.heading(c, text=headings[c], command=lambda col=c: self.on_heading(col))
            self.tree.column(c, width=widths[c], anchor="w",
                             stretch=(c == "title"))
        self.tree.column("sel", anchor="center")
        self.tree.column("time", anchor="center")
        self.tree.column("status", anchor="center")

        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<space>", self._toggle_selected_rows)
        self.search_var.trace_add("write", self._on_search_changed)

        # 导出与路径
        f4 = ttk.LabelFrame(self, text=" ④ 输出路径与导出 ")
        f4.pack(fill="x", **pad)
        row4 = ttk.Frame(f4)
        row4.pack(fill="x", padx=10, pady=(6, 2))
        ttk.Button(row4, text="导出 Excel", command=lambda: self.on_export("xlsx")).pack(side="left", padx=3)
        ttk.Button(row4, text="导出 CSV", command=lambda: self.on_export("csv")).pack(side="left", padx=3)
        ttk.Button(row4, text="导出 JSON", command=lambda: self.on_export("json")).pack(side="left", padx=3)
        ttk.Button(row4, text="打开导出目录", command=self.on_open_dir).pack(side="left", padx=10)
        self.count_var = tk.StringVar(value="库内文章：0 篇")
        ttk.Label(row4, textvariable=self.count_var).pack(side="right")

        paths = ttk.Frame(f4)
        paths.pack(fill="x", padx=10, pady=(2, 8))
        paths.columnconfigure(1, weight=1)

        ttk.Label(paths, text="导出目录：").grid(row=0, column=0, sticky="w", pady=2)
        self.out_dir_var = tk.StringVar(value=self.cfg.get("out_dir", os.path.join(BASE_DIR, "exports")))
        out_entry = ttk.Entry(paths, textvariable=self.out_dir_var)
        out_entry.grid(row=0, column=1, sticky="ew", padx=6, pady=2)
        out_entry.bind("<FocusOut>", lambda _e: self._persist_dirs())
        ttk.Button(paths, text="浏览…", width=7,
                   command=self.choose_export_dir).grid(row=0, column=2, pady=2)

        ttk.Label(paths, text="下载目录：").grid(row=1, column=0, sticky="w", pady=2)
        self.dl_dir_var = tk.StringVar(
            value=self.cfg.get("download_dir", os.path.join(BASE_DIR, "downloads")))
        dl_entry = ttk.Entry(paths, textvariable=self.dl_dir_var)
        dl_entry.grid(row=1, column=1, sticky="ew", padx=6, pady=2)
        dl_entry.bind("<FocusOut>", lambda _e: self._persist_dirs())
        ttk.Button(paths, text="浏览…", width=7,
                   command=self.choose_download_dir).grid(row=1, column=2, pady=2)

        # 日志（可折叠大小）
        f5 = ttk.LabelFrame(self, text=" 日志 ")
        f5.pack(fill="x", **pad)
        self.log_box = ScrolledText(f5, height=6, state="disabled", font=("Consolas", 9))
        self.log_box.pack(fill="both", expand=True, padx=8, pady=4)

    # ---------- helpers ----------
    def log(self, msg: str) -> None:
        self.log_box.configure(state="normal")
        self.log_box.insert("end", log_line(msg) + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "key":
                    self.key_var.set(payload)
                elif kind == "biz":
                    self.biz_var.set(payload)
                elif kind == "fetch":
                    self.fetch_var.set(payload)
                elif kind == "count":
                    self.count_var.set(f"库内文章：{payload} 篇")
                elif kind == "table_reload":
                    self.reload_table()
                elif kind == "row_status":
                    key, text = payload
                    if self.tree.exists(key):
                        self.tree.set(key, "status", text)
                elif kind == "download_done":
                    ok, fail = payload
                    self._set_busy(False)
                    self.fetch_var.set(f"下载结束：成功 {ok}，失败 {fail}")
                    if fail:
                        messagebox.showwarning(APP_NAME, f"下载结束：成功 {ok} 篇，失败 {fail} 篇，详见日志。")
                    else:
                        messagebox.showinfo(APP_NAME, f"下载完成：成功 {ok} 篇。\n目录：{self.cfg.get('download_dir')}")
                elif kind == "single_done":
                    path, title = payload
                    self._set_busy(False)
                    self.fetch_var.set("单篇下载完成")
                    self.log(f"单篇下载完成：{title} -> {path}")
                    messagebox.showinfo(APP_NAME, f"已下载：\n{title}\n\n{path}")
                elif kind == "error":
                    self.log("错误：" + payload)
                    messagebox.showerror(APP_NAME, payload)
                    self._set_busy(False)
                elif kind == "done":
                    self._set_busy(False)
        except queue.Empty:
            pass
        self.after(120, self._poll_queue)

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for btn in (self.btn_single, self.btn_fetch_account,
                    self.btn_fetch, self.btn_download, self.btn_download_all):
            btn.configure(state=state)
        self.btn_stop.configure(state="normal" if busy else "disabled")
        if busy:
            self.progress.start(12)
        else:
            self.progress.stop()

    def _run(self, fn) -> None:
        def wrap():
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                self.q.put(("error", str(e)))
            finally:
                self.q.put(("done", None))
        self.worker = threading.Thread(target=wrap, daemon=True)
        self.worker.start()

    # ---------- 路径设置 ----------
    def _persist_dirs(self) -> None:
        self.cfg["out_dir"] = self.out_dir_var.get().strip()
        self.cfg["download_dir"] = self.dl_dir_var.get().strip()
        save_settings(self.cfg)

    def _get_dir(self, var: tk.StringVar, default_name: str) -> str | None:
        path = var.get().strip() or os.path.join(BASE_DIR, default_name)
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as e:
            messagebox.showerror(APP_NAME, f"目录不可用：\n{path}\n\n{e}")
            return None
        var.set(path)
        return path

    def choose_export_dir(self) -> None:
        d = filedialog.askdirectory(parent=self, title="选择导出目录",
                                    initialdir=self.out_dir_var.get() or BASE_DIR)
        if d:
            self.out_dir_var.set(os.path.normpath(d))
            self._persist_dirs()

    def choose_download_dir(self) -> None:
        d = filedialog.askdirectory(parent=self, title="选择下载目录",
                                    initialdir=self.dl_dir_var.get() or BASE_DIR)
        if d:
            self.dl_dir_var.set(os.path.normpath(d))
            self._persist_dirs()

    # ---------- 表格 ----------
    def reload_table(self) -> None:
        self.rows = self.st.list_rows(self.biz) if self.biz else []
        # 清理已不存在的勾选
        valid = {self._key(r) for r in self.rows}
        self.checked &= valid
        self.apply_filter()
        self.q.put(("count", len(self.rows)))

    @staticmethod
    def _key(row: dict) -> str:
        return f"{row.get('mid', '')}|{row.get('idx', '1')}"

    def _match(self, row: dict, terms: list[str]) -> bool:
        hay = f"{row.get('title', '')} {row.get('author', '')} {row.get('time', '')}".lower()
        return all(t in hay for t in terms)

    def apply_filter(self) -> None:
        terms = [t for t in self.search_var.get().lower().split() if t]
        self.filtered = [r for r in self.rows if self._match(r, terms)]
        reverse = self.sort_desc
        if self.sort_field == "time":
            self.filtered.sort(key=lambda r: (r.get("ts") or 0, int(r.get("idx") or 1)), reverse=reverse)
        else:
            self.filtered.sort(key=lambda r: r.get("title", ""), reverse=reverse)

        self.tree.delete(*self.tree.get_children())
        for r in self.filtered:
            key = self._key(r)
            mark = self.CHECKED if key in self.checked else self.UNCHECKED
            self.tree.insert("", "end", iid=key,
                             values=(mark, r.get("time", ""), r.get("title", ""),
                                     r.get("author", ""), ""))
        self._update_headings()
        self._update_counts()

    def _update_headings(self) -> None:
        base = {"sel": "选", "time": "发布时间", "title": "标题", "author": "作者", "status": "状态"}
        for col, text in base.items():
            if col == self.sort_field:
                text += " ▼" if self.sort_desc else " ▲"
            self.tree.heading(col, text=text)

    def _update_counts(self) -> None:
        self.sel_var.set(f"已选 {len(self.checked)} / 共 {len(self.rows)}（显示 {len(self.filtered)}）")

    def on_heading(self, col: str) -> None:
        if col not in ("time", "title"):
            return
        if self.sort_field == col:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_field = col
            self.sort_desc = (col == "time")
        self.apply_filter()

    def _on_search_changed(self, *_args) -> None:
        self.apply_filter()

    def _on_tree_click(self, event) -> None:
        col = self.tree.identify_column(event.x)
        iid = self.tree.identify_row(event.y)
        if iid and col == "#1":
            self._toggle(iid)
            return "break"
        return None

    def _toggle(self, iid: str) -> None:
        if iid in self.checked:
            self.checked.discard(iid)
        else:
            self.checked.add(iid)
        if self.tree.exists(iid):
            self.tree.set(iid, "sel", self.CHECKED if iid in self.checked else self.UNCHECKED)
        self._update_counts()

    def _toggle_selected_rows(self, _event=None) -> None:
        for iid in self.tree.selection():
            self._toggle(iid)

    def check_visible(self, checked: bool) -> None:
        for r in self.filtered:
            key = self._key(r)
            if checked:
                self.checked.add(key)
            else:
                self.checked.discard(key)
            if self.tree.exists(key):
                self.tree.set(key, "sel", self.CHECKED if checked else self.UNCHECKED)
        self._update_counts()

    def invert_visible(self) -> None:
        for r in self.filtered:
            key = self._key(r)
            if key in self.checked:
                self.checked.discard(key)
            else:
                self.checked.add(key)
            if self.tree.exists(key):
                self.tree.set(key, "sel", self.CHECKED if key in self.checked else self.UNCHECKED)
        self._update_counts()

    def clear_checked(self) -> None:
        self.checked.clear()
        for key in self.tree.get_children():
            self.tree.set(key, "sel", self.UNCHECKED)
        self._update_counts()

    # ---------- actions ----------
    def _require_link(self) -> str | None:
        link = self.url_var.get().strip()
        if not link:
            messagebox.showinfo(APP_NAME, "请先粘贴公众号文章链接")
            return None
        if "mp.weixin.qq.com" not in link:
            messagebox.showerror(APP_NAME, "请粘贴 mp.weixin.qq.com 的公众号文章链接")
            return None
        return link

    def _selected_formats(self) -> set[str]:
        formats = set()
        if self.fmt_html.get():
            formats.add("html")
        if self.fmt_md.get():
            formats.add("md")
        if self.fmt_txt.get():
            formats.add("txt")
        return formats

    def on_download_single(self) -> None:
        """方式一：只下载当前链接的这一篇文章（不需要抓取整个公众号）。"""
        link = self._require_link()
        if not link:
            return
        formats = self._selected_formats()
        if not formats:
            messagebox.showinfo(APP_NAME, "请至少勾选一种下载格式")
            return
        out_dir = self._get_dir(self.dl_dir_var, "downloads")
        if not out_dir:
            return
        self.cfg["download_dir"] = out_dir
        save_settings(self.cfg)

        self.stop_flag.clear()
        self._set_busy(True)
        self.fetch_var.set("单篇下载：准备中…")
        self.q.put(("log", "开始下载单篇文章…"))

        def work():
            biz = ""
            try:
                biz = resolve_biz(link)
                self.biz = biz
                self.q.put(("biz", f"公众号：{biz}"))
                self.q.put(("log", f"解析成功：__biz = {biz}"))
            except Exception as e:  # noqa: BLE001
                self.q.put(("log", f"未能解析 __biz（不影响单篇下载）：{e}"))

            creds = None
            if self.client and (not biz or self.client.biz == biz) and self.client.verify():
                creds = (self.client.uin, self.client.key, self.client.pass_ticket)
            elif biz:
                self.q.put(("fetch", "单篇下载：尝试获取完整正文…"))
                try:
                    client = acquire_client(biz, attempts=4,
                                            log=lambda m: self.q.put(("log", m)))
                    self.client = client
                    creds = (client.uin, client.key, client.pass_ticket)
                    name = client.nickname()
                    if name:
                        self.nickname = name
                        self.st.set_account(biz, name)
                        self.q.put(("biz", f"{name}（{biz}）"))
                except Exception as e:  # noqa: BLE001
                    self.q.put(("log", f"未获取有效密钥，将下载摘要文本：{e}"))

            # 链接缺少 chksm 时微信会返回“环境异常”，优先使用库内保存的完整链接
            effective = link
            try:
                mid0, idx0 = _mid_idx_from_url(link)
                if biz and mid0:
                    stored = self.st.get_url(biz, mid0, idx0 or "1")
                    if stored and "chksm=" in stored:
                        effective = stored
                        self.q.put(("log", "使用库内完整链接（含 chksm）下载"))
            except Exception:  # noqa: BLE001
                pass
            try:
                info = downloader.fetch_article(effective, creds=creds)
            except Exception:
                if effective != link:
                    info = downloader.fetch_article(link, creds=creds)
                else:
                    raise
            link = effective
            nickname = self.nickname or info.get("author") or "单篇"
            row = {
                "url": link, "title": info.get("title", ""),
                "author": info.get("author", ""), "ts": info.get("ts", 0),
                "time": datetime.fromtimestamp(info["ts"]).strftime("%Y-%m-%d %H:%M:%S")
                if info.get("ts") else "",
            }
            paths = downloader.save_article(row, nickname, out_dir, formats,
                                            info=info, creds=creds)
            if biz:
                mid, idx = _mid_idx_from_url(link)
                self.st.upsert_articles(biz, [{
                    "mid": mid or link, "idx": idx or "1",
                    "title": row["title"], "url": link, "author": row["author"],
                    "digest": "", "ts": row["ts"],
                }])
                self.q.put(("table_reload", None))
            extra = "" if info.get("complete") else "（仅摘要）"
            self.q.put(("log", f"单篇下载完成{extra}：{row['title']}"))
            self.q.put(("single_done", (paths[0] if paths else out_dir, row["title"])))
        self._run(work)

    def on_fetch_account(self) -> None:
        """方式二：抓取该公众号的文章列表（自动获取密钥），抓完在表格中选择全部/部分下载。"""
        link = self._require_link()
        if not link:
            return
        try:
            delay = float(self.delay_var.get())
            max_pages = int(self.pages_var.get())
        except ValueError:
            messagebox.showerror(APP_NAME, "间隔和页数必须是数字")
            return
        self.cfg.update({"delay": delay, "max_pages": max_pages,
                         "incremental": self.incremental_var.get()})
        save_settings(self.cfg)

        self.stop_flag.clear()
        self._set_busy(True)
        self.fetch_var.set("准备中…")

        def work():
            biz = resolve_biz(link)
            self.biz = biz
            self.q.put(("biz", f"公众号：{biz}"))
            self.q.put(("log", f"解析成功：__biz = {biz}"))
            self.q.put(("fetch", "获取密钥…"))

            client = None
            if self.client and self.client.biz == biz and self.client.verify():
                client = self.client
                self.q.put(("log", "复用已获取的密钥"))
            else:
                client = acquire_client(biz, log=lambda m: self.q.put(("log", m)))
                self.client = client
            name = client.nickname()
            if name:
                self.nickname = name
                self.st.set_account(biz, name)
                self.q.put(("biz", f"{name}（{biz}）"))
            self.q.put(("key", f"有效（{self.nickname or '已获取'}）"))

            def progress(page, total):
                self.q.put(("fetch", f"已抓取 {page} 页 / {total} 篇"))

            run_fetch(client, self.st, biz, delay=delay, max_pages=max_pages,
                      incremental=self.incremental_var.get(),
                      log=lambda m: self.q.put(("log", m)),
                      progress=progress,
                      should_stop=self.stop_flag.is_set)
            self.q.put(("table_reload", None))
        self._run(work)

    def on_get_key(self) -> None:
        if not self.biz:
            messagebox.showinfo(APP_NAME, "请先粘贴文章链接并点『抓取该号文章』（或先下载一篇）")
            return
        self.q.put(("key", "获取中…"))
        self.q.put(("log", "开始扫描微信本地文件…"))

        def work():
            client = acquire_client(self.biz, log=lambda m: self.q.put(("log", m)))
            self.client = client
            name = client.nickname()
            if name:
                self.nickname = name
                self.st.set_account(self.biz, name)
                self.q.put(("biz", f"{name}（{self.biz}）"))
            self.q.put(("key", f"有效（{self.nickname or '已获取'}）"))
            self.q.put(("table_reload", None))
        self._run(work)

    def on_fetch(self) -> None:
        if not self.biz:
            messagebox.showinfo(APP_NAME, "请先粘贴链接并点『抓取该号文章』")
            return
        if not self.client:
            messagebox.showinfo(APP_NAME, "请先获取密钥")
            return
        try:
            delay = float(self.delay_var.get())
            max_pages = int(self.pages_var.get())
        except ValueError:
            messagebox.showerror(APP_NAME, "间隔和页数必须是数字")
            return
        self.cfg.update({"delay": delay, "max_pages": max_pages,
                         "incremental": self.incremental_var.get()})
        save_settings(self.cfg)
        self.stop_flag.clear()
        self._set_busy(True)
        self.q.put(("fetch", "抓取中…"))

        def work():
            client, st = self.client, self.st

            def progress(page, total):
                self.q.put(("fetch", f"已抓取 {page} 页 / {total} 篇"))

            run_fetch(client, st, self.biz, delay=delay, max_pages=max_pages,
                      incremental=self.incremental_var.get(),
                      log=lambda m: self.q.put(("log", m)),
                      progress=progress,
                      should_stop=self.stop_flag.is_set)
            self.q.put(("table_reload", None))
        self._run(work)

    def on_stop(self) -> None:
        self.stop_flag.set()
        self.fetch_var.set("正在停止…")

    def on_download(self) -> None:
        """下载表格中勾选的文章（部分下载）。"""
        if not self.checked:
            messagebox.showinfo(APP_NAME, "请先勾选要下载的文章（点击列表最左侧方框）")
            return
        by_key = {self._key(r): r for r in self.rows}
        rows = [by_key[k] for k in by_key if k in self.checked]
        # 按当前显示顺序下载
        order = {self._key(r): i for i, r in enumerate(self.filtered)}
        rows.sort(key=lambda r: order.get(self._key(r), 10 ** 9))
        if len(rows) > 100:
            if not messagebox.askyesno(
                    APP_NAME,
                    f"将下载 {len(rows)} 篇文章，预计需要 {len(rows) * 2 // 60 + 1} 分钟以上，继续吗？"):
                return
        self._start_download(rows)

    def on_download_all(self) -> None:
        """下载该公众号的全部文章。"""
        if not self.rows:
            messagebox.showinfo(APP_NAME, "列表为空，请先抓取该号文章")
            return
        rows = list(self.rows)
        if not messagebox.askyesno(
                APP_NAME,
                f"将下载「{self.nickname or self.biz}」的全部 {len(rows)} 篇文章，\n"
                f"预计需要 {len(rows) * 2 // 60 + 1} 分钟以上，继续吗？"):
            return
        self._start_download(rows)

    def _start_download(self, rows: list[dict]) -> None:
        formats = self._selected_formats()
        if not formats:
            messagebox.showinfo(APP_NAME, "请至少勾选一种下载格式")
            return
        out_dir = self._get_dir(self.dl_dir_var, "downloads")
        if not out_dir:
            return
        self.cfg["download_dir"] = out_dir
        save_settings(self.cfg)

        self.stop_flag.clear()
        self._set_busy(True)
        self.fetch_var.set(f"下载 0/{len(rows)}…")

        def on_status(row, text):
            self.q.put(("row_status", (self._key(row), text)))

        def work():
            done = [0]
            creds = ((self.client.uin, self.client.key, self.client.pass_ticket)
                     if self.client else None)
            if not creds:
                self.q.put(("log", "提示：未获取密钥，将以纯文本模式下载（无图片与排版）"))

            def status(row, text):
                on_status(row, text)
                if text in ("完成", "失败"):
                    done[0] += 1
                    self.q.put(("fetch", f"下载 {done[0]}/{len(rows)}…"))

            ok, fail = downloader.download_many(
                rows, self.nickname or self.biz, out_dir, formats,
                log=lambda m: self.q.put(("log", m)),
                on_status=status,
                should_stop=self.stop_flag.is_set,
                creds=creds,
            )
            self.q.put(("download_done", (ok, fail)))
        self._run(work)

    def on_open_download_dir(self) -> None:
        d = self._get_dir(self.dl_dir_var, "downloads")
        if d:
            os.startfile(d)  # type: ignore[attr-defined]

    def on_export(self, kind: str) -> None:
        if not self.biz:
            messagebox.showinfo(APP_NAME, "还没有解析/抓取任何公众号")
            return
        rows = self.st.export_rows(self.biz, "desc")
        if not rows:
            messagebox.showinfo(APP_NAME, "库内没有文章，请先抓取")
            return
        name = self.nickname or self.st.get_account(self.biz) or self.biz
        out_dir = self._get_dir(self.out_dir_var, "exports")
        if not out_dir:
            return
        self.cfg["out_dir"] = out_dir
        save_settings(self.cfg)
        default = exporters.default_path(out_dir, name, kind)
        path = filedialog.asksaveasfilename(
            parent=self, title="导出文章列表", initialdir=out_dir,
            initialfile=os.path.basename(default),
            defaultextension="." + kind,
            filetypes=[(kind.upper(), "*." + kind)],
        )
        if not path:
            return
        if kind == "csv":
            exporters.export_csv(rows, path)
        elif kind == "json":
            exporters.export_json(rows, path)
        else:
            exporters.export_xlsx(rows, path)
        self.log(f"已导出 {len(rows)} 篇 -> {path}")
        messagebox.showinfo(APP_NAME, f"已导出 {len(rows)} 篇：\n{path}")

    def on_open_dir(self) -> None:
        out_dir = self._get_dir(self.out_dir_var, "exports")
        if out_dir:
            os.startfile(out_dir)  # type: ignore[attr-defined]


# ---------------------------------------------------------------- main
def main() -> int:
    parser = argparse.ArgumentParser(description=f"{APP_NAME}（WenPick）v{APP_VERSION} · 公众号文章提取器")
    parser.add_argument("--cli", action="store_true", help="命令行模式")
    parser.add_argument("--url", help="公众号文章链接")
    parser.add_argument("--biz", help="公众号 __biz（与 --url 二选一）")
    parser.add_argument("--out", help="导出文件路径（.xlsx/.csv/.json）")
    parser.add_argument("--delay", type=float, default=2.0, help="每页间隔秒数")
    parser.add_argument("--max-pages", type=int, default=500)
    parser.add_argument("--no-incremental", action="store_true")
    parser.add_argument("--since-hours", type=float, default=48, help="扫描凭证的时间范围")
    parser.add_argument("--scan-only", action="store_true", help="只扫描并列出凭证候选")
    parser.add_argument("--import-json", help="从已有 JSON 导入文章")
    parser.add_argument("--fetch", action="store_true", help="强制抓取（配合 --import-json 时）")
    args = parser.parse_args()

    if args.cli:
        return cli_main(args)

    app = App()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
