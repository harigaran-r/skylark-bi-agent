from __future__ import annotations

import os
import uuid
import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .agent import Agent

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("main")

app = FastAPI(title="Skylark BI Agent")

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

# In-memory session store: {session_id: [messages...]}
# Fine for a prototype / single-instance deployment; swap for Redis if you
# need multi-instance or persistence across restarts.
SESSIONS: dict[str, list[dict]] = {}

_agent: Agent | None = None


def get_agent() -> Agent:
    global _agent
    if _agent is None:
        _agent = Agent()
    return _agent


class ChatRequest(BaseModel):
    session_id: str | None = None
    message: str


class ChatResponse(BaseModel):
    session_id: str
    reply: str


@app.post("/api/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    session_id = req.session_id or str(uuid.uuid4())
    history = SESSIONS.get(session_id, [])
    history.append({"role": "user", "content": req.message})

    try:
        agent = get_agent()
        reply_text, updated_history = agent.run(history)
    except Exception as e:  # noqa: BLE001
        logger.exception("Chat turn failed")
        raise HTTPException(status_code=500, detail=str(e)) from e

    SESSIONS[session_id] = updated_history
    return ChatResponse(session_id=session_id, reply=reply_text)


@app.post("/api/reset")
def reset(session_id: str):
    SESSIONS.pop(session_id, None)
    return {"ok": True}


@app.get("/api/health")
def health():
    """Checks config presence without making live calls (keeps this endpoint free)."""
    missing = [
        var for var in (
            "ANTHROPIC_API_KEY", "MONDAY_API_TOKEN",
            "MONDAY_DEALS_BOARD_ID", "MONDAY_WORK_ORDERS_BOARD_ID",
        )
        if not os.environ.get(var)
    ]
    return JSONResponse({"ok": not missing, "missing_env_vars": missing})


app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
