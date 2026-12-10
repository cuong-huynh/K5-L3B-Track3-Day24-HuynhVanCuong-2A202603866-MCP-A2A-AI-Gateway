# Báo cáo Day 24 · Track 3 · Huỳnh Văn Cường · 2A202603866

Fork: https://github.com/cuong-huynh/K5-L3B-Track3-Day24-HuynhVanCuong-2A202603866-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `7a2dd8e` (`cp5: du doan thi nghiem`, 2026-12-10 07:02:12 UTC). Lần chạy `fault=0`
đầu tiên trong `results/runs.csv` có `at = 2026-12-10T07:02:37Z`, sau commit này.

Cơ sở dự đoán:

- Lần chạy `dev` cuối (`workflow_sha` `2af627b661ad`, server không lỗi) có `requests = 361` cho 100 case.
  Luồng agent cố định theo dữ liệu, nên số request logic gần như không đổi giữa các điều kiện.
- Mock server trả `503 service unavailable` độc lập cho mỗi lời gọi tool với xác suất `F`.
  `ResilientGateway` thử tối đa 3 lần (`RetryPolicy.max_attempts = 3`), nên một request chỉ thất
  bại khi cả 3 lần đều lỗi: xác suất `F³`.
- Số retry kỳ vọng ≈ `requests × (F + F²)` (retry sau lần 1 lỗi, và sau lần 2 lỗi).
- `server_calls = requests + retries` vì cache idempotency chỉ lưu kết quả thành công, lần gọi lại
  cùng khoá trong một case không lên server.
- Một request thất bại hẳn làm thiếu evidence bắt buộc → coordinator raise `GatewayError` → CLI ghi
  case đó là fallback `insufficient_evidence`. Mỗi case trung bình 3,6 request.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm, `server_calls = requests = 361` |
| `fault=0.05` | ≈ 19 (361 × 0,0525) | 0 | Xác suất một request hỏng cả 3 lần là 0,05³ = 1,25·10⁻⁴; kỳ vọng 0,05 request hỏng trong 361 → gần như chắc chắn 0 fallback |
| `fault=0.2` | ≈ 87 (361 × 0,24) | 2–3 | 0,2³ = 0,008/request → kỳ vọng ≈ 2,9 request hỏng; mỗi request hỏng làm 1 case fallback (xác suất một case có request hỏng ≈ 1 − 0,992^3,6 ≈ 2,9 %) |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

| Điều kiện | `retries` dự đoán → đo | `fallback_cases` dự đoán → đo |
|---|---|---|
| `fault=0` | 0 → 0 | 0 → 0 |
| `fault=0.05` | ≈ 19 → 23 | 0 → 0 |
| `fault=0.2` | ≈ 87 → 83 | 2–3 → 2 |

- `fallback_cases` đúng ở cả 3 điều kiện.
- `retries` lệch +4 ở `fault=0.05` và −4 ở `fault=0.2`. Đây là nhiễu ngẫu nhiên, không phải sai cơ
  chế: số lần lỗi tiêm theo phân phối nhị thức, độ lệch chuẩn ≈ √(361 × 0,05 × 0,95) ≈ 4,1 lời gọi ở
  `fault=0.05` và ≈ √(361 × 0,2 × 0,8) ≈ 7,6 ở `fault=0.2`; cả hai sai số đều nằm trong 1 độ lệch chuẩn.
- Điều tôi **không** dự đoán: `requests` ở `fault=0.2` giảm từ 361 xuống 359. Cơ chế: case
  `L3A_MOCK_089` hỏng ngay ở `get_order`, coordinator không giao tiếp việc cho shipment-agent và
  policy-agent (2 request) mà raise `GatewayError` → CLI fallback. Còn `L3A_MOCK_037` hỏng ở
  `get_refunds` nhưng luồng huỷ đơn vẫn chạy tiếp payment-agent và policy-agent, nên không giảm request.
  Giả định "số request không đổi giữa các điều kiện" chỉ đúng khi không có request nào hỏng hẳn.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `2af627b661ad` | 361 | 361 | 0 | 0 | 0 |
| `fault=0.05` | `2af627b661ad` | 361 | 384 | 23 | 0 | 0 |
| `fault=0.2` | `2af627b661ad` | 359 | 442 | 83 | 2 (`transient`) | 2 |

Cả 3 lần chạy dùng cùng `workflow_sha` `2af627b661ad`, cùng 100 case, `RetryPolicy` mặc định
(3 lần thử, backoff 0,5 s × 2ⁿ, jitter ±25 %).

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức nào.** Ở `fault=0.05`, 23 lời gọi bị 503 và cả 23 đều được retry
  thành công: `failures = 0`, `fallback_cases = 0`. Retry che 100 % lỗi tiêm. Ở `fault=0.2` có
  85 lần lỗi tiêm (83 retry + 2 lần thử cuối cùng vẫn lỗi). Retry cứu được 357/359 request
  (99,4 %), nhưng 2 request lỗi cả 3 lần → 2 case fallback. Fallback bắt đầu xuất hiện giữa
  `fault=0.05` (kỳ vọng 0,05 request hỏng) và `fault=0.2` (kỳ vọng 2,9 request hỏng), đúng như xác
  suất `F³` dự đoán.
- **Vì sao `server_calls` > `requests`.** `server_calls = requests + retries` ở mọi điều kiện:
  `fault=0`: 361 = 361 + 0; `fault=0.05`: 384 = 361 + 23 (+6,4 %); `fault=0.2`: 442 = 359 + 83
  (+23,1 %). Mỗi request logic `(case_id, tool, args)` được đếm 1 lần trong `requests`, còn mỗi lần
  thử lại sau 503 là thêm một lời gọi thật tới server. Cache idempotency không làm giảm con số này
  vì nó chỉ lưu kết quả **thành công**; `cache_hits = 0` ở cả 3 điều kiện vì luồng của tôi không
  gọi lặp cùng khoá trong một case.
- **Case fallback ở `fault=0.2`.**
  - `L3A_MOCK_037` (khách báo đơn huỷ vẫn bị trừ R$ 242,67): `get_refunds` lỗi 3 lần. Ở `fault=0`
    case này là `canceled_order_paid`, hoàn 242,67 BRL, confidence 0,9. Ở `fault=0.2` CLI ghi
    `insufficient_evidence` / `needs_investigation`, confidence 0,2, hoàn 0 BRL. Tôi chủ động
    không kết luận "chưa có refund" khi chưa đọc được nguồn refund, vì như vậy có thể hoàn tiền
    hai lần cho một refund đang chạy.
  - `L3A_MOCK_089` (khách báo chưa nhận hàng): `get_order` lỗi 3 lần → không có evidence nào,
    output fallback không trích ref nào. Ở `fault=0` case này là `unsupported_claim` (shipment
    ghi đã giao 2017-11-23, trước hạn 2017-12-08).
  - Cả hai case đều mất điểm nghiệp vụ nếu nộp output của lần chạy này, nên lần chạy chấm điểm phải
    là lần `final` với server không lỗi.

## 2. Naive so với resilient (`day24 simulate`)

Lệnh `day24 simulate` (offline, không cần server), cùng workflow cho cả hai bên:

| Kịch bản | Naive | Naive calls | Resilient | Resilient calls | Retry | Dedup | LLM | Ghi chú |
|---|---|---|---|---|---|---|---|---|
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 | - | |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 | - | naive: `TimeoutError` ở `get_payments` |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 | - | naive: `RuntimeError` 503 ở `get_order` |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 | - | |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 | - | transient → `insufficient_evidence` |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | - | not_found → `insufficient_evidence` |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 | - | invalid_response → `insufficient_evidence` |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 | - | |
| `llm_primary_down` | CRASH | 1 | OK | 1 | 0 | 0 | secondary | naive: `LLMError: overloaded` |
| `llm_bad_json` | CRASH | 1 | OK | 1 | 0 | 0 | secondary | naive: `ValueError` JSON hỏng |
| `llm_all_down` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | rule_fallback | LLM down → luật |

Naive crash ở 8/11 kịch bản; resilient không crash kịch bản nào (8 OK, 3 FALLBACK có kiểm soát).

Hai kịch bản và cơ chế sửa trong `resilience.py`:

- **`server_503_twice` (naive crash sau 1 lời gọi).** `classify()` nhận ra chuỗi `503` /
  `try again` trong `TRANSIENT_MARKERS` → `ErrorKind.TRANSIENT`; `_call_with_retry()` thử lại có
  backoff (`RetryPolicy.delay`: 0,5 s rồi 1 s, jitter ±25 %). Lần thử thứ 3 thành công: resilient
  dùng 4 lời gọi, 2 retry, ra OK. Đây chính là cơ chế đã cứu 23/23 lỗi ở `fault=0.05` và 83/85 lỗi
  ở `fault=0.2`.
- **`duplicate_calls` (naive gọi trùng: 5 lời gọi).** `idempotency_key(case_id, tool, args)` +
  `_results` (cache kết quả thành công) + `_inflight` (các lời gọi đồng thời cùng khoá chờ chung
  một future) → chỉ 2 lời gọi tới server, 3 lời gọi được dedup. Trên MCP thật điều này quan trọng
  vì mỗi lời gọi được audit và cấp một `evidence_ref` mới: gọi trùng tạo ra ref thừa và tốn ngân
  sách gọi.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

Ref trích từ lần chạy `final` (`results/runs.csv`, server không lỗi, đóng gói trong
`submission/submission.zip`).

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

- **Lời khách:** "I paid for order 17730abf… and never heard back. What happened?" Khách nói đã trả
  tiền nhưng không nêu số tiền.
- **Agent và tool:** coordinator giao `LOOKUP_ORDER` cho order-agent → `get_order` trả
  `data.found = false` (ref `ev_MOCK_6aARJYdeUgUoLGCCa5NqxZkrnCWuCZ30`). Order-agent handoff
  `ORDER_NOT_FOUND`; coordinator không giao tiếp cho payment/shipment vì không còn entity hợp lệ để
  tra (gọi `get_payments` với một đơn không tồn tại chỉ thêm ref vô nghĩa).
- **Kết luận:** `insufficient_evidence`, `needs_investigation`, confidence 0,3, hoàn 0 BRL,
  `ESCALATE_TO_MANUAL_REVIEW`, trích đúng 1 ref là bằng chứng vắng mặt. Verifier PASS (kiểm
  `insufficient_evidence` thì confidence ≤ 0,3 và refund = 0).
- **Vì sao không phải `unsupported_claim`:** `unsupported_claim` cần evidence **nói ngược** lời
  khách (ví dụ shipment ghi đã giao). Ở đây không có đơn nào để đối chiếu: không có evidence ủng
  hộ cũng không có evidence phản bác lời "đã trả tiền". 9 case cùng mẫu (007, 019, 027, 028, 031,
  036, 042, 061, 079) đều ra kết luận này.

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_021`

- **Lời khách:** "arrived 22 days late. I want compensation."
- **Agent và tool:**
  - order-agent `get_order` (`ev_MOCK_OLddou2IQPexUw_HIGSCR_f6eQnsE56q`):
    `order_delivered_customer_date = 2018-01-08 17:35:24`, hạn `2017-12-18`.
  - shipment-agent `get_shipment` (`ev_MOCK_bhXKh5nU2jbzN7GMs5_Eh670Vr-y3zK2`):
    `delivered_at = 2018-01-09 19:35:24`, bàn giao hãng `2017-11-29 18:59:01`, carrier `carrier_loggi`.
  - Hai nguồn lệch nhau ở ngày giao → coordinator giao policy-agent tra `get_policy("data_sources")`
    (`ev_MOCK_AiHKtDG1xzja2g6Jkcq3uDnoaLzcNeDS`): "Carrier tracking (shipment) is authoritative".
  - policy-agent `get_policy("late_delivery")` (`ev_MOCK_Z2cEQJs7KF7YfFO2MfZH92qrIIyRIdab`):
    trễ theo ngày lịch, hoàn tổng `freight_value`, bên chịu trách nhiệm theo mốc bàn giao.
  - Vì đã trễ, order-agent `get_order_items` (`ev_MOCK_YZLTrVEi9f0tCmDT0jBAxX_PIGR6v6NO`):
    `shipping_limit_date = 2017-12-04 03:31:44`, `freight_value = 14,10`.
- **Kết luận:** chọn `shipment.delivered_at` (2018-01-09) → trễ 22 ngày lịch so với 2017-12-18
  (khớp lời khách, nhưng tôi kết luận theo evidence chứ không theo con số khách nói). Bàn giao
  2017-11-29 18:59 **trước** hạn seller 2017-12-04 03:31 → `late_delivery_logistics`, bên chịu
  trách nhiệm `logistics_provider` / `carrier_loggi`, hoàn 14,10 BRL phí ship theo `order_id`.
  `data_conflicts` ghi `field = delivered_at`, 2 nguồn, `selected_source = shipment.delivered_at`,
  `resolution_code = CARRIER_TRACKING_AUTHORITATIVE`. Confidence hạ từ 0,9 xuống 0,85 vì có xung
  đột nguồn (dù ở case này cả hai nguồn đều cho kết quả trễ).

### 3.3 Một case tôi không chắc: `L3A_MOCK_043`

- **Lời khách:** "product … is unavailable, but I paid R$ 61.19. I want my money back."
- **Agent và tool:**
  - refund-agent `get_refunds`: chưa có refund nào → handoff `NO_REFUND_RECORD`, không trích ref.
  - order-agent `get_order` (`ev_MOCK_YU40inU7XoerOW9sMOs2vhgrxGahei3B`): `order_status = unavailable`.
  - order-agent `get_order_items` (`ev_MOCK_q_SMRfDet2etlHlkGzbAIgXEqZDDkYWt`): `items: []`.
  - payment-agent `get_payments` (`ev_MOCK_fiwc4BW8lBAdXaET-rUTWMp7TBFZ15Vm`): 1 capture 61,19 BRL.
  - policy-agent `get_policy("refund")` (`ev_MOCK_0dddhP00eawU5c3BwO4-1_BOQATWyStJ`): hoàn toàn bộ
    số đã capture, refund line theo `order_id`.
- **Kết luận:** `unavailable_order_paid`, hoàn 61,19 BRL theo `order_id`, confidence 0,9.
- **Chỗ không chắc:** `responsible_parties`. Policy `refund` chỉ nói số tiền và entity, không nói
  ai chịu trách nhiệm. Về nghiệp vụ, hết hàng thường là lỗi seller, nhưng `items: []` nên không có
  `seller_id`, và GUIDE yêu cầu không gọi `get_seller` với id đoán. Tôi chọn `platform` (bên giữ
  tiền và phải hoàn) thay vì `seller` với `party_id = null`, để không vi phạm kiểm tra "seller chịu
  trách nhiệm phải nằm trong `seller_ids`" của verifier. Lựa chọn tương tự (`platform`) cho
  `canceled_order_paid` và `payment_mismatch`, và danh sách rỗng cho các case không có bên lỗi
  (`valid_split_payment`, `unsupported_claim`, `refund_pending` trong hạn). Nếu scorer kỳ vọng
  `seller`/`unknown`, 19 case huỷ/hết hàng (10 + 9) sẽ mất điểm ở field này. Cách sửa: hỏi coach quy ước,
  hoặc thêm luật "chỉ gán seller khi có `seller_id` từ evidence, ngược lại `unknown`" và so điểm.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Refund, trừ trùng, thu thừa và xung đột nguồn là dữ liệu sinh: mỗi loại vấn đề có đúng 9 case (canceled 10) và các mẫu rất "sạch" (trùng = cùng `authorization_id` và cùng số tiền tuyệt đối). Luật cứng của tôi đạt 0 verifier downgrade trên bộ này, nhưng không chứng minh được gì với dữ liệu thật, nơi trùng có thể lệch vài centavo hoặc khác `authorization_id`. |
| Lời khiếu nại sinh từ mẫu câu | 18 mẫu câu tiếng Anh cố định (chỉ thay mã đơn, số tiền, số ngày), nên vài regex trong `rules.read_claim` đủ để định tuyến 100/100 case. Với tin nhắn thật (tiếng Bồ Đào Nha, mơ hồ, nhiều vấn đề một lúc) bộ định tuyến này sẽ rơi vào nhánh `CLAIM_NOT_RECOGNISED` và cần LLM qua `llm_gateway.py` có rule fallback. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi là 503 độc lập, xác suất cố định, không có latency thật. Vì vậy công thức `F³` dự đoán đúng 2 fallback ở `fault=0.2`. Lỗi thật thường theo cụm (một dịch vụ sập vài phút): 3 lần retry với tổng backoff ≈ 1,5 s sẽ không đủ, số fallback sẽ cao hơn nhiều so với số đo ở đây. |
| Chấm bằng scorer so với đáp án có sẵn | Scorer chấm theo allowed-value của từng field. Các quy ước không có trong policy (`responsible_parties` cho đơn huỷ, mã `reason_code`/`resolution_actions`) có thể lệch đáp án dù nghiệp vụ hợp lý (xem 3.3). Điểm cao chỉ chứng minh khớp quy ước của bộ chấm, không chứng minh chất lượng chăm sóc khách hàng thật. |

## 5. Ghi nhận hỗ trợ

- **AI:** dùng AI coding agent trong Cursor để đọc đề, khảo sát dữ liệu qua MCP, viết khung
  `workflow.py` / `agents.py` / `rules.py` / `verifier.py`, chạy thí nghiệm và soạn nháp
  `ARCHITECTURE.md` + báo cáo. Tôi kiểm tra lại luật nghiệp vụ với nội dung `get_policy`, đối chiếu
  số liệu với `results/runs.csv` và tự chịu trách nhiệm giải thích từng dòng code.
- **Tài liệu:** `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`,
  `RUBRIC.md`, `contracts/scoring/scoring-policy-v2.json`, schema `l3a-output-v2`, `trace-event-v1`.
  Bonus: `docs/advanced/01-mcp-apps.md`, `docs/advanced/02-ag-ui.md`, spec + `basic-host` của
  [ext-apps](https://github.com/modelcontextprotocol/ext-apps), mã nguồn `mcp.server.apps` và
  `ag_ui.core` trong `.venv`.
- **Người:** không trao đổi với bạn học về bài này.

## 6. Bonus (nếu làm)

Làm cả hai. Code ở [`advanced/`](../../advanced/README.md) (có README cách chạy), không sửa
`solve_case` hay artefact nộp bài. `python -m pytest advanced/tests -q` → **13 passed**
(8 MCP Apps, 5 AG-UI), đều dùng client in-process `from mcp import Client`.

### 6.1 MCP Apps: server `case-review`

- `review_case(case_id)` gắn `_meta.ui.resourceUri = ui://case-review/review.html`; resource trả
  MIME `text/html;profile=mcp-app`. `structuredContent` gồm assessment, refund + `refund_lines`,
  `responsible_parties`, `data_conflicts`, timeline trace và từng `evidence_ref` kèm agent đã
  `tool_result_consumed` nó; ref không có consume → `không liên kết` (test bằng output giả có 1 ref
  mồ côi). Có `content` text cho host không hỗ trợ Apps.
- `flag_case` chỉ cho UI (`visibility=["app"]`, basic-host không liệt kê nó cho model), ghi
  `review/flags.jsonl`, idempotent; `list_cases`, `list_flagged` cho model.
- Server chỉ đọc `outputs/` + `traces/`; `case_id` qua `CASE_ID_PATTERN` (test `../secrets`,
  `..\.env` đều bị từ chối, không tạo file), `reason_code` qua regex. UI không dùng `innerHTML`,
  không tải CDN, chỉ nhận message từ `window.parent`.
- Demo trong `examples/basic-host` của ext-apps: duyệt 007 (insufficient_evidence), 021 (data
  conflict), 043 (bên chịu trách nhiệm chưa chắc) và flag 043 `NEEDS_HUMAN_APPROVAL`; bấm lần hai
  UI báo "đã có (idempotent)", `flags.jsonl` vẫn 1 dòng.

![case 021 trong basic-host](../../advanced/screenshots/mcp-apps-case-021.png)
![evidence refs + timeline của 021](../../advanced/screenshots/mcp-apps-case-021-timeline.png)
![case 043 đã flag](../../advanced/screenshots/mcp-apps-case-043-flagged.png)

### 6.2 AG-UI: timeline điều tra + chat

- `ObservingSource` bọc nguồn MCP **dưới** `ResilientGateway`, nên mỗi lần thử là một nhóm
  `TOOL_CALL_START/ARGS/END/RESULT`; retry hiện thành hai tool call (lần 1 lỗi 503, lần 2 ok).
  `TOOL_CALL_RESULT` chỉ mang `{attempt, ok, evidence_ref, domain, found}`. `ObservingTrace` ghi
  trace vào `traces/agui-trace.jsonl` (tách khỏi trace nộp bài) rồi phát `STEP_*` và
  `STATE_DELTA add /timeline/-`; output cuối là `replace /output` + tin nhắn tóm tắt.
- 4 test theo đề + 1 biến thể: thứ tự event (fault 0 và fault 0.4), dựng lại state từ
  `STATE_SNAPSHOT` + mọi `STATE_DELTA` ra `status="done"` và đủ 5 loại event workflow, câu hỏi tiếp
  theo cùng `threadId` trả lời từ output (thread khác thì báo chưa có kết quả), solver ném
  `NotImplementedError` → stream kết thúc bằng `RUN_ERROR` có tên lỗi.
- Chat trả lời bằng luật trên output (không gọi LLM), nên không thể bịa ngoài output.
- Demo với `day24 mock-server --fault-rate 0.05`: case 012 có `get_refunds` lỗi 503 rồi thành công ở
  lần thử 2 (`retries 1`), run vẫn `done`.

![AG-UI: retry trong stream](../../advanced/screenshots/agui-fault005-retry.png)
![AG-UI: timeline + chat](../../advanced/screenshots/agui-chat.png)

### 6.3 Câu hỏi thảo luận (ngắn)

- **Tách server duyệt khỏi Evidence Gateway:** gateway là nguồn bằng chứng có audit, chỉ đọc theo
  scope case; server duyệt là quyền của người vận hành (flag, ghi file). Gộp lại thì UI có thể chạm
  dữ liệu thô và audit lẫn hành vi người với agent.
- **Khi nào người duyệt trước khi hoàn tiền:** confidence < 0.9, có `data_conflicts`, số tiền lớn
  (vd. hoàn toàn bộ đơn), hoặc `responsible_parties` là seller/logistics (đòi tiền bên thứ ba).
- **Không đi qua `postMessage` / SSE:** `.env`, API key, prompt, chain-of-thought, dữ liệu thô của
  tool (thông tin khách, thanh toán); chỉ gửi kết luận và `evidence_ref`.
- **Snapshot vs delta:** delta cho từng bước; gửi lại snapshot khi bắt đầu run mới hoặc client nối
  lại. Người dùng đóng tab thì generator bị huỷ và task điều tra bị `cancel()` (khối `finally`
  trong `service.py`).
