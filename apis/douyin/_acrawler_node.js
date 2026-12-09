'use strict';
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
