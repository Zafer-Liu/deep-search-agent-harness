"""HTTP Subagent Server (`drtulu --serve-subagent`) with:
1. `POST /v1/research` (sync JSON or `stream=true` Server-Sent Events)
2. `POST /v1/tasks`, `GET /v1/tasks`, `GET /v1/tasks/{task_id}`, `DELETE /v1/tasks/{task_id}`
3. `GET /v1/models` & `POST /v1/chat/completions` — OpenAI-compatible Subagent endpoint!
   OpenAI-compatible clients can point `base_url=http://127.0.0.1:18080/v1`
   and use `dr-tulu2-subagent` as the model.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from drtulu_agent.branding import PROJECT_NAME
from drtulu_agent.client import check_endpoints_health
from drtulu_agent.config import AppConfig, ResearchMode, load_config
from drtulu_agent.subagent.runner import ResearchRequest, SubagentRunner


class ResearchHttpRequest(BaseModel):
    query: str
    mode: str = "standard"
    max_tool_calls: int = Field(default=40, ge=1, le=150)
    focus_hint: str = ""
    extra_instructions: str = ""
    stream: bool = False
    parent_id: str | None = None
    trace_id: str | None = None


class TaskStartHttpRequest(BaseModel):
    query: str
    name: str = ""
    mode: str = "standard"
    max_tool_calls: int = Field(default=40, ge=1, le=150)
    focus_hint: str = ""


class ChatMessageItem(BaseModel):
    role: str
    content: Any


class ChatCompletionHttpRequest(BaseModel):
    model: str = "dr-tulu2-subagent"
    messages: list[ChatMessageItem]
    stream: bool = False
    max_tool_calls: int = 40


def _parse_mode(mode_str: str) -> ResearchMode:
    try:
        return ResearchMode(mode_str)
    except ValueError:
        return ResearchMode.STANDARD


def _extract_query_from_chat_messages(messages: list[ChatMessageItem]) -> tuple[str, str]:
    """Extract the research task and any caller system instructions from OpenAI chat messages."""
    system_parts: list[str] = []
    user_parts: list[str] = []
    for m in messages:
        text = ""
        if isinstance(m.content, str):
            text = m.content
        elif isinstance(m.content, list):
            text = "\n".join(
                str(b.get("text", "")) for b in m.content if isinstance(b, dict) and b.get("type") == "text"
            )
        if m.role == "system" and text.strip():
            system_parts.append(text.strip())
        elif m.role == "user" and text.strip():
            user_parts.append(text.strip())

    query = user_parts[-1] if user_parts else ""
    if len(user_parts) > 1:
        prior = "\n\n".join(user_parts[:-1])
        query = f"Prior conversation context:\n{prior}\n\nCurrent research request:\n{query}"
    return query, "\n\n".join(system_parts)


def create_subagent_http_app(
    runner: SubagentRunner | None = None,
    config: AppConfig | None = None,
    work_dir: str = ".",
) -> FastAPI:
    cfg = config or (runner.config if runner else load_config(work_dir=work_dir))
    active_runner = runner or SubagentRunner(config=cfg, work_dir=work_dir)

    app = FastAPI(
        title=f"{PROJECT_NAME} Subagent API",
        version="0.2.0",
    )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        h = await check_endpoints_health(cfg.primary_provider, cfg.tools)
        return {
            "status": "ok",
            "subagent": "dr-tulu2-subagent",
            "model_endpoint": {"ok": h.model_ok, "url": h.model_url, "detail": h.model_detail},
            "tools_endpoint": {
                "ok": h.tools_ok,
                "url": h.tools_url,
                "detail": h.tools_detail,
                "documents": h.documents_count,
            },
            "active_background_tasks": sum(
                1 for t in active_runner.task_manager.list_tasks() if t.status == "running"
            ),
        }

    @app.post("/v1/research")
    @app.post("/research")
    async def research(body: ResearchHttpRequest) -> Any:
        if not body.query.strip():
            raise HTTPException(status_code=400, detail="query must not be empty")
        req = ResearchRequest(
            query=body.query,
            mode=_parse_mode(body.mode),
            max_tool_calls=body.max_tool_calls,
            focus_hint=body.focus_hint,
            extra_instructions=body.extra_instructions,
            parent_id=body.parent_id,
            trace_id=body.trace_id,
        )
        if not body.stream:
            res = await active_runner.run(req)
            return res.to_dict()

        async def _sse_gen() -> AsyncIterator[str]:
            async for ev in active_runner.stream_events(req):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(_sse_gen(), media_type="text/event-stream")

    @app.post("/v1/tasks")
    async def start_task(body: TaskStartHttpRequest) -> dict[str, Any]:
        if not body.query.strip():
            raise HTTPException(status_code=400, detail="query must not be empty")
        req = ResearchRequest(
            query=body.query,
            mode=_parse_mode(body.mode),
            max_tool_calls=body.max_tool_calls,
            focus_hint=body.focus_hint,
        )
        tid = active_runner.launch_background(req, name=body.name)
        return {"task_id": tid, "status": "running"}

    @app.get("/v1/tasks")
    async def list_tasks() -> dict[str, Any]:
        return {
            "tasks": [t.to_dict() for t in active_runner.task_manager.list_tasks()]
        }

    @app.get("/v1/tasks/{task_id}")
    async def get_task(task_id: str) -> dict[str, Any]:
        bg = active_runner.task_manager.get(task_id)
        if bg is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")
        return bg.to_dict()

    @app.delete("/v1/tasks/{task_id}")
    async def cancel_task(task_id: str) -> dict[str, Any]:
        bg = active_runner.task_manager.get(task_id)
        if bg is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")
        cancelled = active_runner.task_manager.cancel(task_id)
        return {"task_id": task_id, "cancelled": cancelled, "status": bg.status}

    @app.get("/v1/traces")
    async def get_traces(trace_id: str | None = None) -> dict[str, Any]:
        return {
            "formatted": active_runner.trace_manager.format_tree(trace_id),
            "nodes": [
                {
                    "agent_id": n.agent_id,
                    "parent_id": n.parent_id,
                    "trace_id": n.trace_id,
                    "agent_type": n.agent_type,
                    "status": n.status,
                    "tool_calls": n.tool_calls,
                    "sources_found": n.sources_found,
                    "compactions": n.compactions,
                    "input_tokens": n.input_tokens,
                    "output_tokens": n.output_tokens,
                    "elapsed_s": round(n.elapsed_s, 2),
                }
                for n in active_runner.trace_manager.get_tree(trace_id)
            ],
        }

    # --- OpenAI-Compatible Subagent Endpoint ---

    @app.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        now = int(time.time())
        return {
            "object": "list",
            "data": [
                {
                    "id": "dr-tulu2-subagent",
                    "object": "model",
                    "created": now,
                    "owned_by": "dr-tulu2",
                    "context_window": cfg.primary_provider.get_context_window(),
                },
                {
                    "id": "dr-tulu2-fast",
                    "object": "model",
                    "created": now,
                    "owned_by": "dr-tulu2",
                    "context_window": cfg.primary_provider.get_context_window(),
                },
            ],
        }

    @app.post("/v1/chat/completions")
    async def chat_completions(body: ChatCompletionHttpRequest) -> Any:
        query, extra_sys = _extract_query_from_chat_messages(body.messages)
        if not query:
            raise HTTPException(status_code=400, detail="No user message provided")

        mode = ResearchMode.FAST if "fast" in body.model.lower() else ResearchMode.STANDARD
        req = ResearchRequest(
            query=query,
            mode=mode,
            max_tool_calls=body.max_tool_calls,
            extra_instructions=extra_sys,
        )
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())

        if not body.stream:
            res = await active_runner.run(req)
            return {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": body.model,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": res.format_for_parent_agent(),
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": res.input_tokens,
                    "completion_tokens": res.output_tokens,
                    "total_tokens": res.input_tokens + res.output_tokens,
                },
            }

        async def _openai_sse() -> AsyncIterator[str]:
            async for ev in active_runner.stream_events(req):
                ev_type = ev.get("type")
                delta: dict[str, Any] = {}
                if ev_type == "thinking":
                    delta = {"reasoning_content": ev["text"]}
                elif ev_type == "tool_use":
                    arg_s = ev["args"].get("query") or ev["args"].get("command") or ""
                    delta = {"reasoning_content": f"\n[Tool: {ev['tool_name']}({arg_s})]\n"}
                elif ev_type == "compact":
                    delta = {"reasoning_content": f"\n[{ev['message']}]\n"}
                elif ev_type == "result":
                    final_body = ev.get("result") or ""
                    inspected = [s["url"] for s in ev.get("sources", []) if s.get("inspected")]
                    if inspected:
                        final_body += "\n\n---\n### Sources with Excerpts\n" + "\n".join(
                            f"- {u}" for u in inspected[:15]
                        )
                    chunk = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": body.model,
                        "choices": [{"index": 0, "delta": {"content": final_body}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                    stop_chunk = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": body.model,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        "usage": {
                            "prompt_tokens": ev["usage"]["input_tokens"],
                            "completion_tokens": ev["usage"]["output_tokens"],
                            "total_tokens": ev["usage"]["input_tokens"] + ev["usage"]["output_tokens"],
                        },
                    }
                    yield f"data: {json.dumps(stop_chunk, ensure_ascii=False)}\n\n"
                    continue

                if delta:
                    chunk = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": body.model,
                        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(_openai_sse(), media_type="text/event-stream")

    return app
