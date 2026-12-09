from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query

from core.depends import verify_api_key
from .video_parser.parser import parse_video_share_url
from .video_parser.parser.base import VideoParseBusy, VideoParseTimeout

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/parse", tags=["parse"], dependencies=[Depends(verify_api_key)])


@router.get("/video", name="video_parse")
async def video_parse(url: str = Query(..., max_length=8192, description="短视频分享链接，支持皮皮虾、小红书等")):
    """通用短视频无水印解析，支持皮皮虾、小红书等平台。"""
    try:
        video_info = await parse_video_share_url(url)
        return {
            "code": 200,
            "msg": "success",
            "data": {
                "title": video_info.title,
                "video_url": video_info.video_url,
                "cover_url": video_info.cover_url,
                "music_url": video_info.music_url,
                "author": {
                    "uid": video_info.author.uid,
                    "name": video_info.author.name,
                    "avatar": video_info.author.avatar,
                },
                "images": [{"url": img.url, "live_photo_url": img.live_photo_url} for img in video_info.images],
            },
        }
    except ValueError:
        raise HTTPException(status_code=400, detail="无法解析该链接，请确认链接有效") from None
    except VideoParseBusy:
        raise HTTPException(status_code=503, detail="视频解析繁忙，请稍后重试", headers={"Retry-After": "5"}) from None
    except VideoParseTimeout:
        raise HTTPException(status_code=504, detail="视频源响应超时") from None
    except Exception:
        logger.exception("视频解析失败")
        raise HTTPException(status_code=500, detail="视频解析失败，请稍后重试")
