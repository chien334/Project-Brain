"""Tests for lean ODC client skills, 4-IDE slash commands, 403-trap removal, and CodeVista client-kit support."""

from __future__ import annotations

import asyncio
import io
import json
import re
import subprocess
import tarfile
import zipfile
from pathlib import Path
from typing import Dict, Set

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.gateway.onboarding import build_codevista_json, build_onboarding_bundle
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes
from projectbrain.server.routes.client_kit import (
    _iter_kit_files,
    get_client_kit_skill_file,
    parse_ide_selection,
    safe_install_kit_tree,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
ROLES_SEED_PATH = REPO_ROOT / "src" / "projectbrain" / "gateway" / "default_roles_seed.json"
ODC_SKILLS = ("pb-investigate", "pb-code-and-test", "pb-review-r1", "pb-estimate")
COMMAND_DIRS = (
    ".codevista/commands",
    ".agents/workflows",
    ".claude/commands",
    ".cursor/commands",
)
ADMIN_TL_TRAPS = (
    "projectbrain_bootstrap_project_hub",
    "projectbrain_upload_document",
    "projectbrain_auto_link_sources",
)
TOOL_RE = re.compile(r"\bprojectbrain_[a-z0-9_]+\b")


def _load_role_tools() -> Dict[str, Set[str]]:
    payload = json.loads(ROLES_SEED_PATH.read_text(encoding="utf-8"))
    out: Dict[str, Set[str]] = {}
    for role in payload["roles"]:
        raw = role["allowed_tools"]
        if raw == "*":
            continue
        out[role["role_id"]] = {t.strip() for t in raw.split(",") if t.strip()}
    return out


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres
    orig_require_rest = getattr(env, "require_rest_auth", False)

    temp_db = tmp_path / "client_kit_odc_test.db"
    monkeypatch.setenv("PB_DB_PATH", str(temp_db))
    monkeypatch.setenv("OM_DB_PATH", str(temp_db))
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setattr(env, "database_url", f"sqlite:///{temp_db}")
    monkeypatch.setattr(env, "db_path", str(temp_db))
    monkeypatch.setattr(env, "require_rest_auth", False)

    db.conn = None
    db.is_postgres = False
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    db.connect()
    auth_routes.init_auth_system()

    app = create_app()
    client = TestClient(app)
    try:
        yield client
    finally:
        temp_conn = db.conn
        if temp_conn is not None and temp_conn is not orig_conn:
            try:
                temp_conn.close()
            except Exception:
                pass
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        env.require_rest_auth = orig_require_rest
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None


# ============================================================================
# 1. Lean ODC Skills & Role-Safe MCP Tool Audit
# ============================================================================


def test_odc_skills_exist_are_lean_and_have_valid_frontmatter():
    for skill in ODC_SKILLS:
        path = REPO_ROOT / ".agents" / "skills" / skill / "SKILL.md"
        assert path.is_file(), f"Missing skill: {path}"
        text = path.read_text(encoding="utf-8")
        assert len(text) <= 5000, f"{skill} exceeds 5000 chars ({len(text)})"
        assert len(text) <= 3800, f"{skill} exceeds ~1000-token target ({len(text)} chars)"
        assert text.startswith("---\n"), f"{skill} missing YAML frontmatter"
        assert f"name: {skill}\n" in text
        assert "description:" in text.split("---", 2)[1]


def test_odc_skills_are_role_safe_with_zero_403_traps():
    roles = _load_role_tools()
    dev_tools = roles["developer"]
    shared_dev_tools = roles["dev_fe"] & roles["dev_be"] & roles["developer"]
    optional_dev_only = {"projectbrain_query_rtm", "projectbrain_database_topology"}

    for skill in ODC_SKILLS:
        path = REPO_ROOT / ".agents" / "skills" / skill / "SKILL.md"
        text = path.read_text(encoding="utf-8")
        for trap in ADMIN_TL_TRAPS:
            assert trap not in text, f"Forbidden admin/TL tool {trap} found in {skill}"

        referenced_tools = set(TOOL_RE.findall(text))
        assert referenced_tools, f"No projectbrain_* tools referenced in {skill}"
        unknown_for_dev = referenced_tools - dev_tools
        assert not unknown_for_dev, f"{skill} references tools unavailable to developer: {sorted(unknown_for_dev)}"

        unconditional_tools = referenced_tools - optional_dev_only
        not_in_intersection = unconditional_tools - shared_dev_tools
        assert not not_in_intersection, (
            f"{skill} has non-optional tools missing from dev_fe ∩ dev_be ∩ developer: "
            f"{sorted(not_in_intersection)}"
        )


def test_matching_slash_commands_exist_across_all_4_ides():
    for skill in ODC_SKILLS:
        for rel_dir in COMMAND_DIRS:
            cmd_path = REPO_ROOT / rel_dir / f"{skill}.md"
            assert cmd_path.is_file(), f"Missing command: {cmd_path}"
            text = cmd_path.read_text(encoding="utf-8")
            assert text.startswith("---\n"), f"{cmd_path} missing YAML frontmatter"
            frontmatter = text.split("---", 2)[1]
            assert "description:" in frontmatter, f"{cmd_path} missing description:"
            assert "$ARGUMENTS" in text, f"{cmd_path} missing $ARGUMENTS placeholder"
            assert "!`" not in text, f"{cmd_path} contains unintended shell interpolation"
            assert f".agents/skills/{skill}/SKILL.md" in text


def test_agents_md_and_workflows_gate_403_tools():
    agents_md = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    for cmd in ("/pb-investigate", "/pb-code-and-test", "/pb-review-r1", "/pb-estimate"):
        assert cmd in agents_md
    assert "projectbrain_query_learned_rules" in agents_md
    assert "projectbrain_get_project_pitfalls" in agents_md
    assert "Admin/Tech Lead only" in agents_md
    assert "Admin/PM/Tech Lead/BA only" in agents_md
    assert "must **NOT** call `projectbrain_bootstrap_project_hub`" in agents_md

    guarded_names = (
        "pb-build.md",
        "pb-plan.md",
        "pb-review.md",
        "pb-security.md",
        "pb-spec.md",
        "pb-sync.md",
        "pb-test.md",
        "pb-orchestrate.md",
        "pb-create-agent.md",
        "pb-create-sub-skill.md",
    )
    for rel_dir in (".agents/workflows", ".claude/commands", ".cursor/commands"):
        bootstrap_text = (REPO_ROOT / rel_dir / "pb-bootstrap.md").read_text(encoding="utf-8")
        assert "Admin / Tech Lead only" in bootstrap_text, f"{rel_dir}/pb-bootstrap.md missing role gate"
        for name in guarded_names:
            text = (REPO_ROOT / rel_dir / name).read_text(encoding="utf-8")
            assert "if empty, call `projectbrain_bootstrap_project_hub" not in text, f"{rel_dir}/{name} still has unconditional bootstrap"
            assert "If empty, call `projectbrain_bootstrap_project_hub" not in text, f"{rel_dir}/{name} still has unconditional bootstrap"
            assert "If empty, run `projectbrain_bootstrap_project_hub" not in text, f"{rel_dir}/{name} still has unconditional bootstrap"
            if "projectbrain_upload_document" in text:
                assert "Admin/PM/Tech Lead/BA only" in text, f"{rel_dir}/{name} missing upload role note"
            if "projectbrain_auto_link_sources" in text:
                assert "Admin/Tech Lead only" in text, f"{rel_dir}/{name} missing auto_link role note"


# ============================================================================
# 2. First-Class CodeVista Support in Client Kit API & Installer
# ============================================================================


def test_parse_ide_selection_and_safe_install_codevista(tmp_path: Path):
    assert "codevista" in parse_ide_selection("all")
    assert parse_ide_selection("codevista") == {"codevista"}
    with pytest.raises(ValueError, match="Unsupported IDE"):
        parse_ide_selection("unknown-ide")

    target_dir = tmp_path / "codevista_ws"
    summary = safe_install_kit_tree(REPO_ROOT, target_dir, ide="codevista")
    assert summary["ide"] == ["codevista"]
    assert summary["codevista_commands_count"] >= len(ODC_SKILLS)
    assert summary["claude_commands_count"] == 0
    assert summary["cursor_commands_count"] == 0
    assert summary["agents_md_installed"] is True

    for skill in ODC_SKILLS:
        assert (target_dir / ".agents" / "skills" / skill / "SKILL.md").is_file()
        assert (target_dir / ".codevista" / "commands" / f"{skill}.md").is_file()
    assert (target_dir / "AGENTS.md").is_file()
    assert not (target_dir / ".claude").exists()
    assert not (target_dir / ".cursor").exists()


def test_client_kit_api_bundles_odc_skills_and_codevista_commands(isolated_client: TestClient):
    m_res = isolated_client.get("/client-kit/manifest")
    assert m_res.status_code == 200
    manifest = m_res.json()
    assert "codevista_commands" in manifest
    for skill in ODC_SKILLS:
        assert skill in manifest["skills"]
        assert f"{skill}.md" in manifest["codevista_commands"]
        assert f"{skill}.md" in manifest["workflows"]
        assert f"{skill}.md" in manifest["claude_commands"]
        assert f"{skill}.md" in manifest["cursor_commands"]

    expected = [arc for arc, _ in _iter_kit_files(REPO_ROOT)]
    assert manifest["file_count"] == len(expected)

    zip_res = isolated_client.get("/client-kit/bundle.zip")
    assert zip_res.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_res.content), mode="r") as zf:
        zip_names = set(zf.namelist())

    tar_res = isolated_client.get("/client-kit/bundle.tar.gz")
    assert tar_res.status_code == 200
    with tarfile.open(fileobj=io.BytesIO(tar_res.content), mode="r:gz") as tar:
        tar_names = {m.name for m in tar.getmembers() if m.isfile()}

    for skill in ODC_SKILLS:
        skill_arc = f".agents/skills/{skill}/SKILL.md"
        cv_arc = f".codevista/commands/{skill}.md"
        assert skill_arc in zip_names and skill_arc in tar_names
        assert cv_arc in zip_names and cv_arc in tar_names

    sh_res = isolated_client.get("/client-kit/install.sh?ide=codevista")
    assert sh_res.status_code == 200
    assert "codevista" in sh_res.text

    ps_res = isolated_client.get("/client-kit/install.ps1?ide=codevista")
    assert ps_res.status_code == 200
    assert "codevista" in ps_res.text

    bad_sh = isolated_client.get("/client-kit/install.sh?ide=notreal")
    assert bad_sh.status_code == 400
    bad_ps = isolated_client.get("/client-kit/install.ps1?ide=notreal")
    assert bad_ps.status_code == 400


def test_install_client_sh_codevista_local_mode(tmp_path: Path):
    target_dir = tmp_path / "sh_codevista"
    proc = subprocess.run(
        [
            "bash",
            str(REPO_ROOT / "scripts" / "install_client.sh"),
            "--local-kit",
            str(REPO_ROOT),
            "--target-dir",
            str(target_dir),
            "--ide",
            "codevista",
            "--non-interactive",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    for skill in ODC_SKILLS:
        assert (target_dir / ".agents" / "skills" / skill / "SKILL.md").is_file()
        assert (target_dir / ".codevista" / "commands" / f"{skill}.md").is_file()
    assert (target_dir / "AGENTS.md").is_file()
    assert not (target_dir / ".claude").exists()
    assert not (target_dir / ".cursor").exists()


# ============================================================================
# 3. CodeVista HTTP SkillDiscovery Feed (/client-kit/skills/*) & Onboarding
# ============================================================================


def test_client_kit_skills_index_lean_full_and_invalid_profile(isolated_client: TestClient):
    m_res = isolated_client.get("/client-kit/manifest")
    assert m_res.status_code == 200
    assert m_res.json().get("skills_feed_url") == "/client-kit/skills/"

    lean_res = isolated_client.get("/client-kit/skills/index.json")
    assert lean_res.status_code == 200
    assert lean_res.headers.get("cache-control") == "public, max-age=60"
    lean_body = lean_res.json()
    lean_skills = lean_body["skills"]
    assert len(lean_skills) == 4
    assert {s["name"] for s in lean_skills} == set(ODC_SKILLS)

    safe_name_re = re.compile(r"^[a-zA-Z0-9._-]+$")
    hex12_re = re.compile(r"^[0-9a-f]{12}$")
    for entry in lean_skills:
        assert set(entry.keys()) == {"name", "version", "files"}
        assert safe_name_re.fullmatch(entry["name"])
        assert hex12_re.fullmatch(entry["version"])
        assert "SKILL.md" in entry["files"]
        for rel in entry["files"]:
            assert not rel.startswith("/") and ".." not in rel.split("/") and "\\" not in rel

    # Deterministic repeat call produces identical versions.
    lean_repeat = isolated_client.get("/client-kit/skills/index.json?profile=lean")
    assert lean_repeat.status_code == 200
    assert lean_repeat.json() == lean_body

    # Full profile includes all .agents/skills/* directories containing SKILL.md.
    full_res = isolated_client.get("/client-kit/skills/index.json?profile=full")
    assert full_res.status_code == 200
    full_names = {s["name"] for s in full_res.json()["skills"]}
    assert set(ODC_SKILLS).issubset(full_names)
    assert len(full_names) > len(ODC_SKILLS)
    for entry in full_res.json()["skills"]:
        assert safe_name_re.fullmatch(entry["name"])
        assert hex12_re.fullmatch(entry["version"])
        assert "SKILL.md" in entry["files"]

    # Invalid profile returns 400.
    bad_res = isolated_client.get("/client-kit/skills/index.json?profile=invalid")
    assert bad_res.status_code == 400


def test_client_kit_skill_file_serving_and_security(
    isolated_client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    res = isolated_client.get("/client-kit/skills/pb-investigate/SKILL.md")
    assert res.status_code == 200
    assert res.headers.get("content-type", "").startswith("text/markdown")
    assert res.headers.get("cache-control") == "public, max-age=60"
    assert res.text.startswith("---\n")
    assert "name: pb-investigate" in res.text

    # Non-markdown text file returns text/plain.
    txt_res = isolated_client.get("/client-kit/skills/frontend-design/LICENSE.txt")
    assert txt_res.status_code == 200
    assert txt_res.headers.get("content-type", "").startswith("text/plain")
    assert txt_res.headers.get("cache-control") == "public, max-age=60"

    # Traversal, encoded traversal, dotfiles, sensitive files, and nonexistent entries -> 400 or 404.
    # Note: httpx normalizes bare `/../` segments client-side before sending (RFC 3986),
    # so we test encoded traversal over HTTP and un-normalized `..` directly against the handler.
    for bad_path in (
        "/client-kit/skills/%2e%2e/AGENTS.md",
        "/client-kit/skills/pb-investigate/%2e%2e/pb-estimate/SKILL.md",
        "/client-kit/skills/pb-investigate/%2e%2e%2fAGENTS.md",
        "/client-kit/skills/pb-investigate/%252e%252e/SKILL.md",
        "/client-kit/skills/pb-investigate/.env",
        "/client-kit/skills/pb-investigate/.git/config",
        "/client-kit/skills/.hidden/SKILL.md",
        "/client-kit/skills/nonexistent-skill/SKILL.md",
        "/client-kit/skills/pb-investigate/nonexistent.md",
    ):
        r = isolated_client.get(bad_path)
        assert r.status_code in (400, 404), f"Expected 400/404 for {bad_path}, got {r.status_code}"

    # Direct handler checks for raw un-normalized traversal (e.g. `curl --path-as-is` / raw HTTP).
    for bad_skill, bad_file in (
        ("..", "AGENTS.md"),
        (".hidden", "SKILL.md"),
        ("pb-investigate/..", "SKILL.md"),
        ("pb-investigate", "../pb-estimate/SKILL.md"),
        ("pb-investigate", "../../AGENTS.md"),
        ("pb-investigate", "foo\\bar.md"),
        ("pb-investigate", "/etc/passwd"),
        ("pb-investigate", "SKILL.md\x00.txt"),
    ):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(get_client_kit_skill_file(bad_skill, bad_file))
        assert exc_info.value.status_code == 400, f"Expected 400 for {(bad_skill, bad_file)}"

    # Verify version changes when file content changes, and symlinks / .env / sub/*.md are blocked.
    fake_kit = tmp_path / "fake_kit"
    skill_dir = fake_kit / ".agents" / "skills" / "pb-demo"
    sub_dir = skill_dir / "sub"
    sub_dir.mkdir(parents=True)
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text("---\nname: pb-demo\ndescription: v1\n---\nBody v1\n", encoding="utf-8")
    (skill_dir / ".env").write_text("SECRET=nope\n", encoding="utf-8")
    (sub_dir / "README.md").write_text("# README\n", encoding="utf-8")
    (sub_dir / "private.md").write_text("# Private working notes\n", encoding="utf-8")
    outside_secret = tmp_path / "outside.md"
    outside_secret.write_text("TOP SECRET\n", encoding="utf-8")
    (skill_dir / "leak.md").symlink_to(outside_secret)
    (fake_kit / ".agents" / "skills" / "pb-link").symlink_to(tmp_path)

    monkeypatch.setenv("PB_CLIENT_KIT_ROOT", str(fake_kit))
    idx1 = isolated_client.get("/client-kit/skills/index.json")
    assert idx1.status_code == 200
    items1 = idx1.json()["skills"]
    assert [s["name"] for s in items1] == ["pb-demo"]
    assert items1[0]["files"] == ["SKILL.md", "sub/README.md"]
    v1 = items1[0]["version"]

    assert isolated_client.get("/client-kit/skills/pb-demo/.env").status_code == 400
    assert isolated_client.get("/client-kit/skills/pb-demo/leak.md").status_code == 400
    assert isolated_client.get("/client-kit/skills/pb-demo/sub/private.md").status_code == 404
    assert isolated_client.get("/client-kit/skills/pb-demo/sub/README.md").status_code == 200
    assert isolated_client.get("/client-kit/skills/pb-link/outside.md").status_code == 400

    skill_md.write_text("---\nname: pb-demo\ndescription: v2\n---\nBody v2\n", encoding="utf-8")
    idx2 = isolated_client.get("/client-kit/skills/index.json")
    assert idx2.status_code == 200
    v2 = idx2.json()["skills"][0]["version"]
    assert v2 != v1


def test_onboarding_codevista_json_includes_workflows_off_and_skills_feed():
    cfg = build_codevista_json(
        "http://192.168.80.70:8090/",
        "http://192.168.80.70:8090/v1",
        client_type="cli",
    )
    assert cfg["workflows"] == {"profile": "off"}
    assert cfg["skills"] == ["http://192.168.80.70:8090/client-kit/skills/"]

    bundle = build_onboarding_bundle(
        server_url="http://192.168.80.70:8090",
        gateway_url="http://192.168.80.70:8090/v1",
        project_id="demo-proj",
        client_type="vscode",
        token=None,
    )
    assert bundle["codevista_json"]["workflows"] == {"profile": "off"}
    assert bundle["codevista_json"]["skills"] == ["http://192.168.80.70:8090/client-kit/skills/"]
