"""case-review MCP Apps server, tested with the in-process MCP client."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from advanced.case_review.server import UI_URI, build_server
from mcp import Client

CASE = "L3A_MOCK_042"
LINKED = "ev_MOCK_linked_order_ref_0000000000"
UNLINKED = "ev_MOCK_never_consumed_ref_00000000"


def _event(event_type: str, actor: str, **extra: Any) -> str:
    return json.dumps({"schema_version": "day24-trace-event-v1", "event_id": "evt_x",
                       "case_id": CASE, "event_type": event_type,
                       "occurred_at": "2026-12-10T07:00:00Z", "actor": actor, **extra})


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    (tmp_path / ".env").write_text("MCP_API_KEY=sk-team-secret_should_never_leak\n")
    output = {
        "schema_version": "day24-l3a-output-v2", "case_id": CASE,
        "assessment": {"primary_issue": "canceled_order_paid", "case_status": "action_required",
                       "confidence": 0.9},
        "affected_entities": {"order_ids": ["o1"], "item_ids": [], "seller_ids": [],
                              "payment_references": ["pay1"], "shipment_ids": []},
        "root_cause_analysis": {"ranked_causes": [{"cause_code": "CANCELED_AFTER_CAPTURE",
                                                   "rank": 1}],
                                "responsible_parties": [{"party_type": "platform",
                                                         "party_id": None}]},
        "evidence_refs": [LINKED, UNLINKED],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 12.0,
                                 "refund_lines": [{"reason_code": "FULL_REFUND_CAPTURED_AMOUNT",
                                                   "amount_brl": 12.0, "entity_id": "o1"}]},
        "resolution_actions": ["REFUND_FULL_CAPTURED_AMOUNT"],
    }
    (tmp_path / "outputs" / f"{CASE}.json").write_text(json.dumps(output))
    (tmp_path / "traces" / "trace.jsonl").write_text("\n".join([
        _event("case_received", "coordinator"),
        _event("task_assigned", "coordinator", target="order-agent",
               decision_code="LOOKUP_ORDER"),
        _event("tool_result_consumed", "order-agent", tool_name="get_order",
               evidence_refs=[LINKED]),
        _event("handoff", "order-agent", target="coordinator", decision_code="ORDER_FOUND"),
    ]) + "\n")
    return tmp_path


def run(root: Path, scenario: Any) -> Any:
    async def main() -> Any:
        async with Client(build_server(root)) as client:
            return await scenario(client)
    return asyncio.run(main())


def test_tools_carry_ui_metadata(root: Path) -> None:
    async def scenario(client: Client) -> Any:
        return {tool.name: tool for tool in (await client.list_tools()).tools}

    tools = run(root, scenario)
    assert {"review_case", "flag_case", "list_cases", "list_flagged"} <= set(tools)
    assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
    assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
    assert not (tools["list_cases"].meta or {}).get("ui")


def test_ui_resource_is_mcp_app_html(root: Path) -> None:
    async def scenario(client: Client) -> Any:
        return await client.read_resource(UI_URI)

    content = run(root, scenario).contents[0]
    assert content.mime_type == "text/html;profile=mcp-app"
    html = content.text
    assert "ui/initialize" in html and "event.source !== window.parent" in html
    assert "innerHTML" not in html and "<script src" not in html


def test_review_case_links_refs_and_flags_unlinked(root: Path) -> None:
    async def scenario(client: Client) -> Any:
        return await client.call_tool("review_case", {"case_id": CASE})

    result = run(root, scenario)
    assert not result.is_error
    data = result.structured_content
    refs = {r["evidence_ref"]: r for r in data["evidence_refs"]}
    assert refs[LINKED]["consumed_by"] == [{"agent": "order-agent", "tool": "get_order"}]
    assert refs[UNLINKED]["linked"] is False and refs[UNLINKED]["status"] == "không liên kết"
    assert data["unlinked_refs"] == [UNLINKED]
    assert [e["event_type"] for e in data["timeline"]][:2] == ["case_received", "task_assigned"]
    assert data["recommended_refund_brl"] == 12.0
    text = result.content[0].text
    assert CASE in text and "unlinked: 1" in text
    assert "sk-team" not in json.dumps(data) + text


@pytest.mark.parametrize("bad", ["../secrets", "..\\.env", "l3a_mock_001", "A/B/C"])
def test_path_traversal_case_id_is_refused(root: Path, bad: str) -> None:
    async def scenario(client: Client) -> Any:
        return (await client.call_tool("review_case", {"case_id": bad}),
                await client.call_tool("flag_case", {"case_id": bad,
                                                     "reason_code": "WRONG_REFUND_AMOUNT"}))

    for result in run(root, scenario):
        assert result.is_error
        assert "invalid case_id" in result.content[0].text
    assert not (root / "review" / "flags.jsonl").exists()


def test_flag_case_is_idempotent_and_does_not_touch_outputs(root: Path) -> None:
    before = (root / "outputs" / f"{CASE}.json").read_bytes()

    async def scenario(client: Client) -> Any:
        first = await client.call_tool("flag_case", {"case_id": CASE,
                                                     "reason_code": "UNLINKED_EVIDENCE"})
        second = await client.call_tool("flag_case", {"case_id": CASE,
                                                      "reason_code": "UNLINKED_EVIDENCE"})
        bad = await client.call_tool("flag_case", {"case_id": CASE, "reason_code": "bad code"})
        flagged = await client.call_tool("list_flagged", {})
        cases = await client.call_tool("list_cases", {})
        return first, second, bad, flagged, cases

    first, second, bad, flagged, cases = run(root, scenario)
    assert first.structured_content["created"] is True
    assert second.structured_content["created"] is False
    assert bad.is_error and "invalid reason_code" in bad.content[0].text
    lines = (root / "review" / "flags.jsonl").read_text().splitlines()
    assert len(lines) == 1
    assert [f["reason_code"] for f in flagged.structured_content["flags"]] == ["UNLINKED_EVIDENCE"]
    assert cases.structured_content["cases"][0]["flagged"] is True
    assert (root / "outputs" / f"{CASE}.json").read_bytes() == before
