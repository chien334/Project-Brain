"""Unit and proxy integration tests for the 4-stage local LLM context compactor."""

from __future__ import annotations

import copy
import json
import logging
import time
from typing import Any, Dict, List, Set

import pytest

from ges_helpers import make_ges_client, seed_account
from ges_mock_upstream import MockLMStudioServer
from projectbrain.core.db import db
from projectbrain.gateway import oauth_service, upstream_pool
from projectbrain.gateway.context_compactor import (
    compact_chat_payload,
    compaction_headers,
    estimate_payload_tokens,
    estimate_tokens,
    resolve_max_context_tokens,
)

PROJECT_ID = "proj-compact"
UPSTREAM_ID = "mock-compact-lm"
CHAT_ALIAS = "ges-coder-fast"
RAW_CHAT_MODEL = "qwen3-coder-30b-a3b-mlx"


def _assert_tool_call_pairing_invariant(messages: List[Dict[str, Any]]) -> None:
    """Verify strict OpenAI pairing: every tool matches a preceding assistant call,
    and every assistant tool_call retains its matching tool response."""
    declared_by_id: Dict[str, int] = {}
    responded_by_id: Dict[str, List[int]] = {}

    for idx, msg in enumerate(messages):
        role = msg.get("role")
        if role == "assistant" and msg.get("tool_calls"):
            for tc in msg["tool_calls"]:
                tc_id = tc["id"]
                assert tc_id not in declared_by_id, f"Duplicate tool_call id {tc_id}"
                declared_by_id[tc_id] = idx
        elif role == "tool":
            tc_id = msg.get("tool_call_id")
            assert tc_id in declared_by_id, f"Orphan tool message at idx={idx} for id={tc_id}"
            assert declared_by_id[tc_id] < idx, f"Tool response precedes assistant call for {tc_id}"
            responded_by_id.setdefault(tc_id, []).append(idx)

    for tc_id, decl_idx in declared_by_id.items():
        assert tc_id in responded_by_id, (
            f"Assistant tool_call {tc_id} at idx={decl_idx} lost its tool response"
        )


def _seed_proxy_fixture(
    base_url: str,
    *,
    context_length: int | None = 60000,
    block_secrets: int = 1,
) -> str:
    now = int(time.time())
    db.execute(
        """
        INSERT INTO gateway_upstreams (
            upstream_id, display_name, provider_type, base_url, api_key_enc,
            max_concurrent_requests, max_queue_size, queue_timeout_seconds,
            request_timeout_seconds, is_enabled, priority, health_status,
            last_probe_at, last_probe_error, created_at, updated_at
        ) VALUES (?, 'Mock Compact LM', 'lmstudio', ?, NULL, 2, 10, 30, 30, 1, 10, 'healthy', NULL, NULL, ?, ?)
        ON CONFLICT(upstream_id) DO UPDATE SET
            base_url = excluded.base_url,
            is_enabled = 1,
            updated_at = excluded.updated_at
        """,
        (UPSTREAM_ID, base_url, now, now),
    )
    db.execute(
        """
        INSERT INTO gateway_models (
            alias_id, display_name, family, upstream_id, upstream_model_name,
            model_type, context_length, max_input_tokens, supports_tools,
            supports_vision, min_role_tier, is_enabled, created_at, updated_at
        ) VALUES (?, 'GES Coder Fast', 'qwen3', ?, ?, 'chat', ?, 56000, 1, 0, 'trainee', 1, ?, ?)
        ON CONFLICT(alias_id) DO UPDATE SET
            upstream_id = excluded.upstream_id,
            upstream_model_name = excluded.upstream_model_name,
            context_length = excluded.context_length,
            is_enabled = 1,
            updated_at = excluded.updated_at
        """,
        (CHAT_ALIAS, UPSTREAM_ID, RAW_CHAT_MODEL, context_length, now, now),
    )
    db.execute(
        """
        INSERT INTO project_policies (
            project_id, display_name, allow_all_models, allowed_models_json,
            max_rpm_limit, max_tpm_limit, max_daily_token_limit, project_daily_token_limit,
            max_concurrent_requests, max_key_ttl_days, block_secrets, block_db_passwords,
            block_jwt_tokens, custom_dlp_patterns_json, updated_by, created_at, updated_at
        ) VALUES (?, ?, 1, '[]', 100, 500000, 2000000, 5000000, 2, 30, ?, 0, 0, '[]', 'tests', ?, ?)
        ON CONFLICT(project_id) DO UPDATE SET
            block_secrets = excluded.block_secrets,
            updated_at = excluded.updated_at
        """,
        (PROJECT_ID, PROJECT_ID, block_secrets, now, now),
    )
    db.commit()
    upstream_pool.registry.reload_from_db()

    seed_account(
        "alice_compact",
        role_preset="developer",
        allowed_projects="*",
        primary_project_id=PROJECT_ID,
    )
    token, _ = oauth_service.issue_gateway_key(
        "alice_compact",
        project_id=PROJECT_ID,
        ttl_seconds=3600,
        issued_by="tests",
    )
    return token


# ---------------------------------------------------------------------------
# Unit tests: token estimation & ceiling resolution
# ---------------------------------------------------------------------------


def test_estimate_tokens_vietnamese_and_tools_overhead() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens(None) == 0
    vn = "Xin chào Việt Nam, hãy kiểm tra cấu trúc dữ liệu."
    assert estimate_tokens(vn) >= len(vn) // 4
    base = {"messages": [{"role": "user", "content": vn}]}
    with_tools = {
        **base,
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read a file from workspace",
                    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
                },
            }
        ],
        "tool_choice": "auto",
    }
    assert estimate_payload_tokens(with_tools) > estimate_payload_tokens(base)


def test_resolve_max_context_tokens_caps_local_upstreams(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PB_GATEWAY_LOCAL_MAX_CONTEXT", "60000")
    assert resolve_max_context_tokens(32768, upstream_base_url="http://192.168.80.50:1234/v1") == 32768
    assert resolve_max_context_tokens(64000, upstream_base_url="http://192.168.80.50:1234/v1") == 64000
    assert resolve_max_context_tokens(None, upstream_base_url="http://192.168.80.50:1234/v1") == 60000
    assert resolve_max_context_tokens(131072, upstream_base_url="http://192.168.80.50:1234/v1") == 60000
    assert resolve_max_context_tokens(131072, upstream_base_url="http://macmini.lan:1234/v1") == 60000
    assert resolve_max_context_tokens(131072, upstream_base_url="https://api.example.com/v1", local_only=True) == 60000
    assert resolve_max_context_tokens(131072, upstream_base_url="https://api.example.com/v1", local_only=False) == 131072


# ---------------------------------------------------------------------------
# Unit tests: 4 compaction stages
# ---------------------------------------------------------------------------


def test_stage0_under_budget_passthrough_zero_mutation() -> None:
    payload = {
        "model": CHAT_ALIAS,
        "max_tokens": 2048,
        "messages": [
            {"role": "system", "content": "You are a helpful coding assistant."},
            {"role": "user", "content": "Explain binary search briefly."},
            {"role": "assistant", "content": "Binary search halves the sorted interval each step."},
        ],
    }
    snapshot = copy.deepcopy(payload)
    out, result = compact_chat_payload(payload, max_context_tokens=60000, reserve_output_tokens=4096)
    assert result.compacted is False
    assert result.stage == 0
    assert result.trimmed_tools == 0
    assert result.folded_turns == 0
    assert result.clamped_max_tokens is None
    assert result.before_tokens == result.after_tokens
    assert out == snapshot
    assert payload == snapshot
    assert compaction_headers(result) == {}


def test_stage1_old_tool_output_trimmed_preserves_anchors_and_tail() -> None:
    old_tool_blob = "HEAD_MARK_" + ("A" * 185000) + "_TAIL_MARK"
    recent_tool_blob = "RECENT_KEEP_" + ("R" * 4000)
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": "SYSTEM_ANCHOR_STRICT"},
        {"role": "developer", "content": "DEV_ANCHOR_STRICT"},
        {"role": "user", "content": "INITIAL_USER_GOAL_KEEP_ME"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_old_1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "call_old_1", "name": "read_file", "content": old_tool_blob},
        {"role": "assistant", "content": "Analyzed old output."},
        # Protected tail (last 6 messages)
        {"role": "user", "content": "TAIL_1"},
        {"role": "assistant", "content": "TAIL_2"},
        {"role": "user", "content": "TAIL_3"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_recent_1", "type": "function", "function": {"name": "grep", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "call_recent_1", "name": "grep", "content": recent_tool_blob},
        {"role": "assistant", "content": "TAIL_6_LATEST"},
    ]
    payload = {"model": CHAT_ALIAS, "messages": messages}
    orig_snapshot = copy.deepcopy(payload)

    out, result = compact_chat_payload(payload, max_context_tokens=60000, reserve_output_tokens=4096)

    assert payload == orig_snapshot, "Caller payload must never be mutated"
    assert result.compacted is True
    assert result.stage == 1
    assert result.trimmed_tools == 1
    assert result.folded_turns == 0
    assert result.after_tokens <= 60000 - 4096

    out_msgs = out["messages"]
    assert len(out_msgs) == len(messages)
    assert out_msgs[0]["content"] == "SYSTEM_ANCHOR_STRICT"
    assert out_msgs[1]["content"] == "DEV_ANCHOR_STRICT"
    assert out_msgs[2]["content"] == "INITIAL_USER_GOAL_KEEP_ME"
    assert "Project-Brain compacted" in out_msgs[4]["content"]
    assert out_msgs[4]["content"].startswith("HEAD_MARK_")
    assert out_msgs[4]["content"].endswith("_TAIL_MARK")
    assert out_msgs[10]["content"] == recent_tool_blob, "Recent tail tool output must stay intact"
    assert out_msgs[-1]["content"] == "TAIL_6_LATEST"
    _assert_tool_call_pairing_invariant(out_msgs)


def test_stage2_strips_think_blocks_and_reasoning_content_from_old_turns() -> None:
    huge_think = "<think>" + ("reasoning token " * 12000) + "</think>\nFinal concise answer."
    payload = {
        "model": CHAT_ALIAS,
        "messages": [
            {"role": "system", "content": "SYS_KEEP"},
            {"role": "user", "content": "GOAL_KEEP"},
            {"role": "assistant", "content": huge_think, "reasoning_content": "old chain of thought"},
            # Protected tail (6 messages)
            {"role": "user", "content": "T1"},
            {"role": "assistant", "content": "<think>keep recent think</think> Recent answer", "reasoning_content": "recent"},
            {"role": "user", "content": "T3"},
            {"role": "assistant", "content": "T4"},
            {"role": "user", "content": "T5"},
            {"role": "assistant", "content": "T6"},
        ],
    }

    out, result = compact_chat_payload(payload, max_context_tokens=60000, reserve_output_tokens=4096)
    assert result.compacted is True
    assert result.stage == 2
    assert result.trimmed_tools == 0
    assert result.folded_turns == 0
    assert result.after_tokens <= 60000 - 4096

    old_asst = out["messages"][2]
    assert "<think>" not in old_asst["content"]
    assert "Final concise answer." in old_asst["content"]
    assert "reasoning_content" not in old_asst

    # Protected tail assistant retains its reasoning intact
    recent_asst = out["messages"][4]
    assert "<think>keep recent think</think>" in recent_asst["content"]
    assert recent_asst["reasoning_content"] == "recent"


def test_stage3_folds_40_plus_middle_turns_preserving_tool_call_invariant() -> None:
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": "SYS_CORE_RULES"},
        {"role": "user", "content": "ORIGINAL_CORE_GOAL"},
    ]
    # 45 multi-message cycles (> 220 middle messages, > 85k tokens even after Stages 1 & 2)
    for i in range(45):
        tc_a = f"call_a_{i}"
        tc_b = f"call_b_{i}"
        messages.append({"role": "user", "content": f"Turn {i}: refactor module_{i}.py " + ("detail " * 240)})
        messages.append(
            {
                "role": "assistant",
                "content": f"Checking module_{i}.py",
                "tool_calls": [
                    {"id": tc_a, "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
                    {"id": tc_b, "type": "function", "function": {"name": "grep_code", "arguments": "{}"}},
                ],
            }
        )
        messages.append({"role": "tool", "tool_call_id": tc_a, "name": "read_file", "content": f"FILE_{i}_" + ("x" * 1600)})
        messages.append({"role": "tool", "tool_call_id": tc_b, "name": "grep_code", "content": f"GREP_{i}_" + ("y" * 1600)})
        messages.append({"role": "assistant", "content": f"Summary for turn {i}: " + ("ok " * 600)})

    # Add tail where the boundary cuts RIGHT inside a tool response so backward expansion is exercised!
    messages.append(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_tail_1", "type": "function", "function": {"name": "run_tests", "arguments": "{}"}},
                {"id": "call_tail_2", "type": "function", "function": {"name": "git_diff", "arguments": "{}"}},
            ],
        }
    )
    messages.append({"role": "tool", "tool_call_id": "call_tail_1", "name": "run_tests", "content": "PASS 100%"})
    messages.append({"role": "tool", "tool_call_id": "call_tail_2", "name": "git_diff", "content": "DIFF_OK"})
    messages.append({"role": "assistant", "content": "All checks passed."})
    messages.append({"role": "user", "content": "Final question?"})
    messages.append({"role": "assistant", "content": "Final answer."})
    # Extra trailing message pushes call_tail assistant outside naive last-6 boundary
    messages.append({"role": "user", "content": "Follow up confirmation"})

    payload = {"model": CHAT_ALIAS, "messages": messages, "max_tokens": 4096}
    t0 = time.perf_counter()
    out, result = compact_chat_payload(payload, max_context_tokens=60000, reserve_output_tokens=4096)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert elapsed_ms < 250.0, f"Compaction took too long: {elapsed_ms:.1f}ms"
    assert result.compacted is True
    assert result.stage == 3
    assert result.folded_turns >= 40
    assert result.before_tokens > 60000
    assert result.after_tokens <= 60000 - 4096

    out_msgs = out["messages"]
    assert out_msgs[0]["content"] == "SYS_CORE_RULES"
    assert out_msgs[1]["content"] == "ORIGINAL_CORE_GOAL"
    assert "Project-Brain Context Summary" in out_msgs[2]["content"]
    assert "read_file" in out_msgs[2]["content"]
    assert out_msgs[-1]["content"] == "Follow up confirmation"
    # Verify tail tool group stayed intact with its declaring assistant
    tail_ids: Set[str] = {
        m["tool_call_id"] for m in out_msgs if m.get("role") == "tool"
    }
    assert {"call_tail_1", "call_tail_2"}.issubset(tail_ids)
    _assert_tool_call_pairing_invariant(out_msgs)


def test_stage4_clamps_max_tokens_and_max_completion_tokens_safely() -> None:
    # Under input budget (~50k tokens) but max_tokens=20000 pushes total past 60000
    big_content = "z" * 150000  # ~46,875 tokens
    payload = {
        "model": CHAT_ALIAS,
        "max_tokens": 20000,
        "max_completion_tokens": 18000,
        "messages": [
            {"role": "system", "content": "SYS"},
            {"role": "user", "content": big_content},
        ],
    }
    out, result = compact_chat_payload(payload, max_context_tokens=60000, reserve_output_tokens=4096)
    assert result.compacted is True
    assert result.stage == 4
    assert result.folded_turns == 0
    assert result.trimmed_tools == 0
    assert result.clamped_max_tokens is not None
    assert result.after_tokens + result.clamped_max_tokens <= 60000
    assert out["max_tokens"] == result.clamped_max_tokens
    assert out["max_completion_tokens"] == result.clamped_max_tokens
    assert out["messages"] == payload["messages"], "Stage 4 alone must not mutate messages"


def test_stage1_trims_huge_initial_user_goal_above_12000_chars() -> None:
    huge_goal = "GOAL_START_" + ("g" * 185000) + "_GOAL_END"
    payload = {
        "model": CHAT_ALIAS,
        "messages": [
            {"role": "system", "content": "SYS"},
            {"role": "user", "content": huge_goal},
            {"role": "assistant", "content": "ack"},
            {"role": "user", "content": "t1"},
            {"role": "assistant", "content": "t2"},
            {"role": "user", "content": "t3"},
            {"role": "assistant", "content": "t4"},
            {"role": "user", "content": "t5"},
            {"role": "assistant", "content": "t6"},
        ],
    }
    out, result = compact_chat_payload(payload, max_context_tokens=60000, reserve_output_tokens=4096)
    assert result.compacted is True
    assert result.after_tokens <= 60000 - 4096
    goal_out = out["messages"][1]["content"]
    assert goal_out.startswith("GOAL_START_")
    assert goal_out.endswith("_GOAL_END")
    assert "initial prompt" in goal_out


# ---------------------------------------------------------------------------
# Proxy integration tests (JSON + SSE + DLP ordering)
# ---------------------------------------------------------------------------


def test_proxy_compacts_json_and_sse_with_headers_and_zero_prompt_logging(
    tmp_path, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.INFO, logger="gateway.proxy")
    secret_marker = "UNIQUE_PROMPT_MARKER_NEVER_LOG_98765"
    with MockLMStudioServer(stream_chunks=("OK",)) as mock_srv:
        with make_ges_client(monkeypatch, tmp_path, local_only=True, block_secrets=True) as (client, _):
            token = _seed_proxy_fixture(mock_srv.base_url, context_length=60000, block_secrets=1)
            big_tool_output = f"HEAD_{secret_marker}_" + ("T" * 185000) + "_TAIL"
            payload = {
                "model": CHAT_ALIAS,
                "messages": [
                    {"role": "system", "content": "SYS_RULE"},
                    {"role": "user", "content": "Initial task"},
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"id": "c1", "type": "function", "function": {"name": "cat", "arguments": "{}"}}
                        ],
                    },
                    {"role": "tool", "tool_call_id": "c1", "name": "cat", "content": big_tool_output},
                    {"role": "user", "content": "tail1"},
                    {"role": "assistant", "content": "tail2"},
                    {"role": "user", "content": "tail3"},
                    {"role": "assistant", "content": "tail4"},
                    {"role": "user", "content": "tail5"},
                    {"role": "assistant", "content": "tail6"},
                ],
            }

            # Non-streaming JSON
            resp_json = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
            assert resp_json.status_code == 200, resp_json.text
            assert resp_json.headers.get("x-pb-context-compacted") == "true"
            assert int(resp_json.headers["x-pb-context-tokens-before"]) > int(
                resp_json.headers["x-pb-context-tokens-after"]
            )
            assert resp_json.headers.get("x-pb-context-stage") == "1"

            sent_json = mock_srv.recorded_requests[0]["json"]
            assert "Project-Brain compacted" in sent_json["messages"][3]["content"]
            _assert_tool_call_pairing_invariant(sent_json["messages"])

            # Streaming SSE
            payload_stream = {**copy.deepcopy(payload), "stream": True}
            resp_sse = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {token}"},
                json=payload_stream,
            )
            assert resp_sse.status_code == 200, resp_sse.text
            assert resp_sse.headers.get("content-type", "").startswith("text/event-stream")
            assert resp_sse.headers.get("x-pb-context-compacted") == "true"
            assert resp_sse.headers.get("x-pb-context-stage") == "1"
            assert int(resp_sse.headers["x-pb-context-tokens-after"]) <= 60000 - 4096

            # Confirm zero prompt contents leaked into proxy INFO logs
            assert secret_marker not in caplog.text
            assert "Context compacted" in caplog.text


def test_proxy_dlp_scans_original_payload_before_compaction(tmp_path, monkeypatch) -> None:
    """A secret buried inside the middle section of an oversized old tool output
    that Stage 1 would otherwise prune MUST still be blocked with 400 before upstream."""
    with MockLMStudioServer() as mock_srv:
        with make_ges_client(monkeypatch, tmp_path, local_only=True, block_secrets=True) as (client, _):
            token = _seed_proxy_fixture(mock_srv.base_url, context_length=60000, block_secrets=1)
            aws_secret = "AKIA1234567890ABCDEF"
            # Place the secret deep in the middle that Stage 1 strips completely (>550 chars in, >350 chars from end)
            buried_tool_output = ("A" * 80000) + f" {aws_secret} " + ("B" * 110000)
            payload = {
                "model": CHAT_ALIAS,
                "messages": [
                    {"role": "system", "content": "SYS"},
                    {"role": "user", "content": "Goal"},
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"id": "c_dlp", "type": "function", "function": {"name": "read", "arguments": "{}"}}
                        ],
                    },
                    {"role": "tool", "tool_call_id": "c_dlp", "name": "read", "content": buried_tool_output},
                    {"role": "user", "content": "t1"},
                    {"role": "assistant", "content": "t2"},
                    {"role": "user", "content": "t3"},
                    {"role": "assistant", "content": "t4"},
                    {"role": "user", "content": "t5"},
                    {"role": "assistant", "content": "t6"},
                ],
            }

            resp = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
            assert resp.status_code == 400, resp.text
            err = resp.json()["error"]
            assert err["code"] == "secret_blocked"
            assert "aws-access-key" in (err.get("rules") or [])
            assert aws_secret not in resp.text
            assert len(mock_srv.recorded_requests) == 0


def test_proxy_respects_auto_compact_disabled_env(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PB_GATEWAY_AUTO_COMPACT", "false")
    with MockLMStudioServer() as mock_srv:
        with make_ges_client(monkeypatch, tmp_path, local_only=True, block_secrets=False) as (client, _):
            token = _seed_proxy_fixture(mock_srv.base_url, context_length=60000, block_secrets=0)
            big_tool_output = "X" * 185000
            payload = {
                "model": CHAT_ALIAS,
                "messages": [
                    {"role": "system", "content": "SYS"},
                    {"role": "user", "content": "Goal"},
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"id": "c_off", "type": "function", "function": {"name": "read", "arguments": "{}"}}
                        ],
                    },
                    {"role": "tool", "tool_call_id": "c_off", "name": "read", "content": big_tool_output},
                    {"role": "user", "content": "t1"},
                    {"role": "assistant", "content": "t2"},
                    {"role": "user", "content": "t3"},
                    {"role": "assistant", "content": "t4"},
                    {"role": "user", "content": "t5"},
                    {"role": "assistant", "content": "t6"},
                ],
            }
            resp = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
            assert resp.status_code == 200, resp.text
            assert resp.headers.get("x-pb-context-compacted") is None
            assert mock_srv.recorded_requests[0]["json"]["messages"][3]["content"] == big_tool_output
