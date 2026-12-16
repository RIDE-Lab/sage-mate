"""Read-after-commit, rollback and local route selection regressions."""
from types import SimpleNamespace

import pytest

from sage_faculty_twin.conversation_state import ConversationState
from sage_faculty_twin.models import ChatRequest
from sage_faculty_twin.service import ChatWorkflowContext, FacultyTwinWorkflowSupport


def test_old_traces_in_return_and_storage(tmp_path):
    path = str(tmp_path / "commits.db")
    state = ConversationState(sqlite_path=path)
    slot = ("neuromem-neural-v1", "test", "one")
    other = ("journal", "test", "two")
    events = [{"event": "done", "nested": ["a", "b"]}]
    row = {"metadata": {"record_payload": {"execution_events": events}}}
    snapshot = {"version": 1, "state": {"format": "neuromem-neural-state-v1", "records": {"old": row}}}

    def update(values):
        assert "execution_events" not in values[slot]["state"]["records"]["old"]["metadata"]["record_payload"]
        values[slot]["state"]["records"]["new"] = row
        values[other] = {"written": True}
        return values

    try:
        state.update_many((slot,), lambda _: {slot: snapshot})
        with state.inserting(slot):
            result = state.update_many((slot, other), update)
        saved = state.peek(slot)
        assert saved == result[slot]
        assert saved["state"]["records"] == {"old": row, "new": row}
        result[slot]["state"]["records"]["old"]["metadata"]["record_payload"]["execution_events"][0]["nested"].clear()
        assert state.peek(slot) == saved
        with state.inserting(slot), pytest.raises(ValueError, match="historical_turn_overwrite"):
            state.update_many((slot, other), update)
        assert state.peek(slot) == saved
        assert state.peek(other) == {"written": True}
    finally:
        state.close()
    reopened = ConversationState(sqlite_path=path)
    try:
        assert reopened.peek(slot) == saved
    finally:
        reopened.close()


def test_selected_model_question_skips_classifier():
    support = object.__new__(FacultyTwinWorkflowSupport)
    support._llm_client = SimpleNamespace(model_name="selected-1", _chat_card={"id": "selected-1"})
    support._settings = SimpleNamespace(owner_name="Owner", llm_structured_output_backend="native")
    support._append_trace = lambda *a, **kw: None
    req = ChatRequest(student_name="guest", question="你现在使用的模型是什么？")
    ctx = ChatWorkflowContext(req, "session", "Owner", "selected-1")
    assert support.understand_interaction(ctx) is ctx
    assert ctx.route == "done" and ctx.used_model == "runtime-identity-provider"
    assert "Owner" in ctx.answer and "selected-1" in ctx.answer
    assert not support._selection_only(req.model_copy(update={"question": req.question + "再介绍团队研究。"}))
    assert not support._selection_only(req.model_copy(update={"web_mode": "always"}))
    assert not support._selection_only(req.model_copy(update={"knowledge_sources": ["wiki"]}))
    support._llm_client._chat_card = None
    assert not support._selection_only(req)
