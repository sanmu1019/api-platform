import logging
from urllib.parse import urlparse
from .base import VideoInfo, VideoSource, ImgInfo, VideoAuthor
from .kuaishou import KuaiShou
from .pipixia import PiPiXia
from .redbook import RedBook
from .weibo import WeiBo
from .xigua import XiGua
from .acfun import AcFun
from core.netsecurity import check_public_url

logger = logging.getLogger(__name__)

video_source_info_mapping = {
    VideoSource.KuaiShou: {
        "domain_list": ["v.kuaishou.com", "www.kuaishou.com"],
        "parser": KuaiShou,
    },
    VideoSource.PiPiXia: {
        "domain_list": ["h5.pipix.com", "www.pipix.com"],
        "parser": PiPiXia,
    },
    VideoSource.RedBook: {
        "domain_list": ["www.xiaohongshu.com", "xhslink.com", "xhslink.cn"],
        "parser": RedBook,
    },
    VideoSource.WeiBo: {
        "domain_list": ["weibo.com", "weibo.cn", "m.weibo.cn"],
        "parser": WeiBo,
    },
    VideoSource.XiGua: {
        "domain_list": ["v.ixigua.com", "www.ixigua.com"],
        "parser": XiGua,
    },
    VideoSource.AcFun: {
        "domain_list": ["www.acfun.cn", "m.acfun.cn"],
        "parser": AcFun,
    },
}


def _is_domain_match(url: str, domain_list: list[str]) -> bool:
    """严格校验URL的hostname是否在域名列表里"""
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        if not hostname:
            return False
        hostname = hostname.lower()
        for domain in domain_list:
            domain = domain.lower()
            if hostname == domain or hostname.endswith("." + domain):
                return True
        return False
    except Exception:
        return False


async def _parse_with_ytdlp(share_url: str) -> VideoInfo:
    """用 yt-dlp 通用解析。YtDlpParser 懒加载，避免 yt-dlp 未安装时拖垮整个模块。"""
    try:
        from .ytdlp import YtDlpParser
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("yt-dlp 兜底解析不可用") from exc
    return await YtDlpParser().parse_share_url(share_url)


async def parse_video_share_url(share_url: str) -> VideoInfo:
    if not check_public_url(share_url, resolve_dns=False)[0]:
        raise ValueError("只允许解析公网 HTTP/HTTPS 链接")
    source = ""
    for item_source, item_source_info in video_source_info_mapping.items():
        if _is_domain_match(share_url, item_source_info["domain_list"]):
            source = item_source
            break

    # 优先用专用解析器；失败（平台改版/风控）则回退 yt-dlp 通用解析，
    # 这样被废的爬虫有机会被持续维护的 yt-dlp 救回，而不是直接 500。
    if source:
        url_parser = video_source_info_mapping[source]["parser"]
        try:
            return await url_parser().parse_share_url(share_url)
        except Exception as dedicated_err:
            logger.warning(
                "平台 %s 专用解析失败，回退 yt-dlp: %s", source, type(dedicated_err).__name__
            )

    return await _parse_with_ytdlp(share_url)
