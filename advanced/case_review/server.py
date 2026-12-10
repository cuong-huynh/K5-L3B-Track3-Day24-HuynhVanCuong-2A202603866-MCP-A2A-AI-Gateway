"""MCP server ``case-review``: human review of agent outputs with an MCP Apps UI.

Run from the repo root: ``python -m advanced.case_review.server --port 3001``
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from .store import CaseStore, ReviewError, summarize

UI_URI = "ui://case-review/review.html"
UI_HTML = (Path(__file__).with_name("review.html")).read_text(encoding="utf-8")


def _text(text: str, structured: dict[str, Any]) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)],
                          structured_content=structured)


def build_server(root: Path, trace_name: str = "trace.jsonl") -> MCPServer:
    store = CaseStore(root, trace_name)
    apps = Apps()

    @apps.tool(resource_uri=UI_URI, title="Review case",
               description="Agent output, trace timeline and evidence provenance of one case, "
               "for a human reviewer.")
    def review_case(case_id: str) -> CallToolResult:
        try:
            review = store.review(case_id)
        except ReviewError as exc:
            raise ToolError(str(exc)) from exc
        return _text(summarize(review), review)

    @apps.tool(resource_uri=UI_URI, visibility=["app"], title="Flag case",
               description="Mark a case for re-investigation (UI only). Idempotent per "
               "(case_id, reason_code).")
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        try:
            record = store.flag(case_id, reason_code)
        except ReviewError as exc:
            raise ToolError(str(exc)) from exc
        verb = "flagged" if record["created"] else "already flagged"
        return _text(f"{case_id} {verb} as {reason_code}", record)

    apps.add_html_resource(UI_URI, UI_HTML, name="case-review",
                           title="Case review", prefers_border=True)

    server = MCPServer(
        "case-review",
        instructions="Read-only review of agent outputs (outputs/ and traces/). "
        "Use review_case to open the review UI for a case.",
        extensions=[apps],
    )

    @server.tool(description="All cases with an output: issue, status, confidence, refund, "
                 "flagged.")
    def list_cases() -> dict[str, Any]:
        return {"cases": store.list_cases()}

    @server.tool(description="Cases flagged by a reviewer (review/flags.jsonl).")
    def list_flagged() -> dict[str, Any]:
        return {"flags": store.flags()}

    return server


def build_app(server: MCPServer, origins: list[str]) -> Any:
    from starlette.middleware.cors import CORSMiddleware

    inner = server.streamable_http_app(stateless_http=True, json_response=True)
    return CORSMiddleware(inner, allow_origins=origins, allow_methods=["GET", "POST", "DELETE"],
                          allow_headers=["*"],
                          expose_headers=["mcp-session-id", "mcp-protocol-version"])


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="case-review MCP Apps server")
    parser.add_argument("--root", default=".")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3001)
    parser.add_argument("--origin", action="append",
                        default=["http://localhost:8080", "http://127.0.0.1:8080"],
                        help="browser origin allowed by CORS (basic-host runs on :8080)")
    args = parser.parse_args()
    server = build_server(Path(args.root).resolve())
    print(f"case-review MCP server: http://{args.host}:{args.port}/mcp")
    uvicorn.run(build_app(server, args.origin), host=args.host, port=args.port,
                log_level="warning")


if __name__ == "__main__":
    main()
