"""抖音作品页 RENDER_DATA 解析（主链路）。

背景：抖音官方详情接口（detail_api.py）已被 Argus/uifid 安全门槛封死
（连续 403「Uifid Not Found」）。参考项目 BEelzebub594/DouyinParser v1.3.0
把下面这条路抬成主链路：

1. 访问 https://www.douyin.com/ 拿 __ac_nonce（由服务端下发的反爬挑战）；
2. 用 ac_sign.sign_ac(nonce, ua) 生成 __ac_signature（acrawler 安全握手）；
3. 带 ``__ac_nonce; __ac_signature`` 两个 Cookie 请求作品页
   ``/user/self?modal_id=<item_id>&showTab=like``；
4. 从页面内嵌的 RENDER_DATA（URL 编码的 JSON）里取 ``app.videoDetail``。

RENDER_DATA 解析失败时，调用方（service.parse_douyin）会回退到
detail_api.py 的官方接口。两条路都失败才视为真正解析失败。
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.parse
from typing import Any, Optional

import requests

from core.config import settings
from .ac_sign import sign_ac

logger = logging.getLogger(__name__)

HOME_URL = "https://www.douyin.com/"
RENDER_PAGE_URL = "https://www.douyin.com/user/self?modal_id={item_id}&showTab=like"
RENDER_DATA_RE = re.compile(
    r'<script id="RENDER_DATA" type="application/json">(.*?)</script>', re.S
)
DESKTOP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
NONCE_RE = re.compile(r"__ac_nonce=([^;]+)")

# —— 全局请求频率控制（比盲目重试重要得多）——
# 抖音风控是「风险评分累积」型：同一 IP 短时间内高密度请求几乎每次都判风险，
# 还会累积评分加重封禁。因此用进程内串行 + 最小间隔，避免多用户并发叠加打爆。
# 单脏 IP 下，降频/冷却比重试更有效；真正根治仍需干净的国内 IP 代理。
_MIN_REQUEST_INTERVAL = 2.0  # 任意两次抖音请求之间最小间隔（秒）
_NONCE_RETRIES = 2           # 最多尝试 2 次（首次 + 1 次冷却后重试），不再狂打


class _RateLimiter:
    """进程内串行 + 最小间隔，约束对抖音的请求密度。

    FastAPI 把同步路由放进线程池跑，多用户并发时会同时打抖音；
    这里用锁把请求串行化，并保证相邻两次请求间隔 ≥ min_interval，
    避免短时间高密度触发/加重风控。
    """

    def __init__(self, min_interval: float) -> None:
        self._lock = threading.Lock()
        self._last = 0.0
        self.min_interval = min_interval

    def acquire(self) -> None:
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()


_rate_limiter = _RateLimiter(_MIN_REQUEST_INTERVAL)


def _new_session(timeout: float) -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    session.headers.update({"User-Agent": DESKTOP_USER_AGENT})
    if settings.douyin_proxy:
        session.proxies = {"http": settings.douyin_proxy, "https": settings.douyin_proxy}
    return session


def _fetch_nonce(session: requests.Session, timeout: float) -> str:
    """访问首页，从 Set-Cookie 里取 __ac_nonce。"""
    _rate_limiter.acquire()  # 全局限频：控制对抖音的请求密度
    try:
        resp = session.get(HOME_URL, timeout=timeout, allow_redirects=False)
    except requests.RequestException as exc:
        raise RuntimeError(f"访问抖音首页失败：{type(exc).__name__}") from exc
    if resp.status_code != 200:
        raise RuntimeError(f"抖音首页返回状态码 {resp.status_code}")
    # requests 会把多次 Set-Cookie 聚合进 cookies jar
    nonce = resp.cookies.get("__ac_nonce")
    if not nonce:
        match = NONCE_RE.search(resp.headers.get("Set-Cookie", ""))
        nonce = match.group(1) if match else ""
    if not nonce:
        raise RuntimeError(
            "抖音首页未下发 __ac_nonce：服务器出口 IP 很可能被抖音风控"
            "（数据中心/机房 IP 常见），建议配置 douyin_proxy 使用干净的国内 IP 代理后重试"
        )
    return nonce


def _fetch_render_html(session: requests.Session, item_id: str, nonce: str, timeout: float) -> str:
    signature = sign_ac(nonce, DESKTOP_USER_AGENT)
    page_url = RENDER_PAGE_URL.format(item_id=item_id)
    _rate_limiter.acquire()  # 全局限频：控制对抖音的请求密度
    try:
        resp = session.get(
            page_url,
            headers={
                "Referer": "https://www.douyin.com/",
                "Cookie": f"__ac_nonce={nonce}; __ac_signature={signature}",
            },
            timeout=timeout,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"请求抖音作品页失败：{type(exc).__name__}") from exc
    if resp.status_code != 200:
        raise RuntimeError(f"抖音作品页返回状态码 {resp.status_code}")
    return resp.text


def _extract_video_detail(html: str) -> dict[str, Any]:
    match = RENDER_DATA_RE.search(html or "")
    if not match:
        raise RuntimeError("作品页未包含 RENDER_DATA（空壳页/风控）")
    try:
        data = json.loads(urllib.parse.unquote(match.group(1)))
        detail = data["app"]["videoDetail"]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(f"RENDER_DATA 解析失败：{exc}") from exc
    if not isinstance(detail, dict):
        raise RuntimeError("RENDER_DATA 未返回作品数据")
    return detail


def fetch_render_aweme(item_id: str, *, timeout: float = 6.0) -> tuple[Optional[dict[str, Any]], str]:
    """按 item_id 取 RENDER_DATA 里的 videoDetail 原始字典。返回 (detail, 失败原因)。

    整条链路（首页拿 nonce → 作品页 → 解析）任一环节失败，都换新 session 重试，
    最多 NONCE_RETRIES 次——用于对抗抖音对脏 IP 的概率性风控。
    """
    last_error = ""
    req_timeout = min(timeout, 5.0)  # 单次请求收敛，避免重试堆叠导致整体过慢
    for attempt in range(_NONCE_RETRIES):
        session = _new_session(req_timeout)
        try:
            # 1) 首页拿 nonce（概率性风控最常卡在这里）
            try:
                nonce = _fetch_nonce(session, req_timeout)
            except RuntimeError as exc:
                last_error = str(exc)
                if attempt < _NONCE_RETRIES - 1:
                    logger.info(
                        "[douyin] 首页 nonce 获取失败(尝试 %s/%s)，冷却后重试: %s",
                        attempt + 1, _NONCE_RETRIES, exc,
                    )
                    continue
                return None, last_error

            # 2) 带签名请求作品页
            try:
                html = _fetch_render_html(session, item_id, nonce, req_timeout)
            except RuntimeError as exc:
                last_error = str(exc)
                if attempt < _NONCE_RETRIES - 1:
                    logger.info(
                        "[douyin] 作品页请求失败(尝试 %s/%s)，冷却后重试: %s",
                        attempt + 1, _NONCE_RETRIES, exc,
                    )
                    continue
                return None, last_error

            # 3) 解析 RENDER_DATA
            try:
                return _extract_video_detail(html), ""
            except RuntimeError as exc:
                last_error = str(exc)
                if attempt < _NONCE_RETRIES - 1:
                    logger.info(
                        "[douyin] RENDER_DATA 解析失败(尝试 %s/%s)，冷却后重试: %s",
                        attempt + 1, _NONCE_RETRIES, exc,
                    )
                    continue
                return None, last_error
        finally:
            session.close()
    return None, last_error
