"""AG-UI web app: SSE endpoint + two-pane frontend (timeline, chat).

Run from the repo root, with ``day24 mock-server`` already listening:
``python -m advanced.agui.app --port 8010`` then open http://127.0.0.1:8010
"""

from __future__ import annotations

import argparse
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import EvidenceSource

from .service import AgentService, file_case_loader

INDEX_HTML = Path(__file__).with_name("index.html").read_text(encoding="utf-8")


def create_app(service: AgentService, inputs_dir: Path | None = None) -> Starlette:
    async def agent(request: Request) -> Response:
        try:
            run_input = RunAgentInput.model_validate(await request.json())
        except (ValueError, ValidationError):
            return JSONResponse({"error": "body must be a RunAgentInput"}, status_code=422)
        encoder = EventEncoder(accept=request.headers.get("accept"))

        async def stream() -> AsyncIterator[str]:
            async for event in service.run(run_input):
                yield encoder.encode(event)

        return StreamingResponse(stream(), media_type=encoder.get_content_type(),
                                 headers={"Cache-Control": "no-cache"})

    async def index(_: Request) -> Response:
        return HTMLResponse(INDEX_HTML)

    async def cases(_: Request) -> Response:
        ids = sorted(p.stem for p in inputs_dir.glob("*.json")
                     if CASE_ID_PATTERN.fullmatch(p.stem)) if inputs_dir else []
        return JSONResponse({"cases": ids})

    return Starlette(routes=[Route("/", index), Route("/cases", cases),
                             Route("/agent", agent, methods=["POST"])])


def build_service(root: Path) -> AgentService:
    contracts = Contracts(root / "contracts" / "schemas")
    settings = Settings.load(root)

    @asynccontextmanager
    async def open_source() -> AsyncIterator[EvidenceSource]:
        async with connect_gateway(settings.mcp_endpoint, settings.team_api_key,
                                   contracts) as gateway:
            yield gateway

    return AgentService(open_source=open_source, case_loader=file_case_loader(root),
                        trace_path=root / "traces" / "agui-trace.jsonl", contracts=contracts)


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="AG-UI investigation app")
    parser.add_argument("--root", default=".")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    app = create_app(build_service(root), root / "inputs")
    print(f"AG-UI app: http://{args.host}:{args.port}  (trace: traces/agui-trace.jsonl)")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
