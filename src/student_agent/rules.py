"""Rule-based claim reading and business decisions; amounts follow the get_policy texts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .agents import CaseContext

CLAIM_PATTERNS: dict[str, re.Pattern[str]] = {
    "payment": re.compile(
        r"charged twice|same charge twice|double charge|more than one charge|several payments"
        r"|charged more than|does not match|amount taken|wrong with the payment",
        re.IGNORECASE,
    ),
    "late": re.compile(r"\blate\b|after the promised date", re.IGNORECASE),
    "not_received": re.compile(r"never received", re.IGNORECASE),
    "refund": re.compile(r"refund for canceled|received my refund", re.IGNORECASE),
}

HIGH = 0.9
CONFLICT = 0.85
LOW = 0.3
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def read_claim(message: str) -> set[str]:
    """Customer claim categories; only routes work, never decides the outcome."""
    return {name for name, pattern in CLAIM_PATTERNS.items() if pattern.search(message or "")}


def money(value: float) -> float:
    return round(float(value) + 1e-9, 2)


def parse_time(value: str | None) -> datetime | None:
    """Gateway timestamps (``YYYY-MM-DD HH:MM:SS``) or case ISO timestamps (``...T...Z``)."""
    if not value:
        return None
    text = value.replace("T", " ").rstrip("Z")[:19]
    return datetime.strptime(text, TIME_FORMAT)


@dataclass
class Decision:
    primary_issue: str
    case_status: str
    confidence: float
    causes: list[str]
    parties: list[dict[str, Any]] = field(default_factory=list)
    refund_lines: list[dict[str, Any]] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    cite: list[str] = field(default_factory=list)  # evidence keys in CaseContext.evidence
    conflicts: list[dict[str, Any]] = field(default_factory=list)


def insufficient(cite: list[str], cause: str, status: str = "needs_investigation") -> Decision:
    return Decision("insufficient_evidence", status, LOW, [cause],
                    parties=[{"party_type": "unknown", "party_id": None}],
                    actions=["ESCALATE_TO_MANUAL_REVIEW"], cite=cite)


def captures_of(ctx: CaseContext) -> list[dict[str, Any]]:
    payments = ctx.evidence.get("payments")
    if payments is None:
        return []
    return [p for p in payments.data.get("payments", []) if p.get("status") == "captured"]


def items_of(ctx: CaseContext) -> list[dict[str, Any]]:
    items = ctx.evidence.get("items")
    return list(items.data.get("items", [])) if items else []


def decide_canceled_or_unavailable(ctx: CaseContext, order_id: str, status: str) -> Decision:
    captures = captures_of(ctx)
    issue = "canceled_order_paid" if status == "canceled" else "unavailable_order_paid"
    cite = ["order", "payments", "policy:refund"]
    if status == "unavailable":
        cite.insert(1, "items")
    if "policy:refund" not in ctx.evidence or "payments" not in ctx.evidence:
        return insufficient([k for k in cite if k in ctx.evidence], "SOURCE_UNAVAILABLE")
    if not captures:
        return insufficient(cite, "NO_CAPTURE_FOUND")
    total = money(sum(p["payment_value"] for p in captures))
    cause = "CANCELED_AFTER_CAPTURE" if status == "canceled" else "ITEM_UNAVAILABLE_AFTER_CAPTURE"
    return Decision(
        issue, "action_required", HIGH, [cause],
        parties=[{"party_type": "platform", "party_id": None}],
        refund_lines=[{"reason_code": "FULL_REFUND_CAPTURED_AMOUNT", "amount_brl": total,
                       "entity_id": order_id}],
        actions=["REFUND_FULL_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"],
        cite=cite,
    )


def decide_payment(ctx: CaseContext) -> Decision:
    cite = ["order", "items", "payments", "policy:payments"]
    if any(key not in ctx.evidence for key in cite):
        return insufficient([k for k in cite if k in ctx.evidence], "SOURCE_UNAVAILABLE")
    captures = captures_of(ctx)
    items = items_of(ctx)
    expected = money(sum(i["price"] + i["freight_value"] for i in items))
    total = money(sum(p["payment_value"] for p in captures))

    seen: dict[tuple[str, float], dict[str, Any]] = {}
    duplicates: list[dict[str, Any]] = []
    for capture in sorted(captures, key=lambda p: p.get("payment_sequential", 0)):
        key = (capture["authorization_id"], money(capture["payment_value"]))
        if key in seen:
            duplicates.append(capture)
        else:
            seen[key] = capture
    if duplicates:
        lines = [{"reason_code": "DUPLICATE_CAPTURE_REFUND",
                  "amount_brl": money(p["payment_value"]),
                  "entity_id": p["payment_reference"]} for p in duplicates]
        return Decision(
            "duplicate_charge", "action_required", HIGH, ["DUPLICATE_CAPTURE"],
            parties=[{"party_type": "payment_provider", "party_id": None}],
            refund_lines=lines, actions=["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"],
            cite=cite,
        )
    if items and total > expected + 0.005:
        target = captures[0]["payment_reference"] if len(captures) == 1 else ctx.case[
            "referenced_order_ids"][0]
        return Decision(
            "payment_mismatch", "action_required", HIGH, ["OVERCHARGE"],
            parties=[{"party_type": "platform", "party_id": None}],
            refund_lines=[{"reason_code": "OVERCHARGE_DIFFERENCE",
                           "amount_brl": money(total - expected), "entity_id": target}],
            actions=["REFUND_OVERCHARGE_DIFFERENCE", "NOTIFY_CUSTOMER"],
            cite=cite,
        )
    if items and len(captures) > 1 and abs(total - expected) <= 0.005:
        return Decision("valid_split_payment", "no_action", HIGH, ["VALID_SPLIT_PAYMENT"],
                        actions=["INFORM_CUSTOMER"], cite=cite)
    if items and len(captures) == 1 and abs(total - expected) <= 0.005:
        return Decision("unsupported_claim", "no_action", 0.8, ["PAYMENT_MATCHES_ORDER_TOTAL"],
                        actions=["INFORM_CUSTOMER"], cite=cite)
    return insufficient(cite, "PAYMENT_TOTAL_UNEXPLAINED")


def decide_refund(ctx: CaseContext) -> Decision:
    """Existing refund record: failed -> re-issue; pending within SLA -> inform only."""
    cite = ["order", "refunds", "policy:refund_sla"]
    if any(key not in ctx.evidence for key in cite):
        return insufficient([k for k in cite if k in ctx.evidence], "SOURCE_UNAVAILABLE")
    refund = ctx.evidence["refunds"].data["refunds"][-1]
    status = str(refund.get("status", "")).lower()
    if status == "failed":
        causes = ["REFUND_PROVIDER_FAILURE"]
        reason = re.sub(r"[^A-Z0-9_]", "_", str(refund.get("failure_reason") or "").upper())
        if len(reason) >= 3 and reason[0].isalpha():
            causes.append(reason)
        return Decision(
            "refund_failed", "action_required", HIGH, causes,
            parties=[{"party_type": "payment_provider", "party_id": None}],
            refund_lines=[{"reason_code": "REISSUE_FAILED_REFUND",
                           "amount_brl": money(refund["amount"]),
                           "entity_id": refund["refund_id"]}],
            actions=["REISSUE_REFUND", "NOTIFY_CUSTOMER"],
            cite=cite,
        )
    if status == "pending":
        received = parse_time(ctx.case.get("received_at"))
        expected_by = parse_time(refund.get("expected_by"))
        if received and expected_by and received <= expected_by:
            return Decision("refund_pending", "no_action", HIGH, ["REFUND_WITHIN_SLA"],
                            actions=["INFORM_CUSTOMER_EXPECTED_DATE"], cite=cite)
        return Decision("refund_pending", "needs_investigation", 0.5, ["REFUND_PAST_SLA"],
                        parties=[{"party_type": "payment_provider", "party_id": None}],
                        actions=["ESCALATE_TO_PAYMENT_PROVIDER"], cite=cite)
    return insufficient(cite, "REFUND_STATUS_UNKNOWN")


def decide_delivery(ctx: CaseContext, order_id: str) -> Decision:
    """Late or not, by calendar day; responsibility by handoff datetime vs shipping limit."""
    order = ctx.evidence.get("order")
    shipment = ctx.evidence.get("shipment")
    policy = ctx.evidence.get("policy:late_delivery")
    if order is None or shipment is None or policy is None:
        present = [k for k in ("order", "shipment", "policy:late_delivery") if k in ctx.evidence]
        return insufficient(present, "SOURCE_UNAVAILABLE")
    if shipment.data.get("found") is False or not shipment.data.get("delivered_at"):
        return insufficient(["order", "shipment"], "DELIVERY_NOT_CONFIRMED")

    conflicts: list[dict[str, Any]] = []
    cite_extra: list[str] = []
    order_delivered = order.data.get("order_delivered_customer_date")
    delivered = shipment.data["delivered_at"]
    if order_delivered and order_delivered != delivered:
        selected = "shipment" if "policy:data_sources" in ctx.evidence else None
        conflicts.append({
            "field": "delivered_at",
            "sources": ["order.order_delivered_customer_date", "shipment.delivered_at"],
            "selected_source": "shipment.delivered_at" if selected else None,
            "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE" if selected
            else "UNRESOLVED_NO_POLICY",
        })
        cite_extra.append("policy:data_sources")
        if not selected:
            return insufficient(["order", "shipment"], "DELIVERY_DATE_CONFLICT_UNRESOLVED")
    estimated = order.data.get("order_estimated_delivery_date") or shipment.data.get(
        "estimated_delivery_date")
    delivered_at, estimated_at = parse_time(delivered), parse_time(estimated)
    if delivered_at is None or estimated_at is None:
        return insufficient(["order", "shipment"], "DELIVERY_DATES_MISSING")
    confidence = CONFLICT if conflicts else HIGH

    if delivered_at.date() <= estimated_at.date():
        return Decision(
            "unsupported_claim", "no_action", confidence, ["DELIVERED_ON_TIME"],
            actions=["INFORM_CUSTOMER"],
            cite=["order", "shipment", "policy:late_delivery", *cite_extra],
            conflicts=conflicts,
        )

    items = items_of(ctx)
    if "items" not in ctx.evidence or not items:
        return insufficient(["order", "shipment"], "ITEMS_UNAVAILABLE")
    handed = parse_time(shipment.data.get("handed_to_carrier_at"))
    limits = [(parse_time(i["shipping_limit_date"]), i) for i in items if i.get(
        "shipping_limit_date")]
    if handed is None or not limits:
        return insufficient(["order", "shipment", "items"], "HANDOFF_DATES_MISSING")
    latest_limit = max(limit for limit, _ in limits)
    freight = money(sum(i["freight_value"] for i in items))
    line = {"reason_code": "LATE_DELIVERY_FREIGHT_REFUND", "amount_brl": freight,
            "entity_id": order_id}
    cite = ["order", "items", "shipment", "policy:late_delivery", *cite_extra]
    if handed > latest_limit:
        sellers = list(dict.fromkeys(i["seller_id"] for limit, i in limits if handed > limit))
        return Decision(
            "late_delivery_seller", "action_required", confidence, ["SELLER_LATE_HANDOFF"],
            parties=[{"party_type": "seller", "party_id": s} for s in sellers],
            refund_lines=[line], actions=["REFUND_FREIGHT", "NOTIFY_SELLER"],
            cite=cite, conflicts=conflicts,
        )
    return Decision(
        "late_delivery_logistics", "action_required", confidence, ["CARRIER_DELAY"],
        parties=[{"party_type": "logistics_provider",
                  "party_id": shipment.data.get("carrier_id")}],
        refund_lines=[line], actions=["REFUND_FREIGHT", "ESCALATE_TO_CARRIER"],
        cite=cite, conflicts=conflicts,
    )
