"""Twin-specific, SQLite-only optimizations for the pinned SAGE state store.

One neural slot contains the *entire* history. A SQLite get already unpickles
a detached graph. Execution traces are opaque to neural training. Lift those
lists out of the neural insert's working copy, never out of durable storage.
"""
import copy
from contextlib import contextmanager
from threading import local

from sage.runtime.flownet.runtime.operator_runtime import stateful


def _payload(row):
    return (row.get("metadata") or {}).get("record_payload")


def _records(snapshot):
    if not snapshot or snapshot.get("version") != 1:
        return {}
    state = snapshot["state"]
    if state.get("format") != "neuromem-neural-state-v1":
        return {}
    return state["records"]


class _InsertTransaction:
    """Backend view used by one synchronous, append-only transaction.

    SAGE retains its original slot validation, journal fencing, transaction,
    rollback and receipt checks. The inner apply gets detached SQLite rows
    and deep-copies them as usual, minus unrelated prior turns' trace lists.
    """

    def __init__(self, backend, slot):
        self.backend, self.slot = backend, slot
        self.return_events = {}

    def update_many(self, slots, apply):
        def transform(entries):
            before = entries[self.slot]
            lifted = self.return_events
            for key, row in _records(before.value if before else None).items():
                payload = _payload(row)
                if payload and payload.get("execution_events"):
                    lifted[key] = payload.pop("execution_events")
            result = apply(entries)
            if lifted:
                rows = _records(result[self.slot].value)
                for key, events in lifted.items():
                    payload = _payload(rows[key])
                    if "execution_events" in payload:
                        raise ValueError("historical_turn_overwrite")
                    payload["execution_events"] = events
            return result

        result = self.backend.update_many(slots, transform)
        # SQLite has serialized and committed all entries. Its detached return
        # value would now be copied again under the runtime lock. Keep only
        # the old, unexposed trace lists aside for that last copy.
        if self.return_events:
            rows = _records(result[self.slot].value)
            for key in self.return_events:
                _payload(rows[key]).pop("execution_events")
        return result

    def restore_result(self, result):
        if self.return_events:
            rows = _records(result[self.slot])
            for key, events in self.return_events.items():
                _payload(rows[key])["execution_events"] = events
        return result


class ConversationState(stateful.StatefulProcessRuntime):
    def __init__(self, *, sqlite_path):
        super().__init__(backend="sqlite", sqlite_path=sqlite_path)
        self._local = local()
        self._sqlite = type(self._backend) is getattr(stateful, "_SQLiteStateBackend", None)

    @contextmanager
    def inserting(self, slot):
        old = getattr(self._local, "slot", None)
        self._local.slot = slot
        try:
            yield
        finally:
            self._local.slot = old

    def update_many(self, slots, transform, *, default=None):
        slot = getattr(self._local, "slot", None)
        if self._sqlite and slot is not None and isinstance(slots, tuple) and slot in slots:
            # A per-call facade shares the runtime lock. Other threads never
            # observe a different backend. Do not replace the live backend.
            view = copy.copy(self)
            view._backend = _InsertTransaction(self._backend, slot)
            result = stateful.StatefulProcessRuntime.update_many(view, slots, transform, default=default)
            return view._backend.restore_result(result)
        return super().update_many(slots, transform, default=default)

    def peek(self, slot, *, default=None):
        if self._sqlite and isinstance(slot, tuple) and slot[:1] in (("neuromem-neural-v1",), ("sage-event-journal-v1",)):
            with self._lock:
                entry = self._backend.get(stateful._normalize_state_slot(slot))
                return copy.deepcopy(default) if entry is None else entry.value
        return super().peek(slot, default=default)

    def append_execution(self, prepared, guard):
        """Commit a prepared journal append without copying the full stream.

        SQLite materializes detached entries and serializes them before commit.
        The append and the read-only lease assertion are the only operations in
        this transaction. No mutable results escape to the caller.
        """
        slots = (prepared.slot,) if guard is None else (prepared.slot, guard.slot)
        if not self._sqlite:
            return False
        if guard is not None:
            guard.validate_store(self)
        normalized = tuple(stateful._normalize_state_slot(slot) for slot in slots)
        if len(set(normalized)) != len(slots) or normalized != slots:
            raise ValueError("atomic_update_requires_distinct_nonempty_slots")

        def append(entries):
            values = {slot: entry.value if entry else None for slot, entry in entries.items()}
            updates = guard.apply(values) if guard is not None else {}
            updates[prepared.slot] = prepared.transform(values[prepared.slot])
            if set(updates) != set(slots):
                raise ValueError("atomic_update_result_slots_mismatch")
            now = self._time_fn()
            return {slot: stateful._StateEntry(value=updates[slot], updated_at=now) for slot in slots}

        with self._lock:
            self._backend.update_many(slots, append)
        return True

    def canonical_records(self, memory):
        if not self._sqlite:
            return memory.read_records()
        # Match DurableNeuralMemory.read_records including version and
        # configuration checks. The detached graph belongs to this read.
        return memory._record(self.peek(memory._slot))["state"]["records"]


def restore_committed(state):
    """Restore a detached snapshot without re-copying the trace of every turn."""
    from sage.neuromem.memory_collection import NeuralMemoryCollection

    traces = {}
    try:
        for key, row in state["records"].items():
            payload = _payload(row)
            if payload and payload.get("execution_events"):
                traces[key] = payload.pop("execution_events")
        result = NeuralMemoryCollection.from_state(state)
    finally:
        for key, events in traces.items():
            _payload(state["records"][key])["execution_events"] = events
    for key, events in traces.items():
        row = result.storage.get(key)
        _payload(row)["execution_events"] = events
        result.storage.put(key, row)
    return result
