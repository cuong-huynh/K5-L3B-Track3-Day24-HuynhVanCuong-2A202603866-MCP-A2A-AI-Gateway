# Architecture Record · Day 24 · Track 3

Huỳnh Văn Cường · 2A202603866. Hệ chạy hoàn toàn bằng luật (không LLM); mọi dữ liệu lấy qua MCP
Evidence Gateway. Code: `src/student_agent/workflow.py` (coordinator), `agents.py` (specialist),
`rules.py` (luật nghiệp vụ), `verifier.py` (verifier).

## 1. System overview

```mermaid
flowchart TB
    IN[/"inputs/case_id.json"/] --> COORD["Coordinator · workflow.solve_case"]
    COORD -->|"task_assigned LOOKUP_ORDER"| ORD["order-agent"]
    ORD -->|"handoff ORDER_NOT_FOUND"| INS["rules.insufficient"]
    ORD -->|"handoff ORDER_FOUND"| ROUTE{"route: order_status, claim"}
    ROUTE -->|"canceled / unavailable"| REF["refund-agent"]
    REF -->|"REFUND_PENDING / FAILED"| POL1["policy-agent refund_sla"] --> DR["rules.decide_refund"]
    REF -->|"NO_REFUND_RECORD"| PAY1["order-agent items (unavailable) + payment-agent + policy refund"] --> DC["rules.decide_canceled_or_unavailable"]
    ROUTE -->|"claim payment"| PAY2["order-agent items + payment-agent + policy payments"] --> DP["rules.decide_payment"]
    ROUTE -->|"claim late / not received"| SHP["shipment-agent + policy late_delivery (+ data_sources) + items nếu trễ"] --> DD["rules.decide_delivery"]
    INS & DR & DC & DP & DD --> BUILD["build_output"] --> VER["verifier · verify()"]
    VER -->|"verification_completed PASS / DOWNGRADED_*"| OUT[/"outputs/ + traces/trace.jsonl"/]
    ORD & REF & PAY1 & PAY2 & SHP -.->|"gateway.try_call"| RG["ResilientGateway: idempotency, retry, timeout"] -.-> MCP["MCP Evidence Gateway"]
```

Mỗi case chạy tuần tự trong một `CaseContext` mới (evidence, ref đã consume, lỗi tool). CLI ghi
`case_received` trước và `case_finalized` sau; phần giữa do coordinator, agent và verifier ghi.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator (`workflow.solve_case`, `route`, `delivery_route`) | input case (`referenced_order_ids`, `customer_message`, `received_at`) và các handoff code | Đọc claim bằng regex (`rules.read_claim`) chỉ để định tuyến; chọn agent theo `order_status` trước, claim sau; gọi luật quyết định; ghép output (`build_output`); raise `GatewayError` nếu nguồn bắt buộc không đọc được | `task_assigned` cho từng agent; output nháp cho verifier. **Không gọi tool** |
| Order/item (`order_agent`, `items_agent`) | `order_id` | Đơn có tồn tại không, trạng thái, ngày giao theo order; item, giá, phí ship, `seller_id`, `shipping_limit_date` | `ORDER_FOUND` / `ORDER_NOT_FOUND` / `ORDER_UNAVAILABLE`; `ITEMS_FOUND` / `ITEMS_EMPTY` / `ITEMS_UNAVAILABLE` |
| Payment (`payment_agent`) | `order_id` | Các capture, số tiền, `authorization_id` | `CAPTURES_n` / `NO_CAPTURE` / `PAYMENTS_UNAVAILABLE` |
| Shipment (`shipment_agent`) | `order_id` | Ngày bàn giao hãng, ngày giao theo carrier, carrier | `SHIPMENT_DELIVERED` / `SHIPMENT_NOT_DELIVERED` / `SHIPMENT_NOT_FOUND` / `SHIPMENT_UNAVAILABLE` |
| Refund (`refund_agent`) | `order_id` | Bản ghi refund, trạng thái, `expected_by`, lý do lỗi | `REFUND_PENDING` / `REFUND_FAILED` / `NO_REFUND_RECORD` / `REFUNDS_UNAVAILABLE` |
| Policy (`policy_agent`) | `topic` do coordinator chọn | Lấy luật nghiệp vụ; số tiền, entity, bên chịu trách nhiệm đều theo nội dung policy | `policy_decided POLICY_<TOPIC>` + handoff `POLICY_<TOPIC>_FOUND` |
| Verifier (`verifier.verify`) | output nháp + `CaseContext` | Kiểm invariant (mục 6), hạ cấp nếu fail | `verification_completed PASS` hoặc `DOWNGRADED_<lý do>`. **Không gọi tool** |

Quyền gọi tool được ép trong code bằng `AGENT_TOOLS` (`agents.py`); `CaseContext.fetch` raise
`PermissionError` nếu agent gọi tool ngoài miền:

| Agent | Tool được phép |
| --- | --- |
| order-agent | `get_order`, `get_order_items` |
| payment-agent | `get_payments` |
| shipment-agent | `get_shipment` |
| refund-agent | `get_refunds` |
| policy-agent | `get_policy` |
| coordinator, verifier | không có |

`get_seller`, `get_customer`, `get_product` không được giao cho agent nào vì không luật nào cần
chúng (tránh trích evidence thừa và gọi `get_seller` với id đoán khi `items: []`).

## 3. Giao tiếp giữa các agent

- **Envelope:** coordinator gọi agent bằng hàm async, truyền `CaseContext` (correlation duy nhất
  là `case_id`) và tham số tối thiểu (`order_id` hoặc `topic`). Agent trả về một handoff code; dữ
  liệu evidence nằm trong `ctx.evidence[key]` (`order`, `items`, `payments`, `shipment`, `refunds`,
  `policy:<topic>`), mỗi key gắn với đúng một `evidence_ref`.
- **Trace:** mỗi lần giao việc là cặp `task_assigned` (coordinator → agent, `decision_code` là
  nhiệm vụ) và `handoff` (agent → coordinator, `decision_code` là kết quả quan sát được). Không ghi
  prompt hay suy luận, chỉ ghi mã quyết định.
- **Điều kiện handoff / định tuyến:**
  1. Không có `referenced_order_ids` → `insufficient_evidence`, không gọi tool.
  2. `ORDER_NOT_FOUND` → dừng, `insufficient_evidence` trích ref vắng mặt.
  3. `order_status ∈ {canceled, unavailable}` → refund-agent trước. Có refund record → nhánh refund
     (`refund_sla`); không có → nhánh hoàn tiền đơn huỷ/hết hàng (`refund`).
  4. Đơn đã giao và claim là thanh toán → items + payment + `payments`.
  5. Claim là trễ hoặc chưa nhận → shipment + `late_delivery`; nếu ngày giao order ≠ shipment thì
     thêm `data_sources`; chỉ khi trễ theo ngày lịch mới lấy items để xét bên chịu trách nhiệm.
  6. Claim không nhận ra → `insufficient_evidence` (`CLAIM_NOT_RECOGNISED`).
- **Timeout và vòng lặp:** luồng là DAG cố định, mỗi agent được giao tối đa một lần cho mỗi nhiệm
  vụ, không có vòng hỏi lại. Timeout nằm ở `ResilientGateway` (`call_timeout` 60 s/lần thử, tối đa 3
  lần). Số lời gọi tool mỗi case bị chặn trên bởi số nhánh: tối đa 5, ví dụ (order, refunds,
  items, payments, policy `refund`) hoặc (order, shipment, policy `late_delivery`, policy
  `data_sources`, items).

## 4. Evidence lifecycle

1. **Validate:** `EvidenceGateway.call` kiểm envelope theo `mcp-evidence-response-v1` (contract có
  sẵn); lỗi contract → `ErrorKind.INVALID_RESPONSE`, không dùng dữ liệu.
2. **Lưu:** `CaseContext.fetch` lưu `Evidence(tool, ref, data)` theo key miền; ref không bao giờ
  được tạo, sửa hay ghép tay.
3. **Consume:** agent chỉ gọi `ctx.consume(agent, ev)` khi evidence thật sự dùng cho kết luận →
  emit `tool_result_consumed` (`tool_name`, `evidence_refs=[ref]`). Ví dụ refund-agent không
  consume khi `refunds: []` (không trích).
4. **Map vào output:** mỗi `Decision` khai báo `cite` (danh sách key evidence hỗ trợ kết luận).
  `build_output` chỉ đưa ref của các key đó vào `evidence_refs`, và lấy entity
  (`order_ids`, `item_ids`, `seller_ids`, `payment_references`, `shipment_ids`) từ đúng các evidence
  được trích. Evidence `found=false` vẫn được trích khi kết luận `insufficient_evidence`.
5. **Không tái sử dụng giữa case:** `CaseContext` tạo mới mỗi case; CLI gọi
  `gateway.forget_case(case_id)` sau mỗi case; khoá idempotency chứa `case_id`.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Agent dùng `try_call`, ghi lỗi vào `ctx.failures` và handoff `*_UNAVAILABLE`; sau khi các agent xong, coordinator `raise_if_failed()` → `GatewayError(transient)` → CLI ghi `insufficient_evidence` (`fallback.py`). Không đoán từ evidence còn thiếu | handoff `*_UNAVAILABLE`, rồi `verification_completed` `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | Server trả `found=false` → order-agent handoff `ORDER_NOT_FOUND` → `insufficient_evidence` trích ref vắng mặt. Lỗi `not_found` dạng exception → fallback như trên | `ORDER_NOT_FOUND` / `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Không áp dụng: hệ không gọi LLM (`LLM_PROVIDER` để trống); định tuyến bằng regex | Rule-based là đường chính | Không có |
| Source conflict | Không | `order.order_delivered_customer_date ≠ shipment.delivered_at` → policy-agent tra `get_policy("data_sources")`, dùng nguồn được chỉ định (shipment), ghi `data_conflicts` (`field`, `sources`, `selected_source`, `resolution_code = CARRIER_TRACKING_AUTHORITATIVE`), confidence 0,85 thay vì 0,9. Không đọc được policy → `insufficient_evidence` (`DELIVERY_DATE_CONFLICT_UNRESOLVED`) | `task_assigned LOOKUP_POLICY_DATA_SOURCES`, `policy_decided POLICY_DATA_SOURCES` |
| Invalid specialist result | Không | Luật thiếu dữ liệu cần thiết (`SOURCE_UNAVAILABLE`, `DELIVERY_DATES_MISSING`, `HANDOFF_DATES_MISSING`, `PAYMENT_TOTAL_UNEXPLAINED`) → `insufficient_evidence` / `needs_investigation`; output vi phạm invariant → verifier hạ cấp | `verification_completed DOWNGRADED_<lý do>` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`). Số đo thật ở
`fault=0.2`: 83 retry, 2 request hỏng hẳn → 2 case fallback (`L3A_MOCK_037`, `L3A_MOCK_089`).

## 6. Verification invariants

`verifier.check()` chạy trên mọi output trước khi finalize (không gọi tool):

| Invariant | Mã lỗi |
| --- | --- |
| Tổng `refund_lines[].amount_brl` = `recommended_refund_brl` (làm tròn 2 chữ số) | `REFUND_TOTAL_MISMATCH` |
| Mỗi refund line > 0 | `NON_POSITIVE_REFUND_LINE` |
| `no_action` ⇒ không hoàn tiền | `NO_ACTION_WITH_REFUND` |
| `action_required` ⇒ có ít nhất một `resolution_action` | `ACTION_REQUIRED_WITHOUT_ACTION` |
| `insufficient_evidence` ⇒ refund = 0 và confidence ≤ 0,3 | `INSUFFICIENT_EVIDENCE_NOT_CONSERVATIVE` |
| `confidence ∈ [0, 1]` | `CONFIDENCE_OUT_OF_RANGE` |
| Evidence ownership: mọi ref trong output nhận từ gateway **trong case này** và đã được consume trong trace | `REF_NOT_FROM_THIS_CASE` |
| Entity scope: `order_ids` ⊆ `referenced_order_ids` của input | `ORDER_OUT_OF_SCOPE` |
| `entity_id` của refund line là order, payment reference hoặc refund id có trong evidence | `REFUND_ENTITY_UNKNOWN` |
| Responsibility: seller chịu trách nhiệm phải nằm trong `seller_ids` | `SELLER_NOT_IN_ENTITIES` |
| Claim linkage: kết luận khác `insufficient_evidence` phải có ít nhất một ref | `CONCLUSION_WITHOUT_EVIDENCE` |

Schema đầy đủ do CLI kiểm (`contracts.validate_output`) sau verifier. Fail bất kỳ invariant nào →
`downgrade()`: `insufficient_evidence` / `needs_investigation`, confidence 0,3, refund 0,
`ESCALATE_TO_MANUAL_REVIEW`, giữ nguyên các ref đã trích. Không "sửa cho đẹp" số liệu. Lần chạy
`final`: 100/100 `PASS`.

## 7. Reproducibility

- **Model/config:** không dùng LLM; `LLM_PROVIDER=` trống. Không có random seed trong
  `solve_case`: cùng dữ liệu ra cùng kết luận (chỉ `evidence_ref` đổi theo lần chạy server). Jitter
  backoff dùng `random.Random()` của `ResilientGateway`, chỉ ảnh hưởng thời gian chờ.
- **Phụ thuộc:** Python 3.12.10 (yêu cầu ≥ 3.11), `pip install -e ".[dev]"` theo `pyproject.toml`
  (`mcp>=2,<3`, `httpx2>=2,<3`, `jsonschema[format]>=4.25,<5`, `python-dotenv>=1.1,<2`).
- **Dữ liệu:** `day26-cases-v2.zip` (SHA-256 kiểm trong script) + Olist từ Kaggle, `day24 build-world`
  kiểm hash `world.json` (91 đơn Olist, 100 case).
- **Concurrency:** tuần tự, 1 case tại một thời điểm, các agent trong case gọi tuần tự; ≈ 3,6 lời
  gọi MCP mỗi case (361 request / 100 case).
- **Retry:** `RetryPolicy` mặc định (3 lần, base 0,5 s, max 8 s, jitter 0,25, timeout 60 s).
- **Lệnh:**

  ```sh
  day24 mock-server                    # terminal riêng, không --fault-rate
  day24 run --note "final"
  day24 validate
  day24 package
  day24 verify --mssv 2A202603866
  ```

- **Tài nguyên:** CPU, không cần GPU; 100 case chạy ≈ 15 s với server local không lỗi, ≈ 60 s ở
  `fault=0.2`.
