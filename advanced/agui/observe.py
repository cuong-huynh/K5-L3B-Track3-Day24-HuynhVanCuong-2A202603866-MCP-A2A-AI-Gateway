"""Observers that turn MCP calls and trace events into AG-UI events, without touching solve_case."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any

from ag_ui.core import (
    BaseEvent,
    StateDeltaEvent,
    StepFinishedEvent,
    StepStartedEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from student_agent.resilience import EvidenceSource, idempotency_key

Emit = Callable[[BaseEvent], None]
TIMELINE_FIELDS = ("occurred_at", "actor", "event_type", "target", "decision_code", "tool_name",
                   "evidence_refs")


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class ObservingSource:
    """Wraps the raw MCP source *below* ResilientGateway: every attempt, retries included,
    becomes one TOOL_CALL_START/ARGS/END/RESULT group. Results carry a summary, never data."""

    def __init__(self, inner: EvidenceSource, emit: Emit) -> None:
        self._inner = inner
        self._emit = emit
        self._attempts: dict[str, int] = {}

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        key = idempotency_key(case_id, tool_name, arguments)
        attempt = self._attempts[key] = self._attempts.get(key, 0) + 1
        call_id = _id("call")
        self._emit(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        self._emit(ToolCallArgsEvent(tool_call_id=call_id,
                                     delta=json.dumps({"case_id": case_id, **arguments})))
        self._emit(ToolCallEndEvent(tool_call_id=call_id))
        summary: dict[str, Any] = {"attempt": attempt}
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        except Exception as exc:
            summary.update(ok=False, error=(str(exc) or type(exc).__name__)[:160])
            raise
        else:
            data = evidence.get("data")
            found = not (isinstance(data, dict) and data.get("found") is False)
            summary.update(ok=True, evidence_ref=evidence.get("evidence_ref"),
                           domain=evidence.get("domain"), found=found)
            return evidence
        finally:
            self._emit(ToolCallResultEvent(message_id=_id("msg"), tool_call_id=call_id,
                                           role="tool", content=json.dumps(summary)))


class ObservingTrace:
    """Same ``emit`` interface as TraceWriter: writes the trace, then streams it."""

    def __init__(self, inner: Any, emit: Emit) -> None:
        self._inner = inner
        self._emit = emit
        self._open_steps: dict[str, str] = {}

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        kind = event["event_type"]
        if kind == "task_assigned" and event.get("target"):
            agent = event["target"]
            self.close_step(agent)
            name = f"{agent}:{event.get('decision_code', 'TASK')}"
            self._open_steps[agent] = name
            self._emit(StepStartedEvent(step_name=name))
        self._emit(StateDeltaEvent(delta=[{
            "op": "add", "path": "/timeline/-",
            "value": {key: event[key] for key in TIMELINE_FIELDS if key in event},
        }]))
        if kind == "handoff":
            self.close_step(event["actor"])
        return event

    def close_step(self, agent: str) -> None:
        name = self._open_steps.pop(agent, None)
        if name:
            self._emit(StepFinishedEvent(step_name=name))

    def close_all(self) -> None:
        for agent in list(self._open_steps):
            self.close_step(agent)
