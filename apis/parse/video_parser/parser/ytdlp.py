import asyncio
import concurrent.futures
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import urllib.request
import urllib.response
import zlib
from dataclasses import asdict
from urllib.parse import urlsplit

import yt_dlp
from yt_dlp.networking._urllib import RedirectHandler, UrllibRH
from yt_dlp.networking.exceptions import RequestError

from core.netsecurity import check_public_url
from core.public_http import PublicHTTPHandler, PublicHTTPSHandler
from .base import BaseParser, ImgInfo, VideoAuthor, VideoInfo, VideoParseBusy, VideoParseTimeout


_WORK_TIMEOUT = 20
_BODY_LIMIT = 8 * 1024 * 1024
_RESULT_LIMIT = 256 * 1024
_WORKERS = concurrent.futures.ThreadPoolExecutor(max_workers=2)
_SLOTS = threading.BoundedSemaphore(2)
_PROJECT_ROOT = Path(__file__).resolve().parents[4]


def _validate_url(url: str) -> None:
    if not check_public_url(url, resolve_dns=False)[0] or urlsplit(url).port not in {None, 80, 443}:
        raise RequestError("视频源仅允许公网 HTTP/HTTPS 链接及标准端口")


class _PublicRedirectHandler(RedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _LimitedResponseHandler(urllib.request.BaseHandler):
    def http_response(self, req, response):
        with response:
            body = response.read(_BODY_LIMIT + 1)
            if len(body) > _BODY_LIMIT:
                raise RequestError("视频源响应过大")
            encoding = (response.headers.get("Content-Encoding") or "identity").lower().strip()
            if body and encoding in {"gzip", "deflate"}:
                window = zlib.MAX_WBITS + 16 if encoding == "gzip" else zlib.MAX_WBITS
                try:
                    decoder = zlib.decompressobj(window)
                    body = decoder.decompress(body, _BODY_LIMIT + 1)
                except zlib.error as exc:
                    raise RequestError("视频源响应压缩格式无效") from exc
                if len(body) > _BODY_LIMIT or not decoder.eof:
                    raise RequestError("视频源响应过大或不完整")
                del response.headers["Content-Encoding"]
                if "Content-Length" in response.headers:
                    response.headers.replace_header("Content-Length", str(len(body)))
            elif body and encoding != "identity":
                raise RequestError("视频源响应压缩格式不受支持")
            result = urllib.response.addinfourl(io.BytesIO(body), response.headers, response.url, response.code)
            result.msg = response.msg
            return result

    https_response = http_response


class _PublicUrllibRH(UrllibRH):
    _SUPPORTED_URL_SCHEMES = ("http", "https")
    _SUPPORTED_PROXY_SCHEMES = ()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._remaining_requests = 24

    def _create_instance(self, proxies, cookiejar, legacy_ssl_support=None):
        context = self._make_sslcontext(legacy_ssl_support=legacy_ssl_support)
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), PublicHTTPHandler(), PublicHTTPSHandler(context=context),
            urllib.request.HTTPCookieProcessor(cookiejar), _PublicRedirectHandler(), _LimitedResponseHandler(),
        )
        opener.addheaders = []
        return opener

    def _prepare_headers(self, request, headers):
        headers["Accept-Encoding"] = "identity"

    def _send(self, request):
        _validate_url(request.url)
        if self._remaining_requests <= 0:
            raise RequestError("视频源请求次数超出限制")
        self._remaining_requests -= 1
        return super()._send(request)


class _PublicYoutubeDL(yt_dlp.YoutubeDL):
    def build_request_director(self, handlers, preferences=None):
        return super().build_request_director([_PublicUrllibRH])


class YtDlpParser(BaseParser):
    async def parse_share_url(self, share_url: str) -> VideoInfo:
        if not _SLOTS.acquire(blocking=False):
            raise VideoParseBusy("视频解析繁忙，请稍后重试")
        try:
            future = _WORKERS.submit(self._run_worker, share_url)
        except BaseException:
            _SLOTS.release()
            raise
        # A cancelled HTTP request keeps its slot until the worker has exited.
        future.add_done_callback(lambda _: _SLOTS.release())
        return await asyncio.wrap_future(future)

    @staticmethod
    def _run_worker(share_url: str) -> VideoInfo:
        try:
            result = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", __spec__.name],
                cwd=_PROJECT_ROOT,
                env={**os.environ, "YTDLP_NO_PLUGINS": "1"},
                input=share_url,
                encoding="utf-8",
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=_WORK_TIMEOUT,
                check=True,
            )
        except subprocess.TimeoutExpired:
            raise VideoParseTimeout("视频源响应超时") from None
        except subprocess.CalledProcessError:
            raise ValueError("无法解析该链接") from None
        data = json.loads(result.stdout)
        data["author"] = VideoAuthor(**data["author"])
        data["images"] = [ImgInfo(**image) for image in data["images"]]
        return VideoInfo(**data)

    @staticmethod
    def _parse_sync(share_url: str) -> VideoInfo:
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            "playlistend": 1,
            "socket_timeout": 5,
            "retries": 0,
            "extractor_retries": 0,
            "proxy": "",
            "js_runtimes": {},
        }

        _validate_url(share_url)
        with _PublicYoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(share_url, download=False)
        if not isinstance(info, dict):
            raise ValueError("视频源未返回可用信息")

        # 提取视频地址（选最好的格式）
        video_url = ""
        formats = info.get("formats", [])
        if formats:
            # 找最好的 mp4 格式
            best = None
            for f in reversed(formats):
                if f.get("ext") == "mp4" and f.get("url"):
                    best = f
                    break
            if not best:
                best = formats[-1]
            video_url = best.get("url", "")

        if not video_url:
            video_url = info.get("url", "")

        # 提取封面
        cover_url = info.get("thumbnail", "")

        # 提取标题
        title = info.get("title", "")

        # 提取作者
        author_name = info.get("uploader", "") or info.get("channel", "")
        author_avatar = info.get("uploader_avatar", "") or info.get("channel_avatar", "")

        # 提取图片（图集）
        images = []
        if info.get("images"):
            for img in info["images"]:
                if isinstance(img, dict) and img.get("url"):
                    images.append(ImgInfo(url=img["url"]))
        elif info.get("thumbnails"):
            for img in info["thumbnails"]:
                if isinstance(img, dict) and img.get("url"):
                    images.append(ImgInfo(url=img["url"]))

        if not video_url and not images:
            raise ValueError("视频源未返回可用媒体")
        return VideoInfo(
            video_url=video_url,
            cover_url=cover_url,
            title=title,
            images=images,
            author=VideoAuthor(
                name=author_name,
                avatar=author_avatar,
            ),
        )

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        raise NotImplementedError("yt-dlp通用解析器暂不支持直接解析视频ID")


if __name__ == "__main__":
    try:
        output = json.dumps(asdict(YtDlpParser._parse_sync(sys.stdin.read(8193))))
        if len(output) > _RESULT_LIMIT:
            raise ValueError("视频解析结果过大")
    except Exception:
        sys.exit(1)
    sys.stdout.write(output)
