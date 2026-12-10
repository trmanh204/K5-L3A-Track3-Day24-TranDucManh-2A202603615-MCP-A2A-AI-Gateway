# Bonus 1 · MCP Apps (`case-review`)

MCP server đọc-duy-nhất (read-only) trên `outputs/` và `traces/trace.jsonl`, cung cấp giao diện
duyệt case nhúng (`ui://case-review/review.html`, MIME `text/html;profile=mcp-app`) theo chuẩn
MCP Apps (`io.modelcontextprotocol/ui`).

## Các tool

| Tool | Visibility | Chức năng |
|---|---|---|
| `review_case(case_id)` | model + app (gắn UI) | Trả `structuredContent` gồm assessment, refund, bên chịu trách nhiệm, `data_conflicts`, timeline trace và đối chiếu `evidence_ref` ↔ `tool_result_consumed` (phát hiện ref "không liên kết") |
| `flag_case(case_id, reason_code)` | `["app"]` (chỉ UI) | Ghi idempotent vào `review/flags.jsonl` (không sửa `outputs/`) |
| `list_cases()` | model | Liệt kê các case đã giải trong `outputs/` |
| `list_flagged()` | model | Liệt kê các case đã bị đánh dấu trong `review/flags.jsonl` |

## Cách chạy & kiểm thử

```powershell
# Cài phụ thuộc bonus
.\.venv\Scripts\python.exe -m pip install -e ".[dev,advanced]"

# Chạy test client in-process
.\.venv\Scripts\pytest.exe -q advanced/mcp_apps/test_mcp_apps.py

# Khởi chạy MCP server (stdio cho IDE/host hoặc streamable-http trên cổng 8010)
.\.venv\Scripts\python.exe -m advanced.mcp_apps.server --transport streamable-http --port 8010
```
