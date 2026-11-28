from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import StreamingResponse
from app.schemas.models import CoachChatRequest
from app.services.auth_service import AuthService
from app.services.domain_services import CoachService
from app.repositories.repos import ChatMessageRepository
from app.core.config import settings
from app.utils.helpers import new_id, now_utc
import httpx
import json as _json
import logging

router = APIRouter(prefix="/coach")
auth_service = AuthService()
coach_svc = CoachService()
chat_repo = ChatMessageRepository()
log = logging.getLogger("wallume.coach")

COACH_SYSTEM = (
    "You are Wallume Coach, a warm, concise, and expert personal finance advisor. "
    "Give practical, numbers-first advice. Keep answers short (3-6 sentences) unless the user asks for detail. "
    "Prefer bullet points. Never give tax or legal advice as authoritative; suggest professionals for complex cases. "
    "If asked for investment specifics, remind the user of risk and diversification. Be encouraging."
)

# Bounds on how much conversation history is sent to the LLM. Prevents token
# overflow for long conversations without truncating recent context.
MAX_HISTORY_MESSAGES = 20


def _build_messages(system_msg: str, history: list[dict]) -> list[dict]:
    """Build the Groq messages array from bounded persisted history.

    History is already scoped by user_id and session_id in the repository
    query, so cross-session and cross-user leakage is structurally prevented.
    The history is sorted chronologically (oldest first) by the repository.
    """
    messages: list[dict] = [{"role": "system", "content": system_msg}]
    # Take only the last N messages to bound token usage.
    recent = history[-MAX_HISTORY_MESSAGES:]
    for msg in recent:
        role = msg.get("role", "")
        text = msg.get("text", "")
        if role in ("user", "assistant") and text:
            messages.append({"role": role, "content": text})
    return messages


@router.post("/chat")
async def coach_chat(payload: CoachChatRequest, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    if not settings.groq_api_key:
        raise HTTPException(500, "Groq API key not configured")

    # Insert the current user message BEFORE fetching history so it appears
    # in the messages array naturally (no duplication).
    await chat_repo.insert_one({
        "id": new_id("msg"), "user_id": u["owner_id"], "session_id": payload.session_id,
        "role": "user", "text": payload.message, "created_at": now_utc(),
    })

    # Fetch the persisted conversation for THIS user and THIS session only.
    # The repository query filters on both fields, structurally preventing
    # cross-session and cross-user leakage.
    history = await chat_repo.history(u["owner_id"], payload.session_id)

    ctx = await coach_svc.build_context(authorization)
    system_msg = COACH_SYSTEM + ("\n" + ctx if ctx else "")
    messages = _build_messages(system_msg, history)

    async def generate():
        acc = ""
        stream_error = False
        try:
            async with httpx.AsyncClient(timeout=60.0) as hc:
                async with hc.stream(
                    "POST",
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {settings.groq_api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        # llama-3.3-70b-versatile was decommissioned by Groq;
                        # gpt-oss-120b is the current flagship chat model.
                        "model": "openai/gpt-oss-120b",
                        "max_tokens": 1024,
                        "stream": True,
                        "messages": messages,
                    },
                ) as resp:
                    if resp.status_code != 200:
                        err_body = await resp.aread()
                        raise RuntimeError(f"Groq API error {resp.status_code}: {err_body.decode(errors='ignore')[:300]}")
                    async for line in resp.aiter_lines():
                        if line.startswith("data: "):
                            data = line[6:]
                            if data == "[DONE]":
                                break
                            try:
                                ev = _json.loads(data)
                                delta = ev["choices"][0]["delta"].get("content", "")
                                if delta:
                                    acc += delta
                                    yield f"data: {_json.dumps({'delta': delta})}\n\n"
                            except Exception:
                                pass
        except Exception as e:
            log.exception("coach stream error")
            stream_error = True
            yield f"data: {_json.dumps({'error': str(e)})}\n\n"
        try:
            if acc.strip():
                # A stream that died mid-answer persists as a partial message
                # (flagged) rather than a complete-looking answer; an empty
                # stream persists nothing at all — previously both were saved
                # as if the coach had finished speaking.
                await chat_repo.insert_one({
                    "id": new_id("msg"), "user_id": u["owner_id"], "session_id": payload.session_id,
                    "role": "assistant", "text": acc, "created_at": now_utc(),
                    "partial": stream_error,
                })
        except Exception:
            pass
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@router.get("/history")
async def coach_history(session_id: str, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    msgs = await chat_repo.history(u["owner_id"], session_id)
    return {"success": True, "data": {"messages": msgs}}


@router.get("/sessions")
async def coach_sessions(authorization: Optional[str] = Header(None)):
    """List conversations.

    The client previously hardcoded a single 'default' session, so every user
    had exactly one conversation forever and "clear" only wiped local state.
    """
    u = await auth_service.get_current_user(authorization)
    sessions = await chat_repo.sessions(u["owner_id"])
    return {"success": True, "data": {"sessions": sessions}}


@router.delete("/sessions/{session_id}")
async def delete_coach_session(session_id: str, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    deleted = await chat_repo.delete_session(u["owner_id"], session_id)
    return {"success": True, "data": {"deleted": deleted}}