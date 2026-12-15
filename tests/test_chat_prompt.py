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

