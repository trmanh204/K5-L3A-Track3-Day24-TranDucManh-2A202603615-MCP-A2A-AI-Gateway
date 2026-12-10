"""Tests for Bonus 2 (AG-UI SSE event ordering, JSON Patch state, follow-up chat, errors)."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from ag_ui.core import RunAgentInput, UserMessage
from mcp.server.mcpserver.exceptions import ToolError

from advanced.ag_ui.app import ThreadStore, stream_agent_run
from evidence_mock.server import EvidenceService
from evidence_mock.world import WORLD_VERSION, World
from student_agent.contracts import Contracts
from student_agent.resilience import ResilientGateway, RetryPolicy
from student_agent.workflow import solve_case

REPO = Path(__file__).resolve().parents[2]


class _InProcessEvidenceSource:
    """Direct adapter from ``EvidenceService`` to ``EvidenceSource`` protocol for fast tests."""

    def __init__(self, service: EvidenceService) -> None:
        self._svc = service

    async def list_tools(self) -> list[str]:
        return [
            "get_order",
            "get_order_items",
            "get_payments",
            "get_shipment",
            "get_refunds",
            "get_policy",
        ]

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        try:
            return await self._dispatch(tool_name, case_id=case_id, **arguments)
        except ToolError as exc:
            raise RuntimeError(f"MCP tool {tool_name} failed: {exc}") from exc

    async def _dispatch(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        if tool_name == "get_order":
            return await self._svc.respond(
                tool_name,
                "order",
                case_id,
                arguments,
                lambda: self._svc.order(case_id, arguments["order_id"]),
            )
        if tool_name == "get_order_items":
            return await self._svc.respond(
                tool_name,
                "item",
                case_id,
                arguments,
                lambda: self._svc.per_order("items", "items", case_id, arguments["order_id"]),
            )
        if tool_name == "get_payments":
            return await self._svc.respond(
                tool_name,
                "payment",
                case_id,
                arguments,
                lambda: self._svc.per_order("payments", "payments", case_id, arguments["order_id"]),
            )
        if tool_name == "get_shipment":
            return await self._svc.respond(
                tool_name,
                "shipment",
                case_id,
                arguments,
                lambda: self._svc.shipment(case_id, arguments["order_id"]),
            )
        if tool_name == "get_refunds":
            return await self._svc.respond(
                tool_name,
                "refund",
                case_id,
                arguments,
                lambda: self._svc.per_order("refunds", "refunds", case_id, arguments["order_id"]),
            )
        if tool_name == "get_policy":
            return await self._svc.respond(
                tool_name,
                "policy",
                case_id,
                arguments,
                lambda: self._svc.policy(case_id, arguments["topic"]),
            )
        raise RuntimeError(f"unknown tool {tool_name}")


def _mock_world_and_case() -> tuple[World, dict[str, dict[str, Any]]]:
    world_data = {
        "world_version": WORLD_VERSION,
        "orders": {
            "ord_late_1": {
                "order_id": "ord_late_1",
                "customer_id": "cust_1",
                "order_status": "delivered",
                "order_purchase_timestamp": "2018-04-01 10:00:00",
                "order_approved_at": "2018-04-01 10:10:00",
                "order_delivered_carrier_date": "2018-04-06 15:00:00",
                "order_delivered_customer_date": "2018-04-17 12:00:00",
                "order_estimated_delivery_date": "2018-04-12 00:00:00",
            }
        },
        "items": {
            "ord_late_1": [
                {
                    "item_id": "ord_late_1#1",
                    "order_item_id": 1,
                    "product_id": "prod_1",
                    "seller_id": "sel_1",
                    "shipping_limit_date": "2018-04-05 10:10:00",
                    "price": 100.0,
                    "freight_value": 24.5,
                }
            ]
        },
        "payments": {
            "ord_late_1": [
                {
                    "payment_reference": "pay_1",
                    "authorization_id": "auth_1",
                    "payment_sequential": 1,
                    "payment_type": "credit_card",
                    "payment_installments": 1,
                    "payment_value": 124.5,
                    "status": "captured",
                    "captured_at": "2018-04-01 10:10:00",
                }
            ]
        },
        "shipments": {
            "ord_late_1": {
                "shipment_id": "shp_1",
                "order_id": "ord_late_1",
                "carrier_id": "carrier_loggi",
                "carrier_name": "Loggi",
                "handed_to_carrier_at": "2018-04-06 15:00:00",
                "shipping_limit_date": "2018-04-05 10:10:00",
                "estimated_delivery_date": "2018-04-12 00:00:00",
                "delivered_at": "2018-04-18 14:00:00",
                "status": "delivered",
                "tracking": [],
            }
        },
        "refunds": {},
        "sellers": {"sel_1": {"seller_id": "sel_1"}},
        "customers": {"cust_1": {"customer_id": "cust_1"}},
        "products": {"prod_1": {"product_id": "prod_1"}},
        "policies": {
            "late_delivery": {
                "definition": "Late when calendar day > estimated",
                "compensation": "Refund total freight_value",
            },
            "data_sources": {
                "delivery_date": "Carrier tracking (shipment) is authoritative over order."
            },
        },
        "case_scopes": {"CASE_AGUI_001": {"order_ids": ["ord_late_1"]}},
    }
    cases = {
        "CASE_AGUI_001": {
            "case_id": "CASE_AGUI_001",
            "channel": "chat",
            "received_at": "2018-04-19T00:00:00Z",
            "customer_id": "cust_1",
            "referenced_order_ids": ["ord_late_1"],
            "customer_message": "Order ord_late_1 arrived 6 days late. I want compensation.",
        }
    }
    return World(world_data), cases


def _apply_json_patch(state: dict[str, Any], delta: list[Any]) -> dict[str, Any]:
    out = copy.deepcopy(state)
    for op in delta:
        kind = op["op"] if isinstance(op, dict) else op.op
        path = op["path"] if isinstance(op, dict) else op.path
        value = op["value"] if isinstance(op, dict) else op.value
        if kind == "add" and path == "/timeline/-":
            out["timeline"].append(value)
        elif kind == "replace" and path == "/output":
            out["output"] = value
        elif kind == "replace" and path == "/status":
            out["status"] = value
    return out


def _make_gateway_factory(service: EvidenceService, policy: RetryPolicy | None = None):
    @asynccontextmanager
    async def factory() -> AsyncIterator[ResilientGateway]:
        async def fast_sleep(_: float) -> None:
            await asyncio.sleep(0)

        yield ResilientGateway(
            _InProcessEvidenceSource(service),
            policy=policy or RetryPolicy(max_attempts=3, base_delay=0.001),
            sleep=fast_sleep,
        )

    return factory


def test_investigation_event_ordering_state_patch_and_followup(tmp_path: Path) -> None:
    world, cases = _mock_world_and_case()
    service = EvidenceService(world, tmp_path / "audit.jsonl")
    contracts = Contracts(REPO / "contracts" / "schemas")
    store = ThreadStore()
    trace_path = tmp_path / "agui-trace.jsonl"

    async def scenario() -> None:
        inp = RunAgentInput(
            thread_id="thr_1",
            run_id="run_1",
            state={"case_id": "CASE_AGUI_001"},
            messages=[UserMessage(id="u1", content="CASE_AGUI_001")],
            tools=[],
            context=[],
            forwarded_props={"case_id": "CASE_AGUI_001"},
        )
        events = [
            ev
            async for ev in stream_agent_run(
                inp,
                cases=cases,
                gateway_factory=_make_gateway_factory(service),
                contracts=contracts,
                trace_path=trace_path,
                store=store,
                solver=solve_case,
            )
        ]

        types_seq = [ev.type.value for ev in events]
        assert types_seq[0] == "RUN_STARTED"
        assert types_seq[-1] == "RUN_FINISHED"
        assert "RUN_ERROR" not in types_seq

        # Verify TOOL_CALL_* sequence per tool_call_id
        tool_seqs: dict[str, list[str]] = {}
        for ev in events:
            if ev.type.value.startswith("TOOL_CALL_"):
                tool_seqs.setdefault(ev.tool_call_id, []).append(ev.type.value)
                if ev.type.value == "TOOL_CALL_RESULT":
                    payload = json.loads(ev.content)
                    assert set(payload.keys()) == {"evidence_ref", "domain", "found", "retries"}
        assert tool_seqs, "expected MCP tool call events"
        for seq in tool_seqs.values():
            assert seq == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]

        # Verify STEP_STARTED / STEP_FINISHED pairing
        open_steps: list[str] = []
        for ev in events:
            if ev.type.value == "STEP_STARTED":
                open_steps.append(ev.step_name)
            elif ev.type.value == "STEP_FINISHED":
                assert ev.step_name in open_steps
                open_steps.remove(ev.step_name)
        assert not open_steps

        # Verify TEXT_MESSAGE_START -> CONTENT+ -> END with same message_id
        msg_events = [ev for ev in events if ev.type.value.startswith("TEXT_MESSAGE_")]
        assert msg_events[0].type.value == "TEXT_MESSAGE_START"
        assert msg_events[-1].type.value == "TEXT_MESSAGE_END"
        assert all(ev.message_id == msg_events[0].message_id for ev in msg_events)
        assert any(ev.type.value == "TEXT_MESSAGE_CONTENT" for ev in msg_events)

        # Apply STATE_SNAPSHOT + all STATE_DELTA sequentially
        state: dict[str, Any] = {}
        for ev in events:
            if ev.type.value == "STATE_SNAPSHOT":
                state = copy.deepcopy(ev.snapshot)
            elif ev.type.value == "STATE_DELTA":
                state = _apply_json_patch(state, ev.delta)
        assert state["status"] == "done"
        assert state["output"]["case_id"] == "CASE_AGUI_001"
        assert state["output"]["assessment"]["primary_issue"] == "late_delivery_seller"
        assert state["output"]["financial_resolution"]["recommended_refund_brl"] == 24.5
        timeline_types = {e["event_type"] for e in state["timeline"]}
        assert {
            "case_received",
            "task_assigned",
            "handoff",
            "verification_completed",
            "case_finalized",
        } <= timeline_types

        # Follow-up question in the same threadId answered from stored output
        followup = RunAgentInput(
            thread_id="thr_1",
            run_id="run_2",
            state={},
            messages=[UserMessage(id="u2", content="Hoàn bao nhiêu tiền?")],
            tools=[],
            context=[],
            forwarded_props={},
        )
        reply_events = [
            ev
            async for ev in stream_agent_run(
                followup,
                cases=cases,
                gateway_factory=_make_gateway_factory(service),
                contracts=contracts,
                trace_path=trace_path,
                store=store,
                solver=solve_case,
            )
        ]
        assert reply_events[0].type.value == "RUN_STARTED"
        assert reply_events[-1].type.value == "RUN_FINISHED"
        reply_text = "".join(
            ev.delta for ev in reply_events if ev.type.value == "TEXT_MESSAGE_CONTENT"
        )
        assert "24.50" in reply_text

    asyncio.run(scenario())


def test_solver_exception_emits_run_error_and_stops(tmp_path: Path) -> None:
    world, cases = _mock_world_and_case()
    service = EvidenceService(world, tmp_path / "audit.jsonl")
    contracts = Contracts(REPO / "contracts" / "schemas")
    store = ThreadStore()

    async def broken_solver(case: dict[str, Any], gateway: Any, trace: Any) -> dict[str, Any]:
        del case, gateway, trace
        raise NotImplementedError("solver not ready")

    async def scenario() -> None:
        inp = RunAgentInput(
            thread_id="thr_err",
            run_id="run_err",
            state={},
            messages=[UserMessage(id="u1", content="CASE_AGUI_001")],
            tools=[],
            context=[],
            forwarded_props={"case_id": "CASE_AGUI_001"},
        )
        events = [
            ev
            async for ev in stream_agent_run(
                inp,
                cases=cases,
                gateway_factory=_make_gateway_factory(service),
                contracts=contracts,
                trace_path=tmp_path / "agui-trace.jsonl",
                store=store,
                solver=broken_solver,
            )
        ]
        assert events[0].type.value == "RUN_STARTED"
        assert events[-1].type.value == "RUN_ERROR"
        assert "NotImplementedError" in events[-1].message
        assert all(ev.type.value != "RUN_FINISHED" for ev in events)

    asyncio.run(scenario())


def test_transient_fault_is_retried_and_completes_cleanly(tmp_path: Path) -> None:
    world, cases = _mock_world_and_case()
    service = EvidenceService(world, tmp_path / "audit.jsonl", fault_rate=0.4, seed=7)
    contracts = Contracts(REPO / "contracts" / "schemas")
    store = ThreadStore()

    async def scenario() -> None:
        inp = RunAgentInput(
            thread_id="thr_retry",
            run_id="run_retry",
            state={},
            messages=[UserMessage(id="u1", content="CASE_AGUI_001")],
            tools=[],
            context=[],
            forwarded_props={"case_id": "CASE_AGUI_001"},
        )
        events = [
            ev
            async for ev in stream_agent_run(
                inp,
                cases=cases,
                gateway_factory=_make_gateway_factory(
                    service, RetryPolicy(max_attempts=6, base_delay=0.001)
                ),
                contracts=contracts,
                trace_path=tmp_path / "agui-trace.jsonl",
                store=store,
                solver=solve_case,
            )
        ]
        assert events[0].type.value == "RUN_STARTED"
        assert events[-1].type.value == "RUN_FINISHED"
        result_payloads = [
            json.loads(ev.content) for ev in events if ev.type.value == "TOOL_CALL_RESULT"
        ]
        assert any(p.get("retries", 0) >= 1 for p in result_payloads)

    asyncio.run(scenario())
