from __future__ import annotations

from typing import Any

from .resilience import ResilientGateway
from .trace import TraceWriter


async def probe_case(case: dict[str, Any], gateway: ResilientGateway) -> dict[str, Any]:
    """CP2 exploration: fetch the core evidence of one case and return the raw data."""
    cid = case["case_id"]
    order_ids = case.get("referenced_order_ids") or []
    if not order_ids:
        return {"case_id": cid, "order_ids": []}
    order_id = order_ids[0]
    result: dict[str, Any] = {"case_id": cid, "order_id": order_id}
    for tool in ("get_order", "get_payments", "get_shipment"):
        evidence = await gateway.call(tool, case_id=cid, order_id=order_id)
        result[tool] = {"evidence_ref": evidence["evidence_ref"], "data": evidence["data"]}
    return result


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Implement the L3A coordinator and specialist-agent workflow here."""
    del case, gateway, trace
    raise NotImplementedError("Implement the L3A multi-agent workflow in solve_case()")
