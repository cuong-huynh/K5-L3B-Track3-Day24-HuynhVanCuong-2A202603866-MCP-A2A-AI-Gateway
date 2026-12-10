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

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

Không làm.
