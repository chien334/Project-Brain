"""Pytest suite for GES workspace guard, migration 018, and extractor path safety (P1-09).

Covers:
1. Migration `018_graph_build_jobs.sql` idempotency, schema columns, defaults, and indexes.
2. Fail-closed root loading (`INV-WF-01`): empty env, dangerous roots, colon/comma parsing, deduplication.
3. Path traversal & control-char blocking (`INV-WF-02`): `..`, absolute/UNC/drive paths, NUL/CR/LF,
   sibling prefix collision, unknown_root, not_directory.
4. Symlink escape blocking (`INV-WF-03`): symlinked dirs & files skipped/blocked across
   `resolve_safe_dir`, `browse_directory`, `collect_safe_files`, `preview_directory`, and
   `GraphifyExtractor.extract_workspace(scoped_paths=[...])`.
5. Sensitive filename & ignored directory filtering (`INV-WF-04`).
6. Zero-shell `.git/HEAD` detection (branch & detached HEAD) and `browse_directory` /
   `preview_directory` dry-run metrics, oversized file skipping, and `max_scan_files` truncation.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
from pathlib import Path
from typing import List

import pytest

from projectbrain.graphify_engine.extractor import (
    GraphifyExtractor,
    _resolve_safe_workspace_path,
    is_sensitive_filename as extractor_is_sensitive_filename,
)
from projectbrain.graphify_engine.workspace_guard import (
    MAX_SAFE_FILE_BYTES,
    WorkspacePathError,
    WorkspaceRootUnconfiguredError,
    browse_directory,
    collect_safe_files,
    get_allowed_workspace_roots,
    is_sensitive_filename,
    preview_directory,
    resolve_safe_dir,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_018_PATH = REPO_ROOT / "src" / "projectbrain" / "migrations" / "018_graph_build_jobs.sql"


# ---------------------------------------------------------------------------
# Helpers / Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_workspace_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure every test starts with clean workspace root environment variables."""
    monkeypatch.delenv("PB_PROJECT_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("PB_EXTRA_WORKSPACE_ROOTS", raising=False)


def _configure_primary(monkeypatch: pytest.MonkeyPatch, root_path: Path) -> Path:
    root_path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PB_PROJECT_WORKSPACE_ROOT", str(root_path))
    return root_path.resolve()


def _write_text(path: Path, content: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 1. Migration 018_graph_build_jobs.sql
# ---------------------------------------------------------------------------


class TestMigration018GraphBuildJobs:
    EXPECTED_COLUMNS = {
        "job_id",
        "project_id",
        "source_id",
        "branch",
        "root_id",
        "rel_path",
        "mode",
        "auto_split_docs",
        "auto_link_sources",
        "cluster_communities",
        "batch_group_id",
        "status",
        "phase",
        "progress_pct",
        "total_files",
        "processed_files",
        "current_file",
        "nodes_count",
        "edges_count",
        "docs_split_count",
        "docs_ingested_count",
        "cross_links_count",
        "skipped_symlinks",
        "skipped_sensitive",
        "error_code",
        "error_detail",
        "logs_tail_json",
        "preview_snapshot_json",
        "requested_by",
        "requested_role",
        "requested_persona",
        "cancel_requested_at",
        "cancel_requested_by",
        "started_at",
        "finished_at",
        "created_at",
        "updated_at",
    }

    EXPECTED_INDEXES = {
        "idx_gbj_project_created",
        "idx_gbj_status_created",
        "idx_gbj_lock_lookup",
        "idx_gbj_batch_group",
    }

    def test_migration_018_idempotent_schema_and_indexes(self) -> None:
        assert MIGRATION_018_PATH.is_file(), f"Missing migration file: {MIGRATION_018_PATH}"
        sql = MIGRATION_018_PATH.read_text(encoding="utf-8")

        conn = sqlite3.connect(":memory:")
        try:
            # Execute twice to verify full idempotency (CREATE TABLE/INDEX IF NOT EXISTS).
            conn.executescript(sql)
            conn.executescript(sql)

            cols = {
                row[1]
                for row in conn.execute("PRAGMA table_info(graph_build_jobs)").fetchall()
            }
            assert cols == self.EXPECTED_COLUMNS

            indexes = {
                row[1]
                for row in conn.execute("PRAGMA index_list(graph_build_jobs)").fetchall()
            }
            assert self.EXPECTED_INDEXES.issubset(indexes)

            # Verify defaults work cleanly on minimal insert.
            conn.execute(
                """
                INSERT INTO graph_build_jobs (
                    job_id, project_id, source_id, root_id, rel_path,
                    requested_by, requested_role, requested_persona,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "job-1",
                    "proj-1",
                    "svc-a",
                    "primary",
                    "repos/svc-a",
                    "user-1",
                    "admin",
                    "architect",
                    1700000000,
                    1700000000,
                ),
            )
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM graph_build_jobs WHERE job_id = ?",
                ("job-1",),
            ).fetchone()
            assert row is not None
            assert row["branch"] == "main"
            assert row["mode"] == "full"
            assert row["status"] == "queued"
            assert row["phase"] == "queued"
            assert row["progress_pct"] == 0
            assert row["auto_split_docs"] == 1
            assert row["auto_link_sources"] == 1
            assert row["cluster_communities"] == 0
            assert row["skipped_symlinks"] == 0
            assert row["skipped_sensitive"] == 0
            assert row["logs_tail_json"] == "[]"
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# 2. Fail-Closed Root Loading (INV-WF-01)
# ---------------------------------------------------------------------------


class TestFailClosedRootLoading:
    def test_empty_env_fails_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert get_allowed_workspace_roots() == []
        with pytest.raises(WorkspaceRootUnconfiguredError):
            resolve_safe_dir("primary", "")

        monkeypatch.setenv("PB_PROJECT_WORKSPACE_ROOT", "   ")
        monkeypatch.setenv("PB_EXTRA_WORKSPACE_ROOTS", "")
        assert get_allowed_workspace_roots() == []
        with pytest.raises(WorkspaceRootUnconfiguredError):
            resolve_safe_dir("primary", "")

    @pytest.mark.parametrize(
        "dangerous_root",
        [
            "/",
            "/etc",
            str(Path.home()),
            "/home",
            "/proc",
        ],
    )
    def test_dangerous_roots_rejected(
        self,
        monkeypatch: pytest.MonkeyPatch,
        dangerous_root: str,
    ) -> None:
        monkeypatch.setenv("PB_PROJECT_WORKSPACE_ROOT", dangerous_root)
        assert get_allowed_workspace_roots() == []
        with pytest.raises(WorkspaceRootUnconfiguredError):
            resolve_safe_dir("primary", "")

    def test_credential_dir_and_file_and_missing_root_rejected(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        ssh_dir = tmp_path / ".ssh"
        ssh_dir.mkdir()
        regular_file = _write_text(tmp_path / "not_a_dir.txt", "hi")
        missing_dir = tmp_path / "does_not_exist"

        monkeypatch.setenv("PB_PROJECT_WORKSPACE_ROOT", str(ssh_dir))
        monkeypatch.setenv(
            "PB_EXTRA_WORKSPACE_ROOTS",
            f"{regular_file}:{missing_dir}",
        )
        assert get_allowed_workspace_roots() == []

    def test_unset_or_invalid_primary_with_valid_extra_roots_fails_closed(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """P1-3 / INV-WF-01: Never fall back to PB_EXTRA_WORKSPACE_ROOTS without a valid primary root."""
        valid_extra = tmp_path / "valid_extra_workspace"
        valid_extra.mkdir()

        # 1. Unset primary + valid extra
        monkeypatch.delenv("PB_PROJECT_WORKSPACE_ROOT", raising=False)
        monkeypatch.setenv("PB_EXTRA_WORKSPACE_ROOTS", str(valid_extra))
        assert get_allowed_workspace_roots() == []
        with pytest.raises(WorkspaceRootUnconfiguredError):
            resolve_safe_dir("primary", "")
        with pytest.raises(WorkspaceRootUnconfiguredError):
            resolve_safe_dir("extra_1", "")

        # 2. Blank primary + valid extra
        monkeypatch.setenv("PB_PROJECT_WORKSPACE_ROOT", "   ")
        assert get_allowed_workspace_roots() == []
        with pytest.raises(WorkspaceRootUnconfiguredError):
            resolve_safe_dir("extra_1", "")

        # 3. Rejected forbidden primary (/etc) + valid extra
        monkeypatch.setenv("PB_PROJECT_WORKSPACE_ROOT", "/etc")
        assert get_allowed_workspace_roots() == []
        with pytest.raises(WorkspaceRootUnconfiguredError):
            resolve_safe_dir("extra_1", "")

        # 4. Non-existent primary + valid extra
        monkeypatch.setenv("PB_PROJECT_WORKSPACE_ROOT", str(tmp_path / "does_not_exist"))
        assert get_allowed_workspace_roots() == []
        with pytest.raises(WorkspaceRootUnconfiguredError):
            resolve_safe_dir("extra_1", "")

    def test_valid_primary_and_extras_colon_and_comma_with_dedup(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        primary = tmp_path / "ws_primary"
        extra_a = tmp_path / "ws_extra_a"
        extra_b = tmp_path / "ws_extra_b"
        extra_c = tmp_path / "ws_extra_c"
        for d in (primary, extra_a, extra_b, extra_c):
            d.mkdir()

        # Colon-separated with duplicates (including duplicate of primary and dangerous /etc)
        monkeypatch.setenv("PB_PROJECT_WORKSPACE_ROOT", str(primary))
        monkeypatch.setenv(
            "PB_EXTRA_WORKSPACE_ROOTS",
            f"{primary}:{extra_a}:/etc:{extra_a}:{extra_b}",
        )
        roots_colon = get_allowed_workspace_roots()
        assert [(r.root_id, r.path, r.is_primary) for r in roots_colon] == [
            ("primary", primary.resolve(), True),
            ("extra_1", extra_a.resolve(), False),
            ("extra_2", extra_b.resolve(), False),
        ]

        # Comma-separated with duplicates and symlink alias to extra_a
        alias_link = tmp_path / "alias_to_extra_a"
        alias_link.symlink_to(extra_a)
        monkeypatch.setenv(
            "PB_EXTRA_WORKSPACE_ROOTS",
            f"{extra_a}, {alias_link}, {extra_c}, /, {extra_c}",
        )
        roots_comma = get_allowed_workspace_roots()
        assert [(r.root_id, r.path, r.is_primary) for r in roots_comma] == [
            ("primary", primary.resolve(), True),
            ("extra_1", extra_a.resolve(), False),
            ("extra_2", extra_c.resolve(), False),
        ]


# ---------------------------------------------------------------------------
# 3. Path Traversal & Control-Char Blocking (INV-WF-02)
# ---------------------------------------------------------------------------


class TestPathTraversalAndControlChars:
    @pytest.mark.parametrize(
        "bad_rel_path",
        [
            "../secret",
            "foo/../../bar",
            "/etc/passwd",
            "\\windows\\sys",
            "C:\\Users",
            "foo\x00bar",
            "foo\nbar",
            "foo\rbar",
            "sub\n",
            ".ssh",
            "nested/.aws",
        ],
    )
    def test_traversal_absolute_drive_and_control_chars_blocked(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        bad_rel_path: str,
    ) -> None:
        root = _configure_primary(monkeypatch, tmp_path / "root")
        (root / "foo").mkdir()

        with pytest.raises(WorkspacePathError) as exc_info:
            resolve_safe_dir("primary", bad_rel_path)
        assert exc_info.value.code == "invalid_path"

    @pytest.mark.parametrize(
        "hidden_rel_path",
        [
            ".git",
            ".kube",
            ".docker",
            ".secrets",
            ".projectbrain",
            ".agents",
            ".gemini",
            "repo/.git",
            "nested/.kube",
            "nested/.docker",
            "nested/.secrets",
        ],
    )
    def test_direct_hidden_sensitive_dirs_blocked_p1_sec_01(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        hidden_rel_path: str,
    ) -> None:
        """P1-SEC-01: Direct rel_path requests to hidden/sensitive dirs are rejected with invalid_path."""
        root = _configure_primary(monkeypatch, tmp_path / "root")
        (root / hidden_rel_path).mkdir(parents=True, exist_ok=True)

        with pytest.raises(WorkspacePathError) as exc_info:
            resolve_safe_dir("primary", hidden_rel_path)
        assert exc_info.value.code == "invalid_path"

    def test_sibling_prefix_collision_blocked(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        root = _configure_primary(monkeypatch, tmp_path / "root")
        sibling = tmp_path / "root_sibling"
        sibling.mkdir()
        _write_text(sibling / "secret.py", "SECRET = 1\n")

        # 1. Direct traversal to sibling prefix
        with pytest.raises(WorkspacePathError) as exc_traversal:
            resolve_safe_dir("primary", "../root_sibling")
        assert exc_traversal.value.code == "invalid_path"

        # 2. Absolute path to sibling prefix
        with pytest.raises(WorkspacePathError) as exc_abs:
            resolve_safe_dir("primary", str(sibling))
        assert exc_abs.value.code == "invalid_path"

        # 3. Symlink pointing to sibling prefix
        link_to_sibling = root / "to_sibling"
        link_to_sibling.symlink_to(sibling)
        with pytest.raises(WorkspacePathError) as exc_link:
            resolve_safe_dir("primary", "to_sibling")
        assert exc_link.value.code == "symlink_escape_blocked"

        # 4. Defense-in-depth check: even if resolve() produced sibling path
        #    without is_symlink() tripping (e.g. TOCTOU race), is_relative_to()
        #    rejects sibling prefix collision with `path_outside_root`.
        real_child = root / "real_child"
        real_child.mkdir()
        orig_resolve = Path.resolve

        def _fake_resolve(self: Path, strict: bool = False) -> Path:
            if self == real_child:
                return sibling.resolve()
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", _fake_resolve)
        with pytest.raises(WorkspacePathError) as exc_outside:
            resolve_safe_dir("primary", "real_child")
        assert exc_outside.value.code == "path_outside_root"

    def test_unknown_root_and_not_directory(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        root = _configure_primary(monkeypatch, tmp_path / "workspace")
        _write_text(root / "file.py", "print('hello')\n")

        with pytest.raises(WorkspacePathError) as exc_unknown:
            resolve_safe_dir("nonexistent_root", "")
        assert exc_unknown.value.code == "unknown_root"

        with pytest.raises(WorkspacePathError) as exc_file:
            resolve_safe_dir("primary", "file.py")
        assert exc_file.value.code == "not_directory"

        with pytest.raises(WorkspacePathError) as exc_missing:
            resolve_safe_dir("primary", "does/not/exist")
        assert exc_missing.value.code == "not_directory"


# ---------------------------------------------------------------------------
# 4. Symlink Escape Blocking (INV-WF-03)
# ---------------------------------------------------------------------------


class TestSymlinkEscapeBlocking:
    def test_symlink_dir_outside_root_blocked_and_skipped(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        root = _configure_primary(monkeypatch, tmp_path / "workspace")
        outside = tmp_path / "outside_secret_dir"
        outside.mkdir()
        outside_file = _write_text(outside / "leaked.py", "def leaked_secret(): return 42\n")
        (outside / "nested").mkdir()

        # Safe sibling repo & symlink directory pointing outside root
        _write_text(root / "safe_repo" / "app.py", "def safe_fn(): return 1\n")
        escape_dir = root / "escape_dir"
        escape_dir.symlink_to(outside, target_is_directory=True)

        # resolve_safe_dir blocks both direct symlink dir and nested segment under symlink dir
        with pytest.raises(WorkspacePathError) as exc_direct:
            resolve_safe_dir("primary", "escape_dir")
        assert exc_direct.value.code == "symlink_escape_blocked"

        with pytest.raises(WorkspacePathError) as exc_nested:
            resolve_safe_dir("primary", "escape_dir/nested")
        assert exc_nested.value.code == "symlink_escape_blocked"

        # browse_directory skips symlink dir
        browse = browse_directory("primary", "", project_id="")
        entry_names = [e["name"] for e in browse["entries"]]
        assert "safe_repo" in entry_names
        assert "escape_dir" not in entry_names

        # collect_safe_files & preview_directory skip symlink dir and increment skipped_symlinks
        collected = collect_safe_files("primary", "")
        assert collected["skipped_symlinks"] >= 1
        assert outside_file.resolve() not in collected["code_files"]
        assert [p.name for p in collected["code_files"]] == ["app.py"]

        preview = preview_directory("primary", "")
        assert preview["skipped_symlinks"] >= 1
        assert preview["code_files_count"] == 1

    def test_symlink_file_outside_root_skipped_by_guard_and_extractor(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        root = _configure_primary(monkeypatch, tmp_path / "workspace")
        outside = tmp_path / "outside_files"
        outside.mkdir()
        secret_outside = _write_text(
            outside / "outside_secret.py",
            "def stolen_outside_function():\n    return 'TOP_SECRET'\n",
        )

        safe_py = _write_text(
            root / "good.py",
            "def legitimate_function():\n    return 'OK'\n",
        )
        link_file = root / "escaped_link.py"
        link_file.symlink_to(secret_outside)

        # 1. collect_safe_files skips symlink file
        collected = collect_safe_files("primary", "")
        assert collected["skipped_symlinks"] >= 1
        assert collected["code_files"] == [safe_py.resolve()]

        # 2. preview_directory skips symlink file
        preview = preview_directory("primary", "")
        assert preview["skipped_symlinks"] >= 1
        assert preview["code_files_count"] == 1
        assert "escaped_link.py" not in preview["sample_code_files"]

        # 3. extractor._resolve_safe_workspace_path returns None for symlink & traversal
        assert _resolve_safe_workspace_path("escaped_link.py", root) is None
        assert _resolve_safe_workspace_path("../outside_files/outside_secret.py", root) is None
        assert _resolve_safe_workspace_path("good.py\x00.txt", root) is None
        assert _resolve_safe_workspace_path("good.py", root) == safe_py.resolve()

        # 4. extractor.extract_workspace(scoped_paths=[...]) skips symlink file cleanly
        extractor = GraphifyExtractor(cache_dir=tmp_path / "extractor_cache")
        delta = extractor.extract_workspace(
            workspace_path=root,
            project_id="test-proj",
            branch="main",
            scoped_paths=["escaped_link.py", "good.py"],
            use_cache=False,
        )
        source_files = {n.source_file for n in delta.nodes}
        labels = {n.label for n in delta.nodes}
        assert all("escaped_link" not in sf and "outside_secret" not in sf for sf in source_files)
        assert "stolen_outside_function" not in labels
        assert any("good.py" in sf for sf in source_files)

        # Only symlink in scoped_paths yields zero extracted nodes without raising
        delta_only_link = extractor.extract_workspace(
            workspace_path=root,
            project_id="test-proj",
            branch="main",
            scoped_paths=["escaped_link.py"],
            use_cache=False,
        )
        assert delta_only_link.nodes == []


# ---------------------------------------------------------------------------
# 5. Sensitive File & Ignored Dir Filtering (INV-WF-04)
# ---------------------------------------------------------------------------


class TestSensitiveAndIgnoredFiltering:
    SENSITIVE_FILES: List[str] = [
        ".env",
        ".env.ges",
        "server.key",
        "cert.pem",
        "id_rsa",
        "credentials.json",
        "secrets.yaml",
        "data.sqlite",
    ]

    IGNORED_DIR_NAMES: List[str] = [
        "node_modules",
        "bin",
        "obj",
        ".git",
        "dist",
        ".venv",
        ".ssh",
    ]

    @pytest.mark.parametrize("filename", SENSITIVE_FILES)
    def test_is_sensitive_filename_matches_all_secret_patterns(self, filename: str) -> None:
        assert is_sensitive_filename(filename) is True
        assert is_sensitive_filename(f"nested/dir/{filename}") is True

    def test_is_sensitive_filename_allows_normal_files(self) -> None:
        for normal in ("main.py", "service.ts", "README.md", "Program.cs", "config.yaml"):
            assert is_sensitive_filename(normal) is False
        # Extractor sensitive helper also flags core credential files
        assert extractor_is_sensitive_filename(".env.ges") is True
        assert extractor_is_sensitive_filename("server.key") is True
        assert extractor_is_sensitive_filename("main.py") is False

    def test_sensitive_files_and_ignored_dirs_filtered(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        root = _configure_primary(monkeypatch, tmp_path / "repo")
        safe_code = _write_text(root / "src" / "main.py", "def main(): pass\n")

        # Create all 8 sensitive files
        for fname in self.SENSITIVE_FILES:
            _write_text(root / fname, "SECRET_VALUE=12345\n")

        # Create all 7 ignored directories with decoy code/doc files inside
        for dname in self.IGNORED_DIR_NAMES:
            _write_text(root / dname / "decoy.py", "def decoy(): pass\n")
            _write_text(root / dname / "decoy.md", "# decoy\n")

        # collect_safe_files skips every sensitive file & prunes every ignored dir
        collected = collect_safe_files("primary", "")
        assert collected["skipped_sensitive"] == len(self.SENSITIVE_FILES)
        assert collected["code_files"] == [safe_code.resolve()]
        assert collected["doc_files"] == []

        # preview_directory counts skipped_sensitive and ignored_dirs_skipped
        preview = preview_directory("primary", "")
        assert preview["skipped_sensitive"] == len(self.SENSITIVE_FILES)
        assert preview["ignored_dirs_skipped"] == len(self.IGNORED_DIR_NAMES)
        assert preview["code_files_count"] == 1
        assert preview["doc_files_count"] == 0

        # browse_directory hides all ignored directories
        browse = browse_directory("primary", "", project_id="")
        browsed_names = {e["name"] for e in browse["entries"]}
        assert browsed_names == {"src"}
        for dname in self.IGNORED_DIR_NAMES:
            assert dname not in browsed_names


# ---------------------------------------------------------------------------
# 6. Zero-Shell Git Detection & Dry-Run Preview
# ---------------------------------------------------------------------------


class TestZeroShellGitAndPreview:
    def _forbid_shell_calls(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _boom(*args, **kwargs):  # type: ignore[no-untyped-def]
            raise AssertionError("Zero-shell invariant violated: shell/subprocess was invoked!")

        monkeypatch.setattr(subprocess, "run", _boom)
        monkeypatch.setattr(subprocess, "Popen", _boom)
        monkeypatch.setattr(subprocess, "check_output", _boom)
        monkeypatch.setattr(subprocess, "check_call", _boom)
        monkeypatch.setattr(os, "system", _boom)
        monkeypatch.setattr(os, "popen", _boom)

    def test_zero_shell_git_branch_and_detached_head(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        self._forbid_shell_calls(monkeypatch)
        root = _configure_primary(monkeypatch, tmp_path / "projects")

        # Repo 1: normal branch ref `develop`
        repo_dev = root / "alpha-service"
        _write_text(repo_dev / ".git" / "HEAD", "ref: refs/heads/develop\n")
        _write_text(repo_dev / "app.py", "def run(): pass\n")

        # Repo 2: detached HEAD full SHA
        repo_detached = root / "beta-worker"
        full_sha = "a1b2c3d4e5f67890abcdef1234567890abcdef12"
        _write_text(repo_detached / ".git" / "HEAD", f"{full_sha}\n")
        _write_text(repo_detached / "index.ts", "export const ok = true;\n")

        # Repo 3: non-git directory
        plain_dir = root / "gamma-docs"
        _write_text(plain_dir / "README.md", "# Docs\n")

        # Preview checks zero-shell git detection on each repo
        prev_dev = preview_directory("primary", "alpha-service")
        assert prev_dev["is_git_repo"] is True
        assert prev_dev["git_branch"] == "develop"

        prev_detached = preview_directory("primary", "beta-worker")
        assert prev_detached["is_git_repo"] is True
        assert prev_detached["git_branch"] == full_sha[:8]

        prev_plain = preview_directory("primary", "gamma-docs")
        assert prev_plain["is_git_repo"] is False
        assert prev_plain["git_branch"] is None

    def test_browse_directory_sorted_breadcrumbs_languages_and_git_info(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        self._forbid_shell_calls(monkeypatch)
        root = _configure_primary(monkeypatch, tmp_path / "monorepo")
        _write_text(root / ".git" / "HEAD", "ref: refs/heads/main\n")

        # Create unsorted subdirectories (mixed case) under `services/`
        services = root / "services"
        _write_text(services / "Zeta_API" / "main.py", "def zeta(): pass\n")
        _write_text(services / "Zeta_API" / "sub" / "util.py", "def u(): pass\n")
        _write_text(services / "Zeta_API" / ".git" / "HEAD", "ref: refs/heads/develop\n")

        _write_text(services / "alpha-ui" / "app.ts", "export const a = 1;\n")
        _write_text(services / "MidCore" / "Program.cs", "class Program {}\n")

        # Top-level browse
        top = browse_directory("primary", "", project_id="")
        assert top["root_id"] == "primary"
        assert top["rel_path"] == ""
        assert top["parent_rel_path"] is None
        assert top["breadcrumbs"] == [{"label": "monorepo", "rel_path": ""}]
        assert top["git_info"] == {"is_git_repo": True, "git_branch": "main"}

        # Nested browse under `services`
        nested = browse_directory("primary", "services", project_id="")
        assert nested["rel_path"] == "services"
        assert nested["parent_rel_path"] == ""
        assert nested["breadcrumbs"] == [
            {"label": "monorepo", "rel_path": ""},
            {"label": "services", "rel_path": "services"},
        ]
        assert nested["truncated"] is False

        entries = nested["entries"]
        assert [e["name"] for e in entries] == ["alpha-ui", "MidCore", "Zeta_API"]

        by_name = {e["name"]: e for e in entries}
        assert by_name["alpha-ui"]["languages"] == ["typescript"]
        assert by_name["alpha-ui"]["is_git_repo"] is False
        assert by_name["alpha-ui"]["suggested_source_id"] == "alpha-ui"

        assert by_name["MidCore"]["languages"] == ["csharp"]
        assert by_name["MidCore"]["suggested_source_id"] == "midcore"

        assert by_name["Zeta_API"]["languages"] == ["python"]
        assert by_name["Zeta_API"]["is_git_repo"] is True
        assert by_name["Zeta_API"]["git_branch"] == "develop"
        assert by_name["Zeta_API"]["rel_path"] == "services/Zeta_API"

        # max_entries truncation
        truncated_res = browse_directory("primary", "services", project_id="", max_entries=2)
        assert truncated_res["truncated"] is True
        assert len(truncated_res["entries"]) == 2

    def test_preview_directory_code_vs_docs_oversized_and_max_scan_truncation(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        self._forbid_shell_calls(monkeypatch)
        root = _configure_primary(monkeypatch, tmp_path / "preview_ws")

        # 3 code files (.py, .ts, .cs)
        _write_text(root / "src" / "engine.py", "def engine(): return 1\n")
        _write_text(root / "web" / "client.ts", "export const x: number = 1;\n")
        _write_text(root / "dotnet" / "Service.cs", "public class Service {}\n")

        # 2 doc files (.md, .pdf)
        _write_text(root / "docs" / "architecture.md", "# Architecture\n")
        pdf_path = root / "docs" / "spec.pdf"
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        pdf_path.write_bytes(b"%PDF-1.4\n% minimal stub\n")

        # 1 oversized file (> 5 MiB)
        oversized_path = root / "src" / "huge_generated.py"
        with open(oversized_path, "wb") as fh:
            fh.truncate(MAX_SAFE_FILE_BYTES + 1)

        preview = preview_directory("primary", "")
        assert preview["code_files_count"] == 3
        assert preview["doc_files_count"] == 2
        assert preview["skipped_oversized"] == 1
        assert preview["truncated"] is False
        assert preview["languages"] == {"csharp": 1, "python": 1, "typescript": 1}
        assert "src/huge_generated.py" not in preview["sample_code_files"]
        assert set(preview["sample_code_files"]) == {
            "dotnet/Service.cs",
            "src/engine.py",
            "web/client.ts",
        }
        assert set(preview["sample_doc_files"]) == {
            "docs/architecture.md",
            "docs/spec.pdf",
        }

        # include_docs=False excludes doc files
        preview_no_docs = preview_directory("primary", "", include_docs=False)
        assert preview_no_docs["code_files_count"] == 3
        assert preview_no_docs["doc_files_count"] == 0

        # max_scan_files truncation stops early and sets truncated=True
        preview_truncated = preview_directory("primary", "", max_scan_files=2)
        assert preview_truncated["truncated"] is True
        assert (
            preview_truncated["code_files_count"] + preview_truncated["doc_files_count"]
        ) <= 2
