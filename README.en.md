# WenPick · 拾文

<p align="center">
  <img src="assets/icon-128.png" width="96" alt="WenPick logo">
</p>

> **Ten articles a page; collect them all.**
> A local-first extractor and archiver for WeChat Official Account articles.

English | [简体中文](README.md)

WenPick is a Windows desktop tool that reads the WeChat session credentials stored on your machine, pulls the **complete article list** of an Official Account, and lets you browse, search, sort, select, download article bodies, and export to Excel / CSV / JSON. No server, no data upload — everything stays local.

---

## ✨ Features

- **No packet capture, no certificates**: scans local WeChat PC files to obtain API credentials (`uin` / `key` / `pass_ticket`).
- **Full history**: paginates 10 articles per page until the earliest post.
- **Article workbench**: table view of title / publish time / author, with keyword search, sortable columns, and batch selection.
- **Body download**: HTML / Markdown / TXT. With a valid key you get full layout and image links; without one it degrades gracefully to a text summary.
- **Incremental sync**: re-runs stop automatically when they reach already-stored articles.
- **Multi-format export**: Excel (descending and ascending sheets), CSV (UTF-8 BOM), JSON.
- **Local-first**: SQLite storage, resumable, zero data leaves your machine.
- **GUI + CLI**.

## 🔧 How It Works

```
1. Open any article of the target account in WeChat
       │  the WeChat client appends uin / key / pass_ticket to the URL
       │  and records it in local files
       ▼
2. WenPick scans recent files under %APPDATA%\Tencent\xwechat,
   extracts the credentials, and verifies them
       │
       ▼
3. Calls mp.weixin.qq.com/mp/profile_ext?action=getmsg page by page
       │  10 articles per page: title / publish time / link / author / digest
       ▼
4. Stores in local SQLite → table view → search / sort / select
   → download bodies / export list
```

- Credentials come from the **WeChat session already logged in on this machine** and expire in roughly one hour; open an article again to refresh.
- The tool only reads local files; credentials are used solely for official WeChat endpoints and are never sent anywhere else.
- Without a valid key you can still browse stored data, export lists, and download summary text.

## 📦 Install & Run

### Option 1: Prebuilt binary (recommended)

Download `WenPick-v1.3.0-win64.exe` from [Releases](https://github.com/MateoDu/WenPick/releases) and double-click. Single file, no Python required.

### Option 2: Run from source

```bat
git clone <repo-url>
cd shiwen
pip install -r requirements.txt
python gzh_extractor.py
```

Or double-click `启动.bat`.

## 🚀 Usage

1. **Parse account**: paste any article link of the target account → click Parse.
2. **Get key**: open that article in WeChat for 3–5 seconds, then click "Get key".
3. **Fetch list**: set delay and max pages → click "Start fetching".
4. **Browse & filter**:
   - live search over title / author / date
   - click the "Publish time" or "Title" header to sort (▼ desc / ▲ asc)
   - tick the ☐ before rows; select all / invert / clear supported
5. **Download bodies**: choose HTML / Markdown / TXT → click "Download selected", saved under `downloads\<account>\`.
6. **Export list**: Excel / CSV / JSON into `exports\`.

## 🧰 CLI

```bat
:: fetch and export to Excel
python gzh_extractor.py --cli --url "https://mp.weixin.qq.com/s/xxxx" --out exports\articles.xlsx

:: scan local credentials only
python gzh_extractor.py --cli --scan-only

:: custom biz, delay, page limit
python gzh_extractor.py --cli --biz MzIyMjYyNDY3OQ== --delay 2.5 --max-pages 200 --out out.xlsx

:: import an existing JSON (offline) and export
python gzh_extractor.py --cli --biz <biz> --import-json old.json --out out.xlsx
```

## 📁 Project Layout

```
shiwen/
├─ gzh_extractor.py    main app (GUI + CLI)
├─ wxkey.py            local WeChat credential harvesting
├─ wxapi.py            profile_ext / getmsg client
├─ store.py            SQLite storage
├─ exporters.py        CSV / XLSX / JSON export
├─ downloader.py       article body download (HTML / Markdown / TXT)
├─ 启动.bat            GUI launcher (Windows)
├─ requirements.txt    runtime dependencies
├─ build_exe.bat       build a standalone exe
├─ data/               local data (gitignored)
├─ exports/            exported lists (gitignored)
└─ downloads/          downloaded bodies (gitignored)
```

## ❓ FAQ

| Symptom | Fix |
|---|---|
| No credentials found | Open any article of the account in WeChat and leave it for a few seconds, then retry |
| Key verification fails / `no session` | Key expired; open an article again and re-acquire |
| Non-JSON response / environment check | Rate-limited or challenged; wait 10–30 minutes or increase the request delay |
| Downloads contain only summaries | Key invalid; refresh it to get full layout |
| Rate limited while fetching | Increase the request delay to 3–5 seconds, or retry later |
| Extracting someone else's account | Just open one of their articles in your local WeChat; following or their consent is not required |

## ⚠️ Disclaimer

This project is intended for personal learning and content backup only. Please comply with WeChat platform rules and applicable laws, and respect the original authors' copyright. You are responsible for any misuse.

## 📄 License

This project is released under the [MIT License](LICENSE).

```
MIT License
Copyright (c) 2026 Mutu_Du
```

You are free to use, modify, and distribute it (including commercial use), provided the copyright and license notices are retained.
