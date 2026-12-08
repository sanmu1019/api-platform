"""抖音 __ac_signature 生成。

抖音对官方详情接口加了 Argus/uifid 安全门槛：必须先走 `acrawler`
（主链路）做安全握手建立会话身份，否则光靠 a_bogus + ttwid 调详情接口
会被 403 封死（见 detail_api.py 的历史 403「Uifid Not Found」）。

本模块移植自参考项目 BEelzebub594/DouyinParser（v1.3.0）：访问 douyin.com
首页拿 `__ac_nonce`，用 acrawler.js 生成 `__ac_signature`，再带这两个
Cookie 请求作品页从 RENDER_DATA 取数据。

引擎优先级：
1. py_mini_racer（与参考项目一致，纯 Python 嵌入 V8）—— 若已安装优先用；
2. node（本机自带即可，最稳的兜底）—— 通过子进程跑 acrawler.js。

acrawler.js 请勿删除，sign_ac 依赖它。
"""

from __future__ import annotations

import json
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

_ACRAWLER_JS = Path(__file__).with_name("acrawler.js")
_NODE_WRAPPER = Path(__file__).with_name("_acrawler_node.js")

# 与参考项目完全一致的浏览器环境垫片，供 py_mini_racer / node 复用。
_SHIM = """
var global = globalThis, window = globalThis, self = globalThis;
var noop = function () {};
var mem = {};
globalThis.console = { log: noop, warn: noop, error: noop, info: noop, debug: noop };
globalThis.setTimeout = function () { return 0; };
globalThis.clearTimeout = function () {};
globalThis.setInterval = function () { return 0; };
globalThis.clearInterval = function () {};
globalThis.document = {
    cookie: "", referrer: "",
    createElement: function () { return { getContext: function () { return null; }, style: {} }; },
    addEventListener: noop, removeEventListener: noop,
    documentElement: { style: {} }, body: { appendChild: noop, style: {} },
    getElementById: function () { return null; }, querySelector: function () { return null; }
};
globalThis.navigator = {
    userAgent: %(ua)s, platform: "Win32", language: "zh-CN", languages: ["zh-CN"],
    hardwareConcurrency: 8, webdriver: false, plugins: [], mimeTypes: [], cookieEnabled: true
};
globalThis.location = {
    protocol: "https:", href: "https://www.douyin.com/", host: "www.douyin.com",
    hostname: "www.douyin.com", pathname: "/", origin: "https://www.douyin.com",
    reload: noop, search: "", hash: ""
};
globalThis.localStorage = {
    getItem: function (k) { return mem[k] || null; },
    setItem: function (k, v) { mem[k] = String(v); },
    removeItem: function (k) { delete mem[k]; }
};
globalThis.sessionStorage = { getItem: function () { return null; }, setItem: noop, removeItem: noop };
globalThis.screen = { width: 1536, height: 864 };
globalThis.performance = { timing: { navigationStart: Date.now() }, now: function () { return Date.now(); } };
globalThis.history = { length: 1 };
globalThis.Image = function () {};
globalThis.PluginArray = function () {};
globalThis.indexedDB = {};
globalThis.DOMException = Error;
globalThis.WebSocket = function () {};
globalThis.Request = function () {};
globalThis.Headers = function () {};
"""


try:  # 优先使用 py_mini_racer（与参考项目一致）
    from py_mini_racer import MiniRacer  # type: ignore
except Exception:  # pragma: no cover - 兜底由 node 承担
    MiniRacer = None  # type: ignore


@lru_cache(maxsize=1)
def _acrawler_source() -> str:
    return _ACRAWLER_JS.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _node_available() -> bool:
    if _NODE_WRAPPER.exists():
        return True
    try:
        subprocess.run(
            ["node", "--version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return True
    except (FileNotFoundError, OSError):
        return False


def _ensure_node_wrapper() -> None:
    if _NODE_WRAPPER.exists():
        return
    _NODE_WRAPPER.write_text(_NODE_WRAPPER_SOURCE, encoding="utf-8")


def sign_ac(nonce: str, user_agent: str) -> str:
    """生成抖音 __ac_signature。优先 py_mini_racer，失败回退 node。"""
    if MiniRacer is not None:
        try:
            return _sign_with_miniracer(nonce, user_agent)
        except Exception:
            # 不应崩，继续尝试 node 兜底
            pass
    if _node_available():
        return _sign_with_node(nonce, user_agent)
    raise RuntimeError("生成 __ac_signature 失败：未找到 py_mini_racer 且本机无 node")


def _sign_with_miniracer(nonce: str, user_agent: str) -> str:
    ctx = MiniRacer()
    ctx.eval(_SHIM % {"ua": json.dumps(user_agent)})
    ctx.eval(_acrawler_source())
    ctx.eval("byted_acrawler.init({aid:99999999,dfp:0})")
    signature = ctx.eval("byted_acrawler.sign('', %s)" % json.dumps(nonce))
    if not isinstance(signature, str) or len(signature) < 40:
        raise RuntimeError("抖音 __ac_signature 生成失败")
    return signature


def _sign_with_node(nonce: str, user_agent: str) -> str:
    _ensure_node_wrapper()
    proc = subprocess.run(
        ["node", str(_NODE_WRAPPER), nonce, user_agent],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"node 生成 __ac_signature 失败: {proc.stderr.decode('utf-8', 'replace')[:300]}"
        )
    signature = proc.stdout.decode("utf-8", "replace").strip()
    if len(signature) < 40:
        raise RuntimeError("node 生成的 __ac_signature 异常（长度不足）")
    return signature


# node 兜底运行器：在独立 vm 上下文里加载 acrawler.js，避免污染 Node 全局。
_NODE_WRAPPER_SOURCE = r"""'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const nonce = process.argv[2] || '';
const ua = process.argv[3] || '';

const acrawlerPath = path.join(__dirname, 'acrawler.js');
const src = fs.readFileSync(acrawlerPath, 'utf8');

const mem = {};
const sandbox = {
  console: console,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  setInterval: setInterval,
  clearInterval: clearInterval,
  noop: function () {},
};
sandbox.window = sandbox;
sandbox.self = sandbox;
sandbox.global = sandbox;
sandbox.globalThis = sandbox;
sandbox.document = {
  cookie: '', referrer: '',
  createElement: function () { return { getContext: function () { return null; }, style: {} }; },
  addEventListener: sandbox.noop, removeEventListener: sandbox.noop,
  documentElement: { style: {} }, body: { appendChild: sandbox.noop, style: {} },
  getElementById: function () { return null; }, querySelector: function () { return null; }
};
sandbox.navigator = {
  userAgent: ua, platform: 'Win32', language: 'zh-CN', languages: ['zh-CN'],
  hardwareConcurrency: 8, webdriver: false, plugins: [], mimeTypes: [], cookieEnabled: true
};
sandbox.location = {
  protocol: 'https:', href: 'https://www.douyin.com/', host: 'www.douyin.com',
  hostname: 'www.douyin.com', pathname: '/', origin: 'https://www.douyin.com',
  reload: sandbox.noop, search: '', hash: ''
};
sandbox.localStorage = {
  getItem: function (k) { return mem[k] || null; },
  setItem: function (k, v) { mem[k] = String(v); },
  removeItem: function (k) { delete mem[k]; }
};
sandbox.sessionStorage = { getItem: function () { return null; }, setItem: sandbox.noop, removeItem: sandbox.noop };
sandbox.screen = { width: 1536, height: 864 };
sandbox.performance = { timing: { navigationStart: Date.now() }, now: function () { return Date.now(); } };
sandbox.history = { length: 1 };
sandbox.Image = function () {};
sandbox.PluginArray = function () {};
sandbox.indexedDB = {};
sandbox.DOMException = Error;
sandbox.WebSocket = function () {};
sandbox.Request = function () {};
sandbox.Headers = function () {};

vm.createContext(sandbox);
try {
  vm.runInContext(src, sandbox, { filename: 'acrawler.js' });
  vm.runInContext("byted_acrawler.init({aid:99999999,dfp:0});", sandbox);
  const sig = vm.runInContext("byted_acrawler.sign('', " + JSON.stringify(nonce) + ");", sandbox);
  if (typeof sig !== 'string' || sig.length < 40) {
    process.stderr.write('SIGN_FAIL: signature too short\n');
    process.exit(1);
  }
  process.stdout.write(sig);
} catch (e) {
  process.stderr.write('SIGN_ERROR: ' + (e && e.message ? e.message : String(e)) + '\n');
  process.exit(2);
}
"""
