# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""CodeVista-compatible OAuth 2.0 PKCE S256 & RFC 8628 Device Flow broker routes.

Implements spec §3.1, INV-05, INV-06, INV-07, and Plan §2.12:
- ``GET  /oauth/authorize``
- ``POST /oauth/login``
- ``POST /oauth/device/code``
- ``GET  /device``
- ``POST /device/approve``
- ``POST /oauth/token``
- ``GET  /oauth/userinfo``
- ``POST /oauth/revoke``
"""

from __future__ import annotations

import html
import json
import logging
import re
import secrets
import threading
import time
from typing import Any, Dict, Optional
from urllib.parse import parse_qsl, quote

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from ...core.config import env
from ...core.db import db
from ..security_guards import SlidingWindowRateLimiter
from ...gateway.config import get_gateway_settings
from ...gateway.db_tx import atomic_txn, fetchone
from ...gateway.oauth_service import (
    OAuthError,
    _fetch_account_row,
    _is_llm_allowed,
    _resolve_default_project_id,
    _resolve_models_for_user,
    approve_device_code,
    build_user_info,
    consume_csrf,
    create_authorization_code,
    create_device_code,
    exchange_authorization_code,
    issue_csrf,
    poll_device_code,
    resolve_gateway_token,
    revoke_token,
    rotate_refresh_token,
)
from ...gateway.schema import ensure_gateway_schema
from ...gateway.validators import (
    canonical_context_hash,
    validate_authorize_params,
    validate_user_code,
)
from .auth import (
    _client_ip,
    _hash_password,
    _log_audit,
    _verify_password,
    ensure_auth_schema,
)

logger = logging.getLogger("projectbrain.oauth_broker")

router = APIRouter(tags=["oauth"])

_OAUTH_NONCE_COOKIE = "pb_oauth_nonce"
_DEVICE_NONCE_COOKIE = "pb_device_nonce"
_CSRF_TTL_SECONDS = 900
_RATE_WINDOW_SECONDS = 900.0
_MAX_BODY_BYTES = 65536
_BEARER_HEADER_RE = re.compile(r"^Bearer\s+([^\s]+)$", re.IGNORECASE)
_CSP_UNSAFE_RE = re.compile(r"[;\r\n\x00-\x1f\x7f]")

# Dual sliding-window rate limiters (per IP and per identifier)
_oauth_ip_limiter = SlidingWindowRateLimiter()
_oauth_user_limiter = SlidingWindowRateLimiter()

_dummy_hash_lock = threading.Lock()
_dummy_password_hash: Optional[str] = None


def _get_dummy_password_hash() -> str:
    """Lazily initialize a real PBKDF2 hash for constant-time unknown-user checks."""
    global _dummy_password_hash
    if _dummy_password_hash is not None:
        return _dummy_password_hash
    with _dummy_hash_lock:
        if _dummy_password_hash is None:
            _dummy_password_hash = _hash_password(secrets.token_hex(16))
        return _dummy_password_hash


# ---------------------------------------------------------------------------
# Bilingual EN/VI UI strings & modern dark/light responsive templates
# ---------------------------------------------------------------------------

_UI_STRINGS: Dict[str, Dict[str, str]] = {
    "en": {
        "brand": "Project-Brain ODC Gateway",
        "sign_in": "Sign In",
        "subtitle_auth": "Sign in with your ODC account to authorize CodeVista.",
        "subtitle_device": "Enter the verification code from your terminal and sign in.",
        "device_title": "Authorize CLI Device",
        "identifier_label": "Username or Work Email",
        "identifier_placeholder": "dev.user or user@odc.local",
        "password_label": "Password",
        "show_password": "Show",
        "hide_password": "Hide",
        "user_code_label": "Device Code",
        "user_code_hint": "8-character code shown by CodeVista CLI (e.g. ABCD-EFGH)",
        "approve_device": "Authorize Device",
        "deny_device": "Deny Request",
        "request_context": "Client request",
        "device_approved_title": "Device Authorized",
        "device_approved_body": "Your CodeVista CLI device is now authorized. You may close this tab and return to your terminal.",
        "device_denied_title": "Authorization Denied",
        "device_denied_body": "The device authorization request has been denied. You may close this tab.",
        "error_title": "Authorization Error",
        "back_device": "Back to Device Verification",
        "lang_toggle": "TIẾNG VIỆT",
        "theme_toggle": "Theme",
        "internal_notice": "Internal ODC authentication only. No external identity providers.",
        "err_invalid_creds": "Invalid username/email, password, or account disabled.",
        "err_llm_denied": "This role is not permitted to sign in to the LLM gateway.",
        "err_invalid_csrf": "Invalid or expired CSRF token. Please restart sign-in.",
        "err_rate_ip": "Too many sign-in attempts from this IP. Please try again later.",
        "err_rate_user": "Too many sign-in attempts for this account. Please try again later.",
        "err_account_locked": "Account is temporarily locked. Please retry in {seconds} seconds.",
        "err_device_disabled": "Device authorization flow is disabled by gateway policy.",
        "err_invalid_user_code": "Invalid device code format or action.",
        "err_device_not_found": "Device code not found, already used, or expired.",
        "err_bad_request": "Invalid OAuth authorization request parameters.",
    },
    "vi": {
        "brand": "Project-Brain ODC Gateway",
        "sign_in": "Đăng nhập",
        "subtitle_auth": "Đăng nhập bằng tài khoản ODC để cấp quyền cho CodeVista.",
        "subtitle_device": "Nhập mã xác thực hiển thị trên terminal và đăng nhập.",
        "device_title": "Xác thực thiết bị CLI",
        "identifier_label": "Tên đăng nhập hoặc Email nội bộ",
        "identifier_placeholder": "dev.user hoặc user@odc.local",
        "password_label": "Mật khẩu",
        "show_password": "Hiện",
        "hide_password": "Ẩn",
        "user_code_label": "Mã thiết bị",
        "user_code_hint": "Mã 8 ký tự hiển thị trên CodeVista CLI (VD: ABCD-EFGH)",
        "approve_device": "Cấp quyền thiết bị",
        "deny_device": "Từ chối",
        "request_context": "Yêu cầu từ ứng dụng",
        "device_approved_title": "Đã cấp quyền thiết bị",
        "device_approved_body": "Thiết bị CodeVista CLI đã được xác thực. Bạn có thể đóng tab này và quay lại terminal.",
        "device_denied_title": "Đã từ chối yêu cầu",
        "device_denied_body": "Yêu cầu xác thực thiết bị đã bị từ chối. Bạn có thể đóng tab này.",
        "error_title": "Lỗi xác thực",
        "back_device": "Quay lại xác thực thiết bị",
        "lang_toggle": "ENGLISH",
        "theme_toggle": "Giao diện",
        "internal_notice": "Xác thực nội bộ ODC. Không sử dụng nhà cung cấp danh tính bên ngoài.",
        "err_invalid_creds": "Tên đăng nhập/email hoặc mật khẩu không đúng, hoặc tài khoản đã bị vô hiệu hóa.",
        "err_llm_denied": "Vai trò này không được phép đăng nhập vào cổng LLM.",
        "err_invalid_csrf": "Mã CSRF không hợp lệ hoặc đã hết hạn. Vui lòng thử đăng nhập lại.",
        "err_rate_ip": "Quá nhiều lần đăng nhập từ IP này. Vui lòng thử lại sau.",
        "err_rate_user": "Quá nhiều lần đăng nhập cho tài khoản này. Vui lòng thử lại sau.",
        "err_account_locked": "Tài khoản đang tạm khóa. Vui lòng thử lại sau {seconds} giây.",
        "err_device_disabled": "Luồng xác thực thiết bị đang bị vô hiệu hóa bởi chính sách cổng.",
        "err_invalid_user_code": "Định dạng mã thiết bị hoặc thao tác không hợp lệ.",
        "err_device_not_found": "Mã thiết bị không tồn tại, đã được sử dụng hoặc đã hết hạn.",
        "err_bad_request": "Tham số yêu cầu cấp quyền OAuth không hợp lệ.",
    },
}

_BASE_CSS = """
:root {
  color-scheme: light dark;
  --bg: light-dark(#f4f7fa, #0b121b);
  --surface: light-dark(#ffffff, #111b27);
  --surface-alt: light-dark(#edf2f7, #172333);
  --border: light-dark(#d5dfea, #26374b);
  --border-strong: light-dark(#b5c6d8, #374f6b);
  --text: light-dark(#0f172a, #edf2f7);
  --text-muted: light-dark(#475569, #94a3b8);
  --primary: light-dark(#0f766e, #14b8a6);
  --primary-hover: light-dark(#115e59, #2dd4bf);
  --primary-text: light-dark(#ffffff, #04201e);
  --accent: light-dark(#4338ca, #818cf8);
  --danger: light-dark(#dc2626, #f87171);
  --danger-bg: light-dark(#fef2f2, #38151d);
  --danger-border: light-dark(#fecaca, #7f1d1d);
  --success: light-dark(#059669, #34d399);
  --success-bg: light-dark(#ecfdf5, #093529);
  --success-border: light-dark(#a7f3d0, #065f46);
  --focus: light-dark(#0f766e, #2dd4bf);
  --radius: 14px;
  --radius-sm: 8px;
  --shadow: 0 12px 32px light-dark(rgba(15, 23, 42, 0.08), rgba(0, 0, 0, 0.5));
  --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
:root:has(> head > meta[name="color-scheme"][content="dark"]) { color-scheme: dark; }
:root:has(> head > meta[name="color-scheme"][content="light"]) { color-scheme: light; }
*, *::before, *::after { box-sizing: border-box; }
body {
  margin: 0;
  min-height: 100vh;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Helvetica, Arial, sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
}
a { color: var(--primary); text-decoration: none; }
a:hover { text-decoration: underline; }
:focus-visible { outline: 2.5px solid var(--focus); outline-offset: 2px; }
.topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  flex-wrap: wrap;
  padding: 0.85rem 1.25rem;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
}
.brand-wrap {
  display: flex;
  align-items: center;
  gap: 0.65rem;
  font-weight: 700;
  font-size: 1rem;
  letter-spacing: -0.015em;
}
.brand-mark {
  width: 32px;
  height: 32px;
  border-radius: 9px;
  background: linear-gradient(135deg, var(--primary), var(--accent));
  color: #ffffff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 0.8rem;
  font-weight: 800;
  flex-shrink: 0;
}
.controls-row { display: flex; gap: 0.5rem; align-items: center; }
.auth-shell {
  min-height: calc(100vh - 64px);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 1.5rem 1rem;
}
.card {
  width: 100%;
  max-width: 440px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow);
  padding: 1.85rem;
}
.card h1 {
  margin: 0 0 0.35rem;
  font-size: 1.35rem;
  letter-spacing: -0.02em;
}
.muted { color: var(--text-muted); font-size: 0.88rem; margin: 0 0 1rem; }
.notice { color: var(--text-muted); font-size: 0.8rem; margin: 1.1rem 0 0; }
.field {
  display: flex;
  flex-direction: column;
  gap: 0.32rem;
  margin-block-end: 1rem;
}
.field label { font-weight: 600; font-size: 0.86rem; }
.field-hint { color: var(--text-muted); font-size: 0.78rem; }
.input-row { display: flex; gap: 0.45rem; align-items: stretch; }
input {
  font: inherit;
  font-size: 0.94rem;
  min-height: 42px;
  padding: 0.55rem 0.78rem;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--text);
  width: 100%;
}
input:hover { border-color: var(--border-strong); }
.code-input {
  font-family: var(--mono);
  font-size: 1.25rem;
  font-weight: 700;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  text-align: center;
}
button, .btn {
  font: inherit;
  font-weight: 600;
  font-size: 0.88rem;
  min-height: 40px;
  padding: 0.48rem 0.9rem;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--text);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  white-space: nowrap;
}
button:hover, .btn:hover { background: var(--surface-alt); border-color: var(--border-strong); text-decoration: none; }
.btn-primary {
  background: var(--primary);
  border-color: var(--primary);
  color: var(--primary-text);
}
.btn-primary:hover {
  background: var(--primary-hover);
  border-color: var(--primary-hover);
  color: var(--primary-text);
}
.btn-danger {
  background: var(--danger-bg);
  border-color: var(--danger-border);
  color: var(--danger);
}
.btn-danger:hover { background: var(--danger); border-color: var(--danger); color: #ffffff; }
.btn-sm { min-height: 32px; padding: 0.25rem 0.65rem; font-size: 0.78rem; }
.btn-block { width: 100%; }
.btn-group { display: flex; gap: 0.5rem; flex-wrap: wrap; align-items: center; }
.btn-flex { flex: 1; }
.context-chip {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.28rem 0.65rem;
  border-radius: 999px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  font-size: 0.8rem;
  color: var(--text-muted);
  margin-block-end: 1rem;
  word-break: break-word;
}
.mono { font-family: var(--mono); font-size: 0.82rem; }
.alert {
  padding: 0.75rem 0.95rem;
  border-radius: var(--radius-sm);
  font-size: 0.88rem;
  margin-block-end: 1rem;
  border: 1px solid var(--border);
}
.alert-error { background: var(--danger-bg); border-color: var(--danger-border); color: var(--danger); }
.alert-success { background: var(--success-bg); border-color: var(--success-border); color: var(--success); }
@media (max-width: 480px) {
  .card { padding: 1.35rem; }
  .btn-group { flex-direction: column; align-items: stretch; }
}
""".strip()

_FOUC_THEME_SCRIPT = """
(function() {
  try {
    var saved = localStorage.getItem("pb_color_scheme");
    if (saved === "dark" || saved === "light") {
      var m = document.querySelector('meta[name="color-scheme"]');
      if (m) m.setAttribute("content", saved);
    }
  } catch (e) {}
})();
""".strip()

_SHELL_TEMPLATE = """<!doctype html>
<html lang="{lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <script nonce="{csp_nonce}">{fouc_script}</script>
  <title>{title} - {brand}</title>
  <style nonce="{csp_nonce}">{css}</style>
</head>
<body>
  <header class="topbar">
    <div class="brand-wrap">
      <span class="brand-mark" aria-hidden="true">PB</span>
      <span data-i18n="brand">{brand}</span>
    </div>
    <div class="controls-row">
      <button type="button" id="lang-toggle-btn" class="btn-sm">{lang_toggle}</button>
      <button type="button" id="theme-toggle-btn" class="btn-sm" data-i18n="theme_toggle">{theme_toggle}</button>
    </div>
  </header>
  <main class="auth-shell">
    {body}
  </main>
  <script nonce="{csp_nonce}">{ui_script}</script>
</body>
</html>"""

_LOGIN_FORM_TEMPLATE = """
<section class="card">
  <h1 data-i18n="sign_in">{sign_in}</h1>
  <p class="muted" data-i18n="subtitle_auth">{subtitle_auth}</p>
  {context_chip}
  {error_banner}
  <form method="POST" action="/oauth/login">
    <input type="hidden" name="csrf_token" value="{csrf_token}">
    <input type="hidden" name="client_id" value="{client_id}">
    <input type="hidden" name="response_type" value="{response_type}">
    <input type="hidden" name="redirect_uri" value="{redirect_uri}">
    <input type="hidden" name="code_challenge" value="{code_challenge}">
    <input type="hidden" name="code_challenge_method" value="{code_challenge_method}">
    <input type="hidden" name="state" value="{state}">
    <input type="hidden" name="device_id" value="{device_id}">
    <input type="hidden" name="client_type" value="{client_type}">

    <div class="field">
      <label for="identifier" data-i18n="identifier_label">{identifier_label}</label>
      <input id="identifier" name="identifier" type="text" autocomplete="username" spellcheck="false" autocapitalize="none" enterkeyhint="next" placeholder="{identifier_placeholder}" required value="{identifier_prefill}">
    </div>

    <div class="field">
      <label for="password" data-i18n="password_label">{password_label}</label>
      <div class="input-row">
        <input id="password" name="password" type="password" autocomplete="current-password" enterkeyhint="done" required>
        <button type="button" id="toggle-password-btn" aria-pressed="false" data-i18n="show_password">{show_password}</button>
      </div>
    </div>

    <button type="submit" class="btn-primary btn-block" data-i18n="sign_in">{sign_in}</button>
  </form>
  <p class="notice" data-i18n="internal_notice">{internal_notice}</p>
</section>
""".strip()

_DEVICE_FORM_TEMPLATE = """
<section class="card">
  <h1 data-i18n="device_title">{device_title}</h1>
  <p class="muted" data-i18n="subtitle_device">{subtitle_device}</p>
  {error_banner}
  <form method="POST" action="/device/approve">
    <input type="hidden" name="csrf_token" value="{csrf_token}">

    <div class="field">
      <label for="user_code" data-i18n="user_code_label">{user_code_label}</label>
      <input id="user_code" name="user_code" type="text" class="code-input" autocomplete="one-time-code" spellcheck="false" autocapitalize="characters" maxlength="9" placeholder="XXXX-XXXX" aria-describedby="user-code-help" required value="{initial_user_code}">
      <span id="user-code-help" class="field-hint" data-i18n="user_code_hint">{user_code_hint}</span>
    </div>

    <div class="field">
      <label for="identifier" data-i18n="identifier_label">{identifier_label}</label>
      <input id="identifier" name="identifier" type="text" autocomplete="username" spellcheck="false" autocapitalize="none" enterkeyhint="next" placeholder="{identifier_placeholder}" required value="{identifier_prefill}">
    </div>

    <div class="field">
      <label for="password" data-i18n="password_label">{password_label}</label>
      <div class="input-row">
        <input id="password" name="password" type="password" autocomplete="current-password" enterkeyhint="done" required>
        <button type="button" id="toggle-password-btn" aria-pressed="false" data-i18n="show_password">{show_password}</button>
      </div>
    </div>

    <div class="btn-group">
      <button type="submit" name="action" value="approve" class="btn-primary btn-flex" data-i18n="approve_device">{approve_device}</button>
      <button type="submit" name="action" value="deny" class="btn-danger" data-i18n="deny_device">{deny_device}</button>
    </div>
  </form>
  <p class="notice" data-i18n="internal_notice">{internal_notice}</p>
</section>
""".strip()

_DEVICE_RESULT_TEMPLATE = """
<section class="card">
  <h1 data-i18n="{title_key}">{title_text}</h1>
  <div class="context-chip mono">{user_code} · {identity_label}</div>
  <div class="alert {alert_class}" role="status" data-i18n="{body_key}">{body_text}</div>
  <a href="/device" class="btn" data-i18n="back_device">{back_device}</a>
</section>
""".strip()

_ERROR_TEMPLATE = """
<section class="card">
  <h1 data-i18n="error_title">{error_title}</h1>
  {code_chip}
  <div class="alert alert-error" role="alert">{message}</div>
  <a href="/device" class="btn" data-i18n="back_device">{back_device}</a>
</section>
""".strip()


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _build_ui_script(lang: str) -> str:
    keys = (
        "brand",
        "sign_in",
        "subtitle_auth",
        "subtitle_device",
        "device_title",
        "identifier_label",
        "password_label",
        "show_password",
        "hide_password",
        "user_code_label",
        "user_code_hint",
        "approve_device",
        "deny_device",
        "request_context",
        "device_approved_title",
        "device_approved_body",
        "device_denied_title",
        "device_denied_body",
        "error_title",
        "back_device",
        "lang_toggle",
        "theme_toggle",
        "internal_notice",
    )
    dict_payload = {
        "en": {k: _UI_STRINGS["en"][k] for k in keys},
        "vi": {k: _UI_STRINGS["vi"][k] for k in keys},
    }
    dict_json = json.dumps(dict_payload, ensure_ascii=True).replace("<", "\\u003c")
    return f"""
(function() {{
  var DICT = {dict_json};
  var currentLang = {json.dumps("vi" if lang == "vi" else "en")};
  try {{
    var saved = localStorage.getItem("pb_lang");
    if (saved === "en" || saved === "vi") currentLang = saved;
  }} catch (e) {{}}
  function applyLang(next) {{
    currentLang = next === "vi" ? "vi" : "en";
    document.documentElement.lang = currentLang;
    try {{
      localStorage.setItem("pb_lang", currentLang);
      document.cookie = "pb_lang=" + currentLang + "; Path=/; SameSite=Lax; Max-Age=31536000";
    }} catch (e) {{}}
    var d = DICT[currentLang] || DICT.en;
    var nodes = document.querySelectorAll("[data-i18n]");
    for (var i = 0; i < nodes.length; i++) {{
      var k = nodes[i].getAttribute("data-i18n");
      if (k && d[k] !== undefined) nodes[i].textContent = d[k];
    }}
    var btn = document.getElementById("lang-toggle-btn");
    if (btn && d.lang_toggle) btn.textContent = d.lang_toggle;
  }}
  function toggleTheme() {{
    var meta = document.querySelector('meta[name="color-scheme"]');
    var cur = "light dark";
    try {{ cur = localStorage.getItem("pb_color_scheme") || "light dark"; }} catch (e) {{}}
    var sysDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    var isDark = cur === "dark" || (cur === "light dark" && sysDark);
    var target = isDark ? "light" : "dark";
    try {{ localStorage.setItem("pb_color_scheme", target); }} catch (e) {{}}
    if (meta) meta.setAttribute("content", target);
  }}
  document.addEventListener("DOMContentLoaded", function() {{
    applyLang(currentLang);
    var langBtn = document.getElementById("lang-toggle-btn");
    if (langBtn) langBtn.addEventListener("click", function() {{ applyLang(currentLang === "en" ? "vi" : "en"); }});
    var themeBtn = document.getElementById("theme-toggle-btn");
    if (themeBtn) themeBtn.addEventListener("click", toggleTheme);
    var pwBtn = document.getElementById("toggle-password-btn");
    var pwInput = document.getElementById("password");
    if (pwBtn && pwInput) {{
      pwBtn.addEventListener("click", function() {{
        var showing = pwInput.type === "text";
        pwInput.type = showing ? "password" : "text";
        pwBtn.setAttribute("aria-pressed", showing ? "false" : "true");
        var d = DICT[currentLang] || DICT.en;
        pwBtn.textContent = showing ? (d.show_password || "Show") : (d.hide_password || "Hide");
      }});
    }}
    var codeEl = document.getElementById("user_code");
    if (codeEl) {{
      codeEl.addEventListener("input", function() {{
        var clean = codeEl.value.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 8);
        codeEl.value = clean.length > 4 ? clean.slice(0, 4) + "-" + clean.slice(4) : clean;
      }});
    }}
  }});
}})();
""".strip()


# ---------------------------------------------------------------------------
# Response & Request Helpers (Plan §2.12)
# ---------------------------------------------------------------------------


def _resolve_lang(request: Request) -> str:
    qp = (request.query_params.get("lang") or "").strip().lower()
    if qp in ("en", "vi"):
        return qp
    cookie_lang = (
        request.cookies.get("pb_lang") or request.cookies.get("cv_lang") or ""
    ).strip().lower()
    if cookie_lang in ("en", "vi"):
        return cookie_lang
    return "en"


def _msg(lang: str, key: str, **fmt: Any) -> str:
    norm = "vi" if lang == "vi" else "en"
    text = _UI_STRINGS[norm][key]
    return text.format(**fmt) if fmt else text


def _html(
    body_html: str,
    *,
    title: str,
    lang: str = "en",
    form_action: str,
    extra_csp: str = "",
    status_code: int = 200,
    headers: Optional[Dict[str, str]] = None,
) -> HTMLResponse:
    """Wrap body markup in a nonce-CSP bilingual HTML shell with strict security headers."""
    norm_lang = "vi" if lang == "vi" else "en"
    strings = _UI_STRINGS[norm_lang]
    csp_nonce = secrets.token_hex(16)
    safe_form_action = _CSP_UNSAFE_RE.sub("", (form_action or "'self'").strip()) or "'self'"

    csp_parts = [
        "default-src 'none'",
        f"script-src 'nonce-{csp_nonce}'",
        f"style-src 'nonce-{csp_nonce}'",
        "img-src 'self' data:",
        "connect-src 'self'",
        f"form-action {safe_form_action}",
        "base-uri 'none'",
        "frame-ancestors 'none'",
    ]
    if extra_csp and extra_csp.strip():
        cleaned_extra = extra_csp.replace("\r", "").replace("\n", "").strip().strip(";")
        if cleaned_extra:
            csp_parts.append(cleaned_extra)

    doc = _SHELL_TEMPLATE.format(
        lang=norm_lang,
        csp_nonce=_esc(csp_nonce),
        fouc_script=_FOUC_THEME_SCRIPT,
        title=_esc(title),
        brand=_esc(strings["brand"]),
        css=_BASE_CSS,
        lang_toggle=_esc(strings["lang_toggle"]),
        theme_toggle=_esc(strings["theme_toggle"]),
        body=body_html,
        ui_script=_build_ui_script(norm_lang),
    )

    resp_headers: Dict[str, str] = {}
    if headers:
        resp_headers.update(headers)
    resp_headers.update(
        {
            "Content-Security-Policy": "; ".join(csp_parts),
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
        }
    )
    return HTMLResponse(content=doc, status_code=status_code, headers=resp_headers)


def _json_no_store(
    payload: Dict[str, Any],
    status_code: int = 200,
    extra_headers: Optional[Dict[str, str]] = None,
) -> JSONResponse:
    """Return JSON response with no-store caching and strict anti-framing CSP headers."""
    headers: Dict[str, str] = {}
    if extra_headers:
        headers.update(extra_headers)
    headers.update(
        {
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
        }
    )
    return JSONResponse(content=payload, status_code=status_code, headers=headers)


def _oauth_error(
    status_code: int,
    error: str,
    description: str = "",
    extra_headers: Optional[Dict[str, str]] = None,
) -> JSONResponse:
    """Return an RFC 6749 / RFC 8628 error JSON payload with no-store headers."""
    body: Dict[str, Any] = {"error": error}
    if description:
        body["error_description"] = description
    return _json_no_store(body, status_code=status_code, extra_headers=extra_headers)


def _render_error_body(lang: str, message: str, code: str = "") -> str:
    strings = _UI_STRINGS["vi" if lang == "vi" else "en"]
    code_chip = f'<div class="context-chip mono">{_esc(code)}</div>' if code else ""
    return _ERROR_TEMPLATE.format(
        error_title=_esc(strings["error_title"]),
        code_chip=code_chip,
        message=_esc(message),
        back_device=_esc(strings["back_device"]),
    )


def _render_login_body(
    lang: str,
    params: Dict[str, str],
    csrf_token: str,
    *,
    error: str = "",
    identifier_prefill: str = "",
) -> str:
    strings = _UI_STRINGS["vi" if lang == "vi" else "en"]
    ctx_parts = []
    if params.get("client_type"):
        ctx_parts.append(params["client_type"])
    if params.get("device_id"):
        ctx_parts.append(params["device_id"])
    context_chip = (
        f'<div class="context-chip"><span data-i18n="request_context">'
        f'{_esc(strings["request_context"])}</span>: '
        f'<strong class="mono">{_esc(" / ".join(ctx_parts))}</strong></div>'
        if ctx_parts
        else ""
    )
    error_banner = (
        f'<div class="alert alert-error" role="alert">{_esc(error)}</div>'
        if error
        else ""
    )
    return _LOGIN_FORM_TEMPLATE.format(
        sign_in=_esc(strings["sign_in"]),
        subtitle_auth=_esc(strings["subtitle_auth"]),
        context_chip=context_chip,
        error_banner=error_banner,
        csrf_token=_esc(csrf_token),
        client_id=_esc(params.get("client_id", "")),
        response_type=_esc(params.get("response_type", "")),
        redirect_uri=_esc(params.get("redirect_uri", "")),
        code_challenge=_esc(params.get("code_challenge", "")),
        code_challenge_method=_esc(params.get("code_challenge_method", "")),
        state=_esc(params.get("state", "")),
        device_id=_esc(params.get("device_id", "")),
        client_type=_esc(params.get("client_type", "")),
        identifier_label=_esc(strings["identifier_label"]),
        identifier_placeholder=_esc(strings["identifier_placeholder"]),
        identifier_prefill=_esc(identifier_prefill),
        password_label=_esc(strings["password_label"]),
        show_password=_esc(strings["show_password"]),
        internal_notice=_esc(strings["internal_notice"]),
    )


def _render_device_body(
    lang: str,
    csrf_token: str,
    *,
    initial_user_code: str = "",
    error: str = "",
    identifier_prefill: str = "",
) -> str:
    strings = _UI_STRINGS["vi" if lang == "vi" else "en"]
    error_banner = (
        f'<div class="alert alert-error" role="alert">{_esc(error)}</div>'
        if error
        else ""
    )
    return _DEVICE_FORM_TEMPLATE.format(
        device_title=_esc(strings["device_title"]),
        subtitle_device=_esc(strings["subtitle_device"]),
        error_banner=error_banner,
        csrf_token=_esc(csrf_token),
        user_code_label=_esc(strings["user_code_label"]),
        user_code_hint=_esc(strings["user_code_hint"]),
        initial_user_code=_esc(initial_user_code),
        identifier_label=_esc(strings["identifier_label"]),
        identifier_placeholder=_esc(strings["identifier_placeholder"]),
        identifier_prefill=_esc(identifier_prefill),
        password_label=_esc(strings["password_label"]),
        show_password=_esc(strings["show_password"]),
        approve_device=_esc(strings["approve_device"]),
        deny_device=_esc(strings["deny_device"]),
        internal_notice=_esc(strings["internal_notice"]),
    )


def _render_device_result_body(
    lang: str, *, approved: bool, user_code: str, identity_label: str
) -> str:
    strings = _UI_STRINGS["vi" if lang == "vi" else "en"]
    title_key = "device_approved_title" if approved else "device_denied_title"
    body_key = "device_approved_body" if approved else "device_denied_body"
    alert_class = "alert-success" if approved else "alert-error"
    return _DEVICE_RESULT_TEMPLATE.format(
        title_key=title_key,
        title_text=_esc(strings[title_key]),
        user_code=_esc(user_code),
        identity_label=_esc(identity_label),
        alert_class=alert_class,
        body_key=body_key,
        body_text=_esc(strings[body_key]),
        back_device=_esc(strings["back_device"]),
    )


def _is_secure_request(request: Request, public_base_url: str) -> bool:
    return public_base_url.lower().startswith("https://") or request.url.scheme == "https"


def _set_cookie_header(
    name: str,
    value: str,
    *,
    path: str,
    secure: bool,
    max_age: int,
) -> str:
    parts = [
        f"{name}={quote(value, safe='')}",
        f"Path={path}",
        "SameSite=Lax",
        "HttpOnly",
        f"Max-Age={max(0, int(max_age))}",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


async def _parse_json_or_form(request: Request) -> Dict[str, str]:
    """Parse ``application/x-www-form-urlencoded`` or ``application/json`` body safely."""
    raw_bytes = await request.body()
    if not raw_bytes or len(raw_bytes) > _MAX_BODY_BYTES:
        return {}
    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return {}
    if not raw.strip():
        return {}

    ct = (request.headers.get("content-type") or "").lower()

    if "application/x-www-form-urlencoded" in ct:
        return {k: v for k, v in parse_qsl(raw, keep_blank_values=True)}

    if "application/json" in ct:
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        if isinstance(parsed, dict):
            return {
                str(k): str(v)
                for k, v in parsed.items()
                if v is not None and not isinstance(v, (dict, list, bool))
            }
        return {}

    # Content-Type omitted or generic: attempt JSON object first, then form-encoded
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return {
                str(k): str(v)
                for k, v in parsed.items()
                if v is not None and not isinstance(v, (dict, list, bool))
            }
    except ValueError:
        pass
    return {k: v for k, v in parse_qsl(raw, keep_blank_values=True)}


def _extract_bearer_header_only(request: Request) -> Optional[str]:
    """Extract Bearer token strictly from the Authorization header (no query/cookies)."""
    auth_header = (request.headers.get("authorization") or "").strip()
    if not auth_header:
        return None
    match = _BEARER_HEADER_RE.fullmatch(auth_header)
    if not match:
        return None
    token = match.group(1).strip()
    return token or None


def _lookup_account_for_login(identifier: str) -> Optional[Dict[str, Any]]:
    clean = (identifier or "").strip()
    if not clean:
        return None
    return fetchone(
        """
        SELECT username, email, display_name, password_hash, status, role,
               role_preset, primary_project_id, allowed_projects,
               failed_login_count, locked_until
        FROM mcp_accounts
        WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)
        """,
        (clean, clean),
    )


def _record_failed_password_attempt(account_row: Dict[str, Any], now: int) -> None:
    username = str(account_row["username"])
    locked_until = int(account_row.get("locked_until") or 0)
    old_count = int(account_row.get("failed_login_count") or 0)
    if 0 < locked_until <= now:
        old_count = 0
    new_count = old_count + 1
    max_attempts = max(1, int(getattr(env, "auth_lockout_max_attempts", 5)))
    lock_seconds = max(1, int(getattr(env, "auth_lockout_seconds", 300)))
    new_locked_until = (now + lock_seconds) if new_count >= max_attempts else 0

    with atomic_txn():
        db.execute(
            """
            UPDATE mcp_accounts
            SET failed_login_count = ?, locked_until = ?, updated_at = ?
            WHERE username = ?
            """,
            (new_count, new_locked_until, now, username),
        )


def _clear_lockout_and_touch_login(username: str, now: int) -> None:
    with atomic_txn():
        db.execute(
            """
            UPDATE mcp_accounts
            SET failed_login_count = 0, locked_until = 0, last_login_at = ?, updated_at = ?
            WHERE username = ?
            """,
            (now, now, username),
        )


def _verify_credentials_timing_safe(
    identifier: str, password: str, request: Request
) -> tuple[str, Optional[Dict[str, Any]], int]:
    """Verify identifier + password with dummy PBKDF2 work for unknown accounts.

    Returns ``(outcome, account_row, retry_after_seconds)`` where outcome is one of:
    ``"ok"``, ``"invalid"``, ``"locked"``, ``"llm_denied"``.
    """
    now = int(time.time())
    account_row = _lookup_account_for_login(identifier)

    if account_row is None:
        _verify_password(password, _get_dummy_password_hash())
        _log_audit(
            "oauth_login_failed",
            "failure",
            actor_username=identifier or None,
            target_username=identifier or None,
            request=request,
            details={"reason": "unknown_account"},
        )
        return ("invalid", None, 0)

    username = str(account_row["username"])
    locked_until = int(account_row.get("locked_until") or 0)
    if locked_until > now:
        _verify_password(password, _get_dummy_password_hash())
        retry_after = max(1, locked_until - now)
        _log_audit(
            "oauth_login_failed",
            "failure",
            actor_username=username,
            target_username=username,
            request=request,
            details={"reason": "locked", "retry_after": retry_after},
        )
        return ("locked", account_row, retry_after)

    pw_hash = account_row.get("password_hash")
    if pw_hash:
        pw_ok = _verify_password(password, pw_hash)
    else:
        _verify_password(password, _get_dummy_password_hash())
        pw_ok = False

    if not pw_ok:
        _record_failed_password_attempt(account_row, now)
        _log_audit(
            "oauth_login_failed",
            "failure",
            actor_username=username,
            target_username=username,
            request=request,
            details={"reason": "invalid_password"},
        )
        return ("invalid", account_row, 0)

    status = (account_row.get("status") or "active").strip().lower()
    if status != "active":
        _log_audit(
            "oauth_login_failed",
            "failure",
            actor_username=username,
            target_username=username,
            request=request,
            details={"reason": f"status_{status}"},
        )
        return ("invalid", account_row, 0)

    return ("ok", account_row, 0)


# ---------------------------------------------------------------------------
# OAuth 2.0 PKCE S256 & RFC 8628 Device Flow Endpoints (Spec §3.1)
# ---------------------------------------------------------------------------


@router.get("/oauth/authorize")
async def oauth_authorize(request: Request) -> HTMLResponse:
    """Render PKCE S256 login page and bind authorize parameters to a CSRF challenge."""
    ensure_auth_schema()
    ensure_gateway_schema()
    lang = _resolve_lang(request)
    settings = get_gateway_settings()

    try:
        validated = validate_authorize_params(dict(request.query_params))
    except ValueError as exc:
        return _html(
            _render_error_body(lang, str(exc) or _msg(lang, "err_bad_request"), "invalid_request"),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=400,
        )

    ctx_hash = canonical_context_hash(validated)
    csrf_token, nonce = issue_csrf("oauth_login", context_hash=ctx_hash, ttl=_CSRF_TTL_SECONDS)
    cookie = _set_cookie_header(
        _OAUTH_NONCE_COOKIE,
        nonce,
        path="/oauth",
        secure=_is_secure_request(request, settings.public_base_url),
        max_age=_CSRF_TTL_SECONDS,
    )
    form_action = f"'self' {validated['redirect_origin']}"
    return _html(
        _render_login_body(lang, validated, csrf_token),
        title=_msg(lang, "sign_in"),
        lang=lang,
        form_action=form_action,
        status_code=200,
        headers={"Set-Cookie": cookie},
    )


@router.post("/oauth/login")
async def oauth_login(request: Request) -> Response:
    """Authenticate user, consume CSRF challenge, and redirect with single-use PKCE code."""
    ensure_auth_schema()
    ensure_gateway_schema()
    lang = _resolve_lang(request)
    settings = get_gateway_settings()
    secure = _is_secure_request(request, settings.public_base_url)

    form = await _parse_json_or_form(request)
    try:
        validated = validate_authorize_params(form)
    except ValueError as exc:
        return _html(
            _render_error_body(lang, str(exc) or _msg(lang, "err_bad_request"), "invalid_request"),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=400,
        )

    form_action = f"'self' {validated['redirect_origin']}"
    ctx_hash = canonical_context_hash(validated)
    nonce = (request.cookies.get(_OAUTH_NONCE_COOKIE) or "").strip()
    csrf_token = (form.get("csrf_token") or "").strip()

    if not consume_csrf(csrf_token, nonce, "oauth_login", context_hash=ctx_hash):
        return _html(
            _render_error_body(lang, _msg(lang, "err_invalid_csrf"), "invalid_csrf"),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=403,
        )

    client_ip = _client_ip(request) or "127.0.0.1"
    ip_ok, ip_retry = _oauth_ip_limiter.allow(
        client_ip, "oauth_login:ip", settings.rate_limit_ip_max, _RATE_WINDOW_SECONDS
    )
    if not ip_ok:
        return _html(
            _render_error_body(lang, _msg(lang, "err_rate_ip"), "rate_limited"),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=429,
            headers={"Retry-After": str(ip_retry)},
        )

    identifier = (
        form.get("identifier") or form.get("email") or form.get("username") or ""
    ).strip()
    norm_id = identifier.lower() or "empty"
    user_ok, user_retry = _oauth_user_limiter.allow(
        norm_id, "oauth_login:user", settings.rate_limit_user_max, _RATE_WINDOW_SECONDS
    )
    if not user_ok:
        return _html(
            _render_error_body(lang, _msg(lang, "err_rate_user"), "rate_limited"),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=429,
            headers={"Retry-After": str(user_retry)},
        )

    password = form.get("password") or ""
    outcome, account_row, retry_after = _verify_credentials_timing_safe(
        identifier, password, request
    )

    if outcome == "locked":
        return _html(
            _render_error_body(
                lang,
                _msg(lang, "err_account_locked", seconds=retry_after),
                "account_locked",
            ),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    if outcome != "ok" or account_row is None:
        next_csrf, next_nonce = issue_csrf(
            "oauth_login", context_hash=ctx_hash, ttl=_CSRF_TTL_SECONDS
        )
        cookie = _set_cookie_header(
            _OAUTH_NONCE_COOKIE, next_nonce, path="/oauth", secure=secure, max_age=_CSRF_TTL_SECONDS
        )
        return _html(
            _render_login_body(
                lang,
                validated,
                next_csrf,
                error=_msg(lang, "err_invalid_creds"),
                identifier_prefill=identifier,
            ),
            title=_msg(lang, "sign_in"),
            lang=lang,
            form_action=form_action,
            status_code=401,
            headers={"Set-Cookie": cookie},
        )

    username = str(account_row["username"])
    if not _is_llm_allowed(username, account_row):
        _log_audit(
            "oauth_login_denied",
            "denied",
            actor_username=username,
            target_username=username,
            request=request,
            details={"reason": "llm_forbidden"},
        )
        next_csrf, next_nonce = issue_csrf(
            "oauth_login", context_hash=ctx_hash, ttl=_CSRF_TTL_SECONDS
        )
        cookie = _set_cookie_header(
            _OAUTH_NONCE_COOKIE, next_nonce, path="/oauth", secure=secure, max_age=_CSRF_TTL_SECONDS
        )
        return _html(
            _render_login_body(
                lang,
                validated,
                next_csrf,
                error=_msg(lang, "err_llm_denied"),
                identifier_prefill=identifier,
            ),
            title=_msg(lang, "sign_in"),
            lang=lang,
            form_action=form_action,
            status_code=403,
            headers={"Set-Cookie": cookie},
        )

    now = int(time.time())
    _clear_lockout_and_touch_login(username, now)
    project_id = _resolve_default_project_id(account_row)

    try:
        raw_code = create_authorization_code(username, validated, project_id)
    except OAuthError as exc:
        return _html(
            _render_error_body(lang, exc.description or exc.error, exc.error),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=exc.status_code,
        )

    _log_audit(
        "oauth_login_success",
        "success",
        actor_username=username,
        target_username=username,
        request=request,
        details={"flow": "pkce", "client_type": validated.get("client_type")},
    )

    redirect_target = (
        f"{validated['redirect_uri']}"
        f"?code={quote(raw_code, safe='')}"
        f"&state={quote(validated['state'], safe='')}"
    )
    clear_cookie = _set_cookie_header(
        _OAUTH_NONCE_COOKIE, "", path="/oauth", secure=secure, max_age=0
    )
    return RedirectResponse(
        url=redirect_target,
        status_code=302,
        headers={
            "Set-Cookie": clear_cookie,
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
        },
    )


@router.post("/oauth/device/code")
async def oauth_device_code(request: Request) -> JSONResponse:
    """Issue an RFC 8628 device authorization pair (``pbdc_*`` + ``XXXX-XXXX``)."""
    ensure_gateway_schema()
    settings = get_gateway_settings()
    if not settings.allow_device_flow:
        return _oauth_error(403, "access_denied", "Device authorization flow is disabled")

    client_ip = _client_ip(request) or "127.0.0.1"
    ip_ok, ip_retry = _oauth_ip_limiter.allow(
        client_ip, "oauth_device_code:ip", settings.rate_limit_ip_max, _RATE_WINDOW_SECONDS
    )
    if not ip_ok:
        return _oauth_error(
            429,
            "slow_down",
            "Too many device code requests from this IP",
            extra_headers={"Retry-After": str(ip_retry)},
        )

    body = await _parse_json_or_form(request)
    client_id = (body.get("client_id") or "").strip()
    device_id = body.get("device_id") or None
    client_type = body.get("client_type") or None

    try:
        payload = create_device_code(client_id, device_id, client_type, settings)
    except OAuthError as exc:
        return _oauth_error(exc.status_code, exc.error, exc.description)

    return _json_no_store(payload, status_code=200)


@router.get("/device")
async def device_page(request: Request) -> HTMLResponse:
    """Render RFC 8628 device verification and approval page."""
    ensure_auth_schema()
    ensure_gateway_schema()
    lang = _resolve_lang(request)
    settings = get_gateway_settings()
    if not settings.allow_device_flow:
        return _html(
            _render_error_body(lang, _msg(lang, "err_device_disabled"), "access_denied"),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=403,
        )

    raw_code = (request.query_params.get("user_code") or "").strip()
    normalized = ""
    if raw_code:
        try:
            normalized = validate_user_code(raw_code)
        except ValueError:
            normalized = ""

    csrf_token, nonce = issue_csrf("device_approve", context_hash=None, ttl=_CSRF_TTL_SECONDS)
    cookie = _set_cookie_header(
        _DEVICE_NONCE_COOKIE,
        nonce,
        path="/device",
        secure=_is_secure_request(request, settings.public_base_url),
        max_age=_CSRF_TTL_SECONDS,
    )
    return _html(
        _render_device_body(lang, csrf_token, initial_user_code=normalized),
        title=_msg(lang, "device_title"),
        lang=lang,
        form_action="'self'",
        status_code=200,
        headers={"Set-Cookie": cookie},
    )


@router.post("/device/approve")
async def device_approve(request: Request) -> HTMLResponse:
    """Authenticate user and approve or deny a pending RFC 8628 device code."""
    ensure_auth_schema()
    ensure_gateway_schema()
    lang = _resolve_lang(request)
    settings = get_gateway_settings()
    secure = _is_secure_request(request, settings.public_base_url)

    if not settings.allow_device_flow:
        return _html(
            _render_error_body(lang, _msg(lang, "err_device_disabled"), "access_denied"),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=403,
        )

    form = await _parse_json_or_form(request)
    nonce = (request.cookies.get(_DEVICE_NONCE_COOKIE) or "").strip()
    csrf_token = (form.get("csrf_token") or "").strip()

    if not consume_csrf(csrf_token, nonce, "device_approve", context_hash=None):
        return _html(
            _render_error_body(lang, _msg(lang, "err_invalid_csrf"), "invalid_csrf"),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=403,
        )

    client_ip = _client_ip(request) or "127.0.0.1"
    ip_ok, ip_retry = _oauth_ip_limiter.allow(
        client_ip, "device_approve:ip", settings.rate_limit_ip_max, _RATE_WINDOW_SECONDS
    )
    if not ip_ok:
        return _html(
            _render_error_body(lang, _msg(lang, "err_rate_ip"), "rate_limited"),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=429,
            headers={"Retry-After": str(ip_retry)},
        )

    identifier = (
        form.get("identifier") or form.get("email") or form.get("username") or ""
    ).strip()
    norm_id = identifier.lower() or "empty"
    user_ok, user_retry = _oauth_user_limiter.allow(
        norm_id, "device_approve:user", settings.rate_limit_user_max, _RATE_WINDOW_SECONDS
    )
    if not user_ok:
        return _html(
            _render_error_body(lang, _msg(lang, "err_rate_user"), "rate_limited"),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=429,
            headers={"Retry-After": str(user_retry)},
        )

    raw_user_code = (form.get("user_code") or "").strip()
    action = (form.get("action") or "").strip().lower()
    password = form.get("password") or ""

    outcome, account_row, retry_after = _verify_credentials_timing_safe(
        identifier, password, request
    )
    if outcome == "locked":
        return _html(
            _render_error_body(
                lang,
                _msg(lang, "err_account_locked", seconds=retry_after),
                "account_locked",
            ),
            title=_msg(lang, "error_title"),
            lang=lang,
            form_action="'self'",
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    if outcome != "ok" or account_row is None:
        next_csrf, next_nonce = issue_csrf("device_approve", context_hash=None, ttl=_CSRF_TTL_SECONDS)
        cookie = _set_cookie_header(
            _DEVICE_NONCE_COOKIE, next_nonce, path="/device", secure=secure, max_age=_CSRF_TTL_SECONDS
        )
        return _html(
            _render_device_body(
                lang,
                next_csrf,
                initial_user_code=raw_user_code,
                error=_msg(lang, "err_invalid_creds"),
                identifier_prefill=identifier,
            ),
            title=_msg(lang, "device_title"),
            lang=lang,
            form_action="'self'",
            status_code=401,
            headers={"Set-Cookie": cookie},
        )

    try:
        norm_code = validate_user_code(raw_user_code)
    except ValueError:
        norm_code = ""

    if action not in ("approve", "deny") or not norm_code:
        next_csrf, next_nonce = issue_csrf("device_approve", context_hash=None, ttl=_CSRF_TTL_SECONDS)
        cookie = _set_cookie_header(
            _DEVICE_NONCE_COOKIE, next_nonce, path="/device", secure=secure, max_age=_CSRF_TTL_SECONDS
        )
        return _html(
            _render_device_body(
                lang,
                next_csrf,
                initial_user_code=raw_user_code,
                error=_msg(lang, "err_invalid_user_code"),
                identifier_prefill=identifier,
            ),
            title=_msg(lang, "device_title"),
            lang=lang,
            form_action="'self'",
            status_code=400,
            headers={"Set-Cookie": cookie},
        )

    username = str(account_row["username"])
    if action == "approve" and not _is_llm_allowed(username, account_row):
        _log_audit(
            "oauth_device_denied",
            "denied",
            actor_username=username,
            target_username=username,
            request=request,
            details={"reason": "llm_forbidden", "user_code": norm_code},
        )
        next_csrf, next_nonce = issue_csrf("device_approve", context_hash=None, ttl=_CSRF_TTL_SECONDS)
        cookie = _set_cookie_header(
            _DEVICE_NONCE_COOKIE, next_nonce, path="/device", secure=secure, max_age=_CSRF_TTL_SECONDS
        )
        return _html(
            _render_device_body(
                lang,
                next_csrf,
                initial_user_code=norm_code,
                error=_msg(lang, "err_llm_denied"),
                identifier_prefill=identifier,
            ),
            title=_msg(lang, "device_title"),
            lang=lang,
            form_action="'self'",
            status_code=403,
            headers={"Set-Cookie": cookie},
        )

    try:
        approve_device_code(norm_code, username, action)
    except OAuthError as exc:
        err_key = "err_llm_denied" if exc.status_code == 403 else "err_device_not_found"
        next_csrf, next_nonce = issue_csrf("device_approve", context_hash=None, ttl=_CSRF_TTL_SECONDS)
        cookie = _set_cookie_header(
            _DEVICE_NONCE_COOKIE, next_nonce, path="/device", secure=secure, max_age=_CSRF_TTL_SECONDS
        )
        return _html(
            _render_device_body(
                lang,
                next_csrf,
                initial_user_code=norm_code,
                error=_msg(lang, err_key),
                identifier_prefill=identifier,
            ),
            title=_msg(lang, "device_title"),
            lang=lang,
            form_action="'self'",
            status_code=exc.status_code,
            headers={"Set-Cookie": cookie},
        )

    if action == "approve":
        _clear_lockout_and_touch_login(username, int(time.time()))

    _log_audit(
        "oauth_device_approved" if action == "approve" else "oauth_device_denied",
        "success",
        actor_username=username,
        target_username=username,
        request=request,
        details={"action": action, "user_code": norm_code},
    )

    identity_label = str(account_row.get("email") or username)
    clear_cookie = _set_cookie_header(
        _DEVICE_NONCE_COOKIE, "", path="/device", secure=secure, max_age=0
    )
    return _html(
        _render_device_result_body(
            lang,
            approved=(action == "approve"),
            user_code=norm_code,
            identity_label=identity_label,
        ),
        title=_msg(lang, "device_approved_title" if action == "approve" else "device_denied_title"),
        lang=lang,
        form_action="'self'",
        status_code=200,
        headers={"Set-Cookie": clear_cookie},
    )


@router.post("/oauth/token")
async def oauth_token(request: Request) -> JSONResponse:
    """Exchange PKCE auth code, device code, or refresh token for a CodeVista TokenBundle."""
    ensure_auth_schema()
    ensure_gateway_schema()
    settings = get_gateway_settings()
    body = await _parse_json_or_form(request)

    grant_type = (body.get("grant_type") or "").strip()
    client_id = (body.get("client_id") or "").strip()

    try:
        if grant_type == "authorization_code":
            bundle = exchange_authorization_code(
                (body.get("code") or "").strip(),
                (body.get("code_verifier") or "").strip(),
                (body.get("redirect_uri") or "").strip(),
                client_id,
            )
            return _json_no_store(bundle, status_code=200)

        if grant_type == "urn:ietf:params:oauth:grant-type:device_code":
            bundle = poll_device_code(
                (body.get("device_code") or "").strip(),
                client_id,
                settings,
            )
            return _json_no_store(bundle, status_code=200)

        if grant_type == "refresh_token":
            bundle = rotate_refresh_token(
                (body.get("refresh_token") or "").strip(),
                client_id,
                settings,
            )
            return _json_no_store(bundle, status_code=200)
    except OAuthError as exc:
        return _oauth_error(exc.status_code, exc.error, exc.description)

    return _oauth_error(400, "unsupported_grant_type", "Unsupported grant_type")


@router.get("/oauth/userinfo")
async def oauth_userinfo(request: Request) -> JSONResponse:
    """Return CodeVista UserInfoSchema strictly from ``Authorization: Bearer`` header."""
    ensure_auth_schema()
    ensure_gateway_schema()

    # Never accept query tokens or cookies (INV-06, INV-08)
    if "token" in request.query_params or "api_key" in request.query_params:
        return _oauth_error(401, "invalid_token")

    raw_token = _extract_bearer_header_only(request)
    if not raw_token:
        return _oauth_error(401, "invalid_token")

    key_row = resolve_gateway_token(raw_token)
    if key_row is None:
        return _oauth_error(401, "invalid_token")

    username = str(key_row.get("username") or "").strip()
    account_row = _fetch_account_row(username) if username else None
    if (
        account_row is None
        or (account_row.get("status") or "active").strip().lower() != "active"
    ):
        return _oauth_error(401, "invalid_token")

    if not _is_llm_allowed(username, account_row):
        return _oauth_error(
            403,
            "access_denied",
            "Role is not permitted to invoke LLM inference",
        )

    settings = get_gateway_settings()
    project_id = _resolve_default_project_id(account_row, key_row.get("project_id"))
    models = _resolve_models_for_user(username, project_id, account_row)
    payload = build_user_info(key_row, account_row, models, settings)
    return _json_no_store(payload, status_code=200)


@router.post("/oauth/revoke")
async def oauth_revoke(request: Request) -> JSONResponse:
    """Idempotently revoke a refresh token (entire family), gateway key, or PAT."""
    ensure_auth_schema()
    ensure_gateway_schema()
    body = await _parse_json_or_form(request)

    token = (body.get("token") or "").strip() or (_extract_bearer_header_only(request) or "")
    hint = (body.get("token_type_hint") or "").strip() or None
    if not token:
        return _oauth_error(400, "invalid_request", "token is required")

    revoke_token(token, token_type_hint=hint)
    return _json_no_store({"revoked": True}, status_code=200)
