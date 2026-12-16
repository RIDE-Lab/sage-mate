"""Exercise the SQLite event journal and owner-scoped interpretation cache."""
import json
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from sage.runtime.evidence_question import prepare_question_relation
from sage.runtime.work_journal import StaleTaskLeaseError, WorkJournal
from sage_faculty_twin.conversation_state import ConversationState
from sage_faculty_twin.evidence_ports import TwinEvidencePorts, overlap_wiki_question
from sage_faculty_twin.workflow_events import WorkflowEventBroker
from test_native_execution_events import native_events
from test_wiki_latency import setup_wiki


def test_execution_transaction_replay_fence_and_rollback(tmp_path):
    path = str(tmp_path / "events.db")
    state = ConversationState(sqlite_path=path)
    key = "owned-stream"
    events = native_events()
    broker = WorkflowEventBroker(lambda: state)
    journal = WorkJournal(state, namespace="http")
    try:
        journal.commit(key, result=None, tasks={"answer": {}})
        guard = journal.prepare_guard(journal.claim(key, "answer", lease_seconds=60))
        for event in events:
            broker.publish_execution(key, event, guard=guard)
        broker.publish_execution(key, events[0], guard=guard)
        before = broker._journal().read(key)
        assert len(before["events"]) == len(events)
        assert journal.read(key)["tasks"]["answer"]["status"] == "running"
        state.peek(broker._journal()._slot(key))["events"].clear()
        with pytest.raises(ValueError, match="event_append_conflict"):
            broker.publish_execution(key, replace(events[0], timestamp_ns=1), guard=guard)
        journal.cancel(key, "answer")
        with pytest.raises(StaleTaskLeaseError):
            broker.publish_execution(key, events[0], guard=guard)
        assert broker._journal().read(key) == before
        broker.publish_complete(key)
        with pytest.raises(ValueError, match="event_stream_closed"):
            broker.publish_execution(key, replace(events[0], event_id="other"))
    finally:
        state.close()
    state = ConversationState(sqlite_path=path)
    try:
        saved = broker._journal().read(key)
        assert saved["closed"] and saved["events"][:-1] == before["events"]
    finally:
        state.close()


def test_question_cache_requires_published_wiki_review(monkeypatch):
    ctx, support = setup_wiki()
    count = []

    def call(self, system, payload, **opts):
        count.append(payload)
        return json.dumps({"digest": json.loads(payload)["digest"], "requested_relation": "topic"})

    monkeypatch.setattr(TwinEvidencePorts, "_call", call)

    def run(publish=False):
        ctx.wiki_relation = None
        with overlap_wiki_question(support, ctx, NS(needs_retrieval=True)):
            pass
        request = prepare_question_relation(ctx.request.question, support._settings.web_search_public_context)
        assert ctx.wiki_relation[0] == request.digest
        ports = TwinEvidencePorts(support, ctx)
        if publish:
            ports._pending[b"coverage"] = "reviewed"
        ports.publish_coverage()

    support._llm_client._wiki_reviews.limit = 4
    run()
    run(True)
    run()
    assert len(count) == 2
    ctx.request.owner_id = "guest:b"
    run()
    ctx.request.owner_id = "guest:a"
    support._llm_client._chat_card["id"] = "other"
    run()
    support._llm_client._chat_card["id"] = "a"
    support._settings.web_search_public_context = "different"
    run()
    assert len(count) == 5
