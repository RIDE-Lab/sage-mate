"""Reuse only verified, source-local witness ranges for identical Wiki inputs."""
import hashlib
import json
import time
from collections import OrderedDict
from threading import Lock

from .evidence_policy import is_public_evidence_hit


class WikiReviewCache:
    def __init__(self, settings):
        self.ttl = min(120, settings.llm_cache_ttl_seconds)
        self.limit = min(128, settings.llm_cache_max_entries)
        self._lock = Lock()
        self._entries = OrderedDict()

    def key(self, ports, request):
        ctx, user = ports.context, ports.request
        card = getattr(ports.support._llm_client, "_chat_card", None)
        if (not self.ttl or not self.limit or not card or not user.owner_id or ports.admin_role
                or request.purpose != "source_support"
                or user.question != request.question or user.attachments or user.course_context
                or user.slack_channel_context or user.deep_thinking or ctx.conversation_sources
                or ctx.memory_hits or ctx.web_search_hits or not ctx.knowledge_hits
                or not all(hit.document_id.startswith("wiki::") and hit.source_content
                           and is_public_evidence_hit(hit) for hit in ctx.knowledge_hits)
                or any(not src.source_id.startswith("knowledge:") for src in request.sources)):
            return None
        # SAGE's digest binds purpose, exact question, public context, relation,
        # requirements, sources, URLs, line contents and paragraph boundaries.
        # Bind the verified caller, ACL selection, document IDs and model too.
        route = {k: v for k, v in card.items() if not k.startswith("_")}
        scope = [route, user.owner_id, user.visitor_profile, user.knowledge_sources,
                 [hit.document_id for hit in ctx.knowledge_hits], request.digest]
        return hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).digest()

    def question_key(self, ports, digest):
        # The interpreter receives exactly the question and public context,
        # never documents, history or tools. SAGE binds both inputs in digest.
        user = ports.request
        card = getattr(ports.support._llm_client, "_chat_card", None)
        if (not self.ttl or not self.limit or not card or not user.owner_id or ports.admin_role
                or user.attachments or user.course_context or user.slack_channel_context
                or user.deep_thinking or user.knowledge_sources not in (None, ["wiki"])
                or "wiki" not in user.question.casefold()):
            return None
        route = {k: v for k, v in card.items() if not k.startswith("_")}
        scope = ["question", route, user.owner_id, user.visitor_profile, user.knowledge_sources, digest]
        return hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).digest()

    def get(self, key):
        with self._lock:
            entry = self._entries.get(key)
            if entry and entry[0] > time.monotonic():
                self._entries.move_to_end(key)
                return entry[1]
            self._entries.pop(key, None)
        return None

    def put(self, key, wire):
        if not key or not self.limit or not self.ttl or len(wire) > 16384:
            return
        with self._lock:
            self._entries[key] = (time.monotonic() + self.ttl, wire)
            self._entries.move_to_end(key)
            while len(self._entries) > self.limit:
                self._entries.popitem(last=False)
