from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError

from core.config import settings
from core.depends import verify_api_key
from .service import DouyinParseError, parse_douyin, probe_douyin

router = APIRouter(prefix="/api/douyin", tags=["douyin"])


class DouyinOptions(BaseModel):
    url: str | None = None
    text: str | None = None
    debug: bool = False
    probe: bool = False
    timeout: float = Field(default=6.0, ge=2.0, le=20.0)


@router.api_route("/parse", methods=["GET", "POST"], name="douyin_parse")
def douyin_parse(
    verified_key: Annotated[str, Depends(verify_api_key)],
    url: str | None = Query(default=None, description="抖音分享链接或包含链接的文本"),
    debug: bool = Query(default=False, description="解析失败时返回页面诊断信息"),
    probe: bool = Query(default=False, description="只探测短链跳转和页面摘要，不强制解析视频数据"),
    timeout: float = Query(default=6.0, ge=2.0, le=20.0, description="服务端请求抖音的超时时间，秒"),
    payload: dict[str, Any] | None = Body(default=None),
) -> dict:
    try:
        options = DouyinOptions.model_validate(
            {"debug": debug, "probe": probe, "timeout": timeout, **(payload or {})}
        )
    except ValidationError:
        raise HTTPException(status_code=400, detail="抖音解析请求参数无效") from None

    can_diagnose = not settings.is_production and verified_key != "public"
    if options.probe and not can_diagnose:
        raise HTTPException(status_code=403, detail="探测功能需要开发环境和有效 Api-Key")
    debug = options.debug and can_diagnose
    text = options.url or options.text or url

    if not text:
        raise HTTPException(status_code=400, detail="请提供 url 或 text")

    try:
        if options.probe:
            data = probe_douyin(text, timeout=options.timeout)
        else:
            data = parse_douyin(text, timeout=options.timeout, debug=debug)
    except DouyinParseError as exc:
        detail: dict[str, Any] = {"message": str(exc)}
        if debug or options.probe:
            detail["debug"] = exc.debug
        raise HTTPException(status_code=400, detail=detail) from exc

    return {
        "code": 200,
        "msg": "success",
        "data": data,
    }
