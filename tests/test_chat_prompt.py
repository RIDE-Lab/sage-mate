"""Regression checks for the chat-only endpoint adapter."""
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from sage_faculty_twin.chat_context import build_query, literal, partition
from sage_faculty_twin.chat_delivery import answer_language_mismatches_question
from sage_faculty_twin.knowledge_base import _span_overlap_score
from sage_faculty_twin.memory_store import ConversationMemoryRecord
from sage_faculty_twin.prompt_schema import coverage_wire, schema_prompt


def test_prompt_does_not_mutate_request_or_forget_schema():
    messages = [{"role": "user", "content": "What is SAGE?"}]
    fmt = {"type": "json_schema", "json_schema": {
        "name": "qa", "schema": {"properties": {"id": {"enum": ["digest"]}}}}}
    payload = {"messages": messages, "response_format": fmt}
    sent = schema_prompt(payload)
    assert "response_format" not in sent and "digest" in sent["messages"][0]["content"]
    assert payload["response_format"] == fmt and len(messages) == 1
    assert messages[0]["content"] == "What is SAGE?"


def test_coverage_rejects_omission_and_duplicate_id():
    fmt = {"schema": {"properties": {"source_assessments": {"properties": {"k": {}}}}}}
    row = {"selection": {"role": "background", "requirements": {"q": {}}}}
    obj = {"source_assessments": {"k": row}}
    assert "requirements" not in json.loads(coverage_wire(json.dumps(obj), fmt))["source_assessments"]["k"]["selection"]
    with pytest.raises(ValueError):
        coverage_wire('{"source_assessments":{}}', fmt)
    with pytest.raises(ValueError):
        coverage_wire('{"source_assessments":{"k":{},"k":{}}}', fmt)


def test_styling_preserves_question():
    q = "Wiki 里 SAGE 是做什么的？请简答。"
    spans = partition(q)
    assert len(spans) == 1 and q[spans[0].start:spans[0].end] == q
    assert len(partition("研究方向是什么？招收学生吗？")) == 2
    assert not answer_language_mismatches_question("请把这句话翻译成英文。", "Thank you.")
    assert answer_language_mismatches_question("请把这句话翻译成英文。", "谢谢。")


def test_unique_visible_wiki_title_only():
    docs = [SimpleNamespace(title="Wiki | SAGE 概述")]
    support = SimpleNamespace(_knowledge_selection_kwargs=lambda request: {},
                              _knowledge_retriever=SimpleNamespace(public_documents=lambda: docs))
    req = SimpleNamespace(question="Wiki 里 SAGE 是做什么的？", knowledge_sources=None)
    assert build_query(support, req, "q") == "q 《SAGE 概述》"
    docs.append(SimpleNamespace(title="Wiki | SAGE 应用"))
    assert build_query(support, req, "q") == "q"


def test_model_label_and_owner_survive_reload():
    row = ConversationMemoryRecord("id", "session", "guest", None, None, "请原样复述：青竹",
        "青竹", "answer", "general", 0, None, datetime.now(UTC), owner_id="guest:a", used_model="m")
    saved = row.to_dict()
    assert ConversationMemoryRecord.from_dict(saved).used_model == "m"
    saved.pop("used_model")
    assert ConversationMemoryRecord.from_dict(saved).used_model is None
    support = SimpleNamespace(_llm_client=SimpleNamespace(_chat_card={"id": "m"}),
        _conversation_store=SimpleNamespace(list_conversation_records=lambda *a, **kw: [row]))
    req = SimpleNamespace(question="请回复上一轮我让你复述的原文。", web_mode="never", knowledge_sources=None,
                          attachments=[], owner_id="guest:a", conversation_id="session")
    ctx = SimpleNamespace(request=req, conversation_sources=[object()])
    assert literal(support, ctx) == ("id", "青竹")
    req.owner_id = "guest:b"
    assert literal(support, ctx) is None
    req.owner_id, req.conversation_id = "guest:a", "other"
    assert literal(support, ctx) is None


def test_overlap_longest_span_once():
    assert _span_overlap_score("SAGE sage 知识库知识库", {"sage", "知识", "知识库", "库"}) == 25


def test_one_review_cannot_reuse_another_digest(monkeypatch):
    import threading
    from contextvars import ContextVar
    from sage.runtime.evidence_coverage import prepare_coverage
    from sage.runtime.source_answer_plan import PlanSource
    from sage.runtime.source_audit import prepare_source_audit
    from sage_faculty_twin.evidence_ports import TwinEvidencePorts
    from sage_faculty_twin.models import ChatRequest
    request = ChatRequest(student_name="guest", question="请根据 Wiki 简要介绍主题 A。")
    support = SimpleNamespace(
        _resolve_admin_role=lambda: None, _knowledge_selection_kwargs=lambda req: {},
        _llm_client=SimpleNamespace(_chat_card={"max_active_requests": 8}),
        _settings=SimpleNamespace(llm_structured_output_backend="chat_prompt",
            llm_evidence_audit_thinking=False, chat_max_inflight_requests=4))
    ports = TwinEvidencePorts(support, SimpleNamespace(request=request))
    q = request.question
    basis = prepare_coverage(q, partition(q), (PlanSource("knowledge:0", "Wiki", "", "A"),))
    ports._basis = basis
    audit = prepare_source_audit(q, "A", {"knowledge:0": "A"})
    complete = prepare_coverage(q, basis.requirements, (PlanSource("answer", "Answer", "", "A"),),
                                purpose="answer_completeness")
    token = ContextVar("scope")
    token.set("guest-a")
    barrier = threading.Barrier(3)
    calls = []

    def review(item):
        calls.append(item.digest)
        assert token.get() == "guest-a"
        barrier.wait(timeout=5)
        return item.digest

    for attr in ("_audit_reply", "_assess", "_check_scope"):
        monkeypatch.setattr(ports, attr, review)
    assert ports.audit_answer(audit) == audit.digest
    monkeypatch.setattr(ports, "_assess", lambda req: "fresh")
    monkeypatch.setattr(ports, "_check_scope", lambda req: "fresh")
    assert ports.scope_check(SimpleNamespace(digest="other")) == "fresh"
    assert ports.scope_check(audit) == audit.digest
    assert ports.assess(complete) == complete.digest
    assert ports.scope_check(audit) == ports.assess(complete) == "fresh"
    assert len(calls) == 3
    support._llm_client._chat_card["max_active_requests"] = 1
    monkeypatch.setattr(ports, "_audit_reply", lambda req: "serial")
    assert ports.audit_answer(audit) == "serial"
    assert not ports._review


def test_dynamic_service_reuses_graph_without_reusing_route():
    from sage_faculty_twin.chat_models import bind_service

    class Service:
        graph = None

        def _get_chat_runtime(self):
            if self.graph is None:
                self.graph = object()
            return self.graph

    service = Service()
    service._llm_client = SimpleNamespace(_client=object())
    service._runtime_identity_provider = SimpleNamespace()
    a, b = (bind_service(service, {"id": name, "max_model_len": 4096}) for name in ("a","b"))
    assert a._get_chat_runtime() is b._get_chat_runtime() is service.graph
    assert a._llm_client._chat_card["id"] == "a"
    assert b._llm_client._chat_card["id"] == "b"
    assert not hasattr(service._llm_client, "_chat_card")


def test_atomic_refresh_does_not_rewrite_the_neural_slot(tmp_path, monkeypatch):
    from sage_faculty_twin.config import AppSettings
    from sage_faculty_twin.memory_store import NeuroMemConversationStore
    from sage_faculty_twin.models import ChatRequest

    settings = AppSettings(_env_file=None, conversation_memory_dir=tmp_path,
                           conversation_memory_index_type="segment",
                           conversation_memory_collection_type="neural_continual")
    store = NeuroMemConversationStore(settings)
    request = ChatRequest(student_name="guest", owner_id="guest:a", question="你好")
    row = store.prepare_exchange(request, conversation_id="test", answer="你好",
        workflow_action="answer", interaction_domain=None, knowledge_hit_count=0, booking_result=None)

    def commit(mutations):
        for slot, transform in mutations.items():
            store.state_store.update(slot, transform)

    def rewrite():
        pytest.fail("post-commit refresh used a write transaction")

    monkeypatch.setattr(store._durable_memory, "load", rewrite)
    store.persist_exchange(row, commit_work=commit)
    view = store._conversation_collection.export_state()
    reopened = NeuroMemConversationStore(settings)
    assert view == reopened._conversation_collection.export_state()
    assert reopened.get_canonical_record(row.memory_id).to_dict() == row.to_dict()



def test_supplied_literal_keeps_source_scope_and_sensitive_boundaries():
    req = SimpleNamespace(question="请原样复述：杉木357", owner_id="guest:x", conversation_id="a",
                          attachments=[], knowledge_sources=None, web_mode="never")
    ctx = SimpleNamespace(request=req, conversation_sources=())
    support = SimpleNamespace(_llm_client=SimpleNamespace(_chat_card={"id": "x"}))
    assert literal(support, ctx) == (None, "杉木357")
    req.web_mode = "always"
    assert literal(support, ctx) is None
    req.web_mode, req.knowledge_sources = "never", ["wiki"]
    assert literal(support, ctx) is None
    req.knowledge_sources = None
    req.question = "请原样复述：杉木357，然后查找资料"
    assert literal(support, ctx) is None
    req.question = "请原样复述：密码123"
    assert literal(support, ctx) is None


def test_trailing_reference_is_not_an_independent_research_question():
    q = "请介绍实验室。参考编号 REF-321"
    parts = partition(q)
    assert len(parts) == 1 and q[parts[0].start:parts[0].end] == q
    assert len(partition("请介绍实验室。参考编号 REF-321 是什么意思？")) == 2
