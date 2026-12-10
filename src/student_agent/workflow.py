from __future__ import annotations

from typing import Any

from .agents import CaseContext, order_agent, payment_agent, policy_agent
from .resilience import ResilientGateway
from .rules import (
    Decision,
    decide_canceled_or_unavailable,
    decide_payment,
    insufficient,
    read_claim,
)
from .trace import TraceWriter


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinator: route the case to specialist agents, decide by rules, then build output."""
    ctx = CaseContext(case, gateway, trace)
    order_ids = case.get("referenced_order_ids") or []
    if not order_ids:
        return build_output(ctx, insufficient([], "NO_ORDER_REFERENCED"))
    order_id = order_ids[0]
    claims = read_claim(case.get("customer_message", ""))

    order_code = await order_agent(ctx, order_id, with_items=False)
    if order_code == "ORDER_NOT_FOUND":
        return build_output(ctx, insufficient(["order"], "ORDER_NOT_FOUND"))
    if order_code != "ORDER_FOUND":
        return build_output(ctx, insufficient([], "ORDER_SOURCE_UNAVAILABLE"))

    status = ctx.evidence["order"].data.get("order_status")
    if status in ("canceled", "unavailable"):
        if status == "unavailable":
            await order_agent_items(ctx, order_id)
        await payment_agent(ctx, order_id)
        await policy_agent(ctx, "refund")
        decision = decide_canceled_or_unavailable(ctx, order_id, status)
    elif "payment" in claims:
        await order_agent_items(ctx, order_id)
        await payment_agent(ctx, order_id)
        await policy_agent(ctx, "payments")
        decision = decide_payment(ctx)
    else:
        decision = insufficient(["order"], "ROUTE_NOT_IMPLEMENTED")
    return build_output(ctx, decision)


async def order_agent_items(ctx: CaseContext, order_id: str) -> None:
    """Second order-agent task: items (prices, freight, sellers, shipping limits)."""
    agent = "order-agent"
    ctx.assign(agent, "LOOKUP_ITEMS")
    items = await ctx.fetch(agent, "get_order_items", "items", order_id=order_id)
    ctx.consume(agent, items)
    ctx.handoff(agent, "ITEMS_FOUND" if items else "ITEMS_UNAVAILABLE")


def build_output(ctx: CaseContext, decision: Decision) -> dict[str, Any]:
    cited = [ctx.evidence[key] for key in decision.cite if key in ctx.evidence]
    refs = list(dict.fromkeys(ev.ref for ev in cited))
    order = ctx.evidence.get("order")
    items = ctx.evidence.get("items") if "items" in decision.cite else None
    payments = ctx.evidence.get("payments") if "payments" in decision.cite else None

    order_ids = []
    if order and order.data.get("found") is not False:
        order_ids = [order.data["order_id"]]
    item_list = items.data.get("items", []) if items else []
    payment_refs = [p["payment_reference"] for p in payments.data.get("payments", [])] if (
        payments) else []
    refund_total = round(sum(line["amount_brl"] for line in decision.refund_lines), 2)
    return {
        "schema_version": "day24-l3a-output-v2",
        "case_id": ctx.cid,
        "assessment": {
            "primary_issue": decision.primary_issue,
            "case_status": decision.case_status,
            "confidence": decision.confidence,
        },
        "affected_entities": {
            "order_ids": order_ids,
            "item_ids": list(dict.fromkeys(i["item_id"] for i in item_list)),
            "seller_ids": list(dict.fromkeys(i["seller_id"] for i in item_list)),
            "payment_references": list(dict.fromkeys(payment_refs)),
            "shipment_ids": [],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": code, "rank": rank}
                              for rank, code in enumerate(decision.causes, start=1)],
            "responsible_parties": decision.parties,
        },
        "evidence_refs": refs,
        "data_conflicts": decision.conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": refund_total,
            "refund_lines": decision.refund_lines,
        },
        "resolution_actions": decision.actions,
    }
