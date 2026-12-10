"""Multi-agent e-commerce complaint investigation workflow for Day 24 (Track 3 · L3A).

Architecture:
- Coordinator: reads the complaint, routes tasks to specialist agents, synthesizes the draft.
- Specialist agents (strict tool-scope ownership):
  - order-agent: ``get_order``, ``get_order_items``
  - payment-agent: ``get_payments``
  - shipment-agent: ``get_shipment``
  - refund-agent: ``get_refunds``
  - policy-agent: ``get_policy``
- Verifier: calls no MCP tools; validates cross-field invariants and downgrades on violation.

Every factual claim, entity, and refund amount is derived solely from MCP evidence returned
within the same ``case_id``. Customer statements are treated strictly as unverified claims.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

DATETIME_FMT = "%Y-%m-%d %H:%M:%S"
MONEY_TOLERANCE_BRL = 0.01

CONFIDENCE_CLEAR = 0.95
CONFIDENCE_CONFLICT_RESOLVED = 0.90
CONFIDENCE_INSUFFICIENT = 0.25


# ---------------------------------------------------------------------------
# Helpers: parsing, money rounding, complaint intent hints
# ---------------------------------------------------------------------------


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1]
    text = text.replace("T", " ")
    return datetime.strptime(text[:19], DATETIME_FMT)


def _calendar_day(value: str | None) -> str | None:
    dt = _parse_dt(value)
    return dt.strftime("%Y-%m-%d") if dt is not None else None


def _money(value: float) -> float:
    return round(float(value), 2)


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(x for x in items if x))


def _complaint_hint(message: str) -> str:
    """Extract a routing hint from the customer's unverified message (rules-only)."""
    text = message.lower()
    if any(
        kw in text
        for kw in ("charged twice", "same charge twice", "double charge", "more than one charge")
    ):
        return "payment"
    if any(
        kw in text
        for kw in ("charged more", "does not match", "payment", "statement", "overcharg")
    ):
        return "payment"
    if any(kw in text for kw in ("late", "promised date", "never received", "arrived", "package")):
        return "delivery"
    if any(kw in text for kw in ("refund", "canceled", "out of stock", "unavailable")):
        return "cancel_or_refund"
    return "general"


# ---------------------------------------------------------------------------
# Case-scoped evidence & trace tracker
# ---------------------------------------------------------------------------


@dataclass
class CaseContext:
    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    consumed_refs: list[str] = field(default_factory=list)
    consumed_by_domain: dict[str, list[str]] = field(default_factory=dict)

    @property
    def case_id(self) -> str:
        return str(self.case["case_id"])

    def assign(self, target: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="task_assigned",
            actor="coordinator",
            target=target,
            decision_code=decision_code,
        )

    def handoff(
        self,
        actor: str,
        decision_code: str,
        attributes: dict[str, str | int | float | bool | None] | None = None,
    ) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="handoff",
            actor=actor,
            target="coordinator",
            decision_code=decision_code,
            attributes=attributes,
        )

    async def fetch(
        self,
        actor: str,
        tool_name: str,
        **arguments: str,
    ) -> dict[str, Any]:
        evidence = await self.gateway.call(tool_name, case_id=self.case_id, **arguments)
        ref = evidence["evidence_ref"]
        domain = evidence["domain"]
        if ref not in self.consumed_refs:
            self.consumed_refs.append(ref)
        self.consumed_by_domain.setdefault(domain, [])
        if ref not in self.consumed_by_domain[domain]:
            self.consumed_by_domain[domain].append(ref)
        self.trace.emit(
            case_id=self.case_id,
            event_type="tool_result_consumed",
            actor=actor,
            tool_name=tool_name,
            evidence_refs=[ref],
        )
        return evidence

    def policy_decided(self, decision_code: str, evidence_ref: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=decision_code,
            evidence_refs=[evidence_ref],
        )


# ---------------------------------------------------------------------------
# Specialist agents (each restricted to its own MCP tools)
# ---------------------------------------------------------------------------


class OrderAgent:
    actor = "order-agent"

    async def lookup_order(self, ctx: CaseContext, order_id: str) -> dict[str, Any]:
        ctx.assign(self.actor, "LOOKUP_ORDER")
        ev = await ctx.fetch(self.actor, "get_order", order_id=order_id)
        found = bool(ev["data"].get("found", True))
        ctx.handoff(
            self.actor,
            "ORDER_FOUND" if found else "ORDER_NOT_FOUND",
            {"order_status": ev["data"].get("order_status") if found else None},
        )
        return ev

    async def lookup_items(self, ctx: CaseContext, order_id: str) -> dict[str, Any]:
        ctx.assign(self.actor, "LOOKUP_ORDER_ITEMS")
        ev = await ctx.fetch(self.actor, "get_order_items", order_id=order_id)
        items = ev["data"].get("items") or []
        ctx.handoff(
            self.actor,
            "ITEMS_FOUND" if items else "ITEMS_EMPTY",
            {"item_count": len(items)},
        )
        return ev


class PaymentAgent:
    actor = "payment-agent"

    async def inspect_payments(self, ctx: CaseContext, order_id: str) -> dict[str, Any]:
        ctx.assign(self.actor, "CHECK_PAYMENTS")
        ev = await ctx.fetch(self.actor, "get_payments", order_id=order_id)
        payments = ev["data"].get("payments") or []
        ctx.handoff(
            self.actor,
            "PAYMENTS_RETRIEVED" if payments else "NO_PAYMENTS",
            {"payment_count": len(payments)},
        )
        return ev


class ShipmentAgent:
    actor = "shipment-agent"

    async def inspect_shipment(self, ctx: CaseContext, order_id: str) -> dict[str, Any]:
        ctx.assign(self.actor, "CHECK_SHIPMENT")
        ev = await ctx.fetch(self.actor, "get_shipment", order_id=order_id)
        found = bool(ev["data"].get("found", True))
        ctx.handoff(
            self.actor,
            "SHIPMENT_FOUND" if found else "SHIPMENT_NOT_FOUND",
            {"shipment_status": ev["data"].get("status") if found else None},
        )
        return ev


class RefundAgent:
    actor = "refund-agent"

    async def inspect_refunds(self, ctx: CaseContext, order_id: str) -> dict[str, Any]:
        ctx.assign(self.actor, "CHECK_REFUNDS")
        ev = await ctx.fetch(self.actor, "get_refunds", order_id=order_id)
        refunds = ev["data"].get("refunds") or []
        ctx.handoff(
            self.actor,
            "REFUNDS_FOUND" if refunds else "NO_REFUNDS",
            {"refund_count": len(refunds)},
        )
        return ev


class PolicyAgent:
    actor = "policy-agent"

    async def fetch_policy(
        self, ctx: CaseContext, topic: str, decision_code: str
    ) -> dict[str, Any]:
        ctx.assign(self.actor, f"LOOKUP_POLICY_{topic.upper()}")
        ev = await ctx.fetch(self.actor, "get_policy", topic=topic)
        ctx.policy_decided(decision_code, ev["evidence_ref"])
        ctx.handoff(self.actor, f"POLICY_{topic.upper()}_APPLIED")
        return ev


# ---------------------------------------------------------------------------
# Verifier (no tool calls; deterministic invariant checks before finalizing)
# ---------------------------------------------------------------------------


class Verifier:
    actor = "verifier"

    def verify(self, ctx: CaseContext, draft: dict[str, Any]) -> dict[str, Any]:
        violations: list[str] = []

        # 1. Case identity & schema version
        if draft.get("schema_version") != OUTPUT_SCHEMA_VERSION:
            violations.append("WRONG_SCHEMA_VERSION")
        if draft.get("case_id") != ctx.case_id:
            violations.append("CASE_ID_MISMATCH")

        # 2. Evidence ownership: every cited ref must belong to this case and be consumed
        allowed_refs = set(ctx.consumed_refs)
        cited_refs = draft.get("evidence_refs") or []
        if not cited_refs or any(ref not in allowed_refs for ref in cited_refs):
            violations.append("INVALID_EVIDENCE_OWNERSHIP")
        if len(cited_refs) != len(set(cited_refs)):
            violations.append("DUPLICATE_EVIDENCE_REF")

        # 3. Financial totals
        fin = draft["financial_resolution"]
        refund_lines = fin["refund_lines"]
        line_sum = _money(sum(line["amount_brl"] for line in refund_lines))
        recommended = _money(fin["recommended_refund_brl"])
        if abs(line_sum - recommended) > MONEY_TOLERANCE_BRL:
            violations.append("REFUND_TOTAL_MISMATCH")
        if recommended < 0 or any(line["amount_brl"] < 0 for line in refund_lines):
            violations.append("NEGATIVE_REFUND_AMOUNT")

        # 4. Status / refund / action / confidence invariants
        assessment = draft["assessment"]
        issue = assessment["primary_issue"]
        status = assessment["case_status"]
        confidence = assessment["confidence"]
        actions = draft["resolution_actions"]

        if not (0.0 <= confidence <= 1.0):
            violations.append("CONFIDENCE_OUT_OF_BOUNDS")
        if len(actions) != len(set(actions)):
            violations.append("DUPLICATE_ACTIONS")
        if status == "no_action" and (recommended > 0 or refund_lines):
            violations.append("NO_ACTION_WITH_REFUND")
        if status == "action_required" and not actions:
            violations.append("ACTION_REQUIRED_WITHOUT_ACTIONS")
        if issue == "insufficient_evidence":
            if status != "needs_investigation" or recommended > 0 or refund_lines:
                violations.append("INSUFFICIENT_EVIDENCE_INCONSISTENT")
            if confidence > 0.4:
                violations.append("INSUFFICIENT_EVIDENCE_HIGH_CONFIDENCE")

        # 5. Seller responsibility consistency
        entities = draft["affected_entities"]
        known_sellers = set(entities["seller_ids"])
        parties = draft["root_cause_analysis"]["responsible_parties"]
        for party in parties:
            if party["party_type"] == "seller" and (
                not party["party_id"] or party["party_id"] not in known_sellers
            ):
                violations.append("SELLER_PARTY_NOT_IN_ENTITIES")
        if issue == "late_delivery_seller" and not any(
            p["party_type"] == "seller" for p in parties
        ):
            violations.append("LATE_SELLER_WITHOUT_SELLER_PARTY")

        if violations:
            downgraded = _build_output(
                case_id=ctx.case_id,
                primary_issue="insufficient_evidence",
                case_status="needs_investigation",
                confidence=CONFIDENCE_INSUFFICIENT,
                order_ids=[],
                item_ids=[],
                seller_ids=[],
                payment_references=[],
                shipment_ids=[],
                cause_code="VERIFIER_DOWNGRADE",
                responsible_parties=[{"party_type": "unknown", "party_id": None}],
                evidence_refs=_unique(ctx.consumed_refs)[:30],
                data_conflicts=[],
                recommended_refund_brl=0.0,
                refund_lines=[],
                resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
            )
            ctx.trace.emit(
                case_id=ctx.case_id,
                event_type="verification_completed",
                actor=self.actor,
                decision_code=f"DOWNGRADED_{violations[0]}"[:80],
                evidence_refs=downgraded["evidence_refs"],
                attributes={"violation_count": len(violations)},
            )
            return downgraded

        ctx.trace.emit(
            case_id=ctx.case_id,
            event_type="verification_completed",
            actor=self.actor,
            decision_code="PASS",
            evidence_refs=cited_refs,
            attributes={"primary_issue": issue, "recommended_refund_brl": recommended},
        )
        return draft


# ---------------------------------------------------------------------------
# Output builder
# ---------------------------------------------------------------------------


def _build_output(
    *,
    case_id: str,
    primary_issue: str,
    case_status: str,
    confidence: float,
    order_ids: list[str],
    item_ids: list[str],
    seller_ids: list[str],
    payment_references: list[str],
    shipment_ids: list[str],
    cause_code: str,
    responsible_parties: list[dict[str, Any]],
    evidence_refs: list[str],
    data_conflicts: list[dict[str, Any]],
    recommended_refund_brl: float,
    refund_lines: list[dict[str, Any]],
    resolution_actions: list[str],
) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": round(confidence, 4),
        },
        "affected_entities": {
            "order_ids": _unique(order_ids),
            "item_ids": _unique(item_ids),
            "seller_ids": _unique(seller_ids),
            "payment_references": _unique(payment_references),
            "shipment_ids": _unique(shipment_ids),
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause_code, "rank": 1}],
            "responsible_parties": responsible_parties,
        },
        "evidence_refs": _unique(evidence_refs)[:30],
        "data_conflicts": data_conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _money(recommended_refund_brl),
            "refund_lines": refund_lines,
        },
        "resolution_actions": _unique(resolution_actions),
    }


# ---------------------------------------------------------------------------
# Coordinator branch resolvers
# ---------------------------------------------------------------------------


async def _resolve_canceled_or_unavailable(
    ctx: CaseContext,
    order: dict[str, Any],
    order_agent: OrderAgent,
    payment_agent: PaymentAgent,
    refund_agent: RefundAgent,
    policy_agent: PolicyAgent,
) -> dict[str, Any]:
    order_id = order["order_id"]
    status = order["order_status"]

    # Check existing refunds first for canceled orders (distinguishes pending/failed vs unrefunded)
    if status == "canceled":
        refund_ev = await refund_agent.inspect_refunds(ctx, order_id)
        refunds = refund_ev["data"].get("refunds") or []
        if refunds:
            failed = [r for r in refunds if r.get("status") == "failed"]
            if failed:
                await policy_agent.fetch_policy(ctx, "refund_sla", "REISSUE_FAILED_REFUND")
                total_refund = _money(sum(float(r["amount"]) for r in failed))
                refund_lines = [
                    {
                        "reason_code": "REISSUE_FAILED_REFUND",
                        "amount_brl": _money(float(r["amount"])),
                        "entity_id": r["refund_id"],
                    }
                    for r in failed
                ]
                return _build_output(
                    case_id=ctx.case_id,
                    primary_issue="refund_failed",
                    case_status="action_required",
                    confidence=CONFIDENCE_CLEAR,
                    order_ids=[order_id],
                    item_ids=[],
                    seller_ids=[],
                    payment_references=[r.get("payment_reference", "") for r in failed],
                    shipment_ids=[],
                    cause_code="PAYMENT_PROVIDER_REFUND_FAILED",
                    responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                    evidence_refs=list(ctx.consumed_refs),
                    data_conflicts=[],
                    recommended_refund_brl=total_refund,
                    refund_lines=refund_lines,
                    resolution_actions=["REISSUE_REFUND", "NOTIFY_PAYMENT_PROVIDER"],
                )

            pending = [r for r in refunds if r.get("status") == "pending"]
            if pending:
                await policy_agent.fetch_policy(ctx, "refund_sla", "REFUND_WITHIN_SLA")
                received_dt = _parse_dt(ctx.case.get("received_at"))
                overdue = [
                    r
                    for r in pending
                    if received_dt is not None
                    and _parse_dt(r.get("expected_by")) is not None
                    and received_dt > _parse_dt(r.get("expected_by"))  # type: ignore[operator]
                ]
                if not overdue:
                    return _build_output(
                        case_id=ctx.case_id,
                        primary_issue="refund_pending",
                        case_status="no_action",
                        confidence=CONFIDENCE_CLEAR,
                        order_ids=[order_id],
                        item_ids=[],
                        seller_ids=[],
                        payment_references=[r.get("payment_reference", "") for r in pending],
                        shipment_ids=[],
                        cause_code="REFUND_PROCESSING_WITHIN_SLA",
                        responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                        evidence_refs=list(ctx.consumed_refs),
                        data_conflicts=[],
                        recommended_refund_brl=0.0,
                        refund_lines=[],
                        resolution_actions=["INFORM_CUSTOMER_REFUND_PENDING"],
                    )
                # Overdue pending refund -> escalate
                return _build_output(
                    case_id=ctx.case_id,
                    primary_issue="refund_pending",
                    case_status="action_required",
                    confidence=CONFIDENCE_CONFLICT_RESOLVED,
                    order_ids=[order_id],
                    item_ids=[],
                    seller_ids=[],
                    payment_references=[r.get("payment_reference", "") for r in overdue],
                    shipment_ids=[],
                    cause_code="REFUND_SLA_BREACHED",
                    responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                    evidence_refs=list(ctx.consumed_refs),
                    data_conflicts=[],
                    recommended_refund_brl=0.0,
                    refund_lines=[],
                    resolution_actions=["ESCALATE_OVERDUE_REFUND"],
                )

    # No refund record: check items (for unavailable orders) and payments
    item_ids: list[str] = []
    seller_ids: list[str] = []
    if status == "unavailable":
        items_ev = await order_agent.lookup_items(ctx, order_id)
        items = items_ev["data"].get("items") or []
        item_ids = [i["item_id"] for i in items if i.get("item_id")]
        seller_ids = [i["seller_id"] for i in items if i.get("seller_id")]

    pay_ev = await payment_agent.inspect_payments(ctx, order_id)
    payments = pay_ev["data"].get("payments") or []
    captured = [p for p in payments if p.get("status") == "captured"]
    captured_total = _money(sum(float(p["payment_value"]) for p in captured))
    pay_refs = [p["payment_reference"] for p in captured if p.get("payment_reference")]

    await policy_agent.fetch_policy(
        ctx,
        "refund",
        "FULL_REFUND_CANCELED" if status == "canceled" else "FULL_REFUND_UNAVAILABLE",
    )

    if captured_total <= 0:
        return _build_output(
            case_id=ctx.case_id,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=CONFIDENCE_CLEAR,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            shipment_ids=[],
            cause_code="NO_CAPTURED_PAYMENT",
            responsible_parties=[
                {"party_type": "customer", "party_id": order.get("customer_id")}
            ],
            evidence_refs=list(ctx.consumed_refs),
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["INFORM_CUSTOMER_NO_CHARGE"],
        )

    is_canceled = status == "canceled"
    primary_issue = "canceled_order_paid" if is_canceled else "unavailable_order_paid"
    reason_code = "CANCELED_ORDER_FULL_REFUND" if is_canceled else "UNAVAILABLE_ORDER_FULL_REFUND"
    cause_code = (
        "CANCELED_ORDER_NOT_REFUNDED" if is_canceled else "UNAVAILABLE_ORDER_CAPTURED_PAYMENT"
    )
    return _build_output(
        case_id=ctx.case_id,
        primary_issue=primary_issue,
        case_status="action_required",
        confidence=CONFIDENCE_CLEAR,
        order_ids=[order_id],
        item_ids=item_ids,
        seller_ids=seller_ids,
        payment_references=pay_refs,
        shipment_ids=[],
        cause_code=cause_code,
        responsible_parties=[{"party_type": "platform", "party_id": None}],
        evidence_refs=list(ctx.consumed_refs),
        data_conflicts=[],
        recommended_refund_brl=captured_total,
        refund_lines=[
            {"reason_code": reason_code, "amount_brl": captured_total, "entity_id": order_id}
        ],
        resolution_actions=["ISSUE_FULL_REFUND"],
    )


async def _resolve_payment_investigation(
    ctx: CaseContext,
    order: dict[str, Any],
    order_agent: OrderAgent,
    payment_agent: PaymentAgent,
    policy_agent: PolicyAgent,
) -> dict[str, Any]:
    order_id = order["order_id"]
    items_ev = await order_agent.lookup_items(ctx, order_id)
    pay_ev = await payment_agent.inspect_payments(ctx, order_id)

    items = items_ev["data"].get("items") or []
    payments = pay_ev["data"].get("payments") or []
    captured = [p for p in payments if p.get("status") == "captured"]

    item_ids = [i["item_id"] for i in items if i.get("item_id")]
    seller_ids = [i["seller_id"] for i in items if i.get("seller_id")]
    pay_refs = [p["payment_reference"] for p in captured if p.get("payment_reference")]

    items_total = _money(
        sum(float(i["price"]) + float(i["freight_value"]) for i in items)
    )
    captured_total = _money(sum(float(p["payment_value"]) for p in captured))

    # Detect duplicate capture: two captures sharing (authorization_id, payment_value)
    seen: dict[tuple[str, float], dict[str, Any]] = {}
    duplicates: list[dict[str, Any]] = []
    for p in sorted(captured, key=lambda row: int(row.get("payment_sequential", 0))):
        key = (str(p.get("authorization_id", "")), _money(float(p["payment_value"])))
        if key[0] and key in seen:
            duplicates.append(p)
        else:
            seen[key] = p

    if duplicates:
        await policy_agent.fetch_policy(ctx, "payments", "DUPLICATE_CAPTURE_REFUND")
        refund_total = _money(sum(float(p["payment_value"]) for p in duplicates))
        refund_lines = [
            {
                "reason_code": "DUPLICATE_CAPTURE_REFUND",
                "amount_brl": _money(float(p["payment_value"])),
                "entity_id": p["payment_reference"],
            }
            for p in duplicates
        ]
        return _build_output(
            case_id=ctx.case_id,
            primary_issue="duplicate_charge",
            case_status="action_required",
            confidence=CONFIDENCE_CLEAR,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            shipment_ids=[],
            cause_code="DUPLICATE_PAYMENT_CAPTURE",
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=list(ctx.consumed_refs),
            data_conflicts=[],
            recommended_refund_brl=refund_total,
            refund_lines=refund_lines,
            resolution_actions=["REFUND_DUPLICATE_CAPTURE"],
        )

    overcharge = _money(captured_total - items_total)
    if overcharge > MONEY_TOLERANCE_BRL:
        await policy_agent.fetch_policy(ctx, "payments", "PAYMENT_OVERCHARGE_REFUND")
        entity_id = pay_refs[0] if len(pay_refs) == 1 else order_id
        return _build_output(
            case_id=ctx.case_id,
            primary_issue="payment_mismatch",
            case_status="action_required",
            confidence=CONFIDENCE_CLEAR,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            shipment_ids=[],
            cause_code="CAPTURED_EXCEEDS_ORDER_TOTAL",
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=list(ctx.consumed_refs),
            data_conflicts=[],
            recommended_refund_brl=overcharge,
            refund_lines=[
                {
                    "reason_code": "PAYMENT_OVERCHARGE_REFUND",
                    "amount_brl": overcharge,
                    "entity_id": entity_id,
                }
            ],
            resolution_actions=["REFUND_PAYMENT_OVERCHARGE"],
        )

    if len(captured) > 1 and abs(captured_total - items_total) <= MONEY_TOLERANCE_BRL:
        await policy_agent.fetch_policy(ctx, "payments", "VALID_SPLIT_PAYMENT")
        return _build_output(
            case_id=ctx.case_id,
            primary_issue="valid_split_payment",
            case_status="no_action",
            confidence=CONFIDENCE_CLEAR,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            shipment_ids=[],
            cause_code="VALID_SPLIT_PAYMENT_TOTAL_MATCHES",
            responsible_parties=[
                {"party_type": "customer", "party_id": order.get("customer_id")}
            ],
            evidence_refs=list(ctx.consumed_refs),
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"],
        )

    await policy_agent.fetch_policy(ctx, "payments", "PAYMENT_CLAIM_UNSUPPORTED")
    return _build_output(
        case_id=ctx.case_id,
        primary_issue="unsupported_claim",
        case_status="no_action",
        confidence=CONFIDENCE_CLEAR,
        order_ids=[order_id],
        item_ids=item_ids,
        seller_ids=seller_ids,
        payment_references=pay_refs,
        shipment_ids=[],
        cause_code="PAYMENT_MATCHES_ORDER_TOTAL",
        responsible_parties=[{"party_type": "customer", "party_id": order.get("customer_id")}],
        evidence_refs=list(ctx.consumed_refs),
        data_conflicts=[],
        recommended_refund_brl=0.0,
        refund_lines=[],
        resolution_actions=["CLOSE_CLAIM_WITH_PAYMENT_PROOF"],
    )


async def _resolve_delivery_investigation(
    ctx: CaseContext,
    order: dict[str, Any],
    order_agent: OrderAgent,
    shipment_agent: ShipmentAgent,
    policy_agent: PolicyAgent,
) -> dict[str, Any]:
    order_id = order["order_id"]
    ship_ev = await shipment_agent.inspect_shipment(ctx, order_id)
    shipment = ship_ev["data"]

    if not shipment.get("found", True):
        return _build_output(
            case_id=ctx.case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=CONFIDENCE_INSUFFICIENT,
            order_ids=[order_id],
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[],
            cause_code="SHIPMENT_RECORD_NOT_FOUND",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=list(ctx.consumed_refs),
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )

    shipment_id = shipment["shipment_id"]
    order_deliv = order.get("order_delivered_customer_date")
    ship_deliv = shipment.get("delivered_at")

    data_conflicts: list[dict[str, Any]] = []
    if order_deliv and ship_deliv and order_deliv != ship_deliv:
        await policy_agent.fetch_policy(ctx, "data_sources", "USE_SHIPMENT_DELIVERED_AT")
        data_conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "AUTHORITATIVE_CARRIER_TRACKING",
            }
        )

    # Carrier tracking (shipment) is authoritative over the order record
    auth_deliv = ship_deliv or order_deliv
    est_date = shipment.get("estimated_delivery_date") or order.get(
        "order_estimated_delivery_date"
    )
    deliv_day = _calendar_day(auth_deliv)
    est_day = _calendar_day(est_date)

    if deliv_day is None or est_day is None:
        return _build_output(
            case_id=ctx.case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=CONFIDENCE_INSUFFICIENT,
            order_ids=[order_id],
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[shipment_id],
            cause_code="MISSING_DELIVERY_TIMESTAMPS",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=list(ctx.consumed_refs),
            data_conflicts=data_conflicts,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )

    # Calendar-day comparison for delivery lateness (hours ignored)
    is_late = deliv_day > est_day
    confidence = CONFIDENCE_CONFLICT_RESOLVED if data_conflicts else CONFIDENCE_CLEAR

    if not is_late:
        await policy_agent.fetch_policy(ctx, "late_delivery", "DELIVERED_ON_TIME")
        return _build_output(
            case_id=ctx.case_id,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=confidence,
            order_ids=[order_id],
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[shipment_id],
            cause_code="DELIVERED_ON_OR_BEFORE_ESTIMATE",
            responsible_parties=[
                {"party_type": "customer", "party_id": order.get("customer_id")}
            ],
            evidence_refs=list(ctx.consumed_refs),
            data_conflicts=data_conflicts,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["CLOSE_CLAIM_WITH_DELIVERY_PROOF"],
        )

    # Confirmed late delivery -> fetch items to compute freight refund and seller handoff SLA
    items_ev = await order_agent.lookup_items(ctx, order_id)
    items = items_ev["data"].get("items") or []
    item_ids = [i["item_id"] for i in items if i.get("item_id")]
    seller_ids = _unique([i["seller_id"] for i in items if i.get("seller_id")])
    freight_total = _money(sum(float(i["freight_value"]) for i in items))

    # Full timestamp comparison (date AND time) for seller handoff vs latest shipping_limit_date
    limit_dts = [
        dt for dt in (_parse_dt(i.get("shipping_limit_date")) for i in items) if dt is not None
    ]
    latest_limit = max(limit_dts) if limit_dts else _parse_dt(shipment.get("shipping_limit_date"))
    handed_at = _parse_dt(shipment.get("handed_to_carrier_at"))

    seller_at_fault = (
        handed_at is not None and latest_limit is not None and handed_at > latest_limit
    )

    if seller_at_fault:
        await policy_agent.fetch_policy(ctx, "late_delivery", "LATE_DELIVERY_SELLER_FAULT")
        responsible = [{"party_type": "seller", "party_id": sid} for sid in seller_ids]
        return _build_output(
            case_id=ctx.case_id,
            primary_issue="late_delivery_seller",
            case_status="action_required",
            confidence=confidence,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=[],
            shipment_ids=[shipment_id],
            cause_code="SELLER_LATE_HANDOFF",
            responsible_parties=responsible,
            evidence_refs=list(ctx.consumed_refs),
            data_conflicts=data_conflicts,
            recommended_refund_brl=freight_total,
            refund_lines=[
                {
                    "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                    "amount_brl": freight_total,
                    "entity_id": order_id,
                }
            ],
            resolution_actions=["REFUND_FREIGHT_VALUE", "LOG_SELLER_SLA_BREACH"],
        )

    await policy_agent.fetch_policy(ctx, "late_delivery", "LATE_DELIVERY_LOGISTICS_FAULT")
    return _build_output(
        case_id=ctx.case_id,
        primary_issue="late_delivery_logistics",
        case_status="action_required",
        confidence=confidence,
        order_ids=[order_id],
        item_ids=item_ids,
        seller_ids=seller_ids,
        payment_references=[],
        shipment_ids=[shipment_id],
        cause_code="CARRIER_TRANSIT_DELAY",
        responsible_parties=[
            {"party_type": "logistics_provider", "party_id": shipment.get("carrier_id")}
        ],
        evidence_refs=list(ctx.consumed_refs),
        data_conflicts=data_conflicts,
        recommended_refund_brl=freight_total,
        refund_lines=[
            {
                "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                "amount_brl": freight_total,
                "entity_id": order_id,
            }
        ],
        resolution_actions=["REFUND_FREIGHT_VALUE", "LOG_CARRIER_DELAY"],
    )


# ---------------------------------------------------------------------------
# Public entrypoint called by `day24 run`
# ---------------------------------------------------------------------------


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinate specialist agents and verifier to investigate a single complaint case."""
    ctx = CaseContext(case=case, gateway=gateway, trace=trace)
    order_agent = OrderAgent()
    payment_agent = PaymentAgent()
    shipment_agent = ShipmentAgent()
    refund_agent = RefundAgent()
    policy_agent = PolicyAgent()
    verifier = Verifier()

    order_ids = case.get("referenced_order_ids") or []
    if not order_ids:
        draft = _build_output(
            case_id=ctx.case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=CONFIDENCE_INSUFFICIENT,
            order_ids=[],
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[],
            cause_code="MISSING_ORDER_REFERENCE",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[],
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return verifier.verify(ctx, draft)

    order_id = str(order_ids[0])
    order_ev = await order_agent.lookup_order(ctx, order_id)
    order = order_ev["data"]

    if not order.get("found", True):
        # Absence of the order in the source system is itself verifiable evidence
        draft = _build_output(
            case_id=ctx.case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=CONFIDENCE_INSUFFICIENT,
            order_ids=[],
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[],
            cause_code="ORDER_NOT_FOUND",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=list(ctx.consumed_refs),
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return verifier.verify(ctx, draft)

    status = order.get("order_status")
    hint = _complaint_hint(str(case.get("customer_message", "")))

    if status in ("canceled", "unavailable"):
        draft = await _resolve_canceled_or_unavailable(
            ctx, order, order_agent, payment_agent, refund_agent, policy_agent
        )
    elif hint == "payment":
        draft = await _resolve_payment_investigation(
            ctx, order, order_agent, payment_agent, policy_agent
        )
    elif hint == "delivery":
        draft = await _resolve_delivery_investigation(
            ctx, order, order_agent, shipment_agent, policy_agent
        )
    else:
        # General fallback routing when message hint is ambiguous
        draft = await _resolve_payment_investigation(
            ctx, order, order_agent, payment_agent, policy_agent
        )

    return verifier.verify(ctx, draft)
