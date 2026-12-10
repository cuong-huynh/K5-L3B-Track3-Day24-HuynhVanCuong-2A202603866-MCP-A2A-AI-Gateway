# Bonus: MCP Apps + AG-UI

Cả hai bài nằm ngoài `src/` và không sửa `solve_case`, `outputs/`, `traces/trace.jsonl`.

```powershell
pip install -e ".[dev,advanced]"
python -m pytest advanced/tests -q      # 13 test: 8 MCP Apps + 5 AG-UI
```

## 1. MCP Apps: server `case-review` (`advanced/case_review/`)

| File | Vai trò |
| --- | --- |
| `server.py` | `MCPServer` + extension `Apps`: `review_case` (UI `ui://case-review/review.html`), `flag_case` (`visibility=["app"]`), `list_cases`, `list_flagged`; HTTP + CORS cho basic-host |
| `store.py` | Chỉ đọc `outputs/` + `traces/`; validate `case_id` bằng `CASE_ID_PATTERN`, `reason_code` bằng `^[A-Z][A-Z0-9_]{2,79}$`; flag ghi `review/flags.jsonl`, idempotent theo `(case_id, reason_code)` |
| `review.html` | UI tự chứa: JSON-RPC qua `postMessage` (`ui/initialize` → `initialized` → nhận `tool-input`/`tool-result` → `tools/call flag_case` → `size-changed`), chỉ nhận `event.source === window.parent`, render bằng `textContent` |

Mỗi evidence ref trong output được nối với agent đã `tool_result_consumed` nó; ref không có
consume tương ứng hiện `không liên kết` (cả trong `structuredContent` và UI). Tool vẫn trả
`content` dạng text cho host không hỗ trợ Apps.

Demo với `basic-host` của [ext-apps](https://github.com/modelcontextprotocol/ext-apps):

```powershell
python -m advanced.case_review.server --port 3001            # repo root, sau khi đã day24 run
# trong ext-apps/examples/basic-host:
npm install
$env:INPUT="index.html"; npx vite build; $env:INPUT="sandbox.html"; npx vite build
npx tsx serve.ts                                              # mở http://localhost:8080
```

## 2. AG-UI: timeline điều tra + chat (`advanced/agui/`)

| File | Vai trò |
| --- | --- |
| `observe.py` | `ObservingSource` bọc nguồn MCP **dưới** `ResilientGateway` nên mỗi lần thử (kể cả retry) là một nhóm `TOOL_CALL_START/ARGS/END/RESULT`; `RESULT` chỉ có `{attempt, ok, evidence_ref, domain, found}` hoặc `error`. `ObservingTrace` vẫn ghi trace rồi phát `STEP_STARTED/FINISHED` (từ `task_assigned`/`handoff`) và `STATE_DELTA add /timeline/-` |
| `service.py` | `AgentService.run(RunAgentInput)`: chạy `solve_case` trong `asyncio.Task`, đọc queue → `RUN_STARTED`, `STATE_SNAPSHOT`, …, `STATE_DELTA replace /output`, tin nhắn tóm tắt, `RUN_FINISHED`. Lỗi solver → `RUN_ERROR` (không gửi gì sau đó). Câu hỏi tiếp theo cùng `threadId` trả lời bằng luật từ output đã có (không LLM) |
| `app.py` | Starlette: `POST /agent` (SSE qua `EventEncoder`), `GET /`, `GET /cases`; trace demo ghi `traces/agui-trace.jsonl` |
| `index.html` | Hai khung; tự parse SSE từ `fetch` (`ReadableStream`) và tự áp JSON Patch |

```powershell
day24 mock-server --fault-rate 0.05                    # terminal 1
python -m advanced.agui.app --port 8010                # terminal 2, mở http://127.0.0.1:8010
```

Test dùng `mcp.Client` in-process bọc `build_server` của mock (world nhỏ tự tạo), nên không cần
mạng hay dữ liệu Kaggle; có thêm biến thể `fault_rate=0.4` để chắc chắn có retry trong stream.

Ảnh demo: `advanced/screenshots/`.
