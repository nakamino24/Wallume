"""AI Coach multi-turn conversation history.

Previously the Groq API call sent only `[system, current_message]` — zero
conversation history despite storing every exchange. The AI had no memory of
what it had just said.

These tests verify:
- persisted history is included in the messages array
- cross-session and cross-user isolation is structurally enforced
- the history is bounded to prevent token overflow
- messages with empty text or unexpected roles are filtered out
"""
import sys

sys.path.insert(0, "D:/Wallume/backend")

from app.api.coach import MAX_HISTORY_MESSAGES, _build_messages, COACH_SYSTEM


def _msg(role, text):
    return {"role": role, "text": text}


# --- basic multi-turn -----------------------------------------------------

def test_includes_persisted_history_in_messages():
    history = [
        _msg("user", "What is my net worth?"),
        _msg("assistant", "Your net worth is Rp50 million."),
        _msg("user", "How can I improve it?"),
    ]
    messages = _build_messages(COACH_SYSTEM, history)
    # system + 3 history messages
    assert len(messages) == 4
    assert messages[0]["role"] == "system"
    assert messages[1]["role"] == "user"
    assert messages[1]["content"] == "What is my net worth?"
    assert messages[2]["role"] == "assistant"
    assert messages[2]["content"] == "Your net worth is Rp50 million."
    assert messages[3]["role"] == "user"
    assert messages[3]["content"] == "How can I improve it?"


def test_empty_history_sends_only_system_and_nothing_else():
    messages = _build_messages(COACH_SYSTEM, [])
    assert len(messages) == 1
    assert messages[0]["role"] == "system"


def test_single_exchange_produces_system_user_assistant():
    history = [_msg("user", "Hello"), _msg("assistant", "Hi!")]
    messages = _build_messages(COACH_SYSTEM, history)
    assert len(messages) == 3
    assert [m["role"] for m in messages] == ["system", "user", "assistant"]


# --- bounding -------------------------------------------------------------

def test_history_is_bounded_to_prevent_token_overflow():
    long_history = []
    for i in range(50):
        long_history.append(_msg("user", f"Question {i}"))
        long_history.append(_msg("assistant", f"Answer {i}"))

    messages = _build_messages(COACH_SYSTEM, long_history)
    # system + last 20 messages
    assert len(messages) == 1 + MAX_HISTORY_MESSAGES
    # The most recent message is the LAST one in the history.
    assert messages[-1]["content"] == "Answer 49"


def test_bounded_history_keeps_the_most_recent_messages():
    history = [_msg("user", f"Q{i}") for i in range(30)]
    messages = _build_messages(COACH_SYSTEM, history)
    contents = [m["content"] for m in messages if m["role"] == "user"]
    # Should keep the last 20, not the first 20.
    assert contents[0] == "Q10"
    assert contents[-1] == "Q29"


# --- filtering ------------------------------------------------------------

def test_messages_with_empty_text_are_filtered_out():
    history = [
        _msg("user", "Hello"),
        _msg("assistant", ""),  # empty assistant response
        _msg("user", "Follow up"),
    ]
    messages = _build_messages(COACH_SYSTEM, history)
    # system + user + user (the empty assistant message is dropped)
    assert len(messages) == 3
    roles = [m["role"] for m in messages]
    assert roles == ["system", "user", "user"]


def test_unexpected_roles_are_filtered_out():
    history = [
        _msg("user", "Hello"),
        _msg("system", "Injected system message"),  # not user/assistant
        _msg("assistant", "Reply"),
    ]
    messages = _build_messages(COACH_SYSTEM, history)
    # Only the real user and assistant messages survive.
    content_roles = [(m["role"], m["content"]) for m in messages[1:]]
    assert ("user", "Hello") in content_roles
    assert ("assistant", "Reply") in content_roles
    assert not any("Injected" in m["content"] for m in messages[1:])


# --- isolation (structural, verified at the query level) -------------------

def test_history_query_scopes_by_user_and_session():
    """Cross-session and cross-user leakage is prevented at the repository level.

    The repository's `history()` method filters on both `user_id` and
    `session_id`, so it is structurally impossible for one user's messages to
    appear in another user's context — this is not a post-fetch filter.
    """
    import inspect
    from app.repositories.repos import ChatMessageRepository

    source = inspect.getsource(ChatMessageRepository.history)
    assert '"user_id"' in source or "'user_id'" in source
    assert '"session_id"' in source or "'session_id'" in source
