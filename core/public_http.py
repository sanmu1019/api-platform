"""Connect to the validated DNS addresses while keeping the original HTTP and TLS host."""
from __future__ import annotations

import asyncio
import http.client
import ipaddress
import socket
import time
import urllib.request

import httpcore
import httpx

from core.netsecurity import resolve_public_host


def _address_list(host: str) -> list[str]:
    allowed, _, addresses = resolve_public_host(host)
    if not allowed:
        raise ValueError("请求目标必须解析到公网地址")
    return addresses


class _PublicNetworkBackend(httpcore.AnyIOBackend):
    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        try:
            addresses = await asyncio.wait_for(asyncio.to_thread(_address_list, host), timeout)
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout("解析请求目标超时") from exc
        except ValueError as exc:
            raise httpcore.ConnectError(str(exc)) from exc

        error = httpcore.ConnectError("无法连接请求目标")
        for address in addresses:
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                raise httpcore.ConnectTimeout("连接请求目标超时")
            try:
                return await super().connect_tcp(address, port, remaining, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                error = exc
        raise error


class PublicAsyncHTTPTransport(httpx.AsyncHTTPTransport):
    def __init__(self):
        # Keep HTTPX's request and response adapter, replacing only its connection pool.
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            network_backend=_PublicNetworkBackend(),
        )


def _connect_public(address, timeout, source_address=None):
    host, port = address
    deadline = time.monotonic() + timeout
    addresses = _address_list(host)
    error = OSError("无法连接请求目标")
    for ip in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("连接请求目标超时")
        family = socket.AF_INET6 if ipaddress.ip_address(ip).version == 6 else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.settimeout(remaining)
            if source_address:
                sock.bind(source_address)
            sock.connect((ip, port))
            return sock
        except OSError as exc:
            sock.close()
            error = exc
    raise error


class _PublicConnection:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect_public


class _PublicHTTPConnection(_PublicConnection, http.client.HTTPConnection):
    pass


class _PublicHTTPSConnection(_PublicConnection, http.client.HTTPSConnection):
    pass


class PublicHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PublicHTTPConnection, req)


class PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PublicHTTPSConnection, req, context=self._context)
