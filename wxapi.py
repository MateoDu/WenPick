"""微信公众号历史文章接口客户端（profile_ext / getmsg）。"""
from __future__ import annotations

import html
import json
import random
import time
from urllib.parse import parse_qs, urlparse

import requests

BASE_URL = "https://mp.weixin.qq.com/mp/profile_ext"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)

RET_MESSAGES = {
    -3: "会话已失效（no session），密钥过期，请重新在微信里打开该公众号的一篇文章后获取密钥",
    -6: "频率限制或参数校验失败，请稍后再试",
    -8: "请求异常，请稍后再试",
}


class WxApiError(Exception):
    def __init__(self, message: str, ret: int | None = None, errmsg: str = ""):
        super().__init__(message)
        self.ret = ret
        self.errmsg = errmsg


class WxClient:
    def __init__(self, uin: str, key: str, pass_ticket: str, biz: str, timeout: int = 25):
        self.uin = uin
        self.key = key
        self.pass_ticket = pass_ticket
        self.biz = biz
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": UA,
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": "https://mp.weixin.qq.com/",
        })

    # ---------- 底层请求 ----------
    def _params(self, action: str, **extra) -> dict:
        params = {
            "action": action,
            "__biz": self.biz,
            "f": "json",
            "scene": 124,
            "uin": self.uin,
            "key": self.key,
            "pass_ticket": self.pass_ticket,
            "wxtoken": "",
            "appmsg_token": "",
            "x5": 0,
        }
        params.update(extra)
        return params

    def _get_text(self, action: str, **extra) -> str:
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                resp = self.session.get(BASE_URL, params=self._params(action, **extra),
                                        timeout=self.timeout)
                resp.raise_for_status()
                return resp.text
            except Exception as e:  # noqa: BLE001
                last_err = e
                time.sleep(1.2 * (attempt + 1) + random.random())
        raise WxApiError(f"网络请求失败：{last_err}")

    def _get_json(self, action: str, **extra) -> dict:
        text = self._get_text(action, **extra)
        if not text.lstrip().startswith("{"):
            hint = ""
            if "环境异常" in text or "verify" in text.lower():
                hint = "微信要求环境验证，请在微信客户端重新打开该公众号文章后重试"
            raise WxApiError(f"返回了非 JSON 内容（可能触发风控）{hint}", errmsg=text[:120])
        data = json.loads(text)
        ret = data.get("ret")
        if ret not in (0, None):
            msg = RET_MESSAGES.get(ret, f"接口返回错误 ret={ret}")
            raise WxApiError(f"{msg}（errmsg={data.get('errmsg', '')}）", ret=ret,
                             errmsg=data.get("errmsg", ""))
        return data

    # ---------- 业务接口 ----------
    def get_home_html(self) -> str:
        return self._get_text("home")

    def nickname(self) -> str:
        """从公众号主页 HTML 中解析昵称。"""
        try:
            text = self.get_home_html()
        except Exception:  # noqa: BLE001
            return ""
        import re
        patterns = [
            r'var\s+nickname\s*=\s*"([^"]+)"',
            r'nickname\s*=\s*"([^"]+)"',
            r'<strong class="profile_nickname">([^<]+)</strong>',
            r'<span class="profile_nickname">([^<]+)</span>',
        ]
        for pat in patterns:
            m = re.search(pat, text)
            if m:
                return html.unescape(m.group(1)).strip()
        return ""

    def getmsg(self, offset: int, count: int = 10) -> dict:
        return self._get_json("getmsg", offset=offset, count=count,
                              is_ok=1, f="json")

    def verify(self) -> bool:
        try:
            data = self.getmsg(0, 10)
            return "general_msg_list" in data
        except WxApiError:
            return False
        except Exception:  # noqa: BLE001
            return False


# ---------- 解析 ----------
def _norm_url(u: str) -> str:
    return html.unescape(u or "").replace("\\/", "/")


def _extract_mid_idx(url: str) -> tuple[str, str]:
    try:
        q = parse_qs(urlparse(url).query)
        return (q.get("mid") or [""])[0], (q.get("idx") or [""])[0]
    except ValueError:
        return "", ""


def parse_messages(msg_list: list[dict]) -> list[dict]:
    """把 general_msg_list.list 展开成文章行。"""
    rows: list[dict] = []
    for m in msg_list:
        comm = m.get("comm_msg_info") or {}
        ts = int(comm.get("datetime") or 0)
        app = m.get("app_msg_ext_info")
        if not app:
            continue
        entries = [(app, app.get("itemidx") or 1)]
        for sub in app.get("multi_app_msg_item_list") or []:
            entries.append((sub, sub.get("itemidx") or 1))
        for item, idx in entries:
            url = _norm_url(item.get("content_url", ""))
            mid, _ = _extract_mid_idx(url)
            rows.append({
                "mid": mid,
                "idx": str(idx),
                "title": html.unescape(item.get("title") or ""),
                "url": url,
                "author": html.unescape(item.get("author") or ""),
                "digest": html.unescape((item.get("digest") or "").strip()),
                "ts": ts,
            })
    return rows


def fetch_page(client: WxClient, offset: int, count: int = 10):
    """返回 (rows, can_continue, next_offset)。"""
    data = client.getmsg(offset, count)
    msg_list = json.loads(data.get("general_msg_list") or '{"list":[]}').get("list", [])
    rows = parse_messages(msg_list)
    return rows, bool(data.get("can_msg_continue")), int(data.get("next_offset", offset + count))


def extract_biz_from_url(session: requests.Session, article_url: str) -> str:
    """从文章链接（或文章页面 HTML）中提取 __biz。"""
    q = parse_qs(urlparse(article_url).query)
    biz = (q.get("__biz") or [""])[0]
    if biz:
        return biz

    import re
    resp = session.get(article_url, headers={"User-Agent": UA}, timeout=25)
    resp.raise_for_status()
    text = resp.text
    for pat in (r'var\s+biz\s*=\s*"([^"]+)"', r'biz\s*=\s*"([^"]+)"',
                r"var\s+biz\s*=\s*'([^']+)'", r'window\.biz\s*=\s*(.*)?'):
        m = re.search(pat, text)
        if m:
            return m.group(1).strip().strip("\"'")
    raise WxApiError("未能从链接或页面中提取 __biz，请确认是公众号文章链接")
