"""In-process server-side state store for local UI conversation sessions."""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Lock
from typing import Any
from uuid import uuid4


@dataclass
class UIConversationState:
    """Mutable local UI conversation state for one browser session."""

    chat_history: list[dict[str, Any]] = field(default_factory=list)
    active_session_id: str | None = None
    snapshot: dict[str, Any] | None = None
    pre_session_state: dict[str, Any] | None = None


_LOCK = Lock()
_STORE: dict[str, UIConversationState] = {}
_MAX_CONVERSATIONS = 300


def get_or_create_conversation_id(raw_conversation_id: str | None) -> str:
    """Return existing conversation id or create a new one if missing."""

    if raw_conversation_id and raw_conversation_id.strip():
        with _LOCK:
            if raw_conversation_id not in _STORE:
                _STORE[raw_conversation_id] = UIConversationState()
        return raw_conversation_id

    conversation_id = uuid4().hex
    with _LOCK:
        if len(_STORE) >= _MAX_CONVERSATIONS:
            oldest_key = next(iter(_STORE))
            _STORE.pop(oldest_key, None)
        _STORE[conversation_id] = UIConversationState()
    return conversation_id


def get_state(conversation_id: str) -> UIConversationState:
    """Get mutable state object for an existing conversation id."""

    with _LOCK:
        state = _STORE.get(conversation_id)
        if state is None:
            state = UIConversationState()
            _STORE[conversation_id] = state
        return state


def reset_state(conversation_id: str) -> None:
    """Reset one conversation state to a clean baseline."""

    with _LOCK:
        _STORE[conversation_id] = UIConversationState()
