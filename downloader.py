"""文章正文下载：抓取单篇页面，保存为 HTML / Markdown / TXT。

只保存正文内容（含公众号排版的内联样式），图片保留远程地址，
文件体积小、离线也能阅读文字与排版。
"""
from __future__ import annotations

import html as html_lib
import os
import re
import time
from datetime import datetime

import html2text
import lxml.html
import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  body {{ max-width: 720px; margin: 32px auto; padding: 0 18px;
         font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
         color: #222; line-height: 1.75; }}
  .meta {{ color: #888; font-size: 13px; margin-bottom: 24px; }}
  .meta a {{ color: #576b95; text-decoration: none; }}
  img {{ max-width: 100%; height: auto; }}
</style>
</head>
<body>
<h1>{title}</h1>
<div class="meta">作者：{author}　|　{date}　|　<a href="{url}">原文链接</a></div>
{content}
</body>
</html>
"""


class ArticleError(Exception):
    pass


def _js_field(text: str, key: str) -> str | None:
    """从页面 JS 中提取 key: '...' 形式的字符串值（处理 \\xNN 等转义）。"""
    m = re.search(rf"(?<![\w]){re.escape(key)}\s*:\s*'", text)
    if not m:
        return None
    i = m.end()
    out: list[str] = []
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            if nxt == "x" and i + 3 < len(text):
                try:
                    out.append(chr(int(text[i + 2:i + 4], 16)))
                except ValueError:
                    out.append(nxt)
                i += 4
                continue
            if nxt == "u" and i + 5 < len(text):
                try:
                    out.append(chr(int(text[i + 2:i + 6], 16)))
                except ValueError:
                    out.append(nxt)
                i += 6
                continue
            out.append({"n": "\n", "r": "\r", "t": "\t"}.get(nxt, nxt))
            i += 2
            continue
        if c == "'":
            break
        out.append(c)
        i += 1
    return "".join(out)


def _new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "*/*",
                      "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
    return s


def fetch_article(url: str, session: requests.Session | None = None,
                  creds: tuple[str, str, str] | None = None) -> dict:
    """抓取文章页面并解析标题/作者/时间/正文。

    creds=(uin, key, pass_ticket) 时带上登录态，通常能拿到带排版与图片的完整正文；
    没有有效密钥时，退化为从页面内嵌数据提取纯文本（content_noencode）。
    """
    session = session or _new_session()
    params = None
    if creds:
        uin, key, pt = creds
        params = {"uin": uin, "key": key, "pass_ticket": pt}
    resp = session.get(url, params=params, timeout=30)
    resp.raise_for_status()
    text = resp.text
    if "该内容已被发布者删除" in text:
        raise ArticleError("文章已被发布者删除")

    doc = lxml.html.fromstring(text)
    body = doc.xpath('//*[@id="js_content"]')
    complete = bool(body)

    if complete:
        content_node = body[0]
        title = ""
        for xp in ('//*[@id="activity-name"]', '//*[@id="rich_media_title"]'):
            nodes = doc.xpath(xp)
            if nodes:
                title = " ".join(nodes[0].text_content().split())
                break
        if not title:
            m = re.search(r'var\s+msg_title\s*=\s*[\'"](.+?)[\'"]', text)
            title = html_lib.unescape(m.group(1)) if m else ""
        author = ""
        for xp in ('//*[@id="js_name"]', '//*[@class="rich_media_meta rich_media_meta_text"]'):
            nodes = doc.xpath(xp)
            if nodes:
                author = nodes[0].text_content().strip()
                break
        ts = 0
        for pat in (r'var\s+ct\s*=\s*"(\d+)"', r'var\s+oriCreateTime\s*=\s*"(\d+)"',
                    r'"publish_time"\s*:\s*"?(\d+)"?'):
            m = re.search(pat, text)
            if m:
                ts = int(m.group(1))
                break
        content_html = lxml.html.tostring(content_node, encoding="unicode")
        content_html = re.sub(r"<script[\s\S]*?</script>", "", content_html, flags=re.I)
        plain = " ".join(content_node.text_content().split())
    else:
        # 兜底：从页面内嵌 JS 数据提取（无密钥时微信返回的是 JS 渲染外壳）
        title = ""
        for pat in (r'<meta\s+property="og:title"\s+content="([^"]*)"',
                    r'window\.msg_title\s*=\s*window\.title\s*=\s*\'([^\']*)\''):
            m = re.search(pat, text)
            if m:
                title = html_lib.unescape(m.group(1)).strip()
                break
        m = re.search(r'<meta\s+name="author"\s+content="([^"]*)"', text)
        author = html_lib.unescape(m.group(1)).strip() if m else ""
        ts = 0
        m = re.search(r"window\.ct\s*=\s*'(\d+)'", text)
        if m:
            ts = int(m.group(1))
        plain = _js_field(text, "content_noencode") or ""
        if not plain.strip():
            if "环境异常" in text:
                raise ArticleError("触发微信环境验证：链接可能缺少 chksm 参数，或访问过于频繁，"
                                   "请使用完整文章链接或稍后重试")
            raise ArticleError("未找到正文（可能被删除或需要验证）")
        content_html = "\n".join(
            f"<p>{html_lib.escape(line.strip())}</p>"
            for line in plain.splitlines() if line.strip()
        )
        plain = " ".join(plain.split())

    if not title:
        title = "未命名文章"

    return {
        "title": title,
        "author": author,
        "ts": ts,
        "content_html": content_html,
        "text": plain,
        "complete": complete,
    }


def _safe(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name).strip()
    return name[:100] or "未命名文章"


def save_article(row: dict, nickname: str, out_dir: str,
                 formats: set[str], session: requests.Session | None = None,
                 info: dict | None = None,
                 creds: tuple[str, str, str] | None = None) -> list[str]:
    """下载并保存一篇文章，返回生成的文件路径。"""
    url = row.get("url") or ""
    if not url:
        raise ArticleError("缺少文章链接")
    data = info or fetch_article(url, session, creds=creds)

    title = data.get("title") or row.get("title") or "未命名文章"
    author = data.get("author") or row.get("author") or ""
    ts = data.get("ts") or row.get("ts") or 0
    date = datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts else (row.get("time") or "")[:10]
    when = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else (row.get("time") or "")

    folder = os.path.join(out_dir, _safe(nickname or "公众号"))
    os.makedirs(folder, exist_ok=True)
    stem = f"{date}_{_safe(title)}" if date else _safe(title)

    paths: list[str] = []
    if "html" in formats:
        p = os.path.join(folder, stem + ".html")
        with open(p, "w", encoding="utf-8") as f:
            f.write(HTML_TEMPLATE.format(
                title=html_lib.escape(title), author=html_lib.escape(author or "未知"),
                date=html_lib.escape(when or date), url=html_lib.escape(url),
                content=data["content_html"],
            ))
        paths.append(p)

    if "md" in formats:
        conv = html2text.HTML2Text()
        conv.body_width = 0
        conv.ignore_images = False
        conv.ignore_links = False
        md_body = conv.handle(data["content_html"]).strip()
        md = (f"---\ntitle: {title}\nauthor: {author}\ndate: {when}\n"
              f"source: {url}\n---\n\n# {title}\n\n{md_body}\n")
        p = os.path.join(folder, stem + ".md")
        with open(p, "w", encoding="utf-8") as f:
            f.write(md)
        paths.append(p)

    if "txt" in formats:
        p = os.path.join(folder, stem + ".txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write(f"{title}\n作者：{author}\n发布时间：{when}\n原文：{url}\n\n{data['text']}\n")
        paths.append(p)

    return paths


def download_many(rows: list[dict], nickname: str, out_dir: str,
                  formats: set[str], log=print,
                  on_status=None, should_stop=None, delay: float = 1.0,
                  creds: tuple[str, str, str] | None = None) -> tuple[int, int]:
    """批量下载，返回 (成功数, 失败数)。on_status(row, status_text) 用于更新界面。"""
    session = _new_session()
    ok = fail = 0
    for i, row in enumerate(rows, 1):
        if should_stop and should_stop():
            log("下载已停止")
            break
        label = f"{row.get('title', '')[:40]}"
        if on_status:
            on_status(row, "下载中…")
        try:
            info = fetch_article(row.get("url", ""), session, creds=creds)
            paths = save_article(row, nickname, out_dir, formats, session=session,
                                 info=info, creds=creds)
            ok += 1
            if on_status:
                on_status(row, "完成")
            extra = "" if info.get("complete") else "（仅摘要：无有效密钥，不含图片与完整排版）"
            log(f"({i}/{len(rows)}) 完成：{label} {extra}")
        except Exception as e:  # noqa: BLE001
            fail += 1
            if on_status:
                on_status(row, "失败")
            log(f"({i}/{len(rows)}) 失败：{label}（{e}）")
        if i < len(rows):
            time.sleep(delay + 0.3)
    log(f"下载结束：成功 {ok} 篇，失败 {fail} 篇，目录：{out_dir}")
    return ok, fail
