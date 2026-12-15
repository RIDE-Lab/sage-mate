"""Scoped speedups must retain the SAGE review and atomic storage contracts."""
import json
import threading
from contextvars import ContextVar
from types import SimpleNamespace as NS

import pytest

from sage.runtime.evidence_coverage import prepare_coverage
from sage.runtime.evidence_question import prepare_question_relation
from sage.runtime.source_answer_plan import PlanSource
from sage_faculty_twin.chat_context import partition
from sage_faculty_twin.evidence_ports import TwinEvidencePorts, overlap_wiki_question
from sage_faculty_twin.models import ChatRequest, KnowledgeSearchHit
from sage_faculty_twin.wiki_review import WikiReviewCache


def setup_wiki():
    req = ChatRequest(question="请根据 Wiki 简要介绍主题 A。", student_name="guest",
                      owner_id="guest:a", deep_thinking=False)
    hit = KnowledgeSearchHit(document_id="wiki::a", title="A", excerpt="A",
                             source_content="Alpha", score=1)
    ctx = NS(request=req, conversation_sources=(), web_search_hits=[], knowledge_hits=[hit],
             memory_hits=[], adaptive_plan=NS(evidence_required=True))
    settings = NS(llm_cache_ttl_seconds=60, llm_cache_max_entries=1,
                  chat_max_inflight_requests=4, web_search_public_context="lab",
                  llm_structured_output_backend="chat_prompt")
    client = NS(_chat_card={"id": "a", "max_active_requests": 8}, _wiki_reviews=WikiReviewCache(settings))
    support = NS(_llm_client=client, _settings=settings, _resolve_admin_role=lambda: None,
                 _knowledge_selection_kwargs=lambda req: {})
    return ctx, support


def basis(ctx):
    hit = ctx.knowledge_hits[0]
    return prepare_coverage(ctx.request.question, partition(ctx.request.question),
                            (PlanSource("knowledge:0", hit.title, "", hit.source_content),))


def test_cache_key_includes_authority_model_and_source_snapshot(monkeypatch):
    ctx, support = setup_wiki()
    cache = support._llm_client._wiki_reviews

    def key():
        return cache.key(TwinEvidencePorts(support, ctx), basis(ctx))

    original = key()
    assert original
    cache.put(original, "hit")
    support._llm_client._chat_card["_audit"] = "next-request"
    assert cache.get(key()) == "hit"
    support._llm_client._chat_card["id"] = "b"
    assert cache.get(key()) is None
    support._llm_client._chat_card["id"] = "a"
    ctx.request.owner_id = "guest:b"
    assert cache.get(key()) is None
    ctx.request.owner_id = "guest:a"
    ctx.knowledge_hits[0].source_content = "Beta"
    assert cache.get(key()) is None
    ctx.knowledge_hits[0].source_content = "Alpha"
    ctx.knowledge_hits[0].tags = ["audience:private"]
    assert key() is None
    ctx.knowledge_hits[0].tags = []
    ctx.memory_hits = [object()]
    assert key() is None
    ctx.memory_hits = []
    assert cache.get(key()) == "hit"
    cache.put(b"other", "new")
    assert cache.get(original) is None
    monkeypatch.setattr("sage_faculty_twin.wiki_review.time", NS(monotonic=lambda: float("inf")))
    assert cache.get(b"other") is None


def test_only_complete_review_published_after_gate(monkeypatch):
    ctx, support = setup_wiki()
    calls = []
    request = basis(ctx)

    def assess(self, req):
        calls.append(req.digest)
        return json.dumps({"digest": req.digest, "items": [
            {"requirement_id": r.requirement_id, "witnesses": [
                {"source_id": "knowledge:0", "start_line": 1, "end_line": 1}]}
            for r in req.requirements]})

    monkeypatch.setattr(TwinEvidencePorts, "_assess", assess)
    ports = TwinEvidencePorts(support, ctx)
    first = ports.assess(request)
    assert TwinEvidencePorts(support, ctx).assess(request) == first
    ports.publish_coverage()
    assert TwinEvidencePorts(support, ctx).assess(request) == first
    assert calls == [request.digest, request.digest]


def test_overlap_propagates_context_consumes_only_exact_question(monkeypatch):
    ctx, support = setup_wiki()
    started, release = threading.Event(), threading.Event()
    marker = ContextVar("marker")
    marker.set("one")
    calls = []

    def call(self, system, payload, **opts):
        assert marker.get() == "one"
        calls.append(payload)
        started.set()
        assert release.wait(3)
        return "answer"

    monkeypatch.setattr(TwinEvidencePorts, "_call", call)
    with overlap_wiki_question(support, ctx, NS(needs_retrieval=True)):
        assert started.wait(3)
        release.set()
    ports = TwinEvidencePorts(support, ctx)
    assert ports.interpret_question(prepare_question_relation(ctx.request.question, "lab")) == "answer"
    assert len(calls) == 1
    ports.interpret_question(prepare_question_relation(ctx.request.question, "other"))
    assert len(calls) == 2
    support._llm_client._chat_card["max_active_requests"] = 1
    with overlap_wiki_question(support, ctx, NS(needs_retrieval=True)):
        pass
    assert len(calls) == 2


def test_neural_append_preserves_events_and_sqlite_rollback(tmp_path):
    from sage.neuromem.memory_collection.durable_neural_memory import DurableNeuralMemory
    from sage_faculty_twin.conversation_state import ConversationState, restore_committed

    state = ConversationState(sqlite_path=str(tmp_path / "test.db"))
    try:
        memory = DurableNeuralMemory(state, namespace="conversation", name="test", config={})
        events = [{"tree": [{"node": i} for i in range(50)]}]
        metadata = {"record_payload": {"execution_events": events}}
        memory.insert_once("first", "first", metadata)
        old = memory.read_records()
        operation = memory.prepare_batch_once("second", [{"text": "second", "metadata": metadata}])
        slot = operation.slot
        side = ("test", "journal", "key")

        def commit(values):
            return {slot: operation.transform(values[slot]), side: "saved"}

        def fail(values):
            commit(values)
            raise RuntimeError("stop")

        with state.inserting(slot):
            with pytest.raises(RuntimeError, match="stop"):
                state.update_many((side, slot), fail)
            assert memory.read_records() == old and state.peek(side) is None
            once = state.update_many((side, slot), commit)
            assert state.update_many((side, slot), commit) == once
        saved = state.peek(slot)
        assert operation.result(saved) and saved == once[slot]
        assert restore_committed(saved["state"]).export_state() == saved["state"]
        rows = state.canonical_records(memory)
        assert len(rows) == 2 and all(rows[k] == v for k, v in old.items())
        rows.clear()
        assert len(memory.read_records()) == 2 and state.peek(side) == "saved"
    finally:
        state.close()
