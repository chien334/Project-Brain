/**
 * Zero-dependency CDP browser automation, action logging, MP4 recording,
 * and test runner utilities for ProjectBrain QA (Node.js v24 ESM).
 */

import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

export const BASE_URL = 'http://192.168.80.70:8090';

const CHROME_BIN = '/usr/bin/google-chrome-stable';
const FFMPEG_BIN = '/usr/bin/ffmpeg';
const FFPROBE_BIN = '/usr/bin/ffprobe';

const SECRET_KEYS_RE = /pass(?:word|wd|code)?|secret|token|api[_-]?key|authorization|pin|passphrase/i;
const SECRET_SELECTOR_RE = /pass(?:word)?|secret|token|pin|passphrase/i;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function redactSecretValues(value) {
  if (Array.isArray(value)) {
    return value.map((item) => redactSecretValues(item));
  }
  if (value && typeof value === 'object') {
    if (typeof value.append === 'function' && typeof value.entries === 'function') {
      // URLSearchParams / FormData-like object
      try {
        const out = {};
        for (const [key, val] of value.entries()) {
          out[key] = SECRET_KEYS_RE.test(key) ? '***' : val;
        }
        return out;
      } catch (_) {
        // fall through to plain object handling
      }
    }
    const out = {};
    for (const [key, val] of Object.entries(value)) {
      out[key] = SECRET_KEYS_RE.test(key) ? '***' : redactSecretValues(val);
    }
    return out;
  }
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
      try {
        const parsed = JSON.parse(trimmed);
        if (parsed && typeof parsed === 'object') {
          return JSON.stringify(redactSecretValues(parsed));
        }
      } catch (_) {
        // not JSON, keep as-is
      }
    }
  }
  return value;
}

function keyDefinition(key) {
  const named = {
    Escape: { key: 'Escape', code: 'Escape', vk: 27 },
    Enter: { key: 'Enter', code: 'Enter', vk: 13, text: '\r' },
    Tab: { key: 'Tab', code: 'Tab', vk: 9 },
    Backspace: { key: 'Backspace', code: 'Backspace', vk: 8 },
    Delete: { key: 'Delete', code: 'Delete', vk: 46 },
    Insert: { key: 'Insert', code: 'Insert', vk: 45 },
    ArrowUp: { key: 'ArrowUp', code: 'ArrowUp', vk: 38 },
    ArrowDown: { key: 'ArrowDown', code: 'ArrowDown', vk: 40 },
    ArrowLeft: { key: 'ArrowLeft', code: 'ArrowLeft', vk: 37 },
    ArrowRight: { key: 'ArrowRight', code: 'ArrowRight', vk: 39 },
    Up: { key: 'ArrowUp', code: 'ArrowUp', vk: 38 },
    Down: { key: 'ArrowDown', code: 'ArrowDown', vk: 40 },
    Left: { key: 'ArrowLeft', code: 'ArrowLeft', vk: 37 },
    Right: { key: 'ArrowRight', code: 'ArrowRight', vk: 39 },
    Home: { key: 'Home', code: 'Home', vk: 36 },
    End: { key: 'End', code: 'End', vk: 35 },
    PageUp: { key: 'PageUp', code: 'PageUp', vk: 33 },
    PageDown: { key: 'PageDown', code: 'PageDown', vk: 34 },
    Space: { key: ' ', code: 'Space', vk: 32, text: ' ' },
    ' ': { key: ' ', code: 'Space', vk: 32, text: ' ' },
    Control: { key: 'Control', code: 'ControlLeft', vk: 17 },
    Shift: { key: 'Shift', code: 'ShiftLeft', vk: 16 },
    Alt: { key: 'Alt', code: 'AltLeft', vk: 18 },
    Meta: { key: 'Meta', code: 'MetaLeft', vk: 91 },
  };
  if (named[key]) return named[key];
  const fnMatch = /^F([1-9]|1[0-2])$/.exec(key);
  if (fnMatch) {
    const n = Number(fnMatch[1]);
    return { key, code: key, vk: 111 + n };
  }
  if (typeof key === 'string' && key.length === 1) {
    let code = '';
    if (/[a-z]/i.test(key)) code = `Key${key.toUpperCase()}`;
    else if (/[0-9]/.test(key)) code = `Digit${key}`;
    else if (key === '-') code = 'Minus';
    else if (key === '=') code = 'Equal';
    else if (key === ',') code = 'Comma';
    else if (key === '.') code = 'Period';
    else if (key === '/') code = 'Slash';
    else if (key === ';') code = 'Semicolon';
    else if (key === "'") code = 'Quote';
    else if (key === '[') code = 'BracketLeft';
    else if (key === ']') code = 'BracketRight';
    else if (key === '\\') code = 'Backslash';
    return {
      key,
      code,
      vk: key.toUpperCase().charCodeAt(0),
      text: key,
    };
  }
  return { key, code: key, vk: 0 };
}

export class CdpBrowser {
  constructor(wsUrl, options = {}) {
    this.wsUrl = wsUrl;
    this.port = options.port ?? null;
    this.width = options.width ?? 1440;
    this.height = options.height ?? 900;
    this.chromeProcess = options.chromeProcess ?? null;
    this.userDataDir = options.userDataDir ?? null;

    this.actionLog = [];
    this.activeSuite = null;
    this.activeTcId = null;
    this.currentUrl = 'about:blank';

    this.exceptions = [];
    this.consoleErrors = [];
    this.httpErrors = [];
    this._requestMethods = new Map();

    this._nextId = 1;
    this._pending = new Map();
    this._eventWaiters = new Map();
    this._closed = false;
    this._closing = false;
    this._closingPromise = null;
    this._recording = null;

    this._ws = new WebSocket(wsUrl);
    this._openPromise = new Promise((resolve, reject) => {
      let settled = false;
      this._ws.addEventListener('open', () => {
        if (settled) return;
        settled = true;
        resolve();
      });
      this._ws.addEventListener('error', (event) => {
        if (settled) return;
        settled = true;
        const message = event?.message || event?.error?.message || 'WebSocket connection error';
        reject(new Error(`CDP WebSocket error: ${message}`));
      });
      this._ws.addEventListener('close', () => {
        if (settled) return;
        settled = true;
        reject(new Error('CDP WebSocket closed before opening'));
      });
    });
    this._ws.addEventListener('message', (event) => this._handleMessage(event.data));
    this._ws.addEventListener('close', () => this._handleClose());
    this._ws.addEventListener('error', () => {
      // Runtime socket errors are surfaced through pending request rejections on close.
    });
  }

  async init() {
    await this._openPromise;
    for (const domain of ['Page', 'Runtime', 'Network', 'Log', 'DOM']) {
      await this.send(`${domain}.enable`);
    }
    // Emulation has no enable command in current Chrome CDP; setDeviceMetricsOverride
    // below activates the emulation state. Keep the attempt tolerant.
    try {
      await this.send('Emulation.enable');
    } catch (_) {
      // Ignore unknown method on Chrome builds without Emulation.enable.
    }
    await this.send('Network.setCacheDisabled', { cacheDisabled: true });
    await this.send('Emulation.setDeviceMetricsOverride', {
      width: this.width,
      height: this.height,
      deviceScaleFactor: 1,
      mobile: false,
    });
    return this;
  }

  _handleClose() {
    this._closed = true;
    for (const [id, pending] of this._pending) {
      clearTimeout(pending.timer);
      pending.reject(new Error(`CDP connection closed during ${pending.method}`));
      this._pending.delete(id);
    }
  }

  _handleMessage(rawData) {
    let text;
    if (typeof rawData === 'string') {
      text = rawData;
    } else if (rawData instanceof ArrayBuffer) {
      text = Buffer.from(rawData).toString('utf8');
    } else if (ArrayBuffer.isView(rawData)) {
      text = Buffer.from(rawData.buffer, rawData.byteOffset, rawData.byteLength).toString('utf8');
    } else {
      text = String(rawData);
    }

    let msg;
    try {
      msg = JSON.parse(text);
    } catch (_) {
      return;
    }

    if (Object.prototype.hasOwnProperty.call(msg, 'id')) {
      const pending = this._pending.get(msg.id);
      if (!pending) return;
      this._pending.delete(msg.id);
      clearTimeout(pending.timer);
      if (msg.error) {
        const err = new Error(
          `CDP ${pending.method} failed: ${msg.error.message || 'unknown error'} (${msg.error.code ?? 'unknown'})`
        );
        err.code = msg.error.code;
        err.data = msg.error.data;
        pending.reject(err);
      } else {
        pending.resolve(msg.result ?? {});
      }
      return;
    }

    if (msg.method) {
      const waiters = this._eventWaiters.get(msg.method);
      if (waiters && waiters.size) {
        for (const waiter of [...waiters]) {
          waiter(msg.params || {});
        }
      }
      this._onEvent(msg.method, msg.params || {});
    }
  }

  _onEvent(method, params) {
    if (method === 'Runtime.exceptionThrown') {
      const details = params.exceptionDetails || {};
      const exception = details.exception || {};
      this.exceptions.push({
        ts: Date.now(),
        text: exception.description || details.text || 'Uncaught exception',
        url: details.url || params.url || '',
        lineNumber: details.lineNumber ?? null,
        columnNumber: details.columnNumber ?? null,
      });
      return;
    }

    if (method === 'Runtime.consoleAPICalled') {
      if (params.type === 'error' || params.type === 'assert') {
        const parts = (params.args || []).map((arg) => {
          if (arg.value !== undefined) {
            return typeof arg.value === 'string' ? arg.value : JSON.stringify(arg.value);
          }
          return arg.description || arg.unserializableValue || String(arg.type || '');
        });
        this.consoleErrors.push({
          ts: Date.now(),
          type: params.type,
          text: parts.join(' '),
          stackTrace: params.stackTrace || null,
        });
      }
      return;
    }

    if (method === 'Log.entryAdded') {
      const entry = params.entry || {};
      if (entry.level === 'error') {
        this.consoleErrors.push({
          ts: Date.now(),
          type: 'log',
          source: entry.source || '',
          text: entry.text || '',
          url: entry.url || '',
          lineNumber: entry.lineNumber ?? null,
        });
      }
      return;
    }

    if (method === 'Network.requestWillBeSent') {
      const req = params.request || {};
      this._requestMethods.set(params.requestId, req.method || '');
      return;
    }

    if (method === 'Network.responseReceived') {
      const response = params.response || {};
      const status = Number(response.status || 0);
      if (status >= 400) {
        this.httpErrors.push({
          ts: Date.now(),
          url: response.url || '',
          status,
          statusText: response.statusText || '',
          mimeType: response.mimeType || '',
          type: params.type || '',
          method: this._requestMethods.get(params.requestId) || '',
          requestId: params.requestId || '',
        });
      }
      return;
    }

    if (method === 'Network.loadingFinished' || method === 'Network.loadingFailed') {
      this._requestMethods.delete(params.requestId);
    }
  }

  _waitForEvent(method, timeoutMs = 10000) {
    return new Promise((resolve, reject) => {
      let set = this._eventWaiters.get(method);
      if (!set) {
        set = new Set();
        this._eventWaiters.set(method, set);
      }
      const cleanup = () => {
        clearTimeout(timer);
        set.delete(handler);
        if (set.size === 0) this._eventWaiters.delete(method);
      };
      const handler = (params) => {
        cleanup();
        resolve(params);
      };
      const timer = setTimeout(() => {
        cleanup();
        reject(new Error(`Timed out waiting for CDP event ${method} after ${timeoutMs}ms`));
      }, timeoutMs);
      set.add(handler);
    });
  }

  async send(method, params = {}, timeoutMs = 20000) {
    if (this._closed) {
      throw new Error(`Cannot send ${method}: CDP connection is closed`);
    }
    if (!this._ws || this._ws.readyState !== 1) {
      await this._openPromise;
    }
    const id = this._nextId++;
    return await new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this._pending.delete(id);
        reject(new Error(`CDP ${method} timed out after ${timeoutMs}ms`));
      }, timeoutMs);
      this._pending.set(id, { resolve, reject, timer, method });
      try {
        this._ws.send(JSON.stringify({ id, method, params }));
      } catch (err) {
        clearTimeout(timer);
        this._pending.delete(id);
        reject(err);
      }
    });
  }

  setActiveCase(suite, tcId) {
    this.activeSuite = suite ?? null;
    this.activeTcId = tcId ?? null;
  }

  getActionLog() {
    return this.actionLog.slice();
  }

  _recordAction(action, target, value, { url = this.currentUrl, ok = true, ms = 0 } = {}) {
    this.actionLog.push({
      ts: new Date().toISOString(),
      suite: this.activeSuite,
      tcId: this.activeTcId,
      action,
      target: target ?? null,
      value: value === undefined ? null : value,
      url: url ?? '',
      ok: Boolean(ok),
      ms: Math.max(0, Math.round(Number(ms) || 0)),
    });
  }

  async _href(fallback = this.currentUrl) {
    try {
      const href = await this.eval('window.location.href');
      if (typeof href === 'string' && href) {
        this.currentUrl = href;
        return href;
      }
    } catch (_) {
      // navigation may be in progress; use last known value
    }
    return fallback || '';
  }

  async eval(expr) {
    const expression = typeof expr === 'function' ? `(${expr.toString()})()` : String(expr);
    const response = await this.send('Runtime.evaluate', {
      expression,
      awaitPromise: true,
      returnByValue: true,
      userGesture: true,
      includeCommandLineAPI: false,
    });
    if (response.exceptionDetails) {
      const details = response.exceptionDetails;
      const desc = details.exception?.description || details.text || 'Evaluation failed';
      const err = new Error(desc);
      err.exceptionDetails = details;
      throw err;
    }
    const remote = response.result || {};
    if (remote.type === 'undefined') return undefined;
    if (Object.prototype.hasOwnProperty.call(remote, 'value')) return remote.value;
    if (remote.unserializableValue !== undefined) return remote.unserializableValue;
    return undefined;
  }

  async goto(url, waitMs = 1500) {
    const started = Date.now();
    const resolved = /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(url)
      ? url
      : new URL(url, BASE_URL).href;
    let ok = true;
    let finalUrl = resolved;
    try {
      const loadPromise = this._waitForEvent('Page.loadEventFired', 12000).catch(() => null);
      const nav = await this.send('Page.navigate', { url: resolved });
      if (nav.errorText) {
        throw new Error(`Navigation failed for ${resolved}: ${nav.errorText}`);
      }
      await loadPromise;
      if (waitMs > 0) await sleep(waitMs);
      finalUrl = await this._href(resolved);
      return finalUrl;
    } catch (err) {
      ok = false;
      finalUrl = resolved;
      throw err;
    } finally {
      this._recordAction('goto', resolved, null, {
        url: finalUrl,
        ok,
        ms: Date.now() - started,
      });
    }
  }

  async waitFor(selectorOrFn, timeoutMs = 10000) {
    const started = Date.now();
    const deadline = started + timeoutMs;
    const isFn = typeof selectorOrFn === 'function';
    const label = isFn ? selectorOrFn.name || 'function' : String(selectorOrFn);

    while (Date.now() < deadline) {
      try {
        let value;
        if (isFn) {
          value = await this.eval(`(${selectorOrFn.toString()})()`);
        } else {
          value = await this.eval(`(() => {
            const el = document.querySelector(${JSON.stringify(String(selectorOrFn))});
            if (!el) return false;
            const style = window.getComputedStyle(el);
            if (!style || style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse') return false;
            if (Number(style.opacity) === 0) return false;
            const rect = el.getBoundingClientRect();
            return Boolean(rect.width > 0 || rect.height > 0 || el.getClientRects().length > 0);
          })()`);
        }
        if (value) return value;
      } catch (_) {
        // Page may be navigating; retry until timeout.
      }
      await sleep(100);
    }
    throw new Error(`waitFor timed out after ${timeoutMs}ms: ${label}`);
  }

  async click(selector, { pauseMs = 500 } = {}) {
    const started = Date.now();
    let ok = true;
    let value = null;
    let target = selector;
    try {
      const sel = String(selector);
      target = sel;
      const point = await this.eval(`(() => {
        const sel = ${JSON.stringify(sel)};
        const el = document.querySelector(sel);
        if (!el) throw new Error('click: selector not found: ' + sel);
        el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
        const rect = el.getBoundingClientRect();
        const x = rect.left + rect.width / 2;
        const y = rect.top + rect.height / 2;

        // Animated blue click ring overlay for video clarity.
        document.querySelectorAll('.pb-click-ring').forEach((old) => old.remove());
        const ring = document.createElement('div');
        ring.className = 'pb-click-ring';
        Object.assign(ring.style, {
          position: 'fixed',
          left: (x - 22) + 'px',
          top: (y - 22) + 'px',
          width: '44px',
          height: '44px',
          borderRadius: '50%',
          border: '3px solid #2563EB',
          background: 'rgba(37, 99, 235, 0.16)',
          boxShadow: '0 0 0 4px rgba(37, 99, 235, 0.22), 0 0 20px rgba(37, 99, 235, 0.6)',
          pointerEvents: 'none',
          zIndex: '2147483646',
          boxSizing: 'border-box',
          transformOrigin: 'center center',
        });
        const host = document.body || document.documentElement;
        host.appendChild(ring);
        if (typeof ring.animate === 'function') {
          const anim = ring.animate([
            { transform: 'scale(0.35)', opacity: 1 },
            { transform: 'scale(1.9)', opacity: 0 },
          ], { duration: 650, easing: 'cubic-bezier(0.22, 1, 0.36, 1)', fill: 'forwards' });
          anim.onfinish = () => ring.remove();
        }
        setTimeout(() => ring.remove(), 800);
        return { x, y, width: rect.width, height: rect.height };
      })()`);

      await this.send('Input.dispatchMouseEvent', {
        type: 'mouseMoved',
        x: point.x,
        y: point.y,
        button: 'none',
        buttons: 0,
        pointerType: 'mouse',
      });
      await this.send('Input.dispatchMouseEvent', {
        type: 'mousePressed',
        x: point.x,
        y: point.y,
        button: 'left',
        buttons: 1,
        clickCount: 1,
        pointerType: 'mouse',
      });
      await this.send('Input.dispatchMouseEvent', {
        type: 'mouseReleased',
        x: point.x,
        y: point.y,
        button: 'left',
        buttons: 0,
        clickCount: 1,
        pointerType: 'mouse',
      });
      if (pauseMs > 0) await sleep(pauseMs);
      return point;
    } catch (err) {
      ok = false;
      throw err;
    } finally {
      const href = await this._href();
      this._recordAction('click', target, value, {
        url: href,
        ok,
        ms: Date.now() - started,
      });
    }
  }

  async fill(selector, value, { secret = false } = {}) {
    const started = Date.now();
    const sel = String(selector);
    const stringValue = value === undefined || value === null ? '' : String(value);
    let ok = true;
    let isPassword = false;
    try {
      const result = await this.eval(`(() => {
        const sel = ${JSON.stringify(sel)};
        const el = document.querySelector(sel);
        if (!el) throw new Error('fill: selector not found: ' + sel);
        el.focus();
        if (typeof el.scrollIntoView === 'function') {
          el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
        }
        const proto = el instanceof HTMLTextAreaElement
          ? HTMLTextAreaElement.prototype
          : HTMLInputElement.prototype;
        const desc = Object.getOwnPropertyDescriptor(proto, 'value');
        const setter = desc && desc.set ? desc.set : function (v) { el.value = v; };
        setter.call(el, '');
        el.dispatchEvent(new Event('input', { bubbles: true }));
        setter.call(el, ${JSON.stringify(stringValue)});
        el.dispatchEvent(new InputEvent('input', {
          bubbles: true,
          inputType: 'insertText',
          data: ${JSON.stringify(stringValue)},
        }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        return { type: (el.type || '').toLowerCase(), tag: (el.tagName || '').toLowerCase() };
      })()`);
      isPassword = result?.type === 'password';
      return true;
    } catch (err) {
      ok = false;
      throw err;
    } finally {
      const redact = secret || isPassword || SECRET_SELECTOR_RE.test(sel);
      const loggedValue = redact ? '***' : stringValue;
      const href = await this._href();
      this._recordAction('fill', sel, loggedValue, {
        url: href,
        ok,
        ms: Date.now() - started,
      });
    }
  }

  async select(selector, value) {
    const started = Date.now();
    const sel = String(selector);
    const stringValue = value === undefined || value === null ? '' : String(value);
    let ok = true;
    try {
      const chosen = await this.eval(`(() => {
        const sel = ${JSON.stringify(sel)};
        const wanted = ${JSON.stringify(stringValue)};
        const el = document.querySelector(sel);
        if (!el) throw new Error('select: selector not found: ' + sel);
        const options = Array.from(el.options || []);
        const option = options.find((o) => o.value === wanted)
          || options.find((o) => (o.textContent || '').trim() === wanted);
        if (!option) throw new Error('select: option not found: ' + wanted);
        const desc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
        const setter = desc && desc.set ? desc.set : function (v) { el.value = v; };
        setter.call(el, option.value);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        return option.value;
      })()`);
      return chosen;
    } catch (err) {
      ok = false;
      throw err;
    } finally {
      const href = await this._href();
      this._recordAction('select', sel, stringValue, {
        url: href,
        ok,
        ms: Date.now() - started,
      });
    }
  }

  async pressKey(key) {
    const started = Date.now();
    const keyName = String(key);
    let ok = true;
    try {
      const def = keyDefinition(keyName);
      const base = {
        key: def.key,
        code: def.code,
        windowsVirtualKeyCode: def.vk,
        nativeVirtualKeyCode: def.vk,
      };
      await this.send('Input.dispatchKeyEvent', {
        type: 'keyDown',
        ...base,
        ...(def.text ? { text: def.text, unmodifiedText: def.text } : {}),
      });
      await this.send('Input.dispatchKeyEvent', {
        type: 'keyUp',
        ...base,
      });
      return true;
    } catch (err) {
      ok = false;
      throw err;
    } finally {
      const href = await this._href();
      this._recordAction('pressKey', keyName, keyName, {
        url: href,
        ok,
        ms: Date.now() - started,
      });
    }
  }

  async setViewport(width, height) {
    await this.send('Emulation.setDeviceMetricsOverride', {
      width: Number(width),
      height: Number(height),
      deviceScaleFactor: 1,
      mobile: false,
    });
    this.width = Number(width);
    this.height = Number(height);
    return { width: this.width, height: this.height };
  }

  async setCaption(stepLabel, text) {
    const label = stepLabel === undefined || stepLabel === null ? '' : String(stepLabel);
    const body = text === undefined || text === null ? '' : String(text);
    return await this.eval(`(() => {
      const stepLabel = ${JSON.stringify(label)};
      const text = ${JSON.stringify(body)};
      let caption = document.getElementById('pb-guide-caption');
      if (!caption) {
        caption = document.createElement('div');
        caption.id = 'pb-guide-caption';
        const host = document.body || document.documentElement;
        host.appendChild(caption);
      }
      caption.setAttribute('role', 'status');
      caption.setAttribute('aria-live', 'polite');
      caption.innerHTML = '';
      Object.assign(caption.style, {
        position: 'fixed',
        left: '50%',
        bottom: '28px',
        transform: 'translateX(-50%)',
        display: 'flex',
        alignItems: 'center',
        gap: '12px',
        maxWidth: 'min(1120px, calc(100vw - 64px))',
        padding: stepLabel ? '12px 18px 12px 12px' : '12px 18px',
        background: 'linear-gradient(135deg, rgba(9, 14, 28, 0.90), rgba(15, 23, 42, 0.78))',
        backdropFilter: 'blur(14px) saturate(140%)',
        WebkitBackdropFilter: 'blur(14px) saturate(140%)',
        border: '1px solid rgba(148, 163, 184, 0.26)',
        borderRadius: '16px',
        boxShadow: '0 18px 48px rgba(2, 6, 23, 0.42)',
        color: '#FFFFFF',
        fontFamily: '"Plus Jakarta Sans", "IBM Plex Sans", "Segoe UI", system-ui, sans-serif',
        fontSize: '16px',
        fontWeight: '500',
        lineHeight: '1.4',
        letterSpacing: '0.005em',
        pointerEvents: 'none',
        zIndex: '2147483647',
        boxSizing: 'border-box',
        opacity: '1',
        margin: '0',
      });
      if (stepLabel) {
        const pill = document.createElement('span');
        pill.className = 'pb-guide-step';
        pill.textContent = stepLabel;
        Object.assign(pill.style, {
          display: 'inline-flex',
          alignItems: 'center',
          justifyContent: 'center',
          padding: '6px 11px',
          borderRadius: '999px',
          background: '#2563EB',
          color: '#FFFFFF',
          fontFamily: '"Plus Jakarta Sans", "IBM Plex Sans", system-ui, sans-serif',
          fontSize: '12px',
          fontWeight: '700',
          lineHeight: '1',
          letterSpacing: '0.06em',
          textTransform: 'uppercase',
          whiteSpace: 'nowrap',
          flexShrink: '0',
          boxShadow: '0 4px 12px rgba(37, 99, 235, 0.38)',
        });
        caption.appendChild(pill);
      }
      const textEl = document.createElement('span');
      textEl.className = 'pb-guide-text';
      textEl.textContent = text;
      Object.assign(textEl.style, {
        color: '#FFFFFF',
        fontSize: '16px',
        fontWeight: '500',
        lineHeight: '1.4',
        whiteSpace: 'normal',
        wordBreak: 'break-word',
      });
      caption.appendChild(textEl);
      return true;
    })()`);
  }

  async clearCaption() {
    return await this.eval(`(() => {
      const el = document.getElementById('pb-guide-caption');
      if (el) el.remove();
      return true;
    })()`);
  }

  resetCollectors() {
    this.exceptions = [];
    this.consoleErrors = [];
    this.httpErrors = [];
    this._requestMethods.clear();
  }

  async getDiagnostics() {
    let toasts = [];
    try {
      toasts = await this.eval(`(() => {
        const selectors = [
          '#toastRegion .toast-item',
          '#toastRegion > *',
          '.toast-item',
          '.toast',
          '[data-pb-toast]'
        ];
        const seen = new Set();
        const visibleTexts = [];
        for (const selector of selectors) {
          for (const el of document.querySelectorAll(selector)) {
            if (seen.has(el)) continue;
            seen.add(el);
            const style = window.getComputedStyle(el);
            if (!style || style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse') continue;
            if (Number(style.opacity) === 0) continue;
            const rect = el.getBoundingClientRect();
            if (!(rect.width > 0 && rect.height > 0)) continue;
            const text = ((el.innerText || el.textContent || '').replace(/\\s+/g, ' ')).trim();
            if (text) visibleTexts.push(text.slice(0, 500));
          }
        }
        return visibleTexts;
      })()`);
      if (!Array.isArray(toasts)) toasts = [];
    } catch (_) {
      toasts = [];
    }

    return {
      exceptions: this.exceptions.slice(),
      consoleErrors: this.consoleErrors.slice(),
      httpErrors: this.httpErrors.slice(),
      toasts,
      visibleToasts: toasts.slice(),
    };
  }

  async apiFetch(pathOrUrl, options = {}) {
    const started = Date.now();
    const resolved = /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(String(pathOrUrl))
      ? String(pathOrUrl)
      : new URL(String(pathOrUrl), BASE_URL).href;
    const method = String(options.method || 'GET').toUpperCase();
    let body = options.body;
    const headers = { ...(options.headers || {}) };
    let ok = true;
    try {
      if (body !== undefined && body !== null && typeof body === 'object'
        && !(typeof URLSearchParams !== 'undefined' && body instanceof URLSearchParams)
        && !Buffer.isBuffer(body)) {
        if (!Object.keys(headers).some((k) => k.toLowerCase() === 'content-type')) {
          headers['Content-Type'] = 'application/json';
        }
        body = JSON.stringify(body);
      }
      const response = await this.eval(`(async () => {
        const res = await fetch(${JSON.stringify(resolved)}, {
          method: ${JSON.stringify(method)},
          headers: ${JSON.stringify(headers)},
          body: ${body === undefined || body === null ? 'undefined' : JSON.stringify(String(body))},
          credentials: 'include',
        });
        const text = await res.text();
        let parsed = null;
        let isJson = false;
        try { parsed = text ? JSON.parse(text) : null; isJson = true; } catch (_) {}
        const respHeaders = {};
        res.headers.forEach((v, k) => { respHeaders[k] = v; });
        return {
          ok: res.ok,
          status: res.status,
          statusText: res.statusText,
          url: res.url,
          headers: respHeaders,
          text,
          data: isJson ? parsed : null,
          body: isJson ? parsed : text,
        };
      })()`);
      if (!response || typeof response !== 'object') {
        throw new Error(`apiFetch received invalid response for ${method} ${resolved}`);
      }
      ok = Boolean(response.ok);
      this.currentUrl = await this._href();
      return {
        ok: Boolean(response.ok),
        status: response.status,
        statusText: response.statusText || '',
        url: response.url || resolved,
        headers: response.headers || {},
        text: response.text ?? '',
        data: response.data ?? null,
        body: response.body ?? null,
      };
    } catch (err) {
      ok = false;
      throw err;
    } finally {
      const loggedBody = body === undefined || body === null
        ? null
        : redactSecretValues(body);
      this._recordAction('apiFetch', `${method} ${resolved}`, loggedBody, {
        url: resolved,
        ok,
        ms: Date.now() - started,
      });
    }
  }

  assert(condition, message = 'assertion failed', target = '') {
    const ok = Boolean(condition);
    this._recordAction('assert', target || message, message, {
      url: this.currentUrl,
      ok,
      ms: 0,
    });
    if (!ok) {
      throw new Error(`Assertion failed: ${message}`);
    }
    return true;
  }

  async loginAs(username, secret, { mode = 'password', theme = 'light', locale = 'vi' } = {}) {
    const normalizedMode = String(mode || 'password').toLowerCase();
    if (normalizedMode !== 'password' && normalizedMode !== 'token') {
      throw new Error(`loginAs: unsupported mode "${mode}" (expected "password" or "token")`);
    }

    await this.goto(`${BASE_URL}/login`, 400);

    // Log out cleanly and clear all client-side storage, then apply preferences.
    await this.eval(`(async () => {
      try {
        await fetch('/auth/logout', { method: 'POST', credentials: 'include' });
      } catch (_) {}
      try { localStorage.clear(); } catch (_) {}
      try { sessionStorage.clear(); } catch (_) {}
      try {
        localStorage.setItem('theme', ${JSON.stringify(theme)});
        localStorage.setItem('pb-color-scheme', ${JSON.stringify(theme)});
        localStorage.setItem('pb_locale', ${JSON.stringify(locale)});
        localStorage.setItem('locale', ${JSON.stringify(locale)});
      } catch (_) {}
      return true;
    })()`);

    // Reload /login so theme and locale preferences take effect before auth.
    await this.goto(`${BASE_URL}/login`, 500);
    await this.waitFor('#passwordLoginForm, #loginForm', 10000);

    if (normalizedMode === 'token') {
      // Open the Token / API Key tab when present.
      const tokenVisible = await this.eval(`(() => {
        const el = document.getElementById('loginToken');
        if (!el) return false;
        const rect = el.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0;
      })()`).catch(() => false);
      if (!tokenVisible) {
        await this.click('#tabAuthToken', { pauseMs: 300 });
        await this.waitFor('#loginToken', 5000);
      }
      await this.fill('#loginToken', secret, { secret: true });
      await this.click('#btnLoginSubmit', { pauseMs: 300 });
    } else {
      await this.fill('#loginIdentifier', username, { secret: false });
      await this.fill('#loginPassword', secret, { secret: true });
      await this.click('#btnPasswordLoginSubmit', { pauseMs: 300 });
    }

    const deadline = Date.now() + 15000;
    let lastState = null;
    while (Date.now() < deadline) {
      lastState = await this.eval(`(() => {
        const err = document.getElementById('loginError');
        let errVisible = false;
        if (err) {
          const style = window.getComputedStyle(err);
          const rect = err.getBoundingClientRect();
          errVisible = style.display !== 'none' && style.visibility !== 'hidden'
            && Number(style.opacity) !== 0 && rect.width > 0 && rect.height > 0;
        }
        const loginScreen = document.getElementById('loginScreen');
        let loginVisible = false;
        if (loginScreen) {
          const style = window.getComputedStyle(loginScreen);
          const rect = loginScreen.getBoundingClientRect();
          loginVisible = style.display !== 'none' && style.visibility !== 'hidden'
            && Number(style.opacity) !== 0 && rect.width > 0 && rect.height > 0;
        }
        return {
          href: window.location.href,
          path: window.location.pathname,
          errVisible,
          errText: (document.getElementById('loginErrorMsg')?.textContent || '').trim(),
          loginVisible,
        };
      })()`).catch(() => null);

      if (lastState && lastState.errVisible) {
        throw new Error(`loginAs failed: ${lastState.errText || 'login error displayed'}`);
      }
      if (lastState && lastState.path !== '/login' && !lastState.loginVisible) {
        await sleep(250);
        const finalUrl = await this._href(lastState.href);
        return finalUrl;
      }
      await sleep(150);
    }

    throw new Error(
      `loginAs timed out waiting for redirect (url=${lastState?.href || 'unknown'})`
    );
  }

  async startRecording(outputMp4Path, { fps = 8 } = {}) {
    if (this._recording) {
      throw new Error('Recording is already in progress');
    }
    const frameRate = Number(fps);
    if (!Number.isFinite(frameRate) || frameRate <= 0) {
      throw new Error(`startRecording: invalid fps ${fps}`);
    }
    const outputPath = path.resolve(String(outputMp4Path));
    fs.mkdirSync(path.dirname(outputPath), { recursive: true });

    const args = [
      '-y',
      '-f', 'image2pipe',
      '-vcodec', 'mjpeg',
      '-framerate', String(frameRate),
      '-i', '-',
      '-c:v', 'libx264',
      '-preset', 'fast',
      '-crf', '22',
      '-pix_fmt', 'yuv420p',
      '-movflags', '+faststart',
      outputPath,
    ];

    const ffmpeg = spawn(FFMPEG_BIN, args, {
      stdio: ['pipe', 'ignore', 'pipe'],
    });

    const rec = {
      outputPath,
      fps: frameRate,
      ffmpeg,
      stdin: ffmpeg.stdin,
      frames: 0,
      active: true,
      stderr: '',
      lastError: null,
      startedAt: Date.now(),
      exitPromise: null,
      loopPromise: null,
    };

    rec.exitPromise = new Promise((resolve) => {
      let settled = false;
      const finish = (result) => {
        if (settled) return;
        settled = true;
        resolve(result);
      };
      ffmpeg.once('error', (err) => finish({ code: -1, error: err }));
      ffmpeg.once('exit', (code, signal) => finish({ code, signal }));
    });

    ffmpeg.stderr.on('data', (chunk) => {
      rec.stderr += chunk.toString();
      if (rec.stderr.length > 12000) {
        rec.stderr = rec.stderr.slice(-12000);
      }
    });

    rec.stdin.on('error', (err) => {
      rec.lastError = err;
    });

    this._recording = rec;

    const intervalMs = 1000 / frameRate;
    rec.loopPromise = (async () => {
      let nextAt = Date.now();
      while (rec.active) {
        const shotStart = Date.now();
        try {
          const shot = await this.send(
            'Page.captureScreenshot',
            { format: 'jpeg', quality: 86 },
            15000
          );
          if (rec.active && shot && shot.data && !rec.stdin.destroyed && rec.stdin.writable) {
            const buffer = Buffer.from(shot.data, 'base64');
            rec.frames += 1;
            const flushed = rec.stdin.write(buffer);
            if (!flushed) {
              await Promise.race([
                new Promise((resolve) => rec.stdin.once('drain', resolve)),
                sleep(1000),
              ]);
            }
          }
        } catch (err) {
          rec.lastError = err;
          if (!rec.active || this._closed) break;
        }
        nextAt += intervalMs;
        const delay = nextAt - Date.now();
        if (delay > 0) {
          await sleep(delay);
        } else {
          nextAt = Date.now();
        }
        if (Date.now() - shotStart < 0) break;
      }
    })();

    return {
      path: outputPath,
      fps: frameRate,
      startedAt: rec.startedAt,
    };
  }

  async stopRecording() {
    const rec = this._recording;
    if (!rec) {
      throw new Error('stopRecording: no active recording');
    }

    rec.active = false;
    try {
      if (rec.loopPromise) await rec.loopPromise;
    } catch (err) {
      rec.lastError = err;
    }

    try {
      if (rec.stdin && !rec.stdin.destroyed) {
        rec.stdin.end();
      }
    } catch (_) {
      // stream may already be closed
    }

    const exitResult = await Promise.race([
      rec.exitPromise,
      sleep(15000).then(() => ({ code: -1, timedOut: true })),
    ]);
    if (exitResult.timedOut) {
      try {
        rec.ffmpeg.kill('SIGKILL');
      } catch (_) {}
      await Promise.race([rec.exitPromise, sleep(2000)]);
    }

    this._recording = null;

    if (exitResult.error) {
      throw new Error(`ffmpeg failed to start: ${exitResult.error.message}`);
    }
    if (exitResult.code !== 0) {
      throw new Error(
        `ffmpeg exited with code ${exitResult.code}: ${rec.stderr.trim().slice(-2000)}`
      );
    }
    if (!fs.existsSync(rec.outputPath)) {
      throw new Error(`ffmpeg did not create output file: ${rec.outputPath}`);
    }

    const probeArgs = [
      '-v', 'error',
      '-select_streams', 'v:0',
      '-show_entries', 'stream=codec_name,width,height,nb_frames,avg_frame_rate',
      '-show_entries', 'format=duration,size',
      '-of', 'json',
      rec.outputPath,
    ];
    const probe = spawnSync(FFPROBE_BIN, probeArgs, { encoding: 'utf8', timeout: 15000 });
    if (probe.error) {
      throw new Error(`ffprobe failed: ${probe.error.message}`);
    }
    if (probe.status !== 0) {
      throw new Error(`ffprobe rejected ${rec.outputPath}: ${(probe.stderr || '').trim()}`);
    }
    let parsed = null;
    try {
      parsed = JSON.parse(probe.stdout || '{}');
    } catch (err) {
      throw new Error(`ffprobe returned invalid JSON: ${err.message}`);
    }
    const stream = parsed.streams && parsed.streams[0];
    if (!stream) {
      throw new Error(`ffprobe found no video stream in ${rec.outputPath}`);
    }
    if (stream.codec_name !== 'h264') {
      throw new Error(`unexpected video codec: ${stream.codec_name}`);
    }
    const format = parsed.format || {};
    const probeDuration = Number(format.duration);
    const elapsedSec = (Date.now() - rec.startedAt) / 1000;
    const durationSec = Number.isFinite(probeDuration) && probeDuration > 0
      ? probeDuration
      : Number(elapsedSec.toFixed(3));
    const stat = fs.statSync(rec.outputPath);
    const bytes = Number(format.size) || stat.size;

    return {
      path: rec.outputPath,
      frames: rec.frames,
      bytes,
      durationSec,
      codec: stream.codec_name,
      width: Number(stream.width),
      height: Number(stream.height),
    };
  }

  async close() {
    if (this._closingPromise) return this._closingPromise;
    this._closing = true;
    this._closingPromise = (async () => {
      if (this._recording) {
        try {
          await this.stopRecording();
        } catch (_) {
          // best-effort finalize before closing browser
        }
      }

      try {
        if (this._ws && this._ws.readyState === 1) {
          this._ws.close();
        }
      } catch (_) {}

      const proc = this.chromeProcess;
      if (proc && proc.exitCode === null) {
        const exited = new Promise((resolve) => {
          proc.once('exit', resolve);
        });
        try {
          proc.kill('SIGTERM');
        } catch (_) {}
        const result = await Promise.race([
          exited.then(() => 'exited'),
          sleep(3000).then(() => 'timeout'),
        ]);
        if (result === 'timeout' && proc.exitCode === null) {
          try {
            proc.kill('SIGKILL');
          } catch (_) {}
          await Promise.race([exited, sleep(1500)]);
        }
      }

      if (this.userDataDir) {
        try {
          fs.rmSync(this.userDataDir, {
            recursive: true,
            force: true,
            maxRetries: 8,
            retryDelay: 100,
          });
        } catch (_) {
          // cleanup is best-effort; profile dir may be reaped by OS
        }
      }
    })();
    return this._closingPromise;
  }
}

export async function launchChrome({ port = 9235, width = 1440, height = 900 } = {}) {
  const userDataDir = `/tmp/pb-qa-chrome-${port}`;
  const args = [
    '--headless=new',
    '--no-sandbox',
    '--disable-gpu',
    '--disable-dev-shm-usage',
    '--no-first-run',
    '--no-default-browser-check',
    `--window-size=${width},${height}`,
    `--remote-debugging-port=${port}`,
    `--user-data-dir=${userDataDir}`,
  ];

  try {
    fs.rmSync(userDataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  } catch (_) {
    // continue; Chrome will report lock errors if any
  }

  let spawnError = null;
  const proc = spawn(CHROME_BIN, args, { stdio: 'ignore' });
  proc.on('error', (err) => {
    spawnError = err;
  });

  const cleanupFailed = () => {
    try {
      if (proc.exitCode === null) proc.kill('SIGKILL');
    } catch (_) {}
    try {
      fs.rmSync(userDataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
    } catch (_) {}
  };

  const deadline = Date.now() + 20000;
  let wsUrl = '';
  let lastError = null;
  while (Date.now() < deadline) {
    if (spawnError) {
      cleanupFailed();
      throw new Error(`Failed to spawn Chrome at ${CHROME_BIN}: ${spawnError.message}`);
    }
    if (proc.exitCode !== null) {
      cleanupFailed();
      throw new Error(`Chrome exited early with code ${proc.exitCode}`);
    }
    try {
      const res = await fetch(`http://127.0.0.1:${port}/json/list`);
      if (res.ok) {
        const targets = await res.json();
        const page = Array.isArray(targets)
          ? targets.find((t) => t.type === 'page' && t.webSocketDebuggerUrl)
          : null;
        if (page) {
          wsUrl = page.webSocketDebuggerUrl;
          break;
        }
      }
    } catch (err) {
      lastError = err;
    }
    await sleep(200);
  }

  if (!wsUrl) {
    cleanupFailed();
    throw new Error(
      `Timed out waiting for Chrome DevTools at http://127.0.0.1:${port}/json/list${lastError ? ` (${lastError.message})` : ''}`
    );
  }

  const browser = new CdpBrowser(wsUrl, {
    port,
    width,
    height,
    chromeProcess: proc,
    userDataDir,
  });
  try {
    await browser.init();
  } catch (err) {
    await browser.close().catch(() => {});
    throw err;
  }
  return browser;
}

export class TestRunner {
  constructor(browser = null, options = {}) {
    this.browser = browser;
    const opts = typeof options === 'string' ? { suite: options } : (options || {});
    this.suite = opts.suite || 'default';
    this.cases = [];
  }

  async runCase(id, category, title, fn) {
    const started = Date.now();
    if (this.browser && typeof this.browser.setActiveCase === 'function') {
      this.browser.setActiveCase(this.suite, id);
    }
    let status = 'PASS';
    let evidence = null;
    let error = null;
    try {
      const result = await fn(this.browser);
      evidence = result === undefined ? null : result;
    } catch (err) {
      status = 'FAIL';
      error = err && err.stack ? err.stack : String(err);
      evidence = null;
    }
    const ms = Date.now() - started;
    const record = {
      id,
      category,
      title,
      status,
      ms,
      evidence,
      error,
    };
    this.cases.push(record);

    const marker = status === 'PASS' ? 'PASS' : 'FAIL';
    const firstLine = error ? String(error).split('\n')[0] : '';
    const line = `${marker} [${category}] ${id} - ${title} (${ms}ms)${firstLine ? ` :: ${firstLine}` : ''}`;
    if (status === 'PASS') {
      console.log(`✓ ${line}`);
    } else {
      console.error(`✗ ${line}`);
    }
    return record;
  }

  summary() {
    const byCategory = {};
    let passed = 0;
    let failed = 0;
    for (const tc of this.cases) {
      if (!byCategory[tc.category]) {
        byCategory[tc.category] = { total: 0, passed: 0, failed: 0 };
      }
      byCategory[tc.category].total += 1;
      if (tc.status === 'PASS') {
        passed += 1;
        byCategory[tc.category].passed += 1;
      } else {
        failed += 1;
        byCategory[tc.category].failed += 1;
      }
    }
    return {
      total: this.cases.length,
      passed,
      failed,
      byCategory,
      cases: this.cases.slice(),
    };
  }
}

export default {
  BASE_URL,
  launchChrome,
  CdpBrowser,
  TestRunner,
};
