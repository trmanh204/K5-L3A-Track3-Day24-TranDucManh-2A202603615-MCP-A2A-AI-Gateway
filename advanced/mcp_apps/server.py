"""Bonus 1 · MCP Apps server (`case-review`) for human-in-the-loop case review.

Strictly read-only on ``outputs/`` and ``traces/trace.jsonl``. Flags are appended
idempotently to ``review/flags.jsonl`` without modifying any graded output files.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from student_agent.cases import CASE_ID_PATTERN

UI_RESOURCE_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
HTML_PATH = Path(__file__).with_name("review.html")


def _validate_case_id(case_id: str) -> str:
    if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
        raise ToolError(f"invalid case_id: {case_id!r}")
    return case_id


def _validate_reason_code(reason_code: str) -> str:
    if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
        raise ToolError(
            f"invalid reason_code {reason_code!r}: must match ^[A-Z][A-Z0-9_]{{2,79}}$"
        )
    return reason_code


def _load_flags(flags_path: Path) -> list[dict[str, Any]]:
    if not flags_path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in flags_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _load_case_trace(trace_path: Path, case_id: str) -> list[dict[str, Any]]:
    if not trace_path.is_file():
        return []
    events: list[dict[str, Any]] = []
    for line in trace_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        ev = json.loads(line)
        if ev.get("case_id") == case_id:
            events.append(ev)
    return events


def build_case_review_server(root: Path | None = None) -> MCPServer:
    """Create the ``case-review`` MCP Apps server anchored at ``root``."""
    repo_root = (root or Path.cwd()).resolve()
    outputs_dir = repo_root / "outputs"
    trace_path = repo_root / "traces" / "trace.jsonl"
    flags_path = repo_root / "review" / "flags.jsonl"

    apps = Apps()
    apps.add_html_resource(
        UI_RESOURCE_URI,
        HTML_PATH.read_text(encoding="utf-8"),
        name="case-review-ui",
        title="Case Review UI",
        description="Interactive MCP App for inspecting case outputs, trace, and evidence.",
    )

    @apps.tool(
        resource_uri=UI_RESOURCE_URI,
        description="Inspect a solved case's assessment, refund, trace timeline, and evidence.",
    )
    def review_case(case_id: str) -> types.CallToolResult:
        cid = _validate_case_id(case_id)
        output_file = (outputs_dir / f"{cid}.json").resolve()
        if output_file.parent != outputs_dir.resolve() or not output_file.is_file():
            raise ToolError(f"case output not found for {cid}")

        output = json.loads(output_file.read_text(encoding="utf-8"))
        events = _load_case_trace(trace_path, cid)

        consumed_by: dict[str, list[str]] = {}
        for ev in events:
            if ev.get("event_type") == "tool_result_consumed":
                actor = str(ev.get("actor", "unknown"))
                for ref in ev.get("evidence_refs") or []:
                    actors = consumed_by.setdefault(ref, [])
                    if actor not in actors:
                        actors.append(actor)

        evidence_entries: list[dict[str, Any]] = []
        unlinked: list[str] = []
        for ref in output.get("evidence_refs") or []:
            actors = consumed_by.get(ref, [])
            linked = bool(actors)
            if not linked:
                unlinked.append(ref)
            evidence_entries.append(
                {
                    "evidence_ref": ref,
                    "consumed_by": actors,
                    "linked": linked,
                    "note": ", ".join(actors) if linked else "không liên kết",
                }
            )

        timeline = [
            {
                "occurred_at": ev.get("occurred_at"),
                "actor": ev.get("actor"),
                "event_type": ev.get("event_type"),
                "decision_code": ev.get("decision_code"),
                "tool_name": ev.get("tool_name"),
            }
            for ev in events
        ]

        flags = [f for f in _load_flags(flags_path) if f.get("case_id") == cid]
        assessment = output["assessment"]
        fin = output["financial_resolution"]
        parties = output["root_cause_analysis"]["responsible_parties"]
        conflicts = output["data_conflicts"]

        payload: dict[str, Any] = {
            "case_id": cid,
            "assessment": assessment,
            "financial_resolution": fin,
            "responsible_parties": parties,
            "data_conflicts": conflicts,
            "resolution_actions": output.get("resolution_actions", []),
            "timeline": timeline,
            "evidence_refs": evidence_entries,
            "unlinked_evidence_refs": unlinked,
            "flags": flags,
        }

        summary = (
            f"Case {cid}: issue={assessment['primary_issue']} "
            f"status={assessment['case_status']} confidence={assessment['confidence']} "
            f"refund=R$ {fin['recommended_refund_brl']:.2f} "
            f"evidence={len(evidence_entries)} (unlinked={len(unlinked)}) "
            f"conflicts={len(conflicts)} timeline_events={len(timeline)}"
        )
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=summary)],
            structured_content=payload,
        )

    @apps.tool(
        resource_uri=UI_RESOURCE_URI,
        visibility=["app"],
        description="Idempotently flag a case for human review in review/flags.jsonl (UI-only).",
    )
    def flag_case(case_id: str, reason_code: str) -> types.CallToolResult:
        cid = _validate_case_id(case_id)
        code = _validate_reason_code(reason_code)
        output_file = (outputs_dir / f"{cid}.json").resolve()
        if output_file.parent != outputs_dir.resolve() or not output_file.is_file():
            raise ToolError(f"case output not found for {cid}")

        existing = _load_flags(flags_path)
        for row in existing:
            if row.get("case_id") == cid and row.get("reason_code") == code:
                payload = {
                    "case_id": cid,
                    "reason_code": code,
                    "flagged": True,
                    "duplicate": True,
                    "flagged_at": row.get("flagged_at"),
                }
                return types.CallToolResult(
                    content=[
                        types.TextContent(
                            type="text",
                            text=f"Case {cid} already flagged with {code} (idempotent).",
                        )
                    ],
                    structured_content=payload,
                )

        record = {
            "case_id": cid,
            "reason_code": code,
            "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        flags_path.parent.mkdir(parents=True, exist_ok=True)
        with flags_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

        payload = {**record, "flagged": True, "duplicate": False}
        return types.CallToolResult(
            content=[
                types.TextContent(type="text", text=f"Flagged {cid} with {code}.")
            ],
            structured_content=payload,
        )

    server = MCPServer(
        "case-review",
        instructions="Read-only human-in-the-loop review server for Day 24 case outputs.",
        extensions=[apps],
    )

    @server.tool(description="List all solved cases available in outputs/ with key metadata.")
    def list_cases() -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        if outputs_dir.is_dir():
            for path in sorted(outputs_dir.glob("*.json")):
                if not CASE_ID_PATTERN.fullmatch(path.stem):
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
                items.append(
                    {
                        "case_id": data["case_id"],
                        "primary_issue": data["assessment"]["primary_issue"],
                        "case_status": data["assessment"]["case_status"],
                        "confidence": data["assessment"]["confidence"],
                        "recommended_refund_brl": data["financial_resolution"][
                            "recommended_refund_brl"
                        ],
                        "has_conflicts": bool(data.get("data_conflicts")),
                    }
                )
        return {"count": len(items), "cases": items}

    @server.tool(description="List all cases flagged for human review in review/flags.jsonl.")
    def list_flagged() -> dict[str, Any]:
        flags = _load_flags(flags_path)
        return {"count": len(flags), "flags": flags}

    return server


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description="Run the Day 24 MCP Apps case-review server")
    ap.add_argument("--root", default=".", help="Repository root containing outputs/ and traces/")
    ap.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8010)
    args = ap.parse_args()
    server = build_case_review_server(Path(args.root))
    if args.transport == "streamable-http":
        import uvicorn

        uvicorn.run(
            server.streamable_http_app(stateless_http=True, json_response=True),
            host=args.host,
            port=args.port,
        )
    else:
        server.run(transport="stdio")


if __name__ == "__main__":
    main()
