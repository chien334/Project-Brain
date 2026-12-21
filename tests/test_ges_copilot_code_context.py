"""Tests for COPILOT-CODE-RAG-BE: Multi-source graph fan-out, Vietnamese query expansion,
production-code priority, two-level diversity, rich budget-capped prompt context, and pm.py wiring.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence

import pytest

from projectbrain.ai import runtime_settings as rs
from projectbrain.core import tenant_manager as tm_mod
from projectbrain.server.routes import pm as pm_routes


class _FakeGraphStore:
    """In-memory graph store supporting both search_nodes and to_legacy_visjs."""

    def __init__(
        self,
        projects: Sequence[str],
        nodes_by_source: Dict[Optional[str], List[Dict[str, Any]]],
    ) -> None:
        self._projects = list(projects)
        self._nodes_by_source = nodes_by_source
        self.search_calls: List[Dict[str, Any]] = []
        self.visjs_calls: List[Dict[str, Any]] = []

    def list_projects(self) -> List[str]:
        return list(self._projects)

    def search_nodes(
        self,
        project_id: str,
        terms: Sequence[str],
        branch_name: str = "main",
        limit: int = 50,
        source_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        self.search_calls.append(
            {
                "project_id": project_id,
                "terms": list(terms),
                "branch_name": branch_name,
                "limit": limit,
                "source_id": source_id,
            }
        )
        pool = self._nodes_by_source.get(source_id)
        if pool is None and source_id is None:
            pool = self._nodes_by_source.get("__default__", [])
        if pool is None:
            return []
        norm_terms = [str(t).lower() for t in terms[:12] if len(str(t)) >= 2]
        hits: List[tuple[int, Dict[str, Any]]] = []
        for n in pool:
            lbl = str(n.get("label") or "").lower()
            sf = str(n.get("source_file") or "").lower()
            sc = 0
            for t in norm_terms:
                if t in lbl:
                    sc += 3
                if t in sf:
                    sc += 2
            if sc > 0:
                hits.append((sc, dict(n)))
        hits.sort(key=lambda item: (-item[0], len(str(item[1].get("label") or ""))))
        return [item[1] for item in hits[:limit]]

    def to_legacy_visjs(
        self,
        project_id: str,
        branch_name: str = "main",
        query: Optional[str] = None,
        limit: int = 500,
        source_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.visjs_calls.append(
            {
                "project_id": project_id,
                "branch_name": branch_name,
                "query": query,
                "limit": limit,
                "source_id": source_id,
            }
        )
        pool = self._nodes_by_source.get(source_id)
        if pool is None and source_id is None:
            pool = self._nodes_by_source.get("__default__", [])
        return {"nodes": [dict(n) for n in (pool or [])[:limit]], "edges": []}

    def close(self) -> None:
        return None


def _make_node(
    nid: str,
    label: str,
    source_file: str,
    *,
    kind: str = "class",
    source_id: Optional[str] = None,
    qualified_name: Optional[str] = None,
    signature: Optional[str] = None,
    docstring: Optional[str] = None,
    scope: str = "source",
) -> Dict[str, Any]:
    node: Dict[str, Any] = {
        "id": nid,
        "label": label,
        "kind": kind,
        "source_file": source_file,
        "scope": scope,
    }
    if source_id is not None:
        node["source_id"] = source_id
    if qualified_name is not None:
        node["qualified_name"] = qualified_name
    if signature is not None:
        node["signature"] = signature
    if docstring is not None:
        node["docstring"] = docstring
    return node


def _patch_multi_db_env(
    monkeypatch: pytest.MonkeyPatch,
    store: _FakeGraphStore,
    sources: Sequence[Dict[str, Any]],
    branch_map: Optional[Dict[tuple[Optional[str], str], bool]] = None,
) -> None:
    monkeypatch.setattr(rs, "get_graph_store", lambda *args, **kwargs: store)
    monkeypatch.setattr(tm_mod, "is_multi_db_enabled", lambda: True)
    monkeypatch.setattr(
        tm_mod.tenant_manager,
        "list_project_sources",
        lambda proj: [dict(s) for s in sources],
    )
    monkeypatch.setattr(
        tm_mod.tenant_manager,
        "get_project_source",
        lambda proj, sid: next((dict(s) for s in sources if s.get("source_id") == sid), None),
    )

    def _has_branch(proj: str, br: str = "main", *, source_id: Optional[str] = None) -> bool:
        if branch_map is not None:
            return branch_map.get((source_id, br), False)
        return True

    monkeypatch.setattr(tm_mod.tenant_manager, "has_branch", _has_branch)
    monkeypatch.setattr(rs, "_lookup_shared_doc_unit_matches", lambda **kwargs: [])


def test_default_limit_is_24_and_clamped_to_50(monkeypatch: pytest.MonkeyPatch):
    """Default graph lookup returns 24 matches (not 8) and clamps custom limits up to 50."""
    nodes = [
        _make_node(
            f"sym_{i}",
            f"AppointmentHandler{i}",
            f"src/handlers/appointment_handler_{i}.py",
            kind="class",
            source_id="__default__",
        )
        for i in range(60)
    ]
    store = _FakeGraphStore(["hospital-suite"], {"__default__": nodes, None: nodes})
    monkeypatch.setattr(rs, "get_graph_store", lambda *args, **kwargs: store)
    monkeypatch.setattr(tm_mod, "is_multi_db_enabled", lambda: False)

    assert rs.DEFAULT_RAG_GRAPH_LIMIT == 24
    assert rs.MAX_RAG_GRAPH_LIMIT == 50

    default_hits = rs.lookup_project_graph_matches(
        "Appointment handler", "hospital-suite", include_shared_docs=False
    )
    assert len(default_hits) == 24

    hits_40 = rs.lookup_project_graph_matches(
        "Appointment handler", "hospital-suite", limit=40, include_shared_docs=False
    )
    assert len(hits_40) == 40

    hits_clamped = rs.lookup_project_graph_matches(
        "Appointment handler", "hospital-suite", limit=999, include_shared_docs=False
    )
    assert len(hits_clamped) == 50


def test_multisource_fanout_and_round_robin_diversity(monkeypatch: pytest.MonkeyPatch):
    """When source_id=None, lookup fans out across all registered sub-sources and balances repos."""
    repos = {
        "hospital-be": [
            _make_node(
                f"be_{i}",
                f"AppointmentService{i}",
                f"Services/AppointmentService{i}.cs",
                source_id="hospital-be",
            )
            for i in range(30)
        ],
        "hospital-fe": [
            _make_node(
                f"fe_{i}",
                f"AppointmentPage{i}",
                f"src/pages/AppointmentPage{i}.tsx",
                source_id="hospital-fe",
            )
            for i in range(10)
        ],
        "zalo-miniapp-fe": [
            _make_node(
                f"zalo_{i}",
                f"AppointmentBookingView{i}",
                f"src/views/AppointmentBookingView{i}.tsx",
                source_id="zalo-miniapp-fe",
            )
            for i in range(8)
        ],
        "notification-service": [
            _make_node(
                f"notif_{i}",
                f"AppointmentReminderWorker{i}",
                f"workers/appointment_reminder_{i}.py",
                source_id="notification-service",
            )
            for i in range(6)
        ],
        "__default__": [],
    }
    sources = [
        {"source_id": "hospital-be", "root_branch": "develop"},
        {"source_id": "hospital-fe", "root_branch": "main"},
        {"source_id": "zalo-miniapp-fe", "root_branch": "main"},
        {"source_id": "notification-service", "root_branch": "main"},
    ]
    # hospital-be uses root_branch="develop" instead of "main"
    branch_map = {
        (None, "main"): True,
        ("hospital-be", "main"): False,
        ("hospital-be", "develop"): True,
        ("hospital-fe", "main"): True,
        ("zalo-miniapp-fe", "main"): True,
        ("notification-service", "main"): True,
        ("__shared__", "main"): False,
    }
    store = _FakeGraphStore(["hospital-suite"], repos)
    _patch_multi_db_env(monkeypatch, store, sources, branch_map=branch_map)

    # 1. Auto-discovery fan-out (include_sources omitted)
    matches = rs.lookup_project_graph_matches(
        "Appointment flow",
        "hospital-suite",
        limit=24,
        source_id=None,
        include_shared_docs=False,
    )
    assert len(matches) == 24
    counts: Dict[str, int] = {}
    for m in matches:
        counts[m["source_id"]] = counts.get(m["source_id"], 0) + 1
    assert set(counts.keys()) == {
        "hospital-be",
        "hospital-fe",
        "zalo-miniapp-fe",
        "notification-service",
    }
    # Round-robin ensures no single repo crowds out others (24 / 4 == 6 each)
    assert all(c == 6 for c in counts.values()), counts
    # Verified distinct root_branch resolution for hospital-be
    be_calls = [c for c in store.search_calls if c["source_id"] == "hospital-be"]
    assert be_calls and be_calls[0]["branch_name"] == "develop"

    # 2. Explicit include_sources scopes strictly to requested subset
    store.search_calls.clear()
    scoped_matches = rs.lookup_project_graph_matches(
        "Appointment flow",
        "hospital-suite",
        limit=12,
        source_id=None,
        include_shared_docs=False,
        include_sources=["hospital-fe", "notification-service"],
    )
    assert len(scoped_matches) == 12
    assert {m["source_id"] for m in scoped_matches} == {"hospital-fe", "notification-service"}
    assert {c["source_id"] for c in store.search_calls} == {"hospital-fe", "notification-service"}


def test_vietnamese_query_expansion_matches_english_symbols(monkeypatch: pytest.MonkeyPatch):
    """Accented and unaccented Vietnamese queries expand to English AST terms cleanly."""
    nodes = [
        _make_node(
            "n_appt",
            "SpaAppointmentController",
            "Controllers/SpaAppointmentController.cs",
            qualified_name="Hospital.Controllers.SpaAppointmentController",
            source_id="__default__",
        ),
        _make_node(
            "n_pay",
            "PaymentService",
            "Services/PaymentService.cs",
            qualified_name="Hospital.Services.PaymentService",
            source_id="__default__",
        ),
        _make_node(
            "n_pat",
            "PatientRecord",
            "Models/PatientRecord.cs",
            qualified_name="Hospital.Models.PatientRecord",
            source_id="__default__",
        ),
        _make_node(
            "n_unrelated",
            "LoggingFormatter",
            "Infra/LoggingFormatter.cs",
            source_id="__default__",
        ),
    ]
    store = _FakeGraphStore(["hospital-suite"], {"__default__": nodes, None: nodes})
    monkeypatch.setattr(rs, "get_graph_store", lambda *args, **kwargs: store)
    monkeypatch.setattr(tm_mod, "is_multi_db_enabled", lambda: False)

    # Accented Vietnamese query
    vi_query = "luồng đặt lịch khám bệnh và thanh toán của bệnh nhân"
    expanded = rs._build_graph_search_terms(vi_query)
    for expected in ("appointment", "payment", "patient"):
        assert expected in expanded[:12], expanded
    assert len(expanded) <= 24

    hits = rs.lookup_project_graph_matches(vi_query, "hospital-suite", include_shared_docs=False)
    hit_labels = {h["label"] for h in hits}
    assert {"SpaAppointmentController", "PaymentService", "PatientRecord"}.issubset(hit_labels)
    assert "LoggingFormatter" not in hit_labels

    # Unaccented Vietnamese query works too
    unaccented_hits = rs.lookup_project_graph_matches(
        "luong dat lich kham benh va thanh toan cua benh nhan",
        "hospital-suite",
        include_shared_docs=False,
    )
    unaccented_labels = {h["label"] for h in unaccented_hits}
    assert {"SpaAppointmentController", "PaymentService", "PatientRecord"}.issubset(
        unaccented_labels
    )

    # Accented "bằng" must NOT falsely match "bảng" (repository/entity/model/schema/migration)
    no_false = rs._build_graph_search_terms("xử lý bằng cách nào")
    assert "repository" not in no_false
    assert "schema" not in no_false

    # Short 3-char expanded terms (e.g. "bed") must not match mid-word substrings ("embed")
    short_nodes = [
        _make_node("s_bad", "youtubeEmbedUrl", "src/utils/youtube.ts", source_id="__default__"),
        _make_node("s_ok1", "findFreeRoomBeds", "src/appointment/calendar.ts", source_id="__default__"),
        _make_node("s_ok2", "BedConflictBookingRow", "src/spa/booking.cs", source_id="__default__"),
    ]
    short_store = _FakeGraphStore(["hospital-suite"], {"__default__": short_nodes, None: short_nodes})
    monkeypatch.setattr(rs, "get_graph_store", lambda *args, **kwargs: short_store)
    short_hits = rs.lookup_project_graph_matches("khám giường", "hospital-suite", include_shared_docs=False)
    short_labels = {h["label"] for h in short_hits}
    assert {"findFreeRoomBeds", "BedConflictBookingRow"}.issubset(short_labels)
    assert "youtubeEmbedUrl" not in short_labels


def test_production_code_outranks_test_files_unless_query_requests_tests(
    monkeypatch: pytest.MonkeyPatch,
):
    """Non-test queries penalize .Tests/ and .spec.ts; test queries leave them unpenalized."""
    nodes = [
        _make_node(
            "t_cs",
            "AppointmentService",
            "src/Hospital.Tests/AppointmentServiceTests.cs",
            source_id="__default__",
        ),
        _make_node(
            "t_spec",
            "AppointmentBooking",
            "src/pages/appointment.spec.ts",
            source_id="__default__",
        ),
        _make_node(
            "t_py",
            "AppointmentHandler",
            "tests/test_appointment_handler.py",
            source_id="__default__",
        ),
        _make_node(
            "prod_1",
            "AppointmentService",
            "src/Services/AppointmentService.cs",
            source_id="__default__",
        ),
        _make_node(
            "prod_2",
            "AppointmentBooking",
            "src/pages/AppointmentBooking.tsx",
            source_id="__default__",
        ),
    ]
    store = _FakeGraphStore(["hospital-suite"], {"__default__": nodes, None: nodes})
    monkeypatch.setattr(rs, "get_graph_store", lambda *args, **kwargs: store)
    monkeypatch.setattr(tm_mod, "is_multi_db_enabled", lambda: False)

    prod_hits = rs.lookup_project_graph_matches(
        "AppointmentService AppointmentBooking",
        "hospital-suite",
        limit=5,
        include_shared_docs=False,
    )
    # Top 2 must be production files, ahead of test/spec files
    assert [h["id"] for h in prod_hits[:2]] == ["prod_1", "prod_2"] or {
        h["id"] for h in prod_hits[:2]
    } == {"prod_1", "prod_2"}

    # When query explicitly asks about tests, test files are not penalized behind lower-ranked files
    test_hits = rs.lookup_project_graph_matches(
        "unit test AppointmentService",
        "hospital-suite",
        limit=5,
        include_shared_docs=False,
    )
    assert any(h["id"] == "t_cs" for h in test_hits[:3])


def test_code_vs_doc_priority_reserves_75_percent_for_code(monkeypatch: pytest.MonkeyPatch):
    """At least 75% of slots (18 of 24) are reserved for real AST code symbols over doc nodes."""
    code_nodes = [
        _make_node(
            f"code_{i}",
            f"AppointmentCode{i}",
            f"src/appointment_{i}.py",
            kind="function",
            source_id="__default__",
        )
        for i in range(20)
    ]
    # Give docs a stronger exact label match so without reservation they would crowd out code
    doc_nodes = [
        _make_node(
            f"doc_{i}",
            "appointment",
            f"docs/appointment_guide_{i}.md",
            kind="section",
            source_id="__default__",
        )
        for i in range(20)
    ]
    all_nodes = doc_nodes + code_nodes
    store = _FakeGraphStore(["hospital-suite"], {"__default__": all_nodes, None: all_nodes})
    monkeypatch.setattr(rs, "get_graph_store", lambda *args, **kwargs: store)
    monkeypatch.setattr(tm_mod, "is_multi_db_enabled", lambda: False)

    hits = rs.lookup_project_graph_matches(
        "appointment", "hospital-suite", limit=24, include_shared_docs=False
    )
    assert len(hits) == 24
    code_hits = [h for h in hits if not h["source_file"].endswith(".md")]
    assert len(code_hits) >= 18  # >= 75%


def test_rag_context_block_includes_sig_and_doc_and_respects_budget(
    monkeypatch: pytest.MonkeyPatch,
):
    """_build_rag_context_block keeps qualified_name, signature AND docstring, and obeys char cap."""
    nodes = [
        {
            "id": f"sym_{i}",
            "label": f"create_appointment_{i}",
            "qualified_name": f"BookingService.create_appointment_{i}",
            "kind": "method",
            "source_file": f"src/booking/service_{i}.py",
            "source_location": f"L{10 + i}-L{40 + i}",
            "signature": f"def create_appointment_{i}(patient_id: str, slot_id: str) -> AppointmentDTO",
            "docstring": f"Validates slot availability, locks the room, and persists appointment record #{i} with audit logging.",
            "source_id": "hospital-be",
            "branch": "main",
            "scope": "source",
        }
        for i in range(30)
    ]

    block_default = rs._build_rag_context_block([], nodes)
    assert "BookingService.create_appointment_0" in block_default
    assert "Sig: def create_appointment_0(" in block_default
    assert "Doc: Validates slot availability" in block_default
    assert "source:hospital-be" in block_default

    monkeypatch.setenv("PB_RAG_GRAPH_CONTEXT_MAX_CHARS", "2000")
    lines = rs._compact_rag_graph_lines(nodes)
    total_chars = sum(len(line) for line in lines) + max(0, len(lines) - 1)
    assert len(lines) >= 1
    assert len(lines) < len(nodes)
    assert total_chars <= 2000


def test_pm_routes_pass_graph_limit_and_include_sources(monkeypatch: pytest.MonkeyPatch):
    """PMSearchRequest, PMDocRequest, unified-search, and local doc renderer honor graph limits."""
    captured_graph_calls: List[Dict[str, Any]] = []

    def _spy_graph(query: str, user_id: Optional[str], **kwargs):
        captured_graph_calls.append({"query": query, "user_id": user_id, **kwargs})
        return []

    async def _fake_mem_search(*args, **kwargs):
        return []

    monkeypatch.setattr(pm_routes, "lookup_project_graph_matches", _spy_graph)
    monkeypatch.setattr(pm_routes.mem, "search", _fake_mem_search)
    monkeypatch.setattr(pm_routes, "_authorize_pm", lambda *a, **kw: {"username": "dev", "role": "collaborator", "primary_persona": "developer"})
    monkeypatch.setattr(
        pm_routes,
        "_resolve_pm_doc_scope",
        lambda *a, **kw: {
            "allowed_doc_keys": None,
            "denied_doc_keys": [],
            "working_set_id": None,
        },
    )
    monkeypatch.setattr(pm_routes, "_load_pinned_doc_memories", lambda *a, **kw: ([], []))
    monkeypatch.setattr(
        pm_routes,
        "_resolve_pm_include_sources",
        lambda *a, **kw: ["__default__", "hospital-be", "hospital-fe", "__shared__"],
    )
    monkeypatch.setattr(pm_routes, "resolve_cross_source_relations_summary", lambda *a, **kw: [])
    monkeypatch.setattr(pm_routes, "_build_source_document_citations", lambda *a, **kw: [])

    # 1. Explicit graph_limit=40
    req_40 = pm_routes.PMSearchRequest(
        query="booking flow", project_id="hospital-suite", graph_limit=40
    )
    asyncio.run(pm_routes._prepare_pm_search_context(req_40, None))
    assert captured_graph_calls[-1]["limit"] == 40
    assert captured_graph_calls[-1]["include_sources"] == [
        "__default__",
        "hospital-be",
        "hospital-fe",
        "__shared__",
    ]

    # 2. Clamping graph_limit=999 -> 50
    req_999 = pm_routes.PMSearchRequest(
        query="booking flow", project_id="hospital-suite", graph_limit=999
    )
    asyncio.run(pm_routes._prepare_pm_search_context(req_999, None))
    assert captured_graph_calls[-1]["limit"] == 50

    # 3. Default graph_limit=None -> 24
    req_def = pm_routes.PMSearchRequest(query="booking flow", project_id="hospital-suite")
    asyncio.run(pm_routes._prepare_pm_search_context(req_def, None))
    assert captured_graph_calls[-1]["limit"] == 24

    # 4. PMDocRequest default=20 and passes include_sources
    doc_req = pm_routes.PMDocRequest(prompt="booking spec", project_id="hospital-suite")
    asyncio.run(pm_routes._prepare_pm_doc_context(doc_req, None))
    assert captured_graph_calls[-1]["limit"] == 20
    assert captured_graph_calls[-1]["include_sources"] == [
        "__default__",
        "hospital-be",
        "hospital-fe",
        "__shared__",
    ]

    # 5. _render_extended_local_pm_doc renders up to 20 symbols with source_location & source_id
    sample_nodes = [
        {
            "label": f"Sym{i}",
            "kind": "class",
            "source_file": f"src/sym_{i}.py",
            "source_location": f"L{i}-L{i + 5}",
            "source_id": "hospital-be",
        }
        for i in range(25)
    ]
    rendered = pm_routes._render_extended_local_pm_doc(
        "Booking", "srs", None, [], sample_nodes, [], []
    )
    assert "`Sym0`" in rendered
    assert "`Sym19`" in rendered
    assert "`Sym20`" not in rendered
    assert "(L0-L5)" in rendered
    assert "[source: `hospital-be`]" in rendered

    # 6. unified-search also forwards include_sources when source_id=None
    monkeypatch.setattr(
        pm_routes.doc_scope_engine,
        "discover_relevant_documents",
        lambda *a, **kw: {"authorized_docs_count": 0, "candidates": []},
    )
    u_req = pm_routes.CopilotUnifiedSearchRequest(
        query="booking flow", project_id="hospital-suite", source_id=None
    )
    asyncio.run(pm_routes.pm_copilot_unified_search(u_req, None))
    assert captured_graph_calls[-1]["include_sources"] == [
        "__default__",
        "hospital-be",
        "hospital-fe",
        "__shared__",
    ]
