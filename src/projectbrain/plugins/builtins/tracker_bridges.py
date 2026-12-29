# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Built-in bidirectional issue tracker bridge plugins for Project-Brain v3.1.0.

Implements 5 concrete ``TrackerBridgePlugin`` adapters:
- ``OpenProjectTrackerPlugin`` (``tracker.openproject``)
- ``JiraTrackerPlugin`` (``tracker.jira``)
- ``LinearTrackerPlugin`` (``tracker.linear``)
- ``GitHubIssuesTrackerPlugin`` (``tracker.github_issues``)
- ``GitLabIssuesTrackerPlugin`` (``tracker.gitlab_issues``)

All outbound HTTP requests enforce SSRF protection via ``validate_outbound_url()``,
disable HTTP redirects (``follow_redirects=False``), validate clean project/item
identifiers, and transparently decrypt ``pbenc:v1:`` secrets.
"""

from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple
import uuid

from fastapi import HTTPException
import httpx

from ...core.db import db
from ...graphify_engine.v31_contracts import get_audit_hook
from ...server.security_guards import (
    decrypt_secret,
    validate_outbound_url,
    verify_hmac_webhook,
)
from ..base import BasePlugin, PluginCategory, PluginMetadata, TrackerBridgePlugin

_SECRET_PREFIX = "pbenc:v1:"

_TRACKER_REF_RE = re.compile(
    r"^[A-Za-z0-9._:-]+(?:/[A-Za-z0-9._:-]+)?(?:#[0-9]+)?$"
)
_COMMIT_SHA_RE = re.compile(r"\b([0-9a-f]{7,40})\b", re.IGNORECASE)

_RESOLVED_STATUSES = frozenset(
    {
        "closed",
        "close",
        "done",
        "resolved",
        "resolve",
        "fixed",
        "fix",
        "completed",
        "complete",
        "verified",
        "merged",
        "rejected",
        "wontfix",
        "won't fix",
    }
)


def validate_tracker_ref(ref: Any, field_name: str = "ref") -> str:
    """Validate that a tracker project/item identifier is a clean ref (no URLs, traversal, or whitespace)."""
    if isinstance(ref, bool) or not isinstance(ref, (str, int)):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {field_name}: must be a non-empty string or integer identifier",
        )
    cleaned = str(ref).strip()
    if not cleaned:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {field_name}: identifier must not be empty",
        )
    if (
        ".." in cleaned
        or "://" in cleaned
        or cleaned.startswith(("/", "\\"))
        or "\\" in cleaned
        or "?" in cleaned
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned)
    ):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {field_name}: raw URLs, whitespace, or traversal sequences are forbidden",
        )
    if not _TRACKER_REF_RE.fullmatch(cleaned):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {field_name}: contains disallowed characters",
        )
    return cleaned


def _resolve_secret_value(raw: Any) -> Optional[str]:
    """Return plaintext secret string, decrypting `pbenc:v1:` payloads when present."""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if s.startswith(_SECRET_PREFIX):
        return decrypt_secret(s)
    return s


def _run_coro_sync(coro: Any) -> Any:
    """Execute an async coroutine from a synchronous call site safely."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _lowercase_headers(headers: Optional[Dict[str, str]]) -> Dict[str, str]:
    return {str(k).lower(): str(v) for k, v in (headers or {}).items()}


def _extract_commit_sha(*candidates: Any) -> Optional[str]:
    for cand in candidates:
        if cand is None:
            continue
        text = str(cand).strip()
        if not text:
            continue
        if re.fullmatch(r"[0-9a-fA-F]{7,40}", text):
            return text.lower()
        m = re.search(
            r"(?:fix(?:ed)?\s*(?:in|by|commit)?|commit|sha)[:=\s]+([0-9a-fA-F]{7,40})\b",
            text,
            re.IGNORECASE,
        )
        if m:
            return m.group(1).lower()
    return None


def _verify_raw_hmac_sha256(
    raw_body: bytes, signature_header: Optional[str], secret: str
) -> bool:
    if not signature_header or not secret:
        return False
    sig = str(signature_header).strip()
    if sig.lower().startswith("sha256="):
        sig = sig[7:].strip()
    if not sig:
        return False
    expected = hmac.new(
        secret.encode("utf-8"), raw_body or b"", hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(sig.lower(), expected.lower())


class _BaseHTTPTrackerBridge(TrackerBridgePlugin):
    """Shared HTTP client, SSRF guard, secret decryption, and HMAC webhook base."""

    provider_name: str = "generic"
    default_base_url: str = ""
    signature_header_names: Tuple[str, ...] = ("x-pb-signature", "x-webhook-signature")

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)

    def _effective_config(
        self, config_override: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        merged = dict(self.config or {})
        if config_override:
            merged.update(config_override)
        return merged

    def _get_base_url(self, cfg: Dict[str, Any]) -> str:
        raw_url = str(cfg.get("base_url") or self.default_base_url or "").strip()
        if not raw_url:
            raise HTTPException(
                status_code=400,
                detail=f"Tracker '{self.metadata.plugin_id}' requires 'base_url' configuration",
            )
        validated = validate_outbound_url(raw_url)
        return validated.rstrip("/")

    def _get_api_secret(
        self, cfg: Dict[str, Any], *extra_keys: str
    ) -> Optional[str]:
        keys = extra_keys + (
            "api_key",
            "token",
            "pat",
            "access_token",
            "password",
            "secret",
        )
        for key in keys:
            val = _resolve_secret_value(cfg.get(key))
            if val:
                return val
        return None

    def _get_webhook_secret(
        self, cfg: Dict[str, Any], explicit_secret: Optional[str] = None
    ) -> Optional[str]:
        if explicit_secret is not None:
            return _resolve_secret_value(explicit_secret)
        for key in ("webhook_secret", "signing_key", "webhook_key", "secret"):
            val = _resolve_secret_value(cfg.get(key))
            if val:
                return val
        return None

    def _resolve_project_ref(
        self, project_id: str, payload: Dict[str, Any], cfg: Dict[str, Any]
    ) -> str:
        raw_ref = (
            payload.get("project_ref")
            or cfg.get("project_ref")
            or project_id
        )
        return validate_tracker_ref(raw_ref, field_name="project_ref")

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        cfg: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        # Enforce SSRF validation on every outbound URL
        safe_url = validate_outbound_url(url)
        req_headers = {"Accept": "application/json", **(headers or {})}

        injected_client = cfg.get("http_client") or cfg.get("client")
        transport = cfg.get("transport")

        if injected_client is not None:
            if isinstance(injected_client, httpx.AsyncClient):
                resp = await injected_client.request(
                    method,
                    safe_url,
                    headers=req_headers,
                    json=json_body,
                    follow_redirects=False,
                )
            elif isinstance(injected_client, httpx.Client):
                resp = injected_client.request(
                    method,
                    safe_url,
                    headers=req_headers,
                    json=json_body,
                    follow_redirects=False,
                )
            else:
                maybe = injected_client.request(
                    method, safe_url, headers=req_headers, json=json_body
                )
                resp = await maybe if asyncio.iscoroutine(maybe) else maybe
        else:
            async with httpx.AsyncClient(
                follow_redirects=False,
                timeout=15.0,
                transport=transport,
            ) as client:
                resp = await client.request(
                    method,
                    safe_url,
                    headers=req_headers,
                    json=json_body,
                )

        if 300 <= resp.status_code < 400:
            raise HTTPException(
                status_code=502,
                detail=f"Outbound tracker redirect blocked ({resp.status_code})",
            )
        if resp.status_code >= 400:
            raise HTTPException(
                status_code=502,
                detail=f"Tracker API error ({resp.status_code}): {resp.text[:300]}",
            )
        if not resp.content:
            return {}
        try:
            data = resp.json()
        except Exception:
            return {"raw_text": resp.text}
        return data if isinstance(data, dict) else {"data": data}

    def verify_webhook(
        self,
        headers: Dict[str, str],
        raw_body: bytes,
        secret: Optional[str] = None,
        *,
        require_replay: Optional[bool] = None,
        max_skew_seconds: int = 300,
    ) -> bool:
        resolved_secret = self._get_webhook_secret(self.config, explicit_secret=secret)
        if not resolved_secret:
            return False

        norm = _lowercase_headers(headers)
        sig_header: Optional[str] = None
        for hname in self.signature_header_names + ("x-pb-signature", "x-webhook-signature"):
            if norm.get(hname):
                sig_header = norm[hname]
                break

        ts_header = (
            norm.get("x-pb-timestamp")
            or norm.get("x-webhook-timestamp")
            or norm.get("x-timestamp")
        )
        nonce_header = (
            norm.get("x-pb-nonce")
            or norm.get("x-webhook-nonce")
            or norm.get("x-nonce")
            or norm.get("x-github-delivery")
            or norm.get("x-gitlab-event-uuid")
        )

        enforce_replay = (
            bool(require_replay)
            if require_replay is not None
            else bool(
                self.config.get("require_replay_protection", False)
                or ts_header is not None
                or nonce_header is not None
            )
        )
        if enforce_replay:
            return verify_hmac_webhook(
                raw_body=raw_body or b"",
                signature_header=sig_header,
                timestamp_header=ts_header,
                nonce_header=nonce_header,
                secret=resolved_secret,
                max_skew_seconds=max_skew_seconds,
            )

        return _verify_raw_hmac_sha256(raw_body or b"", sig_header, resolved_secret)

    # Sync interface implementations required by TrackerBridgePlugin ABC
    def create_issue(
        self,
        project_id: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return _run_coro_sync(
            self.acreate_issue(project_id, payload, config=config)
        )

    def update_issue(
        self,
        project_id: str,
        external_ref: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return _run_coro_sync(
            self.aupdate_issue(project_id, external_ref, payload, config=config)
        )

    async def acreate_issue(
        self,
        project_id: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        raise NotImplementedError

    async def aupdate_issue(
        self,
        project_id: str,
        external_ref: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# 1. OpenProjectTrackerPlugin (tracker.openproject)
# ---------------------------------------------------------------------------
class OpenProjectTrackerPlugin(_BaseHTTPTrackerBridge):
    """OpenProject API v3 work packages adapter + X-OpenProject-Signature webhook."""

    provider_name = "openproject"
    signature_header_names = ("x-openproject-signature",)
    metadata: PluginMetadata = PluginMetadata(
        plugin_id="tracker.openproject",
        name="OpenProject Tracker Bridge",
        version="1.0.0",
        category=PluginCategory.TRACKER_BRIDGE.value,
        priority=100,
        capabilities=["create_issue", "update_issue", "webhook_verify", "webhook_parse"],
        description="Bidirectional OpenProject API v3 work package bridge with HMAC-SHA256 webhook verification.",
    )

    def _auth_headers(self, cfg: Dict[str, Any]) -> Dict[str, str]:
        api_key = self._get_api_secret(cfg, "openproject_key")
        if not api_key:
            return {}
        if str(cfg.get("auth_type") or "").lower() == "bearer":
            return {"Authorization": f"Bearer {api_key}"}
        creds = base64.b64encode(f"apikey:{api_key}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {creds}"}

    async def acreate_issue(
        self,
        project_id: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cfg = self._effective_config(config)
        base_url = self._get_base_url(cfg)
        proj_ref = self._resolve_project_ref(project_id, payload, cfg)
        body: Dict[str, Any] = {
            "subject": str(payload.get("title") or payload.get("subject") or "Project-Brain Issue"),
            "description": {
                "format": "markdown",
                "raw": str(payload.get("description") or payload.get("body") or ""),
            },
        }
        if isinstance(payload.get("_links"), dict):
            body["_links"] = payload["_links"]

        url = f"{base_url}/api/v3/projects/{urllib.parse.quote(proj_ref, safe='')}/work_packages"
        data = await self._request_json(
            "POST", url, cfg=cfg, headers=self._auth_headers(cfg), json_body=body
        )
        ext_ref = str(data.get("id") or data.get("external_ref") or "")
        links = data.get("_links") if isinstance(data.get("_links"), dict) else {}
        status_title = (
            (links.get("status") or {}).get("title")
            if isinstance(links.get("status"), dict)
            else None
        )
        return {
            "provider": self.provider_name,
            "plugin_id": self.metadata.plugin_id,
            "project_id": project_id,
            "external_ref": ext_ref,
            "url": (links.get("self") or {}).get("href") if isinstance(links.get("self"), dict) else None,
            "status": str(status_title or data.get("status") or "open"),
            "raw": data,
        }

    async def aupdate_issue(
        self,
        project_id: str,
        external_ref: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cfg = self._effective_config(config)
        base_url = self._get_base_url(cfg)
        clean_ref = validate_tracker_ref(external_ref, field_name="external_ref")

        body: Dict[str, Any] = {}
        if "lock_version" in payload or "lockVersion" in payload:
            body["lockVersion"] = payload.get("lockVersion", payload.get("lock_version", 0))
        else:
            body["lockVersion"] = 0
        if payload.get("title") or payload.get("subject"):
            body["subject"] = str(payload.get("title") or payload.get("subject"))
        if "description" in payload or "body" in payload:
            body["description"] = {
                "format": "markdown",
                "raw": str(payload.get("description") or payload.get("body") or ""),
            }
        if isinstance(payload.get("_links"), dict):
            body["_links"] = payload["_links"]

        url = f"{base_url}/api/v3/work_packages/{urllib.parse.quote(clean_ref, safe='')}"
        data = await self._request_json(
            "PATCH", url, cfg=cfg, headers=self._auth_headers(cfg), json_body=body
        )
        links = data.get("_links") if isinstance(data.get("_links"), dict) else {}
        status_title = (
            (links.get("status") or {}).get("title")
            if isinstance(links.get("status"), dict)
            else None
        )
        return {
            "provider": self.provider_name,
            "plugin_id": self.metadata.plugin_id,
            "project_id": project_id,
            "external_ref": str(data.get("id") or clean_ref),
            "updated": True,
            "status": str(status_title or payload.get("status") or "updated"),
            "raw": data,
        }

    def parse_webhook(
        self, headers: Dict[str, str], payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        norm = _lowercase_headers(headers)
        data = dict(payload or {})
        wp = data.get("work_package") if isinstance(data.get("work_package"), dict) else {}
        links = wp.get("_links") if isinstance(wp.get("_links"), dict) else {}
        status_obj = links.get("status") if isinstance(links.get("status"), dict) else {}

        event_type = str(
            data.get("action")
            or norm.get("x-openproject-event")
            or data.get("event_type")
            or "work_package:updated"
        )
        ext_ref = str(
            wp.get("id")
            or data.get("work_package_id")
            or data.get("external_ticket_ref")
            or ""
        )
        status = str(
            status_obj.get("title")
            or wp.get("status")
            or data.get("status")
            or "open"
        )
        is_closed_flag = bool(status_obj.get("isClosed"))
        is_resolved = is_closed_flag or status.strip().lower() in _RESOLVED_STATUSES
        desc_raw = (
            wp.get("description", {}).get("raw")
            if isinstance(wp.get("description"), dict)
            else wp.get("description")
        )
        fix_sha = _extract_commit_sha(
            data.get("fix_commit_sha"),
            wp.get("fix_commit_sha"),
            data.get("commit_sha"),
            desc_raw,
        )
        return {
            "provider": self.provider_name,
            "event_type": event_type,
            "external_ticket_ref": ext_ref,
            "status": status,
            "is_resolved": is_resolved,
            "fix_commit_sha": fix_sha,
        }


# ---------------------------------------------------------------------------
# 2. JiraTrackerPlugin (tracker.jira)
# ---------------------------------------------------------------------------
class JiraTrackerPlugin(_BaseHTTPTrackerBridge):
    """Jira REST API v3 issues adapter + HMAC-SHA256 webhook verification."""

    provider_name = "jira"
    signature_header_names = ("x-jira-signature", "x-hub-signature-256")
    metadata: PluginMetadata = PluginMetadata(
        plugin_id="tracker.jira",
        name="Jira Tracker Bridge",
        version="1.0.0",
        category=PluginCategory.TRACKER_BRIDGE.value,
        priority=95,
        capabilities=["create_issue", "update_issue", "webhook_verify", "webhook_parse"],
        description="Bidirectional Jira REST API v3 issue bridge with HMAC-SHA256 webhook verification.",
    )

    def _auth_headers(self, cfg: Dict[str, Any]) -> Dict[str, str]:
        api_key = self._get_api_secret(cfg, "jira_key")
        if not api_key:
            return {}
        email = str(cfg.get("email") or cfg.get("username") or "").strip()
        if email:
            creds = base64.b64encode(f"{email}:{api_key}".encode("utf-8")).decode("ascii")
            return {"Authorization": f"Basic {creds}"}
        return {"Authorization": f"Bearer {api_key}"}

    async def acreate_issue(
        self,
        project_id: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cfg = self._effective_config(config)
        base_url = self._get_base_url(cfg)
        proj_ref = self._resolve_project_ref(project_id, payload, cfg)
        title = str(payload.get("title") or payload.get("summary") or "Project-Brain Issue")
        desc = str(payload.get("description") or payload.get("body") or "")

        body: Dict[str, Any] = {
            "fields": {
                "project": {"key": proj_ref},
                "summary": title,
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [{"type": "text", "text": desc}],
                        }
                    ],
                },
                "issuetype": {"name": str(payload.get("issue_type") or "Bug")},
            }
        }
        url = f"{base_url}/rest/api/3/issue"
        data = await self._request_json(
            "POST", url, cfg=cfg, headers=self._auth_headers(cfg), json_body=body
        )
        ext_ref = str(data.get("key") or data.get("id") or "")
        return {
            "provider": self.provider_name,
            "plugin_id": self.metadata.plugin_id,
            "project_id": project_id,
            "external_ref": ext_ref,
            "url": data.get("self"),
            "status": str(payload.get("status") or "open"),
            "raw": data,
        }

    async def aupdate_issue(
        self,
        project_id: str,
        external_ref: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cfg = self._effective_config(config)
        base_url = self._get_base_url(cfg)
        clean_ref = validate_tracker_ref(external_ref, field_name="external_ref")

        fields: Dict[str, Any] = {}
        if payload.get("title") or payload.get("summary"):
            fields["summary"] = str(payload.get("title") or payload.get("summary"))
        if "description" in payload or "body" in payload:
            fields["description"] = {
                "type": "doc",
                "version": 1,
                "content": [
                    {
                        "type": "paragraph",
                        "content": [
                            {"type": "text", "text": str(payload.get("description") or payload.get("body") or "")}
                        ],
                    }
                ],
            }
        if isinstance(payload.get("fields"), dict):
            fields.update(payload["fields"])

        url = f"{base_url}/rest/api/3/issue/{urllib.parse.quote(clean_ref, safe='')}"
        data = await self._request_json(
            "PUT",
            url,
            cfg=cfg,
            headers=self._auth_headers(cfg),
            json_body={"fields": fields},
        )
        return {
            "provider": self.provider_name,
            "plugin_id": self.metadata.plugin_id,
            "project_id": project_id,
            "external_ref": clean_ref,
            "updated": True,
            "status": str(payload.get("status") or "updated"),
            "raw": data,
        }

    def parse_webhook(
        self, headers: Dict[str, str], payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        data = dict(payload or {})
        issue = data.get("issue") if isinstance(data.get("issue"), dict) else {}
        fields = issue.get("fields") if isinstance(issue.get("fields"), dict) else {}
        status_obj = fields.get("status") if isinstance(fields.get("status"), dict) else {}
        status_cat = (
            status_obj.get("statusCategory")
            if isinstance(status_obj.get("statusCategory"), dict)
            else {}
        )

        event_type = str(
            data.get("webhookEvent") or data.get("event_type") or "jira:issue_updated"
        )
        ext_ref = str(
            issue.get("key")
            or issue.get("id")
            or data.get("external_ticket_ref")
            or ""
        )
        status = str(
            status_obj.get("name")
            or data.get("status")
            or "open"
        )
        is_resolved = (
            str(status_cat.get("key") or "").lower() == "done"
            or status.strip().lower() in _RESOLVED_STATUSES
            or bool(fields.get("resolution"))
        )
        comment_body = (
            data.get("comment", {}).get("body")
            if isinstance(data.get("comment"), dict)
            else None
        )
        fix_sha = _extract_commit_sha(
            data.get("fix_commit_sha"),
            fields.get("fix_commit_sha"),
            data.get("commit_sha"),
            comment_body,
        )
        return {
            "provider": self.provider_name,
            "event_type": event_type,
            "external_ticket_ref": ext_ref,
            "status": status,
            "is_resolved": is_resolved,
            "fix_commit_sha": fix_sha,
        }


# ---------------------------------------------------------------------------
# 3. LinearTrackerPlugin (tracker.linear)
# ---------------------------------------------------------------------------
class LinearTrackerPlugin(_BaseHTTPTrackerBridge):
    """Linear GraphQL issues adapter + Linear-Signature webhook verification."""

    provider_name = "linear"
    default_base_url = "https://api.linear.app/graphql"
    signature_header_names = ("linear-signature",)
    metadata: PluginMetadata = PluginMetadata(
        plugin_id="tracker.linear",
        name="Linear Tracker Bridge",
        version="1.0.0",
        category=PluginCategory.TRACKER_BRIDGE.value,
        priority=90,
        capabilities=["create_issue", "update_issue", "webhook_verify", "webhook_parse"],
        description="Bidirectional Linear GraphQL issue bridge with Linear-Signature HMAC-SHA256 verification.",
    )

    def _graphql_url(self, cfg: Dict[str, Any]) -> str:
        base = self._get_base_url(cfg)
        if base.endswith("/graphql"):
            return base
        return f"{base}/graphql"

    def _auth_headers(self, cfg: Dict[str, Any]) -> Dict[str, str]:
        api_key = self._get_api_secret(cfg, "linear_key")
        if not api_key:
            return {}
        if str(cfg.get("auth_type") or "").lower() == "bearer":
            return {"Authorization": f"Bearer {api_key}"}
        return {"Authorization": api_key}

    async def acreate_issue(
        self,
        project_id: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cfg = self._effective_config(config)
        url = self._graphql_url(cfg)
        team_ref = self._resolve_project_ref(project_id, payload, cfg)
        mutation = (
            "mutation IssueCreate($input: IssueCreateInput!) { "
            "issueCreate(input: $input) { success issue { id identifier url state { name type } } } }"
        )
        gql_input: Dict[str, Any] = {
            "teamId": team_ref,
            "title": str(payload.get("title") or "Project-Brain Issue"),
            "description": str(payload.get("description") or payload.get("body") or ""),
        }
        if payload.get("priority") is not None:
            gql_input["priority"] = payload["priority"]

        data = await self._request_json(
            "POST",
            url,
            cfg=cfg,
            headers=self._auth_headers(cfg),
            json_body={"query": mutation, "variables": {"input": gql_input}},
        )
        issue = (
            ((data.get("data") or {}).get("issueCreate") or {}).get("issue")
            or data.get("issue")
            or {}
        )
        state = issue.get("state") if isinstance(issue.get("state"), dict) else {}
        return {
            "provider": self.provider_name,
            "plugin_id": self.metadata.plugin_id,
            "project_id": project_id,
            "external_ref": str(issue.get("identifier") or issue.get("id") or ""),
            "url": issue.get("url"),
            "status": str(state.get("name") or "open"),
            "raw": data,
        }

    async def aupdate_issue(
        self,
        project_id: str,
        external_ref: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cfg = self._effective_config(config)
        url = self._graphql_url(cfg)
        clean_ref = validate_tracker_ref(external_ref, field_name="external_ref")
        mutation = (
            "mutation IssueUpdate($id: String!, $input: IssueUpdateInput!) { "
            "issueUpdate(id: $id, input: $input) { success issue { id identifier url state { name type } } } }"
        )
        gql_input: Dict[str, Any] = {}
        if payload.get("title"):
            gql_input["title"] = str(payload["title"])
        if "description" in payload or "body" in payload:
            gql_input["description"] = str(payload.get("description") or payload.get("body") or "")
        if payload.get("state_id"):
            gql_input["stateId"] = str(payload["state_id"])

        data = await self._request_json(
            "POST",
            url,
            cfg=cfg,
            headers=self._auth_headers(cfg),
            json_body={"query": mutation, "variables": {"id": clean_ref, "input": gql_input}},
        )
        issue = (
            ((data.get("data") or {}).get("issueUpdate") or {}).get("issue")
            or data.get("issue")
            or {}
        )
        state = issue.get("state") if isinstance(issue.get("state"), dict) else {}
        return {
            "provider": self.provider_name,
            "plugin_id": self.metadata.plugin_id,
            "project_id": project_id,
            "external_ref": str(issue.get("identifier") or issue.get("id") or clean_ref),
            "updated": True,
            "status": str(state.get("name") or payload.get("status") or "updated"),
            "raw": data,
        }

    def parse_webhook(
        self, headers: Dict[str, str], payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        data = dict(payload or {})
        issue_data = data.get("data") if isinstance(data.get("data"), dict) else {}
        state = issue_data.get("state") if isinstance(issue_data.get("state"), dict) else {}

        raw_type = str(data.get("type") or "Issue").lower()
        raw_action = str(data.get("action") or "update").lower()
        event_type = str(data.get("event_type") or f"{raw_type}.{raw_action}")
        ext_ref = str(
            issue_data.get("identifier")
            or issue_data.get("id")
            or data.get("external_ticket_ref")
            or ""
        )
        status = str(
            state.get("name")
            or issue_data.get("status")
            or data.get("status")
            or "open"
        )
        state_type = str(state.get("type") or "").lower()
        is_resolved = (
            state_type in ("completed", "canceled")
            or status.strip().lower() in _RESOLVED_STATUSES
        )
        fix_sha = _extract_commit_sha(
            data.get("fix_commit_sha"),
            issue_data.get("fix_commit_sha"),
            data.get("commit_sha"),
            issue_data.get("description"),
        )
        return {
            "provider": self.provider_name,
            "event_type": event_type,
            "external_ticket_ref": ext_ref,
            "status": status,
            "is_resolved": is_resolved,
            "fix_commit_sha": fix_sha,
        }


# ---------------------------------------------------------------------------
# 4. GitHubIssuesTrackerPlugin (tracker.github_issues)
# ---------------------------------------------------------------------------
class GitHubIssuesTrackerPlugin(_BaseHTTPTrackerBridge):
    """GitHub REST Issues adapter + X-Hub-Signature-256 webhook verification."""

    provider_name = "github_issues"
    default_base_url = "https://api.github.com"
    signature_header_names = ("x-hub-signature-256",)
    metadata: PluginMetadata = PluginMetadata(
        plugin_id="tracker.github_issues",
        name="GitHub Issues Tracker Bridge",
        version="1.0.0",
        category=PluginCategory.TRACKER_BRIDGE.value,
        priority=85,
        capabilities=["create_issue", "update_issue", "webhook_verify", "webhook_parse"],
        description="Bidirectional GitHub REST Issues bridge with X-Hub-Signature-256 HMAC-SHA256 verification.",
    )

    def _auth_headers(self, cfg: Dict[str, Any]) -> Dict[str, str]:
        headers = {"Accept": "application/vnd.github+json"}
        token = self._get_api_secret(cfg)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _split_repo_and_number(
        self, project_id: str, external_ref: str, payload: Dict[str, Any], cfg: Dict[str, Any]
    ) -> Tuple[str, str]:
        clean_ref = validate_tracker_ref(external_ref, field_name="external_ref")
        if "#" in clean_ref:
            repo_part, num_part = clean_ref.split("#", 1)
            return validate_tracker_ref(repo_part, field_name="project_ref"), validate_tracker_ref(
                num_part, field_name="external_ref"
            )
        repo = self._resolve_project_ref(project_id, payload, cfg)
        return repo, clean_ref

    async def acreate_issue(
        self,
        project_id: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cfg = self._effective_config(config)
        base_url = self._get_base_url(cfg)
        repo_ref = self._resolve_project_ref(project_id, payload, cfg)
        body: Dict[str, Any] = {
            "title": str(payload.get("title") or "Project-Brain Issue"),
            "body": str(payload.get("description") or payload.get("body") or ""),
        }
        if isinstance(payload.get("labels"), list):
            body["labels"] = payload["labels"]

        url = f"{base_url}/repos/{repo_ref}/issues"
        data = await self._request_json(
            "POST", url, cfg=cfg, headers=self._auth_headers(cfg), json_body=body
        )
        return {
            "provider": self.provider_name,
            "plugin_id": self.metadata.plugin_id,
            "project_id": project_id,
            "external_ref": str(data.get("number") or data.get("id") or ""),
            "url": data.get("html_url") or data.get("url"),
            "status": str(data.get("state") or "open"),
            "raw": data,
        }

    async def aupdate_issue(
        self,
        project_id: str,
        external_ref: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cfg = self._effective_config(config)
        base_url = self._get_base_url(cfg)
        repo_ref, issue_num = self._split_repo_and_number(
            project_id, external_ref, payload, cfg
        )
        body: Dict[str, Any] = {}
        if payload.get("title"):
            body["title"] = str(payload["title"])
        if "description" in payload or "body" in payload:
            body["body"] = str(payload.get("description") or payload.get("body") or "")
        if payload.get("status") or payload.get("state"):
            body["state"] = str(payload.get("state") or payload.get("status"))

        url = f"{base_url}/repos/{repo_ref}/issues/{urllib.parse.quote(issue_num, safe='')}"
        data = await self._request_json(
            "PATCH", url, cfg=cfg, headers=self._auth_headers(cfg), json_body=body
        )
        return {
            "provider": self.provider_name,
            "plugin_id": self.metadata.plugin_id,
            "project_id": project_id,
            "external_ref": str(data.get("number") or issue_num),
            "updated": True,
            "status": str(data.get("state") or payload.get("status") or "updated"),
            "raw": data,
        }

    def parse_webhook(
        self, headers: Dict[str, str], payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        norm = _lowercase_headers(headers)
        data = dict(payload or {})
        issue = data.get("issue") if isinstance(data.get("issue"), dict) else {}
        pr = data.get("pull_request") if isinstance(data.get("pull_request"), dict) else {}
        target = issue or pr

        action = str(data.get("action") or "").lower()
        gh_event = str(norm.get("x-github-event") or ("pull_request" if pr else "issues"))
        event_type = str(
            data.get("event_type") or (f"{gh_event}.{action}" if action else gh_event)
        )
        ext_ref = str(
            target.get("number")
            or target.get("id")
            or data.get("external_ticket_ref")
            or ""
        )
        status = str(target.get("state") or data.get("status") or "open")
        is_resolved = (
            action in ("closed", "completed", "resolved")
            or bool(pr.get("merged"))
            or status.strip().lower() in _RESOLVED_STATUSES
        )
        fix_sha = _extract_commit_sha(
            data.get("fix_commit_sha"),
            data.get("commit_id"),
            pr.get("merge_commit_sha"),
            target.get("body"),
        )
        return {
            "provider": self.provider_name,
            "event_type": event_type,
            "external_ticket_ref": ext_ref,
            "status": status,
            "is_resolved": is_resolved,
            "fix_commit_sha": fix_sha,
        }


# ---------------------------------------------------------------------------
# 5. GitLabIssuesTrackerPlugin (tracker.gitlab_issues)
# ---------------------------------------------------------------------------
class GitLabIssuesTrackerPlugin(_BaseHTTPTrackerBridge):
    """GitLab REST Issues adapter + HMAC-SHA256 / X-Gitlab-Token webhook verification."""

    provider_name = "gitlab_issues"
    default_base_url = "https://gitlab.com/api/v4"
    signature_header_names = ("x-gitlab-signature", "x-hub-signature-256")
    metadata: PluginMetadata = PluginMetadata(
        plugin_id="tracker.gitlab_issues",
        name="GitLab Issues Tracker Bridge",
        version="1.0.0",
        category=PluginCategory.TRACKER_BRIDGE.value,
        priority=80,
        capabilities=["create_issue", "update_issue", "webhook_verify", "webhook_parse"],
        description="Bidirectional GitLab REST Issues bridge with HMAC-SHA256 / token verification.",
    )

    def _api_base(self, cfg: Dict[str, Any]) -> str:
        base = self._get_base_url(cfg)
        if base.endswith("/api/v4"):
            return base
        return f"{base}/api/v4"

    def _auth_headers(self, cfg: Dict[str, Any]) -> Dict[str, str]:
        token = self._get_api_secret(cfg, "private_token")
        if not token:
            return {}
        if str(cfg.get("auth_type") or "").lower() == "bearer":
            return {"Authorization": f"Bearer {token}"}
        return {"PRIVATE-TOKEN": token}

    def verify_webhook(
        self,
        headers: Dict[str, str],
        raw_body: bytes,
        secret: Optional[str] = None,
        *,
        require_replay: Optional[bool] = None,
        max_skew_seconds: int = 300,
    ) -> bool:
        norm = _lowercase_headers(headers)
        resolved_secret = self._get_webhook_secret(self.config, explicit_secret=secret)
        if not resolved_secret:
            return False

        # When replay protection is active (or timestamp/nonce headers exist), enforce HMAC + 300s skew + nonce
        ts_header = (
            norm.get("x-pb-timestamp")
            or norm.get("x-webhook-timestamp")
            or norm.get("x-timestamp")
        )
        nonce_header = (
            norm.get("x-pb-nonce")
            or norm.get("x-webhook-nonce")
            or norm.get("x-nonce")
            or norm.get("x-gitlab-event-uuid")
        )
        enforce_replay = (
            bool(require_replay)
            if require_replay is not None
            else bool(
                self.config.get("require_replay_protection", False)
                or ts_header is not None
                or nonce_header is not None
            )
        )
        if enforce_replay:
            return super().verify_webhook(
                headers,
                raw_body,
                secret=resolved_secret,
                require_replay=True,
                max_skew_seconds=max_skew_seconds,
            )

        if norm.get("x-gitlab-token") is not None:
            return hmac.compare_digest(norm["x-gitlab-token"], resolved_secret)
        return super().verify_webhook(
            headers,
            raw_body,
            secret=resolved_secret,
            require_replay=False,
            max_skew_seconds=max_skew_seconds,
        )

    async def acreate_issue(
        self,
        project_id: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cfg = self._effective_config(config)
        api_base = self._api_base(cfg)
        proj_ref = self._resolve_project_ref(project_id, payload, cfg)
        encoded_proj = urllib.parse.quote(proj_ref, safe="")
        body: Dict[str, Any] = {
            "title": str(payload.get("title") or "Project-Brain Issue"),
            "description": str(payload.get("description") or payload.get("body") or ""),
        }
        if isinstance(payload.get("labels"), list):
            body["labels"] = ",".join(str(x) for x in payload["labels"])

        url = f"{api_base}/projects/{encoded_proj}/issues"
        data = await self._request_json(
            "POST", url, cfg=cfg, headers=self._auth_headers(cfg), json_body=body
        )
        return {
            "provider": self.provider_name,
            "plugin_id": self.metadata.plugin_id,
            "project_id": project_id,
            "external_ref": str(data.get("iid") or data.get("id") or ""),
            "url": data.get("web_url"),
            "status": str(data.get("state") or "opened"),
            "raw": data,
        }

    async def aupdate_issue(
        self,
        project_id: str,
        external_ref: str,
        payload: Dict[str, Any],
        *,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cfg = self._effective_config(config)
        api_base = self._api_base(cfg)
        proj_ref = self._resolve_project_ref(project_id, payload, cfg)
        clean_ref = validate_tracker_ref(external_ref, field_name="external_ref")
        encoded_proj = urllib.parse.quote(proj_ref, safe="")

        body: Dict[str, Any] = {}
        if payload.get("title"):
            body["title"] = str(payload["title"])
        if "description" in payload or "body" in payload:
            body["description"] = str(payload.get("description") or payload.get("body") or "")
        if payload.get("state_event"):
            body["state_event"] = str(payload["state_event"])
        elif str(payload.get("status") or "").lower() in ("closed", "resolved", "done"):
            body["state_event"] = "close"

        url = f"{api_base}/projects/{encoded_proj}/issues/{urllib.parse.quote(clean_ref, safe='')}"
        data = await self._request_json(
            "PUT", url, cfg=cfg, headers=self._auth_headers(cfg), json_body=body
        )
        return {
            "provider": self.provider_name,
            "plugin_id": self.metadata.plugin_id,
            "project_id": project_id,
            "external_ref": str(data.get("iid") or clean_ref),
            "updated": True,
            "status": str(data.get("state") or payload.get("status") or "updated"),
            "raw": data,
        }

    def parse_webhook(
        self, headers: Dict[str, str], payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        norm = _lowercase_headers(headers)
        data = dict(payload or {})
        attrs = (
            data.get("object_attributes")
            if isinstance(data.get("object_attributes"), dict)
            else {}
        )
        event_type = str(
            data.get("object_kind")
            or norm.get("x-gitlab-event")
            or data.get("event_type")
            or "issue"
        )
        ext_ref = str(
            attrs.get("iid")
            or attrs.get("id")
            or data.get("external_ticket_ref")
            or ""
        )
        status = str(attrs.get("state") or data.get("status") or "opened")
        action = str(attrs.get("action") or "").lower()
        is_resolved = (
            action in ("close", "closed")
            or status.strip().lower() in _RESOLVED_STATUSES
        )
        last_commit = attrs.get("last_commit") if isinstance(attrs.get("last_commit"), dict) else {}
        fix_sha = _extract_commit_sha(
            data.get("fix_commit_sha"),
            attrs.get("fix_commit_sha"),
            last_commit.get("id"),
            attrs.get("description"),
        )
        return {
            "provider": self.provider_name,
            "event_type": event_type,
            "external_ticket_ref": ext_ref,
            "status": status,
            "is_resolved": is_resolved,
            "fix_commit_sha": fix_sha,
        }


# ---------------------------------------------------------------------------
# Closed-Loop UAT Sync Helper
# ---------------------------------------------------------------------------
def sync_resolved_ticket_to_uat(
    project_id: str,
    external_ticket_ref: str,
    fix_commit_sha: Optional[str] = None,
    *,
    provider: Optional[str] = None,
) -> Dict[str, Any]:
    """Transition matching fail/blocked ``uat_executions`` to ``retest_ready`` when a linked ticket resolves."""
    proj = str(project_id or "").strip()
    ref = str(external_ticket_ref or "").strip()
    if not proj or not ref:
        raise ValueError("project_id and external_ticket_ref are required")

    if db.conn is None:
        db.connect()

    now_ms = int(time.time() * 1000)
    matched = db.fetchall(
        "SELECT id, cycle_id, status, fix_commit_sha FROM uat_executions "
        "WHERE project_id = ? AND external_ticket_ref = ? AND status IN ('fail', 'blocked')",
        (proj, ref),
    )

    if matched:
        db.execute(
            "UPDATE uat_executions "
            "SET status = 'retest_ready', "
            "    fix_commit_sha = COALESCE(?, fix_commit_sha), "
            "    updated_at = ? "
            "WHERE project_id = ? AND external_ticket_ref = ? AND status IN ('fail', 'blocked')",
            (fix_commit_sha, now_ms, proj, ref),
        )
        db.commit()

        try:
            get_audit_hook().record_audit(
                project_id=proj,
                entity_type="uat_execution",
                entity_key=ref,
                action="tracker_webhook_retest_ready",
                actor_username=f"tracker:{provider or 'webhook'}",
                actor_role="system",
                actor_persona="qc",
                auth_method="webhook",
                status="success",
                summary=(
                    f"Resolved ticket '{ref}' transitioned {len(matched)} UAT execution(s) to retest_ready"
                ),
                after_state={
                    "external_ticket_ref": ref,
                    "status": "retest_ready",
                    "fix_commit_sha": fix_commit_sha,
                    "updated_execution_ids": [row["id"] for row in matched],
                },
            )
        except Exception:
            pass

    return {
        "project_id": proj,
        "external_ticket_ref": ref,
        "updated_count": len(matched),
        "updated_execution_ids": [row["id"] for row in matched],
        "status": "retest_ready",
        "fix_commit_sha": fix_commit_sha,
    }


def get_plugins(config: Optional[Dict[str, Any]] = None) -> List[BasePlugin]:
    """Instantiate and return all 5 built-in TrackerBridgePlugin adapters."""
    return [
        OpenProjectTrackerPlugin(config=config),
        JiraTrackerPlugin(config=config),
        LinearTrackerPlugin(config=config),
        GitHubIssuesTrackerPlugin(config=config),
        GitLabIssuesTrackerPlugin(config=config),
    ]


def register_plugins(
    registry: Any,
    config: Optional[Dict[str, Any]] = None,
    *,
    override: bool = False,
) -> List[str]:
    """Register all 5 built-in TrackerBridgePlugin adapters into ``PluginRegistry``."""
    registered: List[str] = []
    for plugin in get_plugins(config=config):
        pid = plugin.metadata.plugin_id
        if registry.get(pid) is None or override:
            registry.register(plugin, override=override)
            registered.append(pid)
    return registered


__all__ = [
    "OpenProjectTrackerPlugin",
    "JiraTrackerPlugin",
    "LinearTrackerPlugin",
    "GitHubIssuesTrackerPlugin",
    "GitLabIssuesTrackerPlugin",
    "validate_tracker_ref",
    "sync_resolved_ticket_to_uat",
    "get_plugins",
    "register_plugins",
]
