"""Bonus 2 · AG-UI streaming server wrapping ``solve_case`` without modifying it.

Streams live MCP tool calls (``TOOL_CALL_*``), agent steps (``STEP_*``), JSON Patch
timeline/output updates (``STATE_SNAPSHOT`` / ``STATE_DELTA``), and grounded follow-up
Q&A over SSE using ``ag_ui.core`` and ``ag_ui.encoder``.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN, load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.llm_gateway import LLMGateway, build_llm_gateway_from_env
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import GatewayError, ResilientGateway, ToolOutcome
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

HTML_PATH = Path(__file__).with_name("index.html")
CASE_ID_IN_TEXT = re.compile(r"\b([A-Z0-9]+_[A-Z0-9_]+)\b")

SolverFn = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]


class ObservingGateway:
    """Wrapper around ``ResilientGateway`` that emits AG-UI ``TOOL_CALL_*`` events."""

    def __init__(
        self, inner: ResilientGateway, queue: asyncio.Queue[BaseEvent | None]
    ) -> None:
        self._inner = inner
        self._queue = queue

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        call_id = f"tc_{secrets.token_hex(6)}"
        self._queue.put_nowait(
            ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name)
        )
        safe_args = {k: v for k, v in arguments.items() if k != "api_key"}
        self._queue.put_nowait(
            ToolCallArgsEvent(
                tool_call_id=call_id,
                delta=json.dumps({"case_id": case_id, **safe_args}, ensure_ascii=False),
            )
        )
        self._queue.put_nowait(ToolCallEndEvent(tool_call_id=call_id))
        retries_before = self._inner.stats.retries
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        except Exception as exc:
            retried = self._inner.stats.retries - retries_before
            summary = {"ok": False, "error": type(exc).__name__, "retries": retried}
            self._queue.put_nowait(
                ToolCallResultEvent(
                    message_id=f"msg_{secrets.token_hex(6)}",
                    tool_call_id=call_id,
                    content=json.dumps(summary, ensure_ascii=False),
                    role="tool",
                )
            )
            raise

        retried = self._inner.stats.retries - retries_before
        data = evidence.get("data")
        found = data.get("found", True) if isinstance(data, dict) else True
        summary = {
            "evidence_ref": evidence["evidence_ref"],
            "domain": evidence["domain"],
            "found": bool(found),
            "retries": retried,
        }
        self._queue.put_nowait(
            ToolCallResultEvent(
                message_id=f"msg_{secrets.token_hex(6)}",
                tool_call_id=call_id,
                content=json.dumps(summary, ensure_ascii=False),
                role="tool",
            )
        )
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        try:
            evidence = await self.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            return ToolOutcome(False, None, exc.kind, str(exc), exc.idempotency_key)
        return ToolOutcome(True, evidence, None, None, "")

    def forget_case(self, case_id: str) -> None:
        self._inner.forget_case(case_id)


class ObservingTrace:
    """Wrapper around ``TraceWriter`` that emits ``STEP_*`` and ``STATE_DELTA`` events."""

    def __init__(
        self, inner: TraceWriter, queue: asyncio.Queue[BaseEvent | None]
    ) -> None:
        self._inner = inner
        self._queue = queue
        self._active_steps: dict[str, str] = {}

    def emit(
        self,
        *,
        case_id: str,
        event_type: str,
        actor: str,
        target: str | None = None,
        decision_code: str | None = None,
        tool_name: str | None = None,
        evidence_refs: list[str] | None = None,
        attributes: dict[str, str | int | float | bool | None] | None = None,
    ) -> dict[str, Any]:
        event = self._inner.emit(
            case_id=case_id,
            event_type=event_type,
            actor=actor,
            target=target,
            decision_code=decision_code,
            tool_name=tool_name,
            evidence_refs=evidence_refs,
            attributes=attributes,
        )

        if event_type == "task_assigned" and target:
            step_name = f"{target}:{decision_code or 'TASK'}"
            self._active_steps[target] = step_name
            self._queue.put_nowait(StepStartedEvent(step_name=step_name))
        elif event_type == "handoff":
            step_name = self._active_steps.pop(actor, None)
            if step_name:
                self._queue.put_nowait(StepFinishedEvent(step_name=step_name))

        timeline_entry = {
            "event_id": event["event_id"],
            "event_type": event["event_type"],
            "actor": event["actor"],
            "target": event.get("target"),
            "decision_code": event.get("decision_code"),
            "tool_name": event.get("tool_name"),
            "evidence_refs": event.get("evidence_refs", []),
            "occurred_at": event["occurred_at"],
        }
        self._queue.put_nowait(
            StateDeltaEvent(
                delta=[{"op": "add", "path": "/timeline/-", "value": timeline_entry}]
            )
        )
        return event

    def close_open_steps(self) -> None:
        for step_name in list(self._active_steps.values()):
            self._queue.put_nowait(StepFinishedEvent(step_name=step_name))
        self._active_steps.clear()


def summarize_output(output: dict[str, Any]) -> str:
    """Concise text summary strictly from the solved output JSON."""
    cid = output["case_id"]
    a = output["assessment"]
    fin = output["financial_resolution"]
    parties = ", ".join(
        f"{p['party_type']}" + (f" ({p['party_id']})" if p.get("party_id") else "")
        for p in output["root_cause_analysis"]["responsible_parties"]
    )
    conflicts = len(output.get("data_conflicts") or [])
    refs = len(output.get("evidence_refs") or [])
    return (
        f"Case {cid} đã hoàn tất điều tra: vấn đề chính `{a['primary_issue']}` "
        f"(trạng thái: `{a['case_status']}`, độ tin cậy: {a['confidence']:.2f}). "
        f"Hoàn tiền khuyến nghị: R$ {fin['recommended_refund_brl']:.2f}. "
        f"Bên chịu trách nhiệm: {parties or 'none'}. "
        f"Số evidence_refs: {refs}; xung đột nguồn dữ liệu: {conflicts}."
    )


def answer_followup_rules(question: str, output: dict[str, Any]) -> str:
    """Deterministic grounded answer strictly derived from the solved output."""
    q = question.lower()
    cid = output["case_id"]
    fin = output["financial_resolution"]
    parties = output["root_cause_analysis"]["responsible_parties"]
    refs = output.get("evidence_refs") or []
    conflicts = output.get("data_conflicts") or []
    actions = output.get("resolution_actions") or []

    if any(k in q for k in ("hoàn", "tiền", "bao nhiêu", "refund", "amount", "brl")):
        lines = fin.get("refund_lines") or []
        detail = (
            "; ".join(
                f"{row['reason_code']} = R$ {row['amount_brl']:.2f} (entity: {row['entity_id']})"
                for row in lines
            )
            if lines
            else "không có dòng hoàn tiền"
        )
        return (
            f"Case {cid}: số tiền hoàn khuyến nghị là R$ {fin['recommended_refund_brl']:.2f} "
            f"({detail})."
        )
    if any(k in q for k in ("trách nhiệm", "ai chịu", "responsible", "fault", "party")):
        party_str = ", ".join(
            f"{p['party_type']}" + (f" ({p['party_id']})" if p.get("party_id") else "")
            for p in parties
        )
        return f"Case {cid}: bên chịu trách nhiệm là {party_str or 'không xác định'}."
    if any(k in q for k in ("bằng chứng", "evidence", "ref", "chứng minh")):
        return f"Case {cid}: có {len(refs)} evidence_ref được trích dẫn: {', '.join(refs)}."
    if any(k in q for k in ("xung đột", "conflict", "lệch")):
        if not conflicts:
            return f"Case {cid}: không ghi nhận xung đột nguồn dữ liệu (`data_conflicts` rỗng)."
        desc = "; ".join(
            f"trường {c['field']} ({'/'.join(c['sources'])} -> chọn {c['selected_source']}, "
            f"mã {c['resolution_code']})"
            for c in conflicts
        )
        return f"Case {cid}: có {len(conflicts)} xung đột nguồn dữ liệu: {desc}."
    if any(k in q for k in ("hành động", "action", "làm gì")):
        return f"Case {cid}: hành động khuyến nghị: {', '.join(actions) or 'không có'}."
    return summarize_output(output)


def _extract_case_id(run_input: RunAgentInput) -> str | None:
    fwd = run_input.forwarded_props if isinstance(run_input.forwarded_props, dict) else {}
    if isinstance(fwd.get("case_id"), str) and CASE_ID_PATTERN.fullmatch(fwd["case_id"]):
        return fwd["case_id"]
    if isinstance(run_input.state, dict):
        cid = run_input.state.get("case_id")
        if isinstance(cid, str) and CASE_ID_PATTERN.fullmatch(cid):
            return cid
    if run_input.messages:
        last = run_input.messages[-1]
        content = getattr(last, "content", "")
        if isinstance(content, str):
            m = CASE_ID_IN_TEXT.search(content.strip())
            if m and CASE_ID_PATTERN.fullmatch(m.group(1)):
                return m.group(1)
    return None


def _last_user_text(run_input: RunAgentInput) -> str:
    for msg in reversed(run_input.messages or []):
        if getattr(msg, "role", None) == "user":
            content = getattr(msg, "content", "")
            if isinstance(content, str):
                return content.strip()
    return ""


class ThreadStore:
    """In-memory store of the most recent solved output per ``thread_id``."""

    def __init__(self) -> None:
        self._outputs: dict[str, dict[str, Any]] = {}

    def set(self, thread_id: str, output: dict[str, Any]) -> None:
        self._outputs[thread_id] = output

    def get(self, thread_id: str) -> dict[str, Any] | None:
        return self._outputs.get(thread_id)


async def stream_agent_run(
    run_input: RunAgentInput,
    *,
    cases: dict[str, dict[str, Any]],
    gateway_factory: Callable[[], AsyncIterator[ResilientGateway]],
    contracts: Contracts,
    trace_path: Path,
    store: ThreadStore,
    solver: SolverFn = solve_case,
    llm: LLMGateway | None = None,
) -> AsyncIterator[BaseEvent]:
    """Yield valid AG-UI events for an investigation or grounded follow-up chat."""
    thread_id = run_input.thread_id
    run_id = run_input.run_id
    yield RunStartedEvent(thread_id=thread_id, run_id=run_id)

    user_text = _last_user_text(run_input)
    requested_cid = _extract_case_id(run_input)
    existing_output = store.get(thread_id)

    # Follow-up question on an already-solved case in this thread (no new case_id in message)
    is_followup = (
        existing_output is not None
        and user_text != ""
        and (
            requested_cid is None
            or (
                requested_cid == existing_output["case_id"]
                and not CASE_ID_IN_TEXT.fullmatch(user_text.strip())
            )
        )
    )

    if is_followup and existing_output is not None:
        if llm is not None:
            res = await llm.complete(
                system=(
                    "Answer the user question strictly from the provided case output JSON. "
                    "Do not invent facts."
                ),
                prompt=json.dumps(
                    {"question": user_text, "output": existing_output}, ensure_ascii=False
                ),
                fallback=lambda: answer_followup_rules(user_text, existing_output),
            )
            reply = str(res.parsed)
        else:
            reply = answer_followup_rules(user_text, existing_output)

        msg_id = f"msg_{secrets.token_hex(6)}"
        yield TextMessageStartEvent(message_id=msg_id, role="assistant")
        yield TextMessageContentEvent(message_id=msg_id, delta=reply)
        yield TextMessageEndEvent(message_id=msg_id)
        yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)
        return

    if not requested_cid or requested_cid not in cases:
        yield RunErrorEvent(
            message=f"Unknown or missing case_id: {requested_cid!r}",
            code="INVALID_CASE_ID",
        )
        return

    case = cases[requested_cid]
    yield StateSnapshotEvent(
        snapshot={
            "status": "running",
            "case_id": requested_cid,
            "timeline": [],
            "output": None,
        }
    )

    queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
    trace_writer = TraceWriter(trace_path, contracts)
    obs_trace = ObservingTrace(trace_writer, queue)
    solved_holder: dict[str, Any] = {}
    error_holder: list[BaseException] = []

    async def worker() -> None:
        try:
            obs_trace.emit(case_id=requested_cid, event_type="case_received", actor="coordinator")
            async with gateway_factory() as resilient_gw:
                obs_gw = ObservingGateway(resilient_gw, queue)
                try:
                    output = await solver(case, obs_gw, obs_trace)
                finally:
                    obs_gw.forget_case(requested_cid)
            contracts.validate_output(output, f"agui/{requested_cid}.json")
            obs_trace.close_open_steps()
            obs_trace.emit(case_id=requested_cid, event_type="case_finalized", actor="coordinator")
            solved_holder["output"] = output
            queue.put_nowait(
                StateDeltaEvent(
                    delta=[
                        {"op": "replace", "path": "/output", "value": output},
                        {"op": "replace", "path": "/status", "value": "done"},
                    ]
                )
            )
        except BaseException as exc:  # noqa: BLE001
            obs_trace.close_open_steps()
            error_holder.append(exc)
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(worker())
    try:
        while True:
            item = await queue.get()
            if item is None:
                break
            yield item
        await task
    finally:
        if not task.done():
            task.cancel()

    if error_holder:
        exc = error_holder[0]
        yield RunErrorEvent(
            message=f"{type(exc).__name__}: {exc}",
            code="SOLVER_ERROR",
        )
        return

    output = solved_holder["output"]
    store.set(thread_id, output)
    msg_id = f"msg_{secrets.token_hex(6)}"
    yield TextMessageStartEvent(message_id=msg_id, role="assistant")
    yield TextMessageContentEvent(message_id=msg_id, delta=summarize_output(output))
    yield TextMessageEndEvent(message_id=msg_id)
    yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)


def build_agui_app(
    root: Path | None = None,
    *,
    solver: SolverFn = solve_case,
    cases_override: dict[str, dict[str, Any]] | None = None,
    gateway_factory: Callable[[], AsyncIterator[ResilientGateway]] | None = None,
    trace_path: Path | None = None,
) -> Starlette:
    """Create the AG-UI Starlette ASGI application."""
    repo_root = (root or Path.cwd()).resolve()
    contracts = Contracts(repo_root / "contracts" / "schemas")
    agui_trace_path = trace_path or (repo_root / "traces" / "agui-trace.jsonl")
    store = ThreadStore()
    llm = build_llm_gateway_from_env()
    encoder = EventEncoder()

    cases = cases_override if cases_override is not None else load_case_set(repo_root).cases

    def default_gateway_factory() -> Any:
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _ctx() -> AsyncIterator[ResilientGateway]:
            settings = Settings.load(repo_root)
            async with connect_gateway(
                settings.mcp_endpoint, settings.team_api_key, contracts
            ) as raw:
                yield ResilientGateway(raw)

        return _ctx()

    gw_factory = gateway_factory or default_gateway_factory

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(HTML_PATH.read_text(encoding="utf-8"))

    async def list_cases(_: Request) -> JSONResponse:
        return JSONResponse({"cases": sorted(cases.keys())})

    async def run_agent(request: Request) -> StreamingResponse:
        body = await request.json()
        run_input = RunAgentInput.model_validate(body)

        async def sse_gen() -> AsyncIterator[str]:
            async for event in stream_agent_run(
                run_input,
                cases=cases,
                gateway_factory=gw_factory,
                contracts=contracts,
                trace_path=agui_trace_path,
                store=store,
                solver=solver,
                llm=llm,
            ):
                yield encoder.encode(event)

        return StreamingResponse(
            sse_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return Starlette(
        routes=[
            Route("/", index),
            Route("/cases", list_cases),
            Route("/agent", run_agent, methods=["POST"]),
        ]
    )


def main() -> None:
    import argparse

    import uvicorn

    ap = argparse.ArgumentParser(description="Run the Day 24 AG-UI streaming app")
    ap.add_argument("--root", default=".", help="Repository root")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8020)
    args = ap.parse_args()
    app = build_agui_app(Path(args.root))
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
