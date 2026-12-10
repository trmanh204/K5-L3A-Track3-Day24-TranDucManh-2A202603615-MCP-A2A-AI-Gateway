# Architecture Record · Day 24 · Track 3

Tài liệu mô tả thiết kế có thể kiểm chứng của hệ multi-agent điều tra khiếu nại thương mại điện tử
(`src/student_agent/workflow.py`, variant `l3a`, schema `day24-l3a-output-v2`). Không chứa prompt
bí mật, chain-of-thought hay khoá API.

## 1. System overview

Hệ thống vận hành theo mô hình **Coordinator – Specialist Agents – Verifier**, cách ly hoàn toàn
việc truy cập dữ liệu qua `ResilientGateway` tới MCP Evidence Gateway (`day24 mock-server`):

```mermaid
flowchart LR
    IN["inputs/<case_id>.json"] --> CLI["day24 run (CLI)<br/>emit case_received"]
    CLI --> COORD["Coordinator<br/>(solve_case)"]
    COORD -- "task_assigned" --> ORD["order-agent<br/>get_order, get_order_items"]
    COORD -- "task_assigned" --> PAY["payment-agent<br/>get_payments"]
    COORD -- "task_assigned" --> SHP["shipment-agent<br/>get_shipment"]
    COORD -- "task_assigned" --> REF["refund-agent<br/>get_refunds"]
    COORD -- "task_assigned" --> POL["policy-agent<br/>get_policy"]
    ORD & PAY & SHP & REF & POL -- "gateway.call(case_id=...)" --> RG["ResilientGateway<br/>idempotency · retry · timeout"]
    RG -- "MCP HTTP + Bearer key" --> SRV["MCP Evidence Gateway"]
    ORD & PAY & SHP & REF & POL -- "tool_result_consumed + handoff" --> COORD
    COORD -- "draft output" --> VER["verifier<br/>kiểm tra invariant"]
    VER -- "verification_completed" --> OUT["outputs/<case_id>.json<br/>traces/trace.jsonl"]
```

Luồng xử lý từng case:
1. CLI ghi `case_received` rồi gọi `solve_case(case, gateway, trace)`.
2. Coordinator trích `order_id` đầu tiên từ `referenced_order_ids` và giao `order-agent` tra cứu
   đơn hàng (`get_order`). Nếu không có `order_id` hoặc `found=false`, hệ thống kết luận ngay
   `insufficient_evidence` (trích dẫn chính `evidence_ref` của `found=false`).
3. Dựa trên `order_status` thật từ MCP (`canceled`, `unavailable`, `delivered`) kết hợp gợi ý định
   tuyến bằng bộ luật (`_complaint_hint`, không tin lời khách làm sự thật), Coordinator điều phối
   đúng các agent chuyên trách tối thiểu cần thiết để tối ưu độ chính xác evidence (F1).
4. `policy-agent` truy vấn luật nghiệp vụ (`refund`, `refund_sla`, `payments`, `late_delivery`, và
   `data_sources` khi có xung đột giữa `order` và `shipment`) và ghi `policy_decided`.
5. `verifier` kiểm tra toàn bộ invariant trước khi chốt, ghi `verification_completed`, rồi CLI
   validate schema output và ghi `case_finalized`.

## 2. Agent ownership

Mỗi actor bị giới hạn chặt trong phạm vi tool thuộc miền của mình (least privilege):

| Actor | Input | Trách nhiệm & quyền gọi MCP tool | Output / handoff |
| --- | --- | --- | --- |
| `coordinator` | `case` (JSON khiếu nại) và kết quả từ các specialist | **Không gọi MCP tool.** Phân loại sơ bộ bằng luật từ khoá (`_complaint_hint`), giao việc (`task_assigned`), điều phối nhánh nghiệp vụ và dựng bản nháp `day24-l3a-output-v2`. | Chuyển bản nháp output cho `verifier`. |
| `order-agent` | `case_id`, `order_id` | Chỉ gọi `get_order` và `get_order_items`. Xác nhận đơn tồn tại (`found`), lấy `order_status`, tổng `price + freight_value`, `shipping_limit_date` và danh sách `item_id`/`seller_id`. Không gọi `get_seller` khi `items` rỗng. | `handoff`: `ORDER_FOUND` / `ORDER_NOT_FOUND`, `ITEMS_FOUND` / `ITEMS_EMPTY`. |
| `payment-agent` | `case_id`, `order_id` | Chỉ gọi `get_payments`. Trả về danh sách các lần capture, `payment_reference`, `authorization_id`, `payment_value` để phân biệt `duplicate_charge`, `payment_mismatch` và `valid_split_payment`. | `handoff`: `PAYMENTS_RETRIEVED` / `NO_PAYMENTS`. |
| `shipment-agent` | `case_id`, `order_id` | Chỉ gọi `get_shipment`. Lấy `shipment_id`, `carrier_id`, `handed_to_carrier_at`, `estimated_delivery_date` và `delivered_at` từ hãng vận chuyển. | `handoff`: `SHIPMENT_FOUND` / `SHIPMENT_NOT_FOUND`. |
| `refund-agent` | `case_id`, `order_id` | Chỉ gọi `get_refunds`. Kiểm tra đơn huỷ đã có yêu cầu hoàn tiền (`pending` trong hạn SLA hay `failed` do cổng thanh toán) hay chưa có refund nào. | `handoff`: `REFUNDS_FOUND` / `NO_REFUNDS`. |
| `policy-agent` | `case_id`, `topic` | Chỉ gọi `get_policy(topic)` cho 5 chủ đề: `refund`, `refund_sla`, `payments`, `late_delivery`, `data_sources`. Áp chính sách chính thức làm căn cứ số tiền hoàn, bên chịu trách nhiệm và ưu tiên nguồn dữ liệu. | `policy_decided` + `handoff`: `POLICY_<TOPIC>_APPLIED`. |
| `verifier` | Bản nháp output + `CaseContext.consumed_refs` | **Không gọi MCP tool.** Kiểm tra chéo 5 nhóm invariant (schema, evidence ownership, tổng tiền hoàn, nhất quán status/action/confidence, trách nhiệm seller) và hạ cấp kết luận nếu vi phạm. | `verification_completed` (`PASS` hoặc `DOWNGRADED_<VIOLATION>`). |

Các tool `get_customer`, `get_product`, `get_seller` không được gọi vì không cần thiết cho 11 loại
vấn đề trong tập L3A, giúp tránh gọi thừa và giữ precision cao cho nhóm evidence.

## 3. Giao tiếp giữa các agent

- **Message envelope & correlation**: Toàn bộ phiên điều tra của một case dùng chung một
  `CaseContext` gắn cố định `case_id`. Mọi lời gọi tool qua `CaseContext.fetch(actor, tool_name, **args)`
  bắt buộc truyền `case_id=self.case_id`, nên không thể phát sinh truy vấn hoặc trộn evidence chéo case.
- **Điều kiện handoff (DAG có hướng, không vòng lặp)**:
  1. `coordinator` → `order-agent` (`LOOKUP_ORDER`). Nếu `ORDER_NOT_FOUND` → dừng điều tra và chuyển thẳng tới `verifier`.
  2. Nếu `order_status == "canceled"`: gọi `refund-agent` (`CHECK_REFUNDS`) trước; nếu có `failed`/`pending` → `policy-agent` (`refund_sla`); nếu `NO_REFUNDS` → `payment-agent` + `policy-agent` (`refund`).
  3. Nếu `order_status == "unavailable"`: `order-agent` (`LOOKUP_ORDER_ITEMS`) → `payment-agent` → `policy-agent` (`refund`).
  4. Nếu đơn đã giao (`delivered`) và nhánh thanh toán: `order-agent` (`LOOKUP_ORDER_ITEMS`) → `payment-agent` → `policy-agent` (`payments`).
  5. Nếu đơn đã giao và nhánh giao hàng: `shipment-agent` → kiểm tra xung đột `delivered_at` (nếu lệch thì `policy-agent` gọi `data_sources`) → kiểm tra trễ theo ngày lịch; nếu đúng hạn thì gọi `policy-agent` (`late_delivery`) và dừng (`unsupported_claim`), nếu trễ thì mới gọi `order-agent` (`LOOKUP_ORDER_ITEMS`) để phân định `late_delivery_seller` vs `late_delivery_logistics` theo mốc giờ `handed_to_carrier_at > max(shipping_limit_date)` và tính `freight_value`.
- **Chống vòng lặp & timeout**: Luồng điều phối là cây quyết định hữu hạn (tối đa 5 lời gọi MCP/case,
  không có chu trình gọi lại giữa các specialist). Mỗi lời gọi MCP có giới hạn `call_timeout = 60.0s`
  và tối đa `max_attempts = 3` tại `ResilientGateway`.
- **Nguyên tắc trace**: Chỉ ghi `event_type`, `actor`, `target`, `decision_code`, `tool_name`,
  `evidence_refs` và các thuộc tính định lượng (`item_count`, `primary_issue`, `recommended_refund_brl`).
  Không ghi lời khiếu nại, prompt, chuỗi suy luận hay dữ liệu cá nhân vào `traces/trace.jsonl`.

## 4. Evidence lifecycle

1. **Validate đầu vào MCP**: `EvidenceGateway.call()` kiểm tra mọi phản hồi của server theo schema
   `day24-mcp-evidence-v1` (`schema_version`, `evidence_ref`, `result_hash`, `domain`, `data`).
   Phản hồi sai contract ném `ValueError`, được `ResilientGateway` phân loại `INVALID_RESPONSE` (không retry).
2. **Idempotency & phạm vi theo case**: `ResilientGateway` tạo khoá SHA-256 từ `(case_id, tool, args)`
   để tránh gọi trùng trong cùng một case. Kết thúc mỗi case, CLI luôn gọi `gateway.forget_case(case_id)`
   để xoá cache, đảm bảo tuyệt đối không tái sử dụng `evidence_ref` sang case khác.
3. **Lưu trữ và ghi nhận tiêu thụ**: Khi một specialist nhận evidence, `CaseContext.fetch()` lưu
   `evidence_ref` vào danh sách `consumed_refs` (theo thứ tự xuất hiện, không trùng) và phát ngay
   sự kiện `tool_result_consumed(actor, tool_name, evidence_refs=[ref])` vào trace.
4. **Ánh xạ vào output & kiểm chứng nguồn gốc**: Bản nháp output chỉ trích dẫn các ref nằm trong
   `ctx.consumed_refs`. `verifier` xác minh 100% ref trong output là tập con của `consumed_refs`
   trước khi `day24 package` đối chiếu audit của server cho từng ref. Evidence có `data.found=false`
   hoặc `items: []` vẫn được giữ nguyên làm bằng chứng hợp lệ của sự vắng mặt.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 (`Error executing tool ...: 503 service unavailable, try again`) | Có: tối đa 3 lần, exponential backoff (`base_delay=0.5s`, `max_delay=8.0s`) + jitter 25%, `call_timeout=60s` (`resilience.py`) | Hết 3 lần thử thì ném `GatewayError(transient)`; CLI ghi output `insufficient_evidence` / `needs_investigation`, `confidence=0.2`, hoàn `0 BRL` (`fallback.py`), các case còn lại tiếp tục chạy bình thường | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Entity không tồn tại (`data.found=false` từ server) | Không (phản hồi hợp lệ, bằng chứng vắng mặt) | `order-agent` hoặc `shipment-agent` bàn giao `*_NOT_FOUND`; Coordinator kết luận `insufficient_evidence` (`confidence=0.25`, hoàn `0 BRL`) và trích dẫn chính `evidence_ref` đó | `tool_result_consumed`, `handoff` (`ORDER_NOT_FOUND` / `SHIPMENT_NOT_FOUND`), `verification_completed` (`PASS`) |
| Tool error `not_found` / `invalid_request` (ví dụ `outside the scope of case`) | Không: cache âm theo idempotency key trong phạm vi case | Không retry, ném `GatewayError(not_found / invalid_request)` → CLI fallback `insufficient_evidence` | `verification_completed`, `FALLBACK_TOOL_NOT_FOUND` / `FALLBACK_TOOL_INVALID_REQUEST` |
| Response sai evidence contract | Không | Phân loại `INVALID_RESPONSE`, từ chối dữ liệu hỏng, fallback `insufficient_evidence` | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`threshold=3`, `cooldown=30s`) trong `llm_gateway.py` | Rule fallback bắt buộc (`LLM_PROVIDER=""` mặc định dùng hoàn toàn bộ luật xác định, không phụ thuộc LLM) | Không trace prompt/output LLM |
| Source conflict (`order.order_delivered_customer_date` ≠ `shipment.delivered_at`) | Không (mâu thuẫn dữ liệu giữa 2 nguồn hợp lệ) | `policy-agent` gọi `get_policy(topic="data_sources")`, chọn `shipment` làm nguồn có thẩm quyền, ghi bản ghi vào `data_conflicts` và giảm `confidence` từ `0.95` xuống `0.90` | `tool_result_consumed` (`get_policy`), `policy_decided` (`USE_SHIPMENT_DELIVERED_AT`), `handoff` (`POLICY_DATA_SOURCES_APPLIED`) |
| Invalid specialist result / vi phạm invariant ở `verifier` | Không | `verifier` không sửa số liệu cho đẹp mà hạ cấp toàn bộ case về `insufficient_evidence` / `needs_investigation`, `confidence=0.25`, `recommended_refund_brl=0.0`, `resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"]` | `verification_completed`, `DOWNGRADED_<VIOLATION_CODE>` |

Kiểm thử offline: `day24 simulate` và `pytest -q` (xem `docs/resilience.md`). Retry luôn có giới hạn,
idempotent và không bao giờ biến dữ liệu thiếu thành dữ liệu phỏng đoán.

## 6. Verification invariants

Trước khi finalize, `Verifier.verify()` thực thi 5 nhóm kiểm tra tất định:
1. **Schema & định danh case**: `schema_version == "day24-l3a-output-v2"` và `output.case_id == case.case_id`.
2. **Evidence ownership & linkage**: Danh sách `evidence_refs` không rỗng, không trùng lặp và mọi ref đều nằm trong `CaseContext.consumed_refs` (đã nhận từ gateway và đã ghi `tool_result_consumed` trong chính case này).
3. **Money totals**: `abs(sum(refund_lines[].amount_brl) - recommended_refund_brl) <= 0.01`, tất cả giá trị không âm và làm tròn 2 chữ số thập phân (`BRL`).
4. **Status / action / confidence consistency**:
   - `case_status == "no_action"` ⇒ `recommended_refund_brl == 0` và `refund_lines == []`.
   - `case_status == "action_required"` ⇒ `len(resolution_actions) >= 1`.
   - Không có `resolution_actions` trùng lặp.
   - `primary_issue == "insufficient_evidence"` ⇒ `case_status == "needs_investigation"`, `recommended_refund_brl == 0`, `refund_lines == []`, và `confidence <= 0.4`.
   - `0.0 <= confidence <= 1.0`.
5. **Seller responsibility & entity consistency**: Mọi phần tử trong `responsible_parties` có `party_type == "seller"` bắt buộc có `party_id` nằm trong `affected_entities.seller_ids`; nếu `primary_issue == "late_delivery_seller"` thì bắt buộc có ít nhất một `party_type == "seller"`.

## 7. Reproducibility

- **Chế độ suy luận**: Rules-only (`LLM_PROVIDER=""` trong `.env`), hoàn toàn tất định (không có thành phần ngẫu nhiên trong `workflow.py`).
- **Môi trường & phụ thuộc**: Python `3.12.8` (yêu cầu `>=3.11`), cài trong `.venv` từ `pyproject.toml` (`httpx2>=2,<3`, `jsonschema[format]>=4.25,<5`, `mcp>=2,<3`, `python-dotenv>=1.1,<2`; bonus: `ag-ui-protocol>=1,<2`, `uvicorn>=0.30`).
- **Concurrency & retry config**: CLI xử lý tuần tự từng case trong tập 100 case (`day24 run`), `RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=8.0, jitter=0.25, call_timeout=60.0)`. Lưu ý: `day24 mock-server --fault-rate F` tiêm lỗi ngẫu nhiên theo phân bố Bernoulli không cố định seed mặc định, nên số `retries` và `fallback_cases` dao động ngẫu nhiên giữa các lần chạy ở `F > 0`.
- **Tài nguyên**: Chạy hoàn toàn trên CPU (~350 MB đĩa cho `.venv` + Olist CSV + `world.json`, < 300 MB RAM). Một lần chạy 100 case không lỗi mất ~5–15 giây; ở `fault=0.2` mất ~1 phút do retry backoff.
- **Lệnh tái lập**:
  ```powershell
  .\.venv\Scripts\day24.exe mock-server          # terminal 1 (không --fault-rate cho lần nộp cuối)
  .\.venv\Scripts\day24.exe run --note "final"   # terminal 2
  .\.venv\Scripts\day24.exe validate
  .\.venv\Scripts\day24.exe package
  .\.venv\Scripts\day24.exe verify --mssv 2A202603615
  .\.venv\Scripts\pytest.exe -q
  .\.venv\Scripts\ruff.exe check .
  ```
- Không ghi `MCP_API_KEY` hay bất kỳ token nào vào mã nguồn, báo cáo hoặc tài liệu này.
