# Báo cáo Day 24 · Track 3 · TranDucManh · 2A202603615

Fork: https://github.com/trmanh204/K5-L3A-Track3-Day24-TranDucManh-2A202603615-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `bf601a4` (`bf601a41469a8127ece7ca8cdb7c85cdaaec0b00`, thời điểm `2026-12-10T16:20:22+07:00` = `2026-12-10T09:20:22Z`, trước lần chạy `fault=0` đầu tiên lúc `2026-12-10T09:20:43Z`).

Hệ thống ở lần chạy `dev` không lỗi thực hiện **352** yêu cầu MCP cho 100 case (trung bình 3,52 request/case). Với `RetryPolicy(max_attempts=3)` trong `resilience.py`, mỗi lời gọi có xác suất lỗi độc lập $F$, nên kỳ vọng số lần retry trên mỗi request là $F + F^2$ và xác suất một request cạn hết 3 lần thử (gây fallback) là $F^3$.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Server không tiêm lỗi 503 ($F = 0$), nên toàn bộ 352 request đều thành công ngay ở lần thử đầu tiên (`server_calls = requests = 352`), không có retry và không có case fallback. |
| `fault=0.05` | 18 | 0 | Với $F = 0.05$, kỳ vọng tổng retry là $352 \times (0.05 + 0.05^2) \approx 18.5$. Xác suất một request lỗi liên tiếp cả 3 lần thử chỉ là $0.05^3 = 0.000125$ (kỳ vọng $\approx 0.044$ case trên 352 lời gọi), nên cơ chế retry sẽ che gần như hoàn toàn lỗi và không phát sinh fallback. |
| `fault=0.2` | 84 | 3 | Với $F = 0.2$, kỳ vọng tổng retry là $352 \times (0.2 + 0.2^2) \approx 84.5$ (thực tế có thể thấp hơn đôi chút nếu vài case dừng sớm do fallback). Xác suất cạn 3 lần thử tăng mạnh lên $0.2^3 = 0.008$, kỳ vọng khoảng $352 \times 0.008 \approx 2.82$ (tức khoảng 2–4 case) sẽ ném `GatewayError(transient)` và rơi về fallback `insufficient_evidence`. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Ở điều kiện `fault=0`: dự đoán khớp tuyệt đối (`retries = 0`, `fallback_cases = 0` so với thực đo `0` và `0`).
- Ở điều kiện `fault=0.05`: dự đoán `retries = 18`, `fallback_cases = 0` rất sát thực đo (`retries = 19`, `fallback_cases = 0`, chênh lệch chỉ $+1$ retry trên 352 requests).
- Ở điều kiện `fault=0.2`: dự đoán `retries = 84`, `fallback_cases = 3`, trong khi thực đo ghi nhận `retries = 71` (thấp hơn kỳ vọng $84.48$ khoảng $13.5$ lần, tương đương $1.27\sigma$ với $\sigma \approx 10.6$) và `fallback_cases = 0`. Nguyên nhân sai lệch là **dao động ngẫu nhiên Bernoulli trên một mẫu chạy đơn lẻ** (vì `day24 mock-server` không cố định seed): xác suất một request lỗi cả 3 lần liên tiếp ở `fault=0.2` là $p = 0.2^3 = 0.008$, nên xác suất cả 352 request độc lập đều không có request nào gặp chuỗi 3 lỗi 503 liên tiếp là $(1 - 0.008)^{352} \approx 5.92\%$ — hoàn toàn khả dĩ trong một lần chạy thực nghiệm. Do đó `ResilientGateway` đã che được toàn bộ 71 lỗi 503 ở lần chạy `fault=0.2` này; tuy nhiên nếu chạy lặp nhiều lần ở `fault=0.2` thì trung bình vẫn sẽ có $\approx 2.82$ case bị fallback (xem thêm kịch bản `full_outage` ở Mục 2).

## 1. Thí nghiệm độ bền

Số lấy nguyên vẹn từ `results/runs.csv` (cột `note`, `workflow_sha`, `requests`, `server_calls`, `retries`, `failures`, `fallback_cases`). Lần chạy nộp bài cuối cùng (`note="final"`, server `fault=0`) cũng có `requests=352`, `server_calls=352`, `retries=0`, `failures=0`, `fallback_cases=0` cùng `workflow_sha=937012e6fb6f`.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `937012e6fb6f` | 352 | 352 | 0 | 0 | 0 |
| `fault=0.05` | `937012e6fb6f` | 352 | 371 | 19 | 0 | 0 |
| `fault=0.2` | `937012e6fb6f` | 352 | 423 | 71 | 0 | 0 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Trong 3 điều kiện đo với `max_attempts=3` trên 100 case (`352` logical requests), cơ chế retry che được `19/19` lỗi tạm thời ở điều kiện `fault=0.05` (`failures=0`, `fallback_cases=0`) và `71/71` lỗi tạm thời ở điều kiện `fault=0.2` (`failures=0`, `fallback_cases=0`). Xét theo mô hình xác suất $1 - (1 - F^3)^{352}$, vùng an toàn gần như không fallback nằm quanh `fault <= 0.05` (xác suất có ít nhất 1 fallback chỉ $4.3\%$), còn từ `fault=0.2` trở lên xác suất xuất hiện ít nhất 1 case fallback đã đạt $94.1\%$ (trung bình $\approx 2.82$ case/lần chạy).
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** `requests` đếm số lời gọi logic từ các agent (không đổi ở mức `352` khi không có case dừng sớm), còn `server_calls` đếm mọi nỗ lực HTTP thực sự gửi tới MCP server kể cả các lần thử lại sau lỗi 503. Với `cache_hits=0` và `inflight_joins=0`, ta luôn có đẳng thức `server_calls = requests + retries`: ở điều kiện `fault=0`, `server_calls = 352` (chênh `0` so với `requests = 352`); ở điều kiện `fault=0.05`, `server_calls = 371` (nhiều hơn `requests = 352` đúng **+19 lần**, tăng `5.40%`); ở điều kiện `fault=0.2`, `server_calls = 423` (nhiều hơn `requests = 352` đúng **+71 lần**, tăng `20.17%`).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** Ở lần chạy `fault=0.2` ghi trong `results/runs.csv`, có **0 case** bị fallback (`fallback_cases=0`, `failures=0`) do toàn bộ 71 lỗi 503 đều hồi phục trong phạm vi 3 lần thử. Tuy nhiên, khi một case bất kỳ gặp 3 lỗi 503 liên tiếp (ví dụ kịch bản `full_outage` trong `day24 simulate`), `ResilientGateway` sẽ ném `GatewayError(transient)` và CLI (`cli.py` + `fallback.py`) sẽ ghi đè kết luận của case đó thành `primary_issue="insufficient_evidence"`, `case_status="needs_investigation"`, `confidence=0.2`, `recommended_refund_brl=0`, không có `evidence_refs` đầy đủ và thiếu chuỗi `handoff` trong trace — dẫn tới mất điểm semantic/evidence/workflow (thậm chí 0 điểm vì hard gate thiếu required evidence) cho case đó dù các case còn lại vẫn chạy xong bình thường. Vì vậy lần chạy cuối nộp bài (`note="final"`) bắt buộc phải chạy trên server `fault=0`.

## 2. Naive so với resilient (`day24 simulate`)

Kết quả chạy `day24 simulate` trên 11 kịch bản lỗi giả lập offline:

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -             
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -             
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -             
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- **Kịch bản naive crash (`server_503_twice`)**: Ở điều kiện `get_order` trả `503 service unavailable` hai lần liên tiếp rồi mới thành công, chế độ `naive` bị **CRASH ngay ở lần gọi thứ 1** (`calls=1`) làm dừng cả tiến trình. Trong `resilience.py`, hàm `classify()` nhận diện chuỗi `"503"` / `"unavailable"` trong `TRANSIENT_MARKERS` thành `ErrorKind.TRANSIENT`, sau đó `_call_with_retry()` thực hiện retry có giới hạn (`max_attempts=3`) với exponential backoff + jitter (`RetryPolicy.delay`), giúp chế độ `resilient` vượt qua cả 2 lần 503 (`retry=2`, `calls=4`) và hoàn tất ở trạng thái `OK`.
- **Kịch bản gọi trùng (`duplicate_calls`)**: Khi 3 agent gọi đồng thời rồi gọi lặp lại `get_order`, chế độ `naive` gửi đủ **5 lời gọi** lên server (`calls=5`), trong khi `ResilientGateway` dùng `idempotency_key(case_id, tool, args)` kết hợp bảng `_inflight` (`inflight_joins`) và bộ nhớ cache `_results` (`cache_hits`) nên loại bỏ được **3 lời gọi thừa** (`dedup=3`), chỉ gửi đúng **2 lời gọi** tới server (`calls=2`, giảm `60%` số lời gọi).

## 3. Phân tích 3 case

Số liệu và `evidence_ref` dưới đây lấy trực tiếp từ `outputs/` và `traces/trace.jsonl` của lần chạy `final` (`fault=0`).

### 3.1 Một case `insufficient_evidence` (`L3A_MOCK_007`)

- **Lời khách**: `"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"` (`customer_id: null`, `referenced_order_ids: ["17730abfa8d9d28e57620c6e99043790"]`).
- **Luồng agent & tool**: `coordinator` giao `order-agent` (`LOOKUP_ORDER`) gọi `get_order(case_id="L3A_MOCK_007", order_id="17730abfa8d9d28e57620c6e99043790")`. Server trả về evidence hợp lệ với `data={"order_id": "17730abfa8d9d28e57620c6e99043790", "found": false}` kèm cảnh báo `"entity not found in source system"`. `order-agent` ghi `tool_result_consumed` và bàn giao `ORDER_NOT_FOUND` về `coordinator`; hệ thống dừng ngay (không gọi thừa payment/shipment/policy).
- **Evidence ref đã trích dẫn**: `ev_MOCK_GVwUONl0jlLV3YV2fOwWG0Hjb5-m9Nl1` (bằng chứng của sự vắng mặt — chứng minh đơn không tồn tại trong hệ thống nguồn).
- **Kết luận & confidence**: `primary_issue="insufficient_evidence"`, `case_status="needs_investigation"`, `confidence=0.25`, `recommended_refund_brl=0.0`, `affected_entities` đều rỗng, `responsible_parties=[{"party_type": "unknown", "party_id": null}]`, `resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"]`. `verifier` xác nhận `PASS` vì confidence thấp ($\le 0.4$), không hoàn tiền và ref hợp lệ thuộc đúng case.

### 3.2 Một case có `data_conflicts` (`L3A_MOCK_022`)

- **Lời khách**: `"Order e6b23db78d4473c921fb9315e04b5c0f arrived 11 days late. I want compensation."`
- **Luồng agent & tool**:
  1. `order-agent` gọi `get_order` → `ev_MOCK_2ZLepvdike6Bph-ecdYajjHMTeq9YZq9`: `order_status="delivered"`, `order_delivered_customer_date="2017-05-17 09:30:02"`, `order_estimated_delivery_date="2017-05-12 00:00:00"`.
  2. `shipment-agent` gọi `get_shipment` → `ev_MOCK_xsWxSy-i1_LzSLbRUP9UtjpNxqdypQ_G`: `shipment_id="shp_11877dc23be99ccb"`, `delivered_at="2017-05-18 18:30:02"`, `handed_to_carrier_at="2017-05-04 11:36:47"`. Phát hiện xung đột trường `delivered_at` giữa nguồn `order` (`2017-05-17 09:30:02`) và `shipment` (`2017-05-18 18:30:02`).
  3. `policy-agent` gọi `get_policy(topic="data_sources")` → `ev_MOCK_EQ1norIMw5kVdFjzGQ8OCJbOZ7FiSTQe`: quy định `"Carrier tracking (shipment) is authoritative over the order record."`, phát `policy_decided(USE_SHIPMENT_DELIVERED_AT)` và ghi `data_conflicts` chọn `selected_source="shipment"`.
  4. Theo ngày lịch, `2017-05-18 > 2017-05-12` (trễ 6 ngày, khác lời khách khai "11 days late"). `order-agent` gọi `get_order_items` → `ev_MOCK_gafqgrLTyvY_Ynzkvh3ZIdwnXt-Y82u_`: đơn có **2 item từ 2 seller khác nhau** (`c1d1ebb4745cc43cb6f05e9c8a705c9a` với `freight_value=19.21` và `cac4c8e7b1ca6252d8f20b2fc1a2e4af` với `freight_value=13.44`, tổng phí vận chuyển `32.65 BRL`), cả hai đều có `shipping_limit_date="2017-04-26 21:01:54"`. Vì `handed_to_carrier_at` (`2017-05-04 11:36:47`) muộn hơn `max(shipping_limit_date)` (`2017-04-26 21:01:54`), lỗi thuộc về phía seller.
  5. `policy-agent` gọi `get_policy(topic="late_delivery")` → `ev_MOCK_R2auMwpseLjDKrPg_UqaiV1IwrTHS2zq`, phát `policy_decided(LATE_DELIVERY_SELLER_FAULT)`.
- **Kết luận & confidence**: `primary_issue="late_delivery_seller"`, `case_status="action_required"`, `confidence=0.90` (hạ nhẹ `0.05` so với case không xung đột nguồn), `recommended_refund_brl=32.65` (`entity_id="e6b23db78d4473c921fb9315e04b5c0f"`), `responsible_parties` liệt kê đầy đủ cả 2 `seller_id` khớp `affected_entities.seller_ids`, `verifier` báo `PASS`.

### 3.3 Một case dễ làm sai / bẫy nghiệp vụ (`L3A_MOCK_033`)

- **Lời khách**: `"Order cdd1432a23108f3aff0acc23792b8285 arrived more than a week late, I want a refund of the shipping."`
- **Vì sao rất dễ làm sai**: Nếu kiểm tra mốc bàn giao của seller trước khi kiểm tra đơn có giao trễ tới khách hay không, ta thấy `handed_to_carrier_at="2018-05-17 14:56:00"` muộn hơn `shipping_limit_date="2018-05-17 03:15:15"` gần 11,7 giờ và sẽ kết luận nhầm là `late_delivery_seller` kèm hoàn `10.37 BRL` phí vận chuyển! Tuy nhiên thực tế đơn được giao tới khách vào ngày `2018-05-18 19:32:22` — **sớm hơn 5 ngày** so với `estimated_delivery_date="2018-05-23 00:00:00"`.
- **Luồng agent & evidence đã dùng**:
  1. `order-agent` gọi `get_order` → `ev_MOCK_YODQC77ui0sEWHSV3AgEeZ_6pQgi2KB7` (`order_status="delivered"`, `order_estimated_delivery_date="2018-05-23 00:00:00"`).
  2. `shipment-agent` gọi `get_shipment` → `ev_MOCK_6S2KXeZSmhzByfHguIX2VxlQON_xn02d` (`shipment_id="shp_cb47682e62f91775"`, `delivered_at="2018-05-18 19:32:22"`).
  3. `policy-agent` gọi `get_policy(topic="late_delivery")` → `ev_MOCK_3321DVcN9en21T8MKiUzoiLuJKik6l33`, xác nhận quy tắc chỉ tính trễ khi ngày lịch giao hàng sau `order_estimated_delivery_date`.
- **Cách xử lý & kết luận**: Workflow kiểm tra điều kiện trễ ngày lịch (`2018-05-18 <= 2018-05-23`) **trước** khi gọi `get_order_items` xét lỗi seller, nhờ đó tránh được bẫy phân loại nhầm lẫn và cũng không gọi thừa `get_order_items`. Kết luận: `primary_issue="unsupported_claim"`, `case_status="no_action"`, `confidence=0.95`, `recommended_refund_brl=0.0`, `responsible_parties=[{"party_type": "customer", "party_id": "2d235daeef950bf253fb464974d9aff6"}]`, `resolution_actions=["CLOSE_CLAIM_WITH_DELIVERY_PROOF"]`.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist (2016–2018), có tình huống được tiêm thêm (refund, trừ tiền trùng, thu thừa, xung đột nguồn) | Logic phân loại trong `workflow.py` chỉ được kiểm chứng trên lược đồ Olist và các mẫu bất thường đã biết (ví dụ trùng `authorization_id` + số tiền, hoặc 1 đơn có tối đa vài item); khi gặp dữ liệu thực tế phức tạp hơn (hoàn tiền một phần nhiều đợt, đổi trả một phần sản phẩm, chênh lệch tỷ giá/phí cổng thanh toán), các luật xác định hiện tại có thể phân loại sai hoặc bỏ sót trường hợp biên. |
| Lời khiếu nại sinh từ mẫu câu tiếng Anh ngắn gọn, luôn chứa sẵn `referenced_order_ids` | Bộ định tuyến `_complaint_hint` dựa trên từ khoá tiếng Anh hoạt động chính xác 100% trên 100 mẫu câu mô phỏng nhưng sẽ giảm mạnh độ chính xác trước tin nhắn thật nhiều ngôn ngữ, sai chính tả, mỉa mai, không ghi mã đơn hàng hoặc gộp nhiều khiếu nại (vừa trễ vừa trừ trùng) trong cùng một hội thoại. |
| Gateway chạy local (`day24 mock-server`), lỗi tiêm ngẫu nhiên Bernoulli 503 theo `--fault-rate` | Thí nghiệm độ bền chứng minh `ResilientGateway` xử lý tốt lỗi 503 độc lập ngắn hạn, nhưng chưa phản ánh các sự cố mạng thật như lỗi tương quan kéo dài (cascading outage nhiều phút khiến cả 3 lần retry đều thất bại cùng lúc), timeout nghẽn TCP, rate limit theo cửa sổ thời gian (429 với `Retry-After`) hay dữ liệu nhất quán cuối cùng (eventual consistency) giữa các microservice. |
| Chấm bằng scorer tự động so với đáp án có sẵn | Điểm scorer cao đảm bảo tuân thủ chặt JSON Schema, provenance và tập luật nghiệp vụ cố định của bộ đề, nhưng không đo lường được chất lượng giao tiếp với khách hàng, khả năng phán đoán các trường hợp ngoại lệ nhân văn (goodwill refund) hay chi phí vận hành thực tế của đội ngũ chăm sóc khách hàng. |

## 5. Ghi nhận hỗ trợ

- **Công cụ AI đã dùng**: Trợ lý AI Antigravity (mô hình Gemini) được sử dụng để phân tích cấu trúc dự án, kiểm tra tài nguyên máy, hỗ trợ thiết kế và lập trình `src/student_agent/workflow.py`, hoàn thiện tài liệu `ARCHITECTURE.md`, viết mã nguồn + bài test tự động cho 2 bài bonus (`advanced/mcp_apps/`, `advanced/ag_ui/`), và rà soát đối chiếu số liệu trong báo cáo. Toàn bộ mã nguồn, kết quả chạy `results/runs.csv`, `outputs/`, `traces/` và `submission/submission.zip` đều được chạy, kiểm chứng trực tiếp trên máy cá nhân và đã được học viên đọc hiểu đầy đủ từng thành phần.
- **Tài liệu đã đọc**: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `RUBRIC.md`, `RULES.md`, `SUBMISSION.md`, `CHECKPOINTS.md`, `contracts/schemas/*.json`, `contracts/scoring/scoring-policy-v2.json`, `docs/advanced/01-mcp-apps.md`, `docs/advanced/02-ag-ui.md`.
- **Người đã trao đổi**: Không trao đổi mã nguồn hay số liệu với học viên khác.

## 6. Bonus (nếu làm)

Đã hoàn thiện **cả 2 bài tập nâng cao** trong thư mục `advanced/` (xem [advanced/README.md](../../advanced/README.md)), vượt qua toàn bộ **6/6 bài test tự động** (`pytest -q advanced/`) và **0 lỗi lint** (`ruff check advanced/`).

### 6.1 Bonus 1 · MCP Apps (`advanced/mcp_apps/`)

- **Thành phần**: MCP server `case-review` ([server.py](../../advanced/mcp_apps/server.py)) dùng `mcp.server.apps.Apps`, gắn giao diện HTML tự chứa ([review.html](../../advanced/mcp_apps/review.html)) qua `ui://case-review/review.html` (MIME `text/html;profile=mcp-app`), giao tiếp JSON-RPC qua `postMessage` (`ui/initialize`, `ui/notifications/initialized`, `tool-input`, `tool-result`, `tools/call`, `size-changed`), chỉ dùng `textContent` (không dùng `innerHTML`) và chỉ đọc `outputs/` + `traces/trace.jsonl`.
- **Công cụ**: `review_case(case_id)` (phát hiện cả `evidence_ref` không có `tool_result_consumed` tương ứng), `flag_case(case_id, reason_code)` (`visibility=["app"]`, ghi idempotent vào `review/flags.jsonl`), `list_cases()`, `list_flagged()`. Chặn path traversal bằng `CASE_ID_PATTERN` và kiểm tra `reason_code` theo `^[A-Z][A-Z0-9_]{2,79}$`.
- **Kiểm thử in-process (`test_mcp_apps.py`)**: `3 passed` bằng `mcp.Client(server)` kiểm tra metadata `_meta.ui`, MIME resource, phát hiện ref không liên kết, chặn `../secrets`, và tính idempotent của `flag_case`.
- **Demo duyệt 3 case & đánh dấu 1 case** (kết quả gọi trực tiếp `review_case` qua `mcp.Client` trên `outputs/` lần chạy `final`):
  | `case_id` | `primary_issue` | `case_status` | `confidence` | Hoàn tiền (BRL) | Evidence (`unlinked`) | Conflicts | Timeline events | Đánh dấu (`flag_case`) |
  |---|---|---|---|---|---|---|---|---|
  | `L3A_MOCK_007` | `insufficient_evidence` | `needs_investigation` | `0.25` | `0.00` | `1` (`0`) | `0` | `6` | Không |
  | `L3A_MOCK_022` | `late_delivery_seller` | `action_required` | `0.90` | `32.65` | `5` (`0`) | `1` | `20` | `DATA_CONFLICT_VERIFY` |
  | `L3A_MOCK_033` | `unsupported_claim` | `no_action` | `0.95` | `0.00` | `3` (`0`) | `0` | `13` | Không |
- **Cách chạy**: `.\.venv\Scripts\python.exe -m advanced.mcp_apps.server --transport streamable-http --port 8010`.
- **Trả lời câu hỏi thảo luận**: (1) Tách server duyệt khỏi Evidence Gateway giúp đảm bảo nguyên tắc phân tách quyền (separation of duties): server duyệt chỉ đọc kết quả đầu ra và không bao giờ chạm dữ liệu gốc hay sinh `ev_...` mới; (2) Nên yêu cầu người duyệt khi `confidence < 0.8`, `recommended_refund_brl` vượt ngưỡng giá trị cao (ví dụ > 200 BRL), có `data_conflicts`, hoặc có `unlinked_evidence_refs`; (3) Tuyệt đối không đưa API key, `.env`, prompt hệ thống, chain-of-thought hay PII nhạy cảm của khách hàng qua kênh `postMessage`.

![MCP Apps Case Review UI](assets/mcp_apps_review_ui.png)

### 6.2 Bonus 2 · AG-UI (`advanced/ag_ui/`)

- **Thành phần**: Web app Starlette + SSE ([app.py](../../advanced/ag_ui/app.py)) và giao diện hai khung tự chứa ([index.html](../../advanced/ag_ui/index.html)) bọc trực tiếp `solve_case` mà **không sửa** `workflow.py`:
  - `ObservingGateway` phát chuỗi `TOOL_CALL_START` → `TOOL_CALL_ARGS` → `TOOL_CALL_END` → `TOOL_CALL_RESULT` (chỉ gửi tóm tắt `{evidence_ref, domain, found, retries}`, làm nổi bật `[RETRIED xN · RECOVERED]` khi có retry từ `ResilientGateway` và không gửi dữ liệu thô).
  - `ObservingTrace` ghi riêng vào `traces/agui-trace.jsonl`, phát cặp `STEP_STARTED`/`STEP_FINISHED` và `STATE_DELTA` (`add /timeline/-`).
  - Khung chat hậu kiểm theo `threadId` trả lời câu hỏi tiếp theo hoàn toàn từ `output` đã giải (qua `LLMGateway` kèm rule fallback `answer_followup_rules`).
- **Kiểm thử (`test_ag_ui.py`)**: `3 passed` kiểm tra toàn bộ quy tắc thứ tự sự kiện (`RUN_STARTED` → ... → `RUN_FINISHED`), áp tuần tự `STATE_SNAPSHOT` + mọi `STATE_DELTA` cho `status="done"` và đủ 5 loại trace event bắt buộc, chat follow-up cùng `threadId`, ném lỗi kết thúc bằng `RUN_ERROR`, và xác nhận `retries >= 1` vẫn hoàn tất khi có lỗi tạm thời.
- **Demo `--fault-rate 0.05`**: Chạy `day24 mock-server --fault-rate 0.05` trên `L3A_MOCK_022`, UI ghi nhận trực tiếp `get_order` bị lỗi 503 và hồi phục sau 1 lần retry (`[RETRIED x1 · RECOVERED]`, `"retries": 1`), hoàn tất `done` và trả lời chính xác 2 câu hỏi hậu kiểm.
- **Cách chạy**: Terminal 1 chạy `day24 mock-server --fault-rate 0.05`; Terminal 2 chạy `.\.venv\Scripts\python.exe -m advanced.ag_ui.app --port 8020` rồi mở `http://127.0.0.1:8020`.
- **Trả lời câu hỏi thảo luận**: (1) `TOOL_CALL_RESULT` chỉ nên mang tóm tắt `{evidence_ref, domain, found}` để tránh rò rỉ PII khách hàng lên trình duyệt và giảm băng thông SSE; (2) `STATE_DELTA` tiết kiệm băng thông cho cập nhật tăng dần, còn `STATE_SNAPSHOT` nên gửi lúc khởi tạo hoặc khi client mất kết nối/reconnect cần đồng bộ lại toàn bộ trạng thái; (3) Khi người dùng đóng tab giữa chừng, backend nên nhận tín hiệu ngắt kết nối (disconnect) để hủy `asyncio.Task` đang chạy (`task.cancel()`) và dọn cache `forget_case()` nhằm tránh rò rỉ tài nguyên.

![AG-UI Live Timeline and Follow-up Chat](assets/ag_ui_timeline_chat.png)
