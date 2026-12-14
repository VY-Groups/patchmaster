"""S1-2 decision engine: evaluate gates and decide promote/hold/rollback."""

from __future__ import annotations

import asyncio
from typing import Any, Iterable

from gates.model import GateDefinition, GateResult, GateDecision
from gates.checkers import check_gate, GATE_CHECKERS


def parse_gates(obj: Any, phase: str = "pre", ring: Any = None) -> list[GateDefinition]:
    """Do not silently discard malformed safety policy."""
    if phase not in {"pre", "post"} or not isinstance(obj, dict):
        raise ValueError("invalid gate configuration")
    global_cfg = obj.get("gates", {})
    if not isinstance(global_cfg, dict):
        raise ValueError("invalid global gates")
    local_cfg = {} if ring is None else ring.get("gates", {}) if isinstance(ring, dict) else None
    if not isinstance(local_cfg, dict):
        raise ValueError("invalid ring gates")
    chosen = local_cfg.get(phase, global_cfg.get(phase, []))
    if not isinstance(chosen, list):
        raise ValueError("gate phase must be a list")
    definitions = []
    for entry in chosen:
        if (not isinstance(entry, dict) or not isinstance(entry.get("type"), str)
                or entry["type"] not in GATE_CHECKERS):
            raise ValueError("unknown or malformed gate definition")
        if entry.get("severity", "required") not in ("required", "advisory"):
            raise ValueError("invalid gate severity")
        if not isinstance(entry.get("parameters", {}), dict):
            raise ValueError("invalid gate parameters")
        timeout = entry.get("timeout_seconds", 60)
        retries = entry.get("retry_count", 0)
        if type(timeout) is not int or not 1 <= timeout <= 300:
            raise ValueError("invalid gate timeout")
        if type(retries) is not int or not 0 <= retries <= 3:
            raise ValueError("invalid gate retry count")
        definitions.append(GateDefinition.from_dict(entry))
    return definitions


async def evaluate_gates(defns: Iterable[GateDefinition], ctx: dict) -> list[GateResult]:
    results: list[GateResult] = []
    for d in defns:
        try:
            result = await asyncio.wait_for(check_gate(d, ctx or {}), timeout=d.timeout_seconds)
        except asyncio.TimeoutError:
            result = GateResult(gate_type=d.type, status="failed", reason="gate_timeout")
        results.append(result)
    return results


def decide(results: Iterable[GateResult], defns: Iterable[GateDefinition],
           on_failure: str = "hold") -> GateDecision:
    # Match each result to its definition in evaluation order. A missing,
    # duplicate or misplaced result must not satisfy a different gate.
    defns_list = list(defns)
    results_list = list(results)
    failed_req: list[str] = []
    failed_adv: list[str] = []
    for index, definition in enumerate(defns_list):
        result = results_list[index] if index < len(results_list) else None
        passed = (result is not None and result.gate_type == definition.type
                  and result.status == "passed")
        if not passed:
            failures = failed_adv if definition.severity == "advisory" else failed_req
            failures.append(definition.type)
    if len(results_list) > len(defns_list):
        failed_req.append("unexpected_gate_result")
    if failed_req:
        outcome = "rollback" if on_failure == "rollback" else "hold"
        return GateDecision(outcome=outcome, reason="required_gate_failed",
                            failed_required=failed_req, failed_advisory=failed_adv)
    return GateDecision(outcome="promote", reason="all_required_passed",
                        failed_required=[], failed_advisory=failed_adv)
