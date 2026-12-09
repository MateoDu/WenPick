"""从微信 PC 版本地文件中提取公众号接口所需的 uin / key / pass_ticket。

原理：微信内置浏览器打开 mp.weixin.qq.com 页面时，会把 uin、key、pass_ticket
附加到 URL 上，并将该 URL 记录在本地文件（Share Data、Favicons、History 等）里。
本模块扫描这些文件，按"新鲜度"排序，返回可用的凭证候选。

仅读取当前用户有权限访问的本地文件，不修改任何数据。
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, unquote, urlparse

# 体积大且与 URL 记录无关的目录，直接跳过以保证扫描速度
SKIP_DIRS = {
    "video", "filestorage", "avatar", "image", "attachment", "music",
    "emoji", "xplugin", "crashinfo", "crashpad", "code cache",
    "gpucache", "dawnwebgpucache", "dawngraphitecache", "service worker",
    "indexeddb", "blob_storage", "local storage", "session storage",
}

URL_RE = re.compile(r"https?://[A-Za-z0-9:/?.&=+%_#@~!$'()*,;-]+")
MAX_FILE_SIZE = 64 * 1024 * 1024


@dataclass
class Credential:
    uin: str
    key: str
    pass_ticket: str
    biz: str = ""
    clicktime: int = 0
    file_mtime: float = 0.0
    source: str = ""
    raw_url: str = ""

    @property
    def score(self) -> float:
        """越大越新。clicktime 是微信记录点击时间，优先使用。"""
        return float(self.clicktime or 0) or self.file_mtime

    @property
    def age_seconds(self) -> float:
        return max(0.0, time.time() - (self.clicktime or self.file_mtime or time.time()))

    def fingerprint(self) -> tuple[str, str, str]:
        return (self.uin, self.key, self.pass_ticket)


def wechat_roots() -> list[str]:
    """返回本机所有用户的微信数据目录（Windows / macOS）。"""
    roots: list[str] = []

    appdata = os.environ.get("APPDATA")
    if appdata and os.path.isdir(appdata):
        for sub in ("Tencent\\xwechat", "Tencent\\WeChat"):
            p = os.path.join(appdata, sub)
            if os.path.isdir(p):
                roots.append(p)

    if os.name == "nt":
        users_root = os.path.join(os.environ.get("SystemDrive", "C:"), "Users")
        skip_users = {"default", "all users", "default user", "public", "defaultuser0"}
        try:
            for name in os.listdir(users_root):
                if name.lower() in skip_users:
                    continue
                roaming = os.path.join(users_root, name, "AppData", "Roaming", "Tencent")
                for sub in ("xwechat", "WeChat"):
                    p = os.path.join(roaming, sub)
                    if os.path.isdir(p) and p not in roots:
                        roots.append(p)
        except OSError:
            pass
    else:
        home = os.path.expanduser("~")
        p = os.path.join(home, "Library", "Containers", "com.tencent.xinWeChat")
        if os.path.isdir(p):
            roots.append(p)

    return roots


def _iter_recent_files(roots: list[str], since_hours: float):
    cutoff = time.time() - since_hours * 3600
    files: list[tuple[float, int, str]] = []
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS]
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if st.st_size == 0 or st.st_size > MAX_FILE_SIZE or st.st_mtime < cutoff:
                    continue
                files.append((st.st_mtime, st.st_size, p))
    files.sort(reverse=True)  # 最新的文件优先
    return files


def parse_credential_url(url: str) -> dict | None:
    """从 URL 中解析 uin/key/pass_ticket，缺失则返回 None。"""
    if "mp.weixin.qq.com" not in url:
        return None
    url = url.replace("&amp;", "&")
    try:
        q = parse_qs(urlparse(url).query)
    except ValueError:
        return None
    uin = (q.get("uin") or [""])[0]
    key = (q.get("key") or [""])[0]
    pt = (q.get("pass_ticket") or [""])[0]
    if not (uin and key and pt):
        return None
    try:
        clicktime = int((q.get("clicktime") or ["0"])[0])
    except ValueError:
        clicktime = 0
    return {
        "uin": unquote(uin),
        "key": unquote(key),
        "pass_ticket": unquote(pt),
        "biz": (q.get("__biz") or [""])[0],
        "clicktime": clicktime,
    }


def harvest_credentials(
    target_biz: str | None = None,
    since_hours: float = 48,
    max_files: int = 3000,
    want: int = 24,
) -> list[Credential]:
    """扫描微信数据目录，返回按新鲜度降序排列的凭证候选。

    target_biz 非空时，优先返回与该公众号相关的凭证，其余凭证作为兜底。
    """
    roots = wechat_roots()
    if not roots:
        return []

    seen: set[tuple[str, str, str]] = set()
    collected: list[Credential] = []

    for mtime, _size, path in _iter_recent_files(roots, since_hours)[:max_files]:
        try:
            data = open(path, "rb").read()
        except OSError:
            continue
        try:
            text = data.decode("latin-1", "ignore")
        except Exception:  # noqa: BLE001
            continue
        for m in URL_RE.finditer(text):
            info = parse_credential_url(m.group())
            if not info:
                continue
            fp = (info["uin"], info["key"], info["pass_ticket"])
            if fp in seen:
                continue
            seen.add(fp)
            collected.append(Credential(
                uin=info["uin"], key=info["key"], pass_ticket=info["pass_ticket"],
                biz=info["biz"], clicktime=info["clicktime"],
                file_mtime=mtime, source=path, raw_url=m.group()[:500],
            ))

    # 全部候选按新鲜度排序（clicktime 优先，其次文件修改时间）
    collected.sort(key=lambda c: c.score, reverse=True)
    if target_biz:
        matched = [c for c in collected if c.biz == target_biz]
        others = [c for c in collected if c.biz != target_biz]
        ordered = matched + others
    else:
        ordered = collected
    return ordered[:want]
