"""PMRS ordering backtest; excludes the outcome label from model inputs."""
from __future__ import annotations

from risk_score import compute_pmrs


def backtest(cases: list[dict]) -> dict:
    """Report pairwise ranking accuracy, half credit for ties.

    A known-exploited outcome is never fed into the score when evaluating
    exploit ranking. A dataset needs both classes. This is not calibration
    and does not establish temporal correctness of other supplied factors.
    """
    scored: list[tuple[float, bool]] = []
    for case in cases:
        label = case.get("known_exploited")
        if type(label) is not bool:
            raise ValueError("Backtest requires explicit boolean outcome labels")
        factors = dict(case["factors"])
        factors.pop("known_exploited", None)
        scored.append((compute_pmrs(factors)["score"], label))
    positives = [score for score, label in scored if label]
    negatives = [score for score, label in scored if not label]
    pair_count = len(positives) * len(negatives)
    wins = 0
    ties = 0
    # Compare sorted values without a quadratic nested loop.
    from bisect import bisect_left, bisect_right
    negatives.sort()
    for score in positives:
        lower = bisect_left(negatives, score)
        upper = bisect_right(negatives, score)
        wins += lower
        ties += upper - lower
    auc = (wins + 0.5 * ties) / pair_count if pair_count else None
    # Preserve rank fields for consumers, use average ranks for ties.
    ranked = sorted(scored, key=lambda item: -item[0])
    pos_ranks: list[float] = []
    neg_ranks: list[float] = []
    i = 0
    while i < len(ranked):
        j = i + 1
        while j < len(ranked) and ranked[j][0] == ranked[i][0]:
            j += 1
        rank = (i + j - 1) / 2
        for _, label in ranked[i:j]:
            (pos_ranks if label else neg_ranks).append(rank)
        i = j
    return {
        "items": len(scored),
        "positive_count": len(positives),
        "negative_count": len(negatives),
        "pair_count": pair_count,
        "pairwise_accuracy": round(auc, 6) if auc is not None else None,
        "exploited_avg_rank": round(sum(pos_ranks) / len(pos_ranks), 2) if pos_ranks else None,
        "non_exploited_avg_rank": round(sum(neg_ranks) / len(neg_ranks), 2) if neg_ranks else None,
        "exploited_ranked_higher": auc > 0.5 if auc is not None else False,
        "valid": pair_count > 0,
        "outcome_label_excluded": True,
    }
