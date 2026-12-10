"""Read-only view of outputs/ + traces/ for human review; flags go to review/flags.jsonl."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from student_agent.cases import CASE_ID_PATTERN

REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
UNLINKED = "không liên kết"


class ReviewError(ValueError):
    pass


def check_case_id(case_id: str) -> str:
    if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
        raise ReviewError(f"invalid case_id {case_id!r}")
    return case_id


def check_reason_code(reason_code: str) -> str:
    if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
        raise ReviewError(f"invalid reason_code {reason_code!r}: expected ^[A-Z][A-Z0-9_]{{2,79}}$")
    return reason_code


class CaseStore:
    def __init__(self, root: Path, trace_name: str = "trace.jsonl") -> None:
        self.outputs = root / "outputs"
        self.trace_path = root / "traces" / trace_name
        self.flags_path = root / "review" / "flags.jsonl"

    def _output(self, case_id: str) -> dict[str, Any]:
        path = self.outputs / f"{check_case_id(case_id)}.json"
        if not path.is_file():
            raise ReviewError(f"no output for {case_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def _trace(self, case_id: str) -> list[dict[str, Any]]:
        if not self.trace_path.is_file():
            return []
        events = []
        with self.trace_path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    event = json.loads(line)
                    if event.get("case_id") == case_id:
                        events.append(event)
        return events

    def flags(self) -> list[dict[str, Any]]:
        if not self.flags_path.is_file():
            return []
        lines = self.flags_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def list_cases(self) -> list[dict[str, Any]]:
        flagged = {f["case_id"] for f in self.flags()}
        rows = []
        for path in sorted(self.outputs.glob("*.json")):
            if not CASE_ID_PATTERN.fullmatch(path.stem):
                continue
            output = json.loads(path.read_text(encoding="utf-8"))
            assessment = output.get("assessment", {})
            rows.append({
                "case_id": output.get("case_id", path.stem),
                "primary_issue": assessment.get("primary_issue"),
                "case_status": assessment.get("case_status"),
                "confidence": assessment.get("confidence"),
                "recommended_refund_brl":
                    output.get("financial_resolution", {}).get("recommended_refund_brl"),
                "flagged": path.stem in flagged,
            })
        return rows

    def review(self, case_id: str) -> dict[str, Any]:
        output = self._output(case_id)
        events = self._trace(case_id)
        consumed: dict[str, list[dict[str, str]]] = {}
        for event in events:
            if event.get("event_type") != "tool_result_consumed":
                continue
            for ref in event.get("evidence_refs") or []:
                consumed.setdefault(ref, []).append(
                    {"agent": event.get("actor", ""), "tool": event.get("tool_name", "")})
        refs = [{"evidence_ref": ref, "consumed_by": consumed.get(ref, []),
                 "linked": ref in consumed, "status": "ok" if ref in consumed else UNLINKED}
                for ref in output.get("evidence_refs", [])]
        timeline = [{key: event[key] for key in
                     ("occurred_at", "actor", "event_type", "target", "decision_code",
                      "tool_name") if key in event}
                    for event in events]
        finance = output.get("financial_resolution", {})
        rca = output.get("root_cause_analysis", {})
        return {
            "case_id": case_id,
            "assessment": output.get("assessment", {}),
            "recommended_refund_brl": finance.get("recommended_refund_brl", 0),
            "currency": finance.get("currency", "BRL"),
            "refund_lines": finance.get("refund_lines", []),
            "responsible_parties": rca.get("responsible_parties", []),
            "ranked_causes": rca.get("ranked_causes", []),
            "resolution_actions": output.get("resolution_actions", []),
            "data_conflicts": output.get("data_conflicts", []),
            "timeline": timeline,
            "evidence_refs": refs,
            "unlinked_refs": [r["evidence_ref"] for r in refs if not r["linked"]],
            "flags": [f["reason_code"] for f in self.flags() if f["case_id"] == case_id],
        }

    def flag(self, case_id: str, reason_code: str) -> dict[str, Any]:
        self._output(case_id)
        check_reason_code(reason_code)
        for existing in self.flags():
            if existing["case_id"] == case_id and existing["reason_code"] == reason_code:
                return {**existing, "created": False}
        record = {"case_id": case_id, "reason_code": reason_code,
                  "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z")}
        self.flags_path.parent.mkdir(parents=True, exist_ok=True)
        with self.flags_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return {**record, "created": True}


def summarize(review: dict[str, Any]) -> str:
    """Text fallback for hosts without MCP Apps."""
    a = review["assessment"]
    parties = ", ".join(f"{p['party_type']}:{p.get('party_id') or '-'}"
                        for p in review["responsible_parties"]) or "none"
    lines = [
        f"{review['case_id']}: {a.get('primary_issue')} / {a.get('case_status')} "
        f"(confidence {a.get('confidence')})",
        f"Refund: {review['recommended_refund_brl']} {review['currency']} "
        f"in {len(review['refund_lines'])} line(s)",
        f"Responsible: {parties}",
        f"Data conflicts: {len(review['data_conflicts'])}",
        f"Trace events: {len(review['timeline'])}; evidence refs: {len(review['evidence_refs'])}"
        f", unlinked: {len(review['unlinked_refs'])}",
    ]
    if review["flags"]:
        lines.append("Flags: " + ", ".join(review["flags"]))
    return "\n".join(lines)
