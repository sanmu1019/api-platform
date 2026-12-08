from __future__ import annotations

import asyncio
import gzip
import io
import json
import sqlite3
import subprocess
import urllib.response
from contextlib import closing
from email.message import Message
from types import SimpleNamespace
from urllib.parse import quote

import httpcore
import pytest
from fastapi.testclient import TestClient
from yt_dlp.networking.exceptions import RequestError

from apis.douyin import ac_sign, render_api, service
from apis.parse.video_parser import parser
from apis.parse.video_parser.parser import ytdlp
from core import public_http
from core.config import settings
from core.database import init_db
from main import create_app


@pytest.fixture
def client():
    init_db()
    with TestClient(create_app()) as client:
        yield client


def test_douyin_errors_omit_proxy_credentials(client, monkeypatch):
    proxy = "http://example-user:example-password@proxy.example:8080"
    monkeypatch.setattr(settings, "douyin_proxy", proxy)
    url = "https://www.douyin.com/video/12345678901"
    monkeypatch.setattr(service, "_fetch", lambda *a, **k: service.FetchResult(url, final_url=url, status=200))
    monkeypatch.setattr(render_api, "fetch_render_aweme", lambda *a, **k: (None, proxy))
    monkeypatch.setattr(service.detail_api, "fetch_aweme_detail", lambda *a, **k: (None, proxy))

    for headers in ({}, {"Api-Key": "test123"}):
        response = client.get("/api/douyin/parse", params={"url": url, "debug": True}, headers=headers)
        assert response.status_code == 400
        assert "example-password" not in response.text
        debug = response.json()["detail"].get("debug")
        if headers:
            assert debug["proxy_enabled"] is True
            assert debug["render_failed"] is True
        else:
            assert debug is None

    monkeypatch.setattr(settings, "environment", "production")
    response = client.get(
        "/api/douyin/parse", params={"url": url, "debug": True}, headers={"Api-Key": "test123"}
    )
    assert response.status_code == 400
    assert "debug" not in response.json()["detail"]
    response = client.get(
        "/api/douyin/parse", params={"url": url, "probe": True}, headers={"Api-Key": "test123"}
    )
    assert response.status_code == 403


def test_douyin_body_validates_flags_and_timeout(client, monkeypatch):
    def parse(text, timeout, debug):
        return {"debug": debug, "timeout": timeout}

    monkeypatch.setattr("apis.douyin.route.parse_douyin", parse)
    endpoint = "/api/douyin/parse?debug=true"
    body = {"url": "https://www.douyin.com/video/12345678901", "debug": "false", "probe": "false"}
    headers = {"Api-Key": "test123"}
    assert client.post(endpoint, json=body, headers=headers).json()["data"]["debug"] is False
    for timeout in (None, "invalid", 21, "nan"):
        assert client.post(endpoint, json={**body, "timeout": timeout}, headers=headers).status_code == 400


def test_render_data_uses_nonce_signature_and_limited_retries(monkeypatch):
    monkeypatch.setattr(render_api._rate_limiter, "acquire", lambda: None)
    monkeypatch.setattr(render_api, "sign_ac", lambda nonce, ua: "signature-for-" + nonce)
    detail = {"awemeId": "12345678901", "desc": "测试"}
    html = f'<script id="RENDER_DATA" type="application/json">{quote(json.dumps({"app": {"videoDetail": detail}}))}</script>'
    state = {"sessions": 0, "closed": 0}

    class FakeSession:
        def get(self, url, **kwargs):
            assert kwargs["allow_redirects"] is False
            if url == render_api.HOME_URL:
                headers = {} if state["sessions"] == 1 else {"Set-Cookie": "__ac_nonce=nonce; Secure"}
                return SimpleNamespace(status_code=200, cookies={}, headers=headers)
            assert kwargs["headers"]["Cookie"] == "__ac_nonce=nonce; __ac_signature=signature-for-nonce"
            return SimpleNamespace(status_code=200, text=html)

        def close(self):
            state["closed"] += 1

    def session(timeout):
        state["sessions"] += 1
        return FakeSession()

    monkeypatch.setattr(render_api, "_new_session", session)
    assert render_api.fetch_render_aweme(detail["awemeId"]) == (detail, "")
    assert state == {"sessions": 2, "closed": 2}


def test_render_rate_limiter_waits_for_minimum_interval(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(render_api.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(render_api.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    limiter = render_api._RateLimiter(2.0)
    limiter.acquire()
    clock[0] += 0.5
    limiter.acquire()
    assert clock[0] == 12.0


def test_douyin_signer_uses_available_backend(monkeypatch):
    monkeypatch.setattr(ac_sign, "MiniRacer", object())

    def fail(*args):
        raise RuntimeError("engine unavailable")

    monkeypatch.setattr(ac_sign, "_sign_with_miniracer", fail)
    monkeypatch.setattr(ac_sign, "_node_available", lambda: True)
    monkeypatch.setattr(ac_sign, "_sign_with_node", lambda nonce, ua: (nonce, ua))
    assert ac_sign.sign_ac("nonce", "ua") == ("nonce", "ua")


def test_async_public_http_connects_to_validated_ip(monkeypatch):
    connected = []
    stream = object()

    async def connect(self, host, port, *args):
        connected.append((host, port))
        return stream

    def resolve(host):
        assert host == "media.example"
        return True, "", ["1.2.3.4"]

    monkeypatch.setattr(public_http, "resolve_public_host", resolve)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)
    assert asyncio.run(public_http._PublicNetworkBackend().connect_tcp("media.example", 443)) is stream
    assert connected == [("1.2.3.4", 443)]


def test_ytdlp_validates_each_redirect_before_connecting():
    policy = ytdlp._PublicRedirectHandler()
    with pytest.raises(RequestError):
        policy.redirect_request(None, None, 302, "Found", {}, "http://localhost/")
    with pytest.raises(RequestError):
        policy.redirect_request(None, None, 302, "Found", {}, "file:///example")


def test_ytdlp_uses_only_public_request_handler(monkeypatch):
    calls = []

    def reject(host):
        calls.append(host)
        return False, "test policy", []

    monkeypatch.setattr(public_http, "resolve_public_host", reject)
    with ytdlp._PublicYoutubeDL({"quiet": True, "proxy": ""}) as ydl:
        with pytest.raises(RequestError):
            ydl.urlopen("https://media.example/video")
    assert calls == ["media.example"]


def test_ytdlp_reads_and_limits_public_response(monkeypatch):
    html = b"<title>Example video</title>"
    compressed = gzip.compress(html)

    def open_page(self, request):
        headers = Message()
        headers["Content-Encoding"] = "gzip"
        headers["Content-Length"] = str(len(compressed))
        response = urllib.response.addinfourl(io.BytesIO(compressed), headers, request.full_url, 200)
        response.msg = "OK"
        return response

    monkeypatch.setattr(public_http.PublicHTTPSHandler, "https_open", open_page)
    with ytdlp._PublicYoutubeDL({"quiet": True, "proxy": ""}) as ydl:
        with ydl.urlopen("https://media.example/video") as response:
            assert response.read() == html
        monkeypatch.setattr(ytdlp, "_BODY_LIMIT", len(html) - 1)
        with pytest.raises(RequestError, match="过大"):
            ydl.urlopen("https://media.example/video")


def test_ytdlp_fallback_and_timeout(client, monkeypatch):
    class FailedParser:
        async def parse_share_url(self, url):
            raise RuntimeError("internal details")

    monkeypatch.setitem(parser.video_source_info_mapping[parser.VideoSource.PiPiXia], "parser", FailedParser)
    result = {
        "video_url": "https://media.example/video.mp4", "cover_url": "", "title": "test",
        "author": {"name": "author"}, "images": [],
    }
    monkeypatch.setattr(ytdlp.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=json.dumps(result)))
    url = "https://h5.pipix.com/share"
    assert client.get("/api/parse/video", params={"url": url}).json()["data"]["video_url"] == result["video_url"]

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(ytdlp.subprocess, "run", timeout)
    assert client.get("/api/parse/video", params={"url": url}).status_code == 504


def test_database_backup_includes_live_wal(client, monkeypatch, tmp_path):
    source_path = tmp_path / "source.sqlite3"
    monkeypatch.setattr(settings, "database_path", str(source_path))
    init_db()
    with closing(sqlite3.connect(source_path)) as source:
        source.execute("PRAGMA wal_autocheckpoint=0")
        source.execute("CREATE TABLE audit_marker (value TEXT)")
        source.execute("INSERT INTO audit_marker VALUES ('recent transaction')")
        source.commit()
        assert source_path.with_name("source.sqlite3-wal").stat().st_size > 0
        response = client.get(
            f"{settings.normalized_admin_path}/backup/database", headers={"Admin-Token": settings.admin_token}
        )
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    copy = tmp_path / "downloaded.sqlite3"
    copy.write_bytes(response.content)
    with closing(sqlite3.connect(copy)) as snapshot:
        assert snapshot.execute("SELECT value FROM audit_marker").fetchone() == ("recent transaction",)


def test_custom_html_escapes_values_and_hides_credentials(client, monkeypatch):
    from apis.dynamic import route

    monkeypatch.setattr(route, "_api_detail", lambda slug: {
        "name": slug, "method": "GET", "response_type": "html", "status_code": 200,
        "response_body": "<p>{{query.name}}|{{headers.api-key}}|{{headers.cookie}}|{{headers.authorization}}</p>",
    })
    monkeypatch.setattr(settings, "require_api_key", True)
    url = "/api/custom/escape-test"
    assert client.get(url).status_code == 401
    response = client.get(url, params={"name": "<example>"}, headers={
        "Api-Key": "test123", "Cookie": "sensitive-cookie", "Authorization": "sensitive-header",
    })
    assert response.status_code == 200
    assert response.text == "<p>&lt;example&gt;|||</p>"
    assert response.headers["Content-Security-Policy"].startswith("sandbox;")


def test_media_limit_counts_versioned_aliases_together(monkeypatch):
    monkeypatch.setattr(settings, "media_rate_limit_per_minute", 1)
    init_db()
    with TestClient(create_app()) as client:
        assert client.get("/api/bilibili/proxy?bvid=invalid").status_code == 400
        assert client.get("/api/v1/bilibili/proxy?bvid=invalid").status_code == 429
        assert client.get("/health").status_code == 200
