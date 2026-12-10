# Bài tập nâng cao (Bonus) · Day 24 · Track 3

Thư mục này chứa cả 2 bài tập nâng cao:

1. **[MCP Apps (`advanced/mcp_apps/`)](mcp_apps/README.md)**: MCP server `case-review` chỉ đọc
   `outputs/` và `traces/trace.jsonl`, cung cấp UI nhúng `ui://case-review/review.html`
   (`text/html;profile=mcp-app`), phát hiện `evidence_ref` không liên kết và cho phép đánh dấu
   case idempotent (`flag_case` với `visibility=["app"]`).
2. **[AG-UI (`advanced/ag_ui/`)](ag_ui/README.md)**: Web app hai khung stream sự kiện SSE từ
   `solve_case` qua `ObservingGateway` / `ObservingTrace` (`TOOL_CALL_*`, `STEP_*`,
   `STATE_SNAPSHOT`/`STATE_DELTA`) cùng khung chat hỏi đáp dựa hoàn toàn trên output đã giải.

## Chạy toàn bộ test bonus

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,advanced]"
.\.venv\Scripts\pytest.exe -q advanced/
.\.venv\Scripts\ruff.exe check advanced/
```
