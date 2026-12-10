# Bonus 2 · AG-UI (Live Investigation Timeline & Follow-up Chat)

Web app hai khung dùng giao thức **AG-UI** (`ag-ui-protocol`) stream sự kiện trực tiếp từ
`solve_case` qua SSE mà **không sửa** `src/student_agent/workflow.py`:

- `ObservingGateway`: bọc `ResilientGateway`, phát `TOOL_CALL_START` → `TOOL_CALL_ARGS` →
  `TOOL_CALL_END` → `TOOL_CALL_RESULT` (chỉ gồm `{evidence_ref, domain, found}`).
- `ObservingTrace`: bọc `TraceWriter` (ghi riêng vào `traces/agui-trace.jsonl`), phát
  `STEP_STARTED` / `STEP_FINISHED` và `STATE_DELTA` (`add /timeline/-`).
- Chat hậu kiểm theo `threadId`: trả lời câu hỏi tiếp theo **chỉ từ `output` đã giải** qua
  `LLMGateway` kèm rule fallback xác định (`answer_followup_rules`).

## Cách chạy & kiểm thử

```powershell
# Chạy bộ test thứ tự sự kiện, JSON Patch, chat follow-up và lỗi RUN_ERROR
.\.venv\Scripts\pytest.exe -q advanced/ag_ui/test_ag_ui.py

# Terminal 1: bật MCP Evidence Gateway (có thể thêm --fault-rate 0.05 để xem retry)
.\.venv\Scripts\day24.exe mock-server --fault-rate 0.05

# Terminal 2: bật AG-UI web server tại http://127.0.0.1:8020
.\.venv\Scripts\python.exe -m advanced.ag_ui.app --port 8020
```
