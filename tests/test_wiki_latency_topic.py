"""A standalone request must not run coverage over an unrelated earlier turn."""
from types import SimpleNamespace

import pytest

from sage_faculty_twin.models import ChatRequest, InteractionIntent
from sage_faculty_twin.service import ChatWorkflowContext, FacultyTwinWorkflowSupport as Support


def planned(question="请用一句话解释归并排序。", **options):
    req = ChatRequest(student_name="guest", question=question, **options)
    ctx = ChatWorkflowContext(req, "session", "teacher", "selected")
    ctx.interaction_intent = InteractionIntent(self_contained=True, task_mode="facts")
    ctx.adaptive_plan = SimpleNamespace(
        route="self_contained", evidence_required=False, retrieve_memory=False,
        retrieve_knowledge=False, search_web=False,
    )
    ctx.recent_session_context = "User: Wiki 里介绍了哪些研究方向？"
    ctx.conversation_sources = (object(),)
    return ctx


def test_standalone_after_wiki():
    ctx = planned()
    previous = ctx.conversation_sources
    assert Support._requires_source_audit(ctx)
    Support._scope_dialogue_evidence(ctx)
    assert not ctx.conversation_sources and not ctx.recent_session_context
    assert len(previous) == 1
    assert not Support._requires_source_audit(ctx)
    ctx.knowledge_hits = [SimpleNamespace(source_content="bound")]
    assert Support._requires_source_audit(ctx)


@pytest.mark.parametrize("question", [
    "上次说了什么？", "详细说说", "帮我总结前文", "它是干什么的？", "请引用资料解释排序。",
    "请根据Wiki解释排序。", "请说说我的项目", "What was the previous answer?",
])
def test_dialogue_and_source_questions_keep_audit(question):
    ctx = planned(question)
    Support._scope_dialogue_evidence(ctx)
    assert Support._requires_source_audit(ctx)
    assert ctx.recent_session_context


@pytest.mark.parametrize("opts", [
    {"knowledge_sources": []}, {"knowledge_sources": ["private"]},
    {"course_context": "算法"}, {"web_mode": "always"}, {"slack_channel_context": "context"},
])
def test_explicit_context_preserved(opts):
    ctx = planned(**opts)
    Support._scope_dialogue_evidence(ctx)
    assert Support._requires_source_audit(ctx)


@pytest.mark.parametrize("field", [
    "evidence_required", "retrieve_memory", "retrieve_knowledge", "search_web",
])
def test_planned_work_preserved(field):
    ctx = planned()
    setattr(ctx.adaptive_plan, field, True)
    Support._scope_dialogue_evidence(ctx)
    assert Support._requires_source_audit(ctx)
