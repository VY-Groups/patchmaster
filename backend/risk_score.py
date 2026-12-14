"""Explainable PatchMaster Risk Score (PMRS), version 1.1.

This is a prioritization heuristic, not a calibrated probability of compromise.
Missing inputs use documented defaults and are disclosed separately.
"""
from __future__ import annotations

import math
from typing import Optional


DEFAULT_WEIGHTS = {
    "severity": 0.30, "exploit": 0.25, "known": 0.15,
    "exposure": 0.15, "criticality": 0.10, "patch": 0.05,
}
DEFAULT_FACTORS = {
    "severity": 5.0, "exploit_likelihood": 0.0, "known_exploited": False,
    "exposure": 0.5, "criticality": 0.5, "compensating_controls": 0.0,
    "patch_available": False,
}


def _number(value, name: str, maximum: float) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"Invalid numerical factor: {name}")
    v = float(value)
    if not math.isfinite(v) or not 0 <= v <= maximum:
        raise ValueError(f"Out-of-range numerical factor: {name}")
    return v


def _boolean(value, name: str) -> float:
    if type(value) is not bool:
        raise ValueError(f"Invalid boolean factor: {name}")
    return float(value)


def compute_pmrs(factors: dict, weights: Optional[dict] = None) -> dict:
    """Return bounded score, effective weights and auditable factor contributions."""
    if not isinstance(factors, dict):
        raise ValueError("Risk factors must be an object")
    if set(factors) - DEFAULT_FACTORS.keys():
        raise ValueError("Unknown risk factor")
    if weights is not None and (not isinstance(weights, dict) or set(weights) - DEFAULT_WEIGHTS.keys()):
        raise ValueError("Unknown risk weight")
    supplied = weights or {}
    raw_weights = {name: _number(supplied.get(name, default), name, 1.0)
                   for name, default in DEFAULT_WEIGHTS.items()}
    total = sum(raw_weights.values())
    if total <= 0:
        raise ValueError("At least one risk weight must be positive")
    ws = {name: value / total for name, value in raw_weights.items()}
    values = {**DEFAULT_FACTORS, **factors}
    sev = _number(values["severity"], "severity", 10.0) / 10.0
    exploit = _number(values["exploit_likelihood"], "exploit_likelihood", 1.0)
    known = _boolean(values["known_exploited"], "known_exploited")
    exposure = _number(values["exposure"], "exposure", 1.0)
    criticality = _number(values["criticality"], "criticality", 1.0)
    comp = _number(values["compensating_controls"], "compensating_controls", 1.0)
    patch = _boolean(values["patch_available"], "patch_available")
    contributions = {
        "severity": ws["severity"] * sev * 100,
        "exploit": ws["exploit"] * exploit * 100,
        "known_exploited": ws["known"] * known * 100,
        "exposure": ws["exposure"] * exposure * 100,
        "criticality": ws["criticality"] * criticality * 100,
        "patch_available": ws["patch"] * patch * 100,
    }
    base = sum(contributions.values())
    reduction = base * 0.2 * comp
    score = max(0.0, min(100.0, base - reduction))
    # A known-exploited flag remains visible regardless of numerical rank.
    priority = "critical" if known or score >= 85 else "high" if score >= 65 else "medium" if score >= 35 else "low"
    return {
        "score": round(score, 2),
        "model_version": "1.1",
        "priority": priority,
        "known_exploited": bool(known),
        "effective_weights": ws,
        "missing_factors": sorted(DEFAULT_FACTORS.keys() - factors.keys()),
        "breakdown": {**{k: round(v, 2) for k, v in contributions.items()},
                      "compensating_controls_reduction": round(0.2 * comp * 100, 2)},
        "base_score": round(base, 2),
        "reduction_points": round(reduction, 2),
    }
