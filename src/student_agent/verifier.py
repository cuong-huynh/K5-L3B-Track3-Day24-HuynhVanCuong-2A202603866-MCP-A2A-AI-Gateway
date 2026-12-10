"""Verifier: calls no tool; checks invariants of the draft output and downgrades on failure."""

from __future__ import annotations

from typing import Any

from .agents import CaseContext

DOWNGRADE_CONFIDENCE = 0.3


def check(ctx: CaseContext, output: dict[str, Any]) -> list[str]:
    """Return the codes of every failed invariant (empty list = PASS)."""
    problems: list[str] = []
    assessment = output["assessment"]
    finance = output["financial_resolution"]
    entities = output["affected_entities"]
    lines = finance["refund_lines"]
    total = round(sum(line["amount_brl"] for line in lines), 2)

    if round(finance["recommended_refund_brl"], 2) != total:
        problems.append("REFUND_TOTAL_MISMATCH")
    if any(line["amount_brl"] <= 0 for line in lines):
        problems.append("NON_POSITIVE_REFUND_LINE")
    if assessment["case_status"] == "no_action" and total > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if assessment["case_status"] == "action_required" and not output["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if assessment["primary_issue"] == "insufficient_evidence" and (
        total > 0 or assessment["confidence"] > DOWNGRADE_CONFIDENCE
    ):
        problems.append("INSUFFICIENT_EVIDENCE_NOT_CONSERVATIVE")
    if not 0 <= assessment["confidence"] <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")

    received_refs = {ev.ref for ev in ctx.evidence.values()}
    if any(ref not in received_refs or ref not in ctx.consumed for ref in output["evidence_refs"]):
        problems.append("REF_NOT_FROM_THIS_CASE")
    if not set(entities["order_ids"]) <= set(ctx.case.get("referenced_order_ids") or []):
        problems.append("ORDER_OUT_OF_SCOPE")

    refund_ids = set()
    refunds = ctx.evidence.get("refunds")
    if refunds is not None:
        refund_ids = {r["refund_id"] for r in refunds.data.get("refunds", [])}
    known = set(entities["order_ids"]) | set(entities["payment_references"]) | refund_ids
    if any(line["entity_id"] not in known for line in lines):
        problems.append("REFUND_ENTITY_UNKNOWN")
    for party in output["root_cause_analysis"]["responsible_parties"]:
        if party["party_type"] == "seller" and party["party_id"] not in entities["seller_ids"]:
            problems.append("SELLER_NOT_IN_ENTITIES")
    if assessment["primary_issue"] != "insufficient_evidence" and not output["evidence_refs"]:
        problems.append("CONCLUSION_WITHOUT_EVIDENCE")
    return problems


def verify(ctx: CaseContext, output: dict[str, Any]) -> dict[str, Any]:
    ctx.assign("verifier", "VERIFY_OUTPUT")
    problems = check(ctx, output)
    if problems:
        output = downgrade(output, problems)
    ctx.trace.emit(
        case_id=ctx.cid, event_type="verification_completed", actor="verifier",
        target="coordinator",
        decision_code="PASS" if not problems else f"DOWNGRADED_{problems[0]}"[:80],
        evidence_refs=output["evidence_refs"][:20] or None,
        attributes={"checks_failed": len(problems)},
    )
    return output


def downgrade(output: dict[str, Any], problems: list[str]) -> dict[str, Any]:
    """Lower the conclusion instead of patching it: no refund, manual review, low confidence."""
    output = dict(output)
    output["assessment"] = {
        "primary_issue": "insufficient_evidence",
        "case_status": "needs_investigation",
        "confidence": DOWNGRADE_CONFIDENCE,
    }
    output["root_cause_analysis"] = {
        "ranked_causes": [{"cause_code": f"VERIFIER_{problems[0]}"[:80], "rank": 1}],
        "responsible_parties": [{"party_type": "unknown", "party_id": None}],
    }
    output["financial_resolution"] = {"currency": "BRL", "recommended_refund_brl": 0,
                                      "refund_lines": []}
    output["resolution_actions"] = ["ESCALATE_TO_MANUAL_REVIEW"]
    return output
