"""In-process MCP Client tests for Bonus 1 (MCP Apps: case-review server)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from mcp import Client
from mcp.server.apps import APP_MIME_TYPE

from advanced.mcp_apps.server import UI_RESOURCE_URI, build_case_review_server


def _seed_workspace(tmp_path: Path) -> None:
    outputs = tmp_path / "outputs"
    traces = tmp_path / "traces"
    outputs.mkdir(parents=True)
    traces.mkdir(parents=True)

    case_ok = {
        "schema_version": "day24-l3a-output-v2",
        "case_id": "L3A_TEST_001",
        "assessment": {
            "primary_issue": "late_delivery_seller",
            "case_status": "action_required",
            "confidence": 0.9,
        },
        "affected_entities": {
            "order_ids": ["ord1"],
            "item_ids": ["ord1#1"],
            "seller_ids": ["sel1"],
            "payment_references": [],
            "shipment_ids": ["shp1"],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": "SELLER_LATE_HANDOFF", "rank": 1}],
            "responsible_parties": [{"party_type": "seller", "party_id": "sel1"}],
        },
        "evidence_refs": [
            "ev_MOCK_linkedRef000000000000000001",
            "ev_MOCK_unlinkedRef0000000000000002",
        ],
        "data_conflicts": [
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "AUTHORITATIVE_CARRIER_TRACKING",
            }
        ],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": 32.65,
            "refund_lines": [
                {
                    "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                    "amount_brl": 32.65,
                    "entity_id": "ord1",
                }
            ],
        },
        "resolution_actions": ["REFUND_FREIGHT_VALUE"],
    }
    (outputs / "L3A_TEST_001.json").write_text(json.dumps(case_ok), encoding="utf-8")

    trace_events = [
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_test_000000000001",
            "case_id": "L3A_TEST_001",
            "event_type": "case_received",
            "occurred_at": "2026-12-10T09:00:00Z",
            "actor": "coordinator",
        },
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_test_000000000002",
            "case_id": "L3A_TEST_001",
            "event_type": "tool_result_consumed",
            "occurred_at": "2026-12-10T09:00:01Z",
            "actor": "order-agent",
            "tool_name": "get_order",
            "evidence_refs": ["ev_MOCK_linkedRef000000000000000001"],
        },
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_test_000000000003",
            "case_id": "L3A_TEST_001",
            "event_type": "verification_completed",
            "occurred_at": "2026-12-10T09:00:02Z",
            "actor": "verifier",
            "decision_code": "PASS",
        },
    ]
    (traces / "trace.jsonl").write_text(
        "\n".join(json.dumps(e) for e in trace_events) + "\n", encoding="utf-8"
    )


def test_tools_metadata_and_ui_resource(tmp_path: Path) -> None:
    _seed_workspace(tmp_path)
    server = build_case_review_server(tmp_path)

    async def scenario() -> None:
        async with Client(server) as client:
            tools_res = await client.list_tools()
            by_name = {t.name: t for t in tools_res.tools}
            assert {"review_case", "flag_case", "list_cases", "list_flagged"} <= set(by_name)

            review_meta = by_name["review_case"].meta or {}
            assert review_meta["ui"]["resourceUri"] == UI_RESOURCE_URI

            flag_meta = by_name["flag_case"].meta or {}
            assert flag_meta["ui"]["visibility"] == ["app"]

            res = await client.read_resource(UI_RESOURCE_URI)
            assert len(res.contents) == 1
            content = res.contents[0]
            assert content.mime_type == APP_MIME_TYPE
            assert "ui/initialize" in content.text
            assert "innerHTML" not in content.text

    asyncio.run(scenario())


def test_review_case_detects_unlinked_evidence_and_rejects_traversal(tmp_path: Path) -> None:
    _seed_workspace(tmp_path)
    server = build_case_review_server(tmp_path)

    async def scenario() -> None:
        async with Client(server) as client:
            res = await client.call_tool("review_case", {"case_id": "L3A_TEST_001"})
            assert not res.is_error
            assert res.content and "L3A_TEST_001" in res.content[0].text
            sc = res.structured_content
            assert sc is not None
            assert sc["case_id"] == "L3A_TEST_001"
            assert sc["unlinked_evidence_refs"] == ["ev_MOCK_unlinkedRef0000000000000002"]
            by_ref = {row["evidence_ref"]: row for row in sc["evidence_refs"]}
            assert by_ref["ev_MOCK_linkedRef000000000000000001"]["consumed_by"] == ["order-agent"]
            assert by_ref["ev_MOCK_unlinkedRef0000000000000002"]["linked"] is False
            assert len(sc["timeline"]) == 3

            bad = await client.call_tool("review_case", {"case_id": "../secrets"})
            assert bad.is_error

    asyncio.run(scenario())


def test_flag_case_is_idempotent_and_readonly_on_outputs(tmp_path: Path) -> None:
    _seed_workspace(tmp_path)
    output_before = (tmp_path / "outputs" / "L3A_TEST_001.json").read_text(encoding="utf-8")
    server = build_case_review_server(tmp_path)

    async def scenario() -> None:
        async with Client(server) as client:
            first = await client.call_tool(
                "flag_case", {"case_id": "L3A_TEST_001", "reason_code": "DATA_CONFLICT_VERIFY"}
            )
            assert not first.is_error
            assert first.structured_content["duplicate"] is False

            second = await client.call_tool(
                "flag_case", {"case_id": "L3A_TEST_001", "reason_code": "DATA_CONFLICT_VERIFY"}
            )
            assert not second.is_error
            assert second.structured_content["duplicate"] is True

            bad_reason = await client.call_tool(
                "flag_case", {"case_id": "L3A_TEST_001", "reason_code": "bad lowercase"}
            )
            assert bad_reason.is_error

            listed = await client.call_tool("list_flagged", {})
            assert not listed.is_error
            assert listed.structured_content["count"] == 1

            cases = await client.call_tool("list_cases", {})
            assert cases.structured_content["count"] == 1

    asyncio.run(scenario())
    lines = (tmp_path / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert (tmp_path / "outputs" / "L3A_TEST_001.json").read_text(encoding="utf-8") == output_before
