# Báo cáo Day 24 · Track 3 · TranDucManh · 2A202603615

Fork: https://github.com/trmanh204/K5-L3A-Track3-Day24-TranDucManh-2A202603615-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit sau khi commit>

Hệ thống ở lần chạy `dev` không lỗi thực hiện **352** yêu cầu MCP cho 100 case (trung bình 3,52 request/case). Với `RetryPolicy(max_attempts=3)` trong `resilience.py`, mỗi lời gọi có xác suất lỗi độc lập $F$, nên kỳ vọng số lần retry trên mỗi request là $F + F^2$ và xác suất một request cạn hết 3 lần thử (gây fallback) là $F^3$.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Server không tiêm lỗi 503 ($F = 0$), nên toàn bộ 352 request đều thành công ngay ở lần thử đầu tiên (`server_calls = requests = 352`), không có retry và không có case fallback. |
| `fault=0.05` | 18 | 0 | Với $F = 0.05$, kỳ vọng tổng retry là $352 \times (0.05 + 0.05^2) \approx 18.5$. Xác suất một request lỗi liên tiếp cả 3 lần thử chỉ là $0.05^3 = 0.000125$ (kỳ vọng $\approx 0.044$ case trên 352 lời gọi), nên cơ chế retry sẽ che gần như hoàn toàn lỗi và không phát sinh fallback. |
| `fault=0.2` | 84 | 3 | Với $F = 0.2$, kỳ vọng tổng retry là $352 \times (0.2 + 0.2^2) \approx 84.5$ (thực tế có thể thấp hơn đôi chút nếu vài case dừng sớm do fallback). Xác suất cạn 3 lần thử tăng mạnh lên $0.2^3 = 0.008$, kỳ vọng khoảng $352 \times 0.008 \approx 2.82$ (tức khoảng 2–4 case) sẽ ném `GatewayError(transient)` và rơi về fallback `insufficient_evidence`. |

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

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
