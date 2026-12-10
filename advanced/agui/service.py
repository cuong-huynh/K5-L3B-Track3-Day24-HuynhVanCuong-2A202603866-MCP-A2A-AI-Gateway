"""AG-UI agent: investigate a case with the student's solve_case, then answer from its output."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)

from student_agent.cases import CASE_ID_PATTERN
from student_agent.contracts import Contracts
from student_agent.fallback import emit_fallback_trace, insufficient_evidence_output
from student_agent.resilience import EvidenceSource, GatewayError, ResilientGateway, RetryPolicy
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

from .observe import ObservingSource, ObservingTrace, _id

Solver = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]
SourceFactory = Callable[[], AbstractAsyncContextManager[EvidenceSource]]
CaseLoader = Callable[[str], dict[str, Any]]
CASE_TOKEN = re.compile(r"\b[A-Za-z0-9]+_[A-Za-z0-9_-]*\d[A-Za-z0-9_-]*\b")


@dataclass
class Thread:
    case_id: str | None = None
    output: dict[str, Any] | None = None


def _text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    return " ".join(getattr(part, "text", "") for part in content or [])


def last_user_text(run_input: RunAgentInput) -> str:
    for message in reversed(run_input.messages):
        if message.role == "user":
            return _text(message).strip()
    return ""


def requested_case(run_input: RunAgentInput, text: str) -> str | None:
    props = run_input.forwarded_props if isinstance(run_input.forwarded_props, dict) else {}
    if props.get("action") == "investigate" and isinstance(props.get("case_id"), str):
        return props["case_id"].strip().upper()
    for token in CASE_TOKEN.findall(text):
        if CASE_ID_PATTERN.fullmatch(token.upper()):
            return token.upper()
    return None


def _leaves(exc: BaseException) -> list[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for inner in exc.exceptions for leaf in _leaves(inner)]
    return [exc]


def text_events(text: str) -> list[BaseEvent]:
    message_id = _id("msg")
    chunks = re.findall(r"\S+\s*", text) or [text]
    size = 6
    return [TextMessageStartEvent(message_id=message_id, role="assistant"),
            *(TextMessageContentEvent(message_id=message_id, delta="".join(chunks[i:i + size]))
              for i in range(0, len(chunks), size)),
            TextMessageEndEvent(message_id=message_id)]


# ---- answers: only from the output already produced ----------------------------------------
def _parties(output: dict[str, Any]) -> str:
    parties = output["root_cause_analysis"]["responsible_parties"]
    return ", ".join(f"{p['party_type']} ({p.get('party_id') or 'không có id'})"
                     for p in parties) or "chưa xác định"


def summary(output: dict[str, Any]) -> str:
    a = output["assessment"]
    money = output["financial_resolution"]["recommended_refund_brl"]
    return (f"Đã điều tra xong {output['case_id']}: {a['primary_issue']} / {a['case_status']} "
            f"(confidence {a['confidence']}). Đề xuất hoàn {money} BRL; bên chịu trách nhiệm: "
            f"{_parties(output)}; dựa trên {len(output['evidence_refs'])} evidence ref. "
            "Bạn có thể hỏi: hoàn bao nhiêu, ai chịu trách nhiệm, bằng chứng nào, nguyên nhân, "
            "xung đột dữ liệu, hành động.")


ANSWERS: list[tuple[re.Pattern[str], Callable[[dict[str, Any]], str]]] = [
    (re.compile(r"hoàn|refund|bao nhiêu|tiền|brl", re.I), lambda o: (
        f"Đề xuất hoàn {o['financial_resolution']['recommended_refund_brl']} BRL"
        + ("".join(f"; {line['reason_code']}: {line['amount_brl']} BRL cho {line['entity_id']}"
                   for line in o["financial_resolution"]["refund_lines"])
           or "; không có dòng hoàn tiền nào.")
    )),
    (re.compile(r"ai |ai$|trách nhiệm|responsible|chịu|lỗi của", re.I),
     lambda o: f"Bên chịu trách nhiệm: {_parties(o)}."),
    (re.compile(r"bằng chứng|evidence|ref|nguồn", re.I), lambda o: (
        f"Kết luận dựa trên {len(o['evidence_refs'])} evidence ref: "
        + ", ".join(o["evidence_refs"]) if o["evidence_refs"]
        else "Output không trích dẫn evidence ref nào.")),
    (re.compile(r"nguyên nhân|cause|vì sao|tại sao|why", re.I), lambda o: (
        "Nguyên nhân theo thứ tự: " + ", ".join(
            f"{c['rank']}. {c['cause_code']}" for c in o["root_cause_analysis"]["ranked_causes"])
        + ".")),
    (re.compile(r"xung đột|conflict|mâu thuẫn", re.I), lambda o: (
        "; ".join(f"{c['field']}: chọn {c['selected_source']} ({c['resolution_code']})"
                  for c in o["data_conflicts"]) or "Không có xung đột dữ liệu.")),
    (re.compile(r"hành động|action|làm gì|bước", re.I), lambda o: (
        "Hành động đề xuất: " + (", ".join(o["resolution_actions"]) or "không có") + ".")),
    (re.compile(r"trạng thái|status|kết luận|issue|vấn đề|tự tin|confidence", re.I), lambda o: (
        f"{o['assessment']['primary_issue']} / {o['assessment']['case_status']}, "
        f"confidence {o['assessment']['confidence']}.")),
]


def answer(question: str, output: dict[str, Any] | None) -> str:
    if output is None:
        return "Thread này chưa có kết quả điều tra. Hãy chọn một case_id để điều tra trước."
    replies = [reply(output) for pattern, reply in ANSWERS if pattern.search(question)]
    if not replies:
        return ("Mình chỉ trả lời từ output của " + output["case_id"]
                + ". Hãy hỏi về: hoàn bao nhiêu, ai chịu trách nhiệm, bằng chứng nào, "
                "nguyên nhân, xung đột dữ liệu, hành động, trạng thái.")
    return " ".join(replies)


# ---- the agent ---------------------------------------------------------------------------------
class AgentService:
    def __init__(
        self,
        *,
        open_source: SourceFactory,
        case_loader: CaseLoader,
        trace_path: Path,
        contracts: Contracts,
        solver: Solver = solve_case,
        policy: RetryPolicy | None = None,
    ) -> None:
        self.open_source = open_source
        self.case_loader = case_loader
        self.trace_path = trace_path
        self.contracts = contracts
        self.solver = solver
        self.policy = policy
        self.threads: dict[str, Thread] = {}

    async def run(self, run_input: RunAgentInput) -> AsyncIterator[BaseEvent]:
        thread = self.threads.setdefault(run_input.thread_id, Thread())
        text = last_user_text(run_input)
        case_id = requested_case(run_input, text)
        yield RunStartedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)
        if case_id is None:
            for event in text_events(answer(text, thread.output)):
                yield event
            yield RunFinishedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)
            return
        finished = False
        async for event in self._investigate(case_id, thread):
            finished = finished or isinstance(event, RunErrorEvent)
            yield event
        if not finished:
            yield RunFinishedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id,
                                   result={"case_id": case_id})

    async def _investigate(self, case_id: str, thread: Thread) -> AsyncIterator[BaseEvent]:
        yield StateSnapshotEvent(snapshot={"status": "running", "case_id": case_id,
                                           "timeline": [], "output": None, "stats": None})
        queue: asyncio.Queue[BaseEvent] = asyncio.Queue()
        task = asyncio.create_task(self._solve(case_id, queue.put_nowait))
        try:
            while True:
                getter = asyncio.ensure_future(queue.get())
                done, _ = await asyncio.wait({task, getter},
                                             return_when=asyncio.FIRST_COMPLETED)
                if getter in done:
                    yield getter.result()
                else:
                    getter.cancel()
                if task in done:
                    break
            while not queue.empty():
                yield queue.get_nowait()
            try:
                output, stats = task.result()
            except Exception as exc:
                message = "; ".join(f"{type(leaf).__name__}: {leaf}" for leaf in _leaves(exc))
                yield StateDeltaEvent(delta=[{"op": "replace", "path": "/status",
                                              "value": "error"}])
                yield RunErrorEvent(message=message[:300], code="SOLVER_ERROR")
                return
        finally:
            if not task.done():
                task.cancel()
        thread.case_id, thread.output = case_id, output
        yield StateDeltaEvent(delta=[
            {"op": "replace", "path": "/output", "value": output},
            {"op": "replace", "path": "/stats", "value": stats},
            {"op": "replace", "path": "/status", "value": "done"},
        ])
        for event in text_events(summary(output)):
            yield event

    async def _solve(self, case_id: str, emit: Callable[[BaseEvent], None]
                     ) -> tuple[dict[str, Any], dict[str, Any]]:
        if not CASE_ID_PATTERN.fullmatch(case_id):
            raise ValueError(f"invalid case_id {case_id!r}")
        case = self.case_loader(case_id)
        async with self.open_source() as raw:
            gateway = ResilientGateway(ObservingSource(raw, emit), self.policy)
            trace = ObservingTrace(TraceWriter(self.trace_path, self.contracts), emit)
            trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
            try:
                output = await self.solver(case, gateway, trace)
            except GatewayError as exc:
                output = insufficient_evidence_output(case_id, reason=f"TOOL_{exc.kind}")
                emit_fallback_trace(trace, case_id, f"TOOL_{exc.kind}")
            finally:
                trace.close_all()
            self.contracts.validate_output(output, f"output of {case_id}")
            if output.get("case_id") != case_id:
                raise ValueError(f"solver returned a mismatched case_id for {case_id}")
            trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
            return output, gateway.stats.as_dict()


def file_case_loader(root: Path) -> CaseLoader:
    def load(case_id: str) -> dict[str, Any]:
        if not CASE_ID_PATTERN.fullmatch(case_id):
            raise ValueError(f"invalid case_id {case_id!r}")
        path = root / "inputs" / f"{case_id}.json"
        if not path.is_file():
            raise ValueError(f"no input for {case_id}")
        return json.loads(path.read_text(encoding="utf-8"))
    return load
