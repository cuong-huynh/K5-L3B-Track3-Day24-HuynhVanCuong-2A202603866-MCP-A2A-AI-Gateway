from __future__ import annotations

from typing import Any

from .agents import (
    CaseContext,
    items_agent,
    order_agent,
    payment_agent,
    policy_agent,
    refund_agent,
    shipment_agent,
)
from .resilience import ResilientGateway
from .rules import (
    Decision,
    decide_canceled_or_unavailable,
    decide_delivery,
    decide_payment,
    decide_refund,
    insufficient,
    parse_time,
    read_claim,
)
from .trace import TraceWriter
from .verifier import verify


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinator: route the case to specialist agents, decide by rules, verify, output."""
    ctx = CaseContext(case, gateway, trace)
    order_ids = case.get("referenced_order_ids") or []
    if not order_ids:
        return verify(ctx, build_output(ctx, insufficient([], "NO_ORDER_REFERENCED")))
    order_id = order_ids[0]

    order_code = await order_agent(ctx, order_id)
    if order_code == "ORDER_NOT_FOUND":
        return verify(ctx, build_output(ctx, insufficient(["order"], "ORDER_NOT_FOUND")))
    decision = insufficient([], "ORDER_SOURCE_UNAVAILABLE")
    if order_code == "ORDER_FOUND":
        decision = await route(ctx, order_id)
    ctx.raise_if_failed()
    return verify(ctx, build_output(ctx, decision))


async def route(ctx: CaseContext, order_id: str) -> Decision:
    """Pick specialists from the order status first, then from the customer's claim."""
    status = ctx.evidence["order"].data.get("order_status")
    claims = read_claim(ctx.case.get("customer_message", ""))

    if status in ("canceled", "unavailable"):
        refund_code = await refund_agent(ctx, order_id)
        if refund_code not in ("NO_REFUND_RECORD", "REFUNDS_UNAVAILABLE"):
            await policy_agent(ctx, "refund_sla")
            return decide_refund(ctx)
        if status == "unavailable":
            await items_agent(ctx, order_id)
        await payment_agent(ctx, order_id)
        await policy_agent(ctx, "refund")
        return decide_canceled_or_unavailable(ctx, order_id, status)

    if "payment" in claims:
        await items_agent(ctx, order_id)
        await payment_agent(ctx, order_id)
        await policy_agent(ctx, "payments")
        return decide_payment(ctx)

    if claims & {"late", "not_received"}:
        return await delivery_route(ctx, order_id)

    return insufficient(["order"], "CLAIM_NOT_RECOGNISED")


async def delivery_route(ctx: CaseContext, order_id: str) -> Decision:
    shipment_code = await shipment_agent(ctx, order_id)
    await policy_agent(ctx, "late_delivery")
    if shipment_code == "SHIPMENT_DELIVERED":
        order = ctx.evidence["order"].data
        shipment = ctx.evidence["shipment"].data
        recorded = order.get("order_delivered_customer_date")
        if recorded and recorded != shipment["delivered_at"]:
            await policy_agent(ctx, "data_sources")
        delivered = parse_time(shipment["delivered_at"])
        estimated = parse_time(order.get("order_estimated_delivery_date")
                               or shipment.get("estimated_delivery_date"))
        if delivered and estimated and delivered.date() > estimated.date():
            await items_agent(ctx, order_id)
    return decide_delivery(ctx, order_id)


def build_output(ctx: CaseContext, decision: Decision) -> dict[str, Any]:
    cited = [ctx.evidence[key] for key in decision.cite if key in ctx.evidence]
    refs = list(dict.fromkeys(ev.ref for ev in cited))
    order = ctx.evidence.get("order")
    items = ctx.evidence.get("items") if "items" in decision.cite else None
    payments = ctx.evidence.get("payments") if "payments" in decision.cite else None
    shipment = ctx.evidence.get("shipment") if "shipment" in decision.cite else None
    refunds = ctx.evidence.get("refunds") if "refunds" in decision.cite else None

    order_ids = []
    if order and order.data.get("found") is not False:
        order_ids = [order.data["order_id"]]
    item_list = items.data.get("items", []) if items else []
    payment_refs = [p["payment_reference"] for p in payments.data.get("payments", [])] if (
        payments) else []
    if refunds:
        payment_refs += [r["payment_reference"] for r in refunds.data.get("refunds", [])
                         if r.get("payment_reference")]
    shipment_ids = [shipment.data["shipment_id"]] if (
        shipment and shipment.data.get("shipment_id")) else []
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
            "shipment_ids": shipment_ids,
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
