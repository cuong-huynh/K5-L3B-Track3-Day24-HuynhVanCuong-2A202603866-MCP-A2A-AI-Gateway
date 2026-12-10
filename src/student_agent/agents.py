"""Specialist agents. Each agent may only call the MCP tools of its own domain."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .resilience import ResilientGateway
from .trace import TraceWriter

AGENT_TOOLS: dict[str, frozenset[str]] = {
    "order-agent": frozenset({"get_order", "get_order_items"}),
    "payment-agent": frozenset({"get_payments"}),
    "policy-agent": frozenset({"get_policy"}),
}


@dataclass
class Evidence:
    tool: str
    ref: str
    data: dict[str, Any]


@dataclass
class CaseContext:
    """Per-case state shared by the coordinator and its agents; never reused across cases."""

    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    evidence: dict[str, Evidence] = field(default_factory=dict)
    consumed: set[str] = field(default_factory=set)
    failed_tools: list[str] = field(default_factory=list)

    @property
    def cid(self) -> str:
        return self.case["case_id"]

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code)

    async def fetch(self, agent: str, tool: str, key: str, **args: str) -> Evidence | None:
        """Call one tool for ``agent``; ``None`` when the source stayed unreachable."""
        if tool not in AGENT_TOOLS[agent]:
            raise PermissionError(f"{agent} may not call {tool}")
        outcome = await self.gateway.try_call(tool, case_id=self.cid, **args)
        if not outcome.ok or outcome.evidence is None:
            self.failed_tools.append(tool)
            return None
        ev = Evidence(tool, outcome.evidence["evidence_ref"], outcome.evidence["data"])
        self.evidence[key] = ev
        return ev

    def consume(self, agent: str, ev: Evidence | None) -> None:
        """Record that ``agent`` used this evidence to reach its finding."""
        if ev is None or ev.ref in self.consumed:
            return
        self.consumed.add(ev.ref)
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=ev.tool, evidence_refs=[ev.ref])


async def order_agent(ctx: CaseContext, order_id: str, *, with_items: bool) -> str:
    agent = "order-agent"
    ctx.assign(agent, "LOOKUP_ORDER")
    order = await ctx.fetch(agent, "get_order", "order", order_id=order_id)
    if order is None:
        ctx.handoff(agent, "ORDER_UNAVAILABLE")
        return "ORDER_UNAVAILABLE"
    ctx.consume(agent, order)
    if order.data.get("found") is False:
        ctx.handoff(agent, "ORDER_NOT_FOUND")
        return "ORDER_NOT_FOUND"
    if with_items:
        items = await ctx.fetch(agent, "get_order_items", "items", order_id=order_id)
        ctx.consume(agent, items)
    ctx.handoff(agent, "ORDER_FOUND")
    return "ORDER_FOUND"


async def payment_agent(ctx: CaseContext, order_id: str) -> str:
    agent = "payment-agent"
    ctx.assign(agent, "CHECK_PAYMENTS")
    payments = await ctx.fetch(agent, "get_payments", "payments", order_id=order_id)
    if payments is None:
        ctx.handoff(agent, "PAYMENTS_UNAVAILABLE")
        return "PAYMENTS_UNAVAILABLE"
    ctx.consume(agent, payments)
    captures = [p for p in payments.data.get("payments", []) if p.get("status") == "captured"]
    code = "NO_CAPTURE" if not captures else f"CAPTURES_{len(captures)}"
    ctx.handoff(agent, code)
    return code


async def policy_agent(ctx: CaseContext, topic: str) -> Evidence | None:
    agent = "policy-agent"
    ctx.assign(agent, f"LOOKUP_POLICY_{topic.upper()}")
    policy = await ctx.fetch(agent, "get_policy", f"policy:{topic}", topic=topic)
    if policy is None:
        ctx.handoff(agent, "POLICY_UNAVAILABLE")
        return None
    ctx.consume(agent, policy)
    ctx.trace.emit(case_id=ctx.cid, event_type="policy_decided", actor=agent,
                   decision_code=f"POLICY_{topic.upper()}", evidence_refs=[policy.ref])
    ctx.handoff(agent, f"POLICY_{topic.upper()}_FOUND")
    return policy
