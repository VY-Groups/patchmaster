import os

os.environ.setdefault("JWT_SECRET", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")

from risk_score import compute_pmrs


def test_higher_for_known_exploited():
    a = compute_pmrs({"severity": 9, "known_exploited": True, "patch_available": True})["score"]
    b = compute_pmrs({"severity": 9, "known_exploited": False, "patch_available": True})["score"]
    assert a > b


def test_breakdown_present():
    r = compute_pmrs({"severity": 7})
    assert "breakdown" in r
    assert "score" in r


def test_range():
    r = compute_pmrs({"severity": 10, "exploit_likelihood": 1.0, "known_exploited": True,
                      "exposure": 1.0, "criticality": 1.0, "patch_available": True})["score"]
    assert 0 <= r <= 100

def test_nonfinite_and_wrong_type_rejected():
    import pytest
    for factors in ({"severity": float("nan")}, {"severity": 11},
                    {"exposure": -0.1}, {"known_exploited": "false"},
                    {"patch_available": 1}, {"exploit_likelihood": True},
                    {"typo": 1}):
        with pytest.raises(ValueError):
            compute_pmrs(factors)


def test_weight_normalization_and_missing_inputs():
    import pytest
    result = compute_pmrs({"severity": 10}, {"severity": 1.0})
    assert sum(result["effective_weights"].values()) == pytest.approx(1.0)
    assert "severity" not in result["missing_factors"]
    assert "exploit_likelihood" in result["missing_factors"]
    with pytest.raises(ValueError):
        compute_pmrs({}, {key: 0.0 for key in result["effective_weights"]})


def test_compensating_control_reduction_and_kev_priority():
    import pytest
    result = compute_pmrs({"severity": 10, "known_exploited": True,
                           "compensating_controls": 1.0})
    assert result["priority"] == "critical"
    assert result["score"] == pytest.approx(result["base_score"] - result["reduction_points"], abs=0.02)


def test_backtest_removes_label_leakage_and_handles_ties():
    from pmrs_backtest import backtest
    cases = [{"factors": {"severity": 5, "known_exploited": True}, "known_exploited": True},
             {"factors": {"severity": 5, "known_exploited": False}, "known_exploited": False}]
    result = backtest(cases)
    assert result["valid"]
    assert result["pairwise_accuracy"] == 0.5
    assert not result["exploited_ranked_higher"]
    assert backtest(list(reversed(cases)))["pairwise_accuracy"] == 0.5
    single = backtest(cases[:1])
    assert not single["valid"]
    assert single["pairwise_accuracy"] is None


def test_backtest_correctly_ranks_higher_severity():
    from pmrs_backtest import backtest
    result = backtest([
        {"factors": {"severity": 10}, "known_exploited": True},
        {"factors": {"severity": 2}, "known_exploited": False},
    ])
    assert result["pairwise_accuracy"] == 1.0
