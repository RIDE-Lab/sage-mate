"""The model choice belongs to a single admitted chat turn."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest

from sage_faculty_twin.chat_models import (
    ModelCatalog, _card, answer_budget, bind_service, route_payload, verify_model,
)


def settings():
    return SimpleNamespace(llm_policy_output_max_tokens_cap=4096, llm_tool_calling_mode="compat")


@pytest.mark.parametrize("row", [
    {"ready": False}, {"capabilities": {"chat": False}}, {"task": "embedding"},
    {"max_model_len": True}, {"max_output_tokens": 0}, {"capabilities": []},
])
def test_unusable_routes_are_not_choices(row):
    assert _card({"id": "example", **row}, settings()) is None


def test_catalog_changes_and_never_reuses_stale_cards_after_failure(monkeypatch):
    now = 50
    monkeypatch.setattr("sage_faculty_twin.chat_models.time", SimpleNamespace(monotonic=lambda: now))
    replies = iter([["A"], ["A", "B/中文"], ["B/中文"], None, [], ["A"]])

    def respond(request):
        assert request.url.path == "/v1/models"
        names = next(replies)
        if names is None:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": [{"id": n} for n in names]})

    catalog = ModelCatalog()
    with httpx.Client(base_url="https://example.test/v1", transport=httpx.MockTransport(respond)) as pool:
        client = SimpleNamespace(_client=pool, _settings=settings())
        for expected in [["A"], ["A", "B/中文"], ["B/中文"], None, [], ["A"]]:
            result = catalog.read(client)
            assert catalog.read(client) is result
            assert (None if result is None else list(result)) == expected
            now += 2


def test_independent_routes_share_existing_pool_only():
    client = SimpleNamespace(_client=object(), model_name="configured", _response_cache={"old": 1})
    base = SimpleNamespace(_llm_client=client, _runtime_identity_provider=SimpleNamespace())

    def turn(name):
        card = _card(dict(id=name, max_model_len=8192, max_output_tokens=2048,
                          capabilities=dict(context_tokens=4096, output_tokens=512)), settings())
        target = bind_service(base, card)
        bound = target._llm_client
        assert bound._client is client._client and bound._intent_client is client._client
        assert bound._model_max_len == 4096
        assert not bound._response_cache and not bound._session_kv_anchors
        assert target._runtime_identity_provider._model_probe()["id"] == name
        wire = route_payload(dict(model="old", messages=[dict(content="你好")], max_tokens=1024), card)
        assert wire["model"] == bound.model_name == bound._intent_model_name == name
        assert wire["max_tokens"] == 512
        assert wire["chat_template_kwargs"]["enable_thinking"] is False
        verify_model(card, dict(model=name), {})
        for invalid in ({}, {"model": "old"}):
            with pytest.raises(ValueError):
                verify_model(card, invalid, {})
        with pytest.raises(ValueError):
            route_payload(dict(previous_response_id="old"), card)

    with ThreadPoolExecutor(4) as workers:
        list(workers.map(turn, ["A", "B/中文"] * 8))
    assert client.model_name == "configured" and client._response_cache == {"old": 1}


def test_retry_keeps_model_in_durable_identity():
    from sage_faculty_twin.chat_models import work_input_identity as identity
    old = {"request": {"question": "q"}}
    assert identity(old) == identity(dict(old, chat_model=None))
    assert identity(dict(old, chat_model="A")) != identity(dict(old, chat_model="B"))


def test_local_tasks_keep_mixed_questions_on_the_evidence_path():
    from sage_faculty_twin.context_routing import _history_text, _local_calculation, _repeat_supplied_value
    assert _history_text("本轮选中的对话模型是 A。课程名是算法。") == "课程名是算法。"
    assert _repeat_supplied_value(SimpleNamespace(question="我的课程是算法，只复述课程名。"))
    assert _local_calculation(SimpleNamespace(question="每小时80千米，3小时走多少千米？"), "")
    assert not _local_calculation(SimpleNamespace(question="根据论文每小时80千米，3小时走多少千米？"), "")
    assert not _local_calculation(SimpleNamespace(question="计算3+5", attachments=["a"]), "")


def test_greedy_chat_is_opt_in_and_does_not_mutate_input():
    card = _card(dict(id="example", context_tokens=8192, max_output_tokens=512), settings())
    body = dict(messages=[{"role": "user", "content": "hello"}], temperature=0.2,
                frequency_penalty=0, presence_penalty=0, repetition_penalty=1,
                top_k=2, top_p=0.9, max_tokens=512, stream=True)
    result = route_payload(body, card, greedy=True)
    assert result["temperature"] == 0
    assert result["stream"] and result["max_tokens"] == 512
    assert result["messages"] == body["messages"]
    for field in ("frequency_penalty", "presence_penalty", "repetition_penalty", "top_p", "top_k"):
        assert field not in result
        assert route_payload(body, card)[field] == body[field]
    assert body["temperature"] == 0.2


def test_declared_window_and_output_override_static_defaults():
    for size, output in [(1048576, 393216), (131072, 65536)]:
        model = dict(id="test", context_tokens=size, max_output_tokens=output)
        card = _card(model, settings())
        assert card["max_model_len"] == size
        assert card["max_output_tokens"] == output
        assert route_payload({"messages": []}, card)["max_tokens"] == output
        assert route_payload({"messages": [], "max_tokens": 257}, card)["max_tokens"] == 257
        limited = _card(dict(model, capabilities={"output_tokens": 2048}), settings())
        assert route_payload({"messages": [], "max_tokens": output}, limited)["max_tokens"] == 2048

        client = SimpleNamespace(_chat_card=card)
        assert answer_budget(client, SimpleNamespace(answer_max_tokens=None)) == output
        assert answer_budget(client, SimpleNamespace(answer_max_tokens=256)) == 256
        assert answer_budget(client, SimpleNamespace(answer_max_tokens=output+1)) == output
        assert answer_budget(SimpleNamespace(), SimpleNamespace()) is None
