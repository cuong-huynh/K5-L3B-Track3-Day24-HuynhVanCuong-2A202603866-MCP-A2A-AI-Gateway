"""AG-UI stream: ordering rules, state reconstruction, follow-up chat, solver failure."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from advanced.agui.service import AgentService
from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from mcp import Client

from evidence_mock.server import EvidenceService, build_server
from evidence_mock.world import WORLD_VERSION, World
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import EvidenceGateway
from student_agent.resilience import RetryPolicy

ROOT = Path(__file__).resolve().parents[2]
CASE = "L3A_MOCK_901"
ORDER = "o_canceled_1"
WORKFLOW_EVENTS = {"task_assigned", "tool_result_consumed", "handoff", "policy_decided",
                   "verification_completed"}


def tiny_world() -> dict[str, Any]:
    return {
        "world_version": WORLD_VERSION,
        "orders": {ORDER: {"order_id": ORDER, "customer_id": "c1", "order_status": "canceled",
                           "order_purchase_timestamp": "2018-01-01T10:00:00Z"}},
        "items": {ORDER: [{"item_id": f"{ORDER}#1", "product_id": "p1", "seller_id": "s1",
                           "price": 50.0, "freight_value": 6.47,
                           "shipping_limit_date": "2018-01-05T10:00:00Z"}]},
        "payments": {ORDER: [{"payment_reference": "pay_1", "payment_sequential": 1,
                              "payment_type": "credit_card", "payment_value": 56.47,
                              "status": "captured", "authorization_id": "auth_1"}]},
        "shipments": {}, "refunds": {},
        "sellers": {"s1": {"seller_id": "s1"}}, "customers": {"c1": {"customer_id": "c1"}},
        "products": {"p1": {"product_id": "p1"}},
        "policies": {"refund": {"canceled_or_unavailable_after_payment": "refund_full"}},
        "case_scopes": {CASE: {"order_ids": [ORDER]}},
    }


CASE_INPUT = {"case_id": CASE, "channel": "email", "received_at": "2018-01-02T10:00:00Z",
              "customer_id": "c1", "referenced_order_ids": [ORDER],
              "customer_message": f"My order {ORDER} was canceled but I was charged."}


def make_service(tmp_path: Path, *, fault_rate: float = 0.0, solver: Any = None) -> AgentService:
    contracts = Contracts(ROOT / "contracts" / "schemas")
    evidence = EvidenceService(World(tiny_world()), None, fault_rate=fault_rate, seed=7)

    @asynccontextmanager
    async def open_source() -> AsyncIterator[EvidenceGateway]:
        async with Client(build_server(evidence)) as client:
            yield EvidenceGateway(client, contracts)  # type: ignore[arg-type]

    kwargs: dict[str, Any] = {"solver": solver} if solver else {}
    return AgentService(open_source=open_source, case_loader=lambda _: dict(CASE_INPUT),
                        trace_path=tmp_path / "traces" / "agui-trace.jsonl", contracts=contracts,
                        policy=RetryPolicy(max_attempts=4, base_delay=0.001), **kwargs)


def run_input(thread: str, text: str, props: dict[str, Any] | None = None) -> RunAgentInput:
    return RunAgentInput.model_validate({
        "threadId": thread, "runId": f"run_{text[:8]}", "state": {}, "tools": [], "context": [],
        "messages": [{"id": "u1", "role": "user", "content": text}],
        "forwardedProps": props or {},
    })


def collect(service: AgentService, *inputs: RunAgentInput) -> list[list[dict[str, Any]]]:
    """Run through the SSE encoder and parse it back, exactly like the frontend does."""
    encoder = EventEncoder()

    async def one(item: RunAgentInput) -> list[dict[str, Any]]:
        frames = [encoder.encode(event) async for event in service.run(item)]
        return [json.loads(frame.removeprefix("data: ").strip()) for frame in frames]

    async def main() -> list[list[dict[str, Any]]]:
        return [await one(item) for item in inputs]

    return asyncio.run(main())


def investigate(thread: str = "t1") -> RunAgentInput:
    return run_input(thread, f"Điều tra {CASE}", {"action": "investigate", "case_id": CASE})


def assert_ordering(events: list[dict[str, Any]]) -> None:
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED"
    assert types[-1] in ("RUN_FINISHED", "RUN_ERROR")
    assert types.count("RUN_FINISHED") + types.count("RUN_ERROR") == 1
    open_text: str | None = None
    calls: dict[str, list[str]] = {}
    steps: list[str] = []
    for event in events:
        kind = event["type"]
        if kind == "TEXT_MESSAGE_START":
            assert open_text is None
            open_text = event["messageId"]
        elif kind == "TEXT_MESSAGE_CONTENT":
            assert event["messageId"] == open_text and event["delta"]
        elif kind == "TEXT_MESSAGE_END":
            assert event["messageId"] == open_text
            open_text = None
        elif kind.startswith("TOOL_CALL_"):
            calls.setdefault(event["toolCallId"], []).append(kind.removeprefix("TOOL_CALL_"))
        elif kind == "STEP_STARTED":
            steps.append(event["stepName"])
        elif kind == "STEP_FINISHED":
            assert event["stepName"] in steps
            steps.remove(event["stepName"])
    assert open_text is None
    assert not steps, f"unfinished steps {steps}"
    assert calls and all(seq == ["START", "ARGS", "END", "RESULT"] for seq in calls.values())
    for event in events:
        if event["type"] == "TOOL_CALL_RESULT":
            assert set(json.loads(event["content"])) <= {
                "attempt", "ok", "evidence_ref", "domain", "found", "error"}


def apply_patch(doc: Any, ops: list[dict[str, Any]]) -> Any:
    for op in ops:
        keys = op["path"].split("/")[1:]
        parent = doc
        for key in keys[:-1]:
            parent = parent[int(key)] if isinstance(parent, list) else parent[key]
        last = keys[-1]
        if isinstance(parent, list) and op["op"] == "add":
            parent.insert(len(parent) if last == "-" else int(last), op["value"])
        elif op["op"] in ("add", "replace"):
            parent[int(last) if isinstance(parent, list) else last] = op["value"]
    return doc


@pytest.mark.parametrize("fault_rate", [0.0, 0.4])
def test_investigation_follows_ordering_rules(tmp_path: Path, fault_rate: float) -> None:
    (events,) = collect(make_service(tmp_path, fault_rate=fault_rate), investigate())
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    results = [json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"]
    if fault_rate:
        assert any(not r["ok"] for r in results) and any(r["attempt"] > 1 for r in results)
    payload = json.dumps(events)
    assert "customer_message" not in payload and "payment_value" not in payload
    trace = (tmp_path / "traces" / "agui-trace.jsonl").read_text().splitlines()
    assert trace and all(json.loads(line)["case_id"] == CASE for line in trace)


def test_state_snapshot_plus_deltas_rebuilds_final_state(tmp_path: Path) -> None:
    (events,) = collect(make_service(tmp_path), investigate())
    state: Any = None
    for event in events:
        if event["type"] == "STATE_SNAPSHOT":
            state = event["snapshot"]
        elif event["type"] == "STATE_DELTA":
            state = apply_patch(state, event["delta"])
    assert state["status"] == "done"
    assert state["output"]["case_id"] == CASE
    assert state["output"]["financial_resolution"]["recommended_refund_brl"] == 56.47
    assert {e["event_type"] for e in state["timeline"]} >= WORKFLOW_EVENTS
    assert state["stats"]["requests"] >= 4


def test_follow_up_question_is_answered_from_output(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    _, refund, who, other_thread = collect(
        service, investigate("t1"), run_input("t1", "Hoàn bao nhiêu?"),
        run_input("t1", "Ai chịu trách nhiệm?"), run_input("t2", "Hoàn bao nhiêu?"))

    def reply(events: list[dict[str, Any]]) -> str:
        assert_text_only(events)
        return "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")

    assert "56.47" in reply(refund) and "FULL_REFUND_CAPTURED_AMOUNT" in reply(refund)
    assert "platform" in reply(who)
    assert "chưa có kết quả" in reply(other_thread)


def assert_text_only(events: list[dict[str, Any]]) -> None:
    assert [e["type"] for e in events] == ["RUN_STARTED", "TEXT_MESSAGE_START",
                                           *["TEXT_MESSAGE_CONTENT"] * (len(events) - 4),
                                           "TEXT_MESSAGE_END", "RUN_FINISHED"]


def test_solver_failure_ends_with_run_error(tmp_path: Path) -> None:
    async def broken(case: dict[str, Any], gateway: Any, trace: Any) -> dict[str, Any]:
        trace.emit(case_id=case["case_id"], event_type="task_assigned", actor="coordinator",
                   target="order-agent", decision_code="LOOKUP_ORDER")
        await gateway.call("get_order", case_id=case["case_id"], order_id=ORDER)
        raise NotImplementedError("solve_case is not implemented")

    (events,) = collect(make_service(tmp_path, solver=broken), investigate())
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_ERROR"
    assert "NotImplementedError" in events[-1]["message"]
    assert "RUN_FINISHED" not in [e["type"] for e in events]
