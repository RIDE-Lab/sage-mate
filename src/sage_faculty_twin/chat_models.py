"""Request-owned chat routes on the configured OpenAI-compatible endpoint."""
import copy
import json
import logging
import re
import threading
import time
from collections import OrderedDict

import httpx

logger = logging.getLogger(__name__)


def _card(row, settings):
    if not isinstance(row, dict) or row.get("object", "model") != "model":
        return
    if row.get("ready", True) is not True or row.get("supports_chat", True) is not True:
        return
    caps = row.get("capabilities", {})
    if not isinstance(caps, dict) or caps.get("chat", True) is not True or row.get("chat", True) is not True:
        return
    if row.get("task", "chat") not in ("chat", "generate", "text-generation", "chat-completion"):
        return
    ident = row.get("id")
    if not (isinstance(ident, str) and 0 < len(ident) <= 256
            and ident.isprintable() and ident == ident.strip()):
        return
    # Prefer the tightest explicit limit when the gateway advertises both formats.
    def bound(fields, fallback):
        values = [obj[key] for obj, key in fields if key in obj]
        return min(values, default=fallback) if all(type(v) is int for v in values) else None
    limit = bound([(row, "context_tokens"), (row, "max_model_len"), (caps, "context_tokens")], 4096)
    if type(limit) is not int or limit <= 512:
        return
    advertised = bound([(row, "max_output_tokens"), (caps, "output_tokens")], 512)
    if type(advertised) is not int or advertised <= 0:
        return
    if max(limit, advertised) >= 2**53:
        return
    result = dict(id=ident, object="model", max_model_len=limit,
                  max_output_tokens=min(advertised, limit),
                  supports_thinking=row.get("supports_thinking", caps.get("thinking", False)) is True
                  and caps.get("thinking", True) is True,
                  supports_tools=row.get("supports_tools", caps.get("tools", False)) is True
                  and caps.get("tools", True) is True
                  and settings.llm_tool_calling_mode == "native")
    result["responses"] = caps.get("responses") is True
    if type(row.get("max_active_requests")) is int and row["max_active_requests"] > 0:
        result["max_active_requests"] = row["max_active_requests"]
    if isinstance(row.get("streaming"), bool):
        result["streaming"] = row["streaming"]
    return result


class ModelCatalog:
    """Share a short-lived discovery result, never a user's selection."""

    def __init__(self):
        self._lock = threading.Lock()
        self._expires = 0
        self._cards = None

    def read(self, client):
        with self._lock:
            if time.monotonic() >= self._expires:
                try:
                    response = client._client.get("/models", timeout=3)
                    response.raise_for_status()
                    rows = response.json()["data"]
                    if not isinstance(rows, list):
                        raise ValueError("invalid model list")
                    self._cards = {c["id"]: c for row in rows if (c := _card(row, client._settings))}
                except (httpx.HTTPError, TypeError, KeyError, ValueError):
                    self._cards = None
                self._expires = time.monotonic() + 1
            return self._cards


def bind_service(service, card):
    # A task may execute on another worker long after ingress. Copy only
    # adapters, keeping the existing pools, stores and cancellation targets.
    bound = copy.copy(service)
    # Lazy runtimes belong to the process. Binding them to a shallow copy
    # rebuilt three execution graphs for each chat. Their ports are scoped
    # by ContextVars during each invocation, not stored on the graph.
    for getter in ("_get_chat_runtime", "_get_retrieval_runtime", "_get_evidence_runtime"):
        if hasattr(service, getter):
            setattr(bound, getter, getattr(service, getter))
    client = bound._llm_client = copy.copy(service._llm_client)
    client._chat_card = dict(card)
    client._chat_generated = False
    client.model_name = client._intent_model_name = card["id"]
    client._intent_client = client._client
    client._model_max_len = card["max_model_len"]
    client._supports_thinking_budget = False
    client._response_cache = OrderedDict()
    client._session_kv_anchors = {}
    bound._runtime_identity_provider = copy.copy(service._runtime_identity_provider)
    bound._runtime_identity_provider._model_probe = lambda: card
    return bound


_ASCII = re.compile(r"[a-zA-Z]+")
_CJK = re.compile(r"[\u3400-\u9fff]")

def estimate(text):
    # Budget half a token per ASCII letter (rounded per word), 1.5 per
    # common Han character, and one per UTF-8 byte for everything else.
    letters = sum(len(word) // 2 for word in _ASCII.findall(text))
    han = len(_CJK.findall(text))
    return len(text.encode("utf-8")) - letters - (3 * han) // 2

def remaining(messages, limit):
    return limit - 256 - sum(24 + estimate(text) for text in messages)

def answer_budget(client, request):
    """User-facing answer only. Internal planning and audit calls own their budgets."""
    card = getattr(client, "_chat_card", None)
    if not card or "max_output_tokens" not in card:
        return None
    cap = card["max_output_tokens"]
    return min(request.answer_max_tokens or cap, cap)


def route_payload(payload, card, *, greedy=False):
    payload = dict(payload, model=card["id"])
    if greedy:
        payload["temperature"] = 0
        for field in ("frequency_penalty", "presence_penalty", "repetition_penalty", "top_p", "top_k"):
            payload.pop(field, None)
    if payload.get("previous_response_id"):
        raise ValueError("selected chat routes require explicit conversation context")
    if not card["supports_thinking"]:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
        payload.pop("reasoning", None)
    payload.pop("thinking_token_budget", None)
    if not card["supports_tools"]:
        if payload.get("tools"):
            raise ValueError("native tools unavailable for selected model")
        for key in ("tool_choice", "parallel_tool_calls", "tools"):
            payload.pop(key, None)
    key = "max_output_tokens" if "max_output_tokens" in payload else "max_tokens"
    cap = card["max_output_tokens"]
    contents = [str(m.get("content") or "") for m in payload.get("messages") or []]
    if payload.get("tools"):
        contents.append(json.dumps(payload["tools"], ensure_ascii=False))
    available = remaining(contents, card["max_model_len"])
    wanted = min(payload.get(key) or cap, cap)
    if available < min(wanted, 64):
        from sage.runtime.model_errors import ModelRequestRejected
        raise ModelRequestRejected("prompt_capacity")
    payload[key] = min(wanted, available)
    return payload


def verify_model(card, data, headers):
    if data.get("model") != card["id"]:
        raise ValueError("response did not confirm the selected chat model")
    key = (data.get("id"), headers.get("x-request-id"))
    if card.get("_audit"):
        logger.info("%s", json.dumps(dict(
            audit=card["_audit"], model=card["id"], gateway=key[1],
            worker=headers.get("x-gennova-worker-id"), completion=key[0])))
    logger.info("chat model=%r gateway=%r worker=%r completion=%r", card["id"],
                headers.get("x-request-id"), headers.get("x-gennova-worker-id"), data.get("id"))


def work_input_identity(payload):
    # Older durable requests omitted optional source and route fields.
    # Missing and null both mean unspecified, but [] and explicit scopes
    # remain distinct. Preserve every other byte-level JSON value/field.
    request = dict(payload["request"])
    if request.get("knowledge_sources") is None:
        request.pop("knowledge_sources", None)
    identity = {**payload, "request": request}
    if identity.get("chat_model") is None:
        identity.pop("chat_model", None)
    return identity
