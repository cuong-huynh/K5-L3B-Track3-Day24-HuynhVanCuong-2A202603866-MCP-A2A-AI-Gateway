# Báo cáo Day 24 · Track 3 · Huỳnh Văn Cường · 2A202603866

Fork: https://github.com/cuong-huynh/K5-L3B-Track3-Day24-HuynhVanCuong-2A202603866-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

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

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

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
