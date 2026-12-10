"""Rule-based claim reading and business decisions; amounts follow the get_policy texts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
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
LOW = 0.3


def read_claim(message: str) -> set[str]:
    """Customer claim categories; only routes work, never decides the outcome."""
    return {name for name, pattern in CLAIM_PATTERNS.items() if pattern.search(message or "")}


def money(value: float) -> float:
    return round(float(value) + 1e-9, 2)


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
