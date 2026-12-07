"""Exact arithmetic and selection tests using synthetic cost laws."""

import json
from dataclasses import asdict
from fractions import Fraction as F
from pathlib import Path

import pytest

from qcert import cli
from qcert.analysis.decision import CandidateEvaluation, select_candidate
from qcert.analysis.tail_sim import (
    analyze_cost_distribution,
    bocharov_fallback_distribution,
    certified_discrete_chernoff,
    certified_geometric_chernoff,
    conditional_stage_convolution,
    geometric_rus_tail_report,
    truncated_distribution_bounds,
)


def test_discrete_grid_uses_strict_exceedance_and_keeps_smallest_tilt():
    dist = {2: F(3, 4)}
    at_cost = certified_discrete_chernoff(dist, 2)
    below_cost = certified_discrete_chernoff(dist, 1)
    assert (at_cost.chosen_z, at_cost.upper_bound) == (9, F(1, 12))
    assert (below_cost.chosen_z, below_cost.upper_bound) == (1, F(3, 4))
    assert at_cost.grid_policy == "finite_513"
    assert at_cost.moment_normalization == "fixed_input_unnormalized"
    assert at_cost.optimal_over_checked_grid


def test_discrete_uniform_moment_multiplier():
    witness = certified_discrete_chernoff({0: 2}, 0, moment_normalization="uniform_multiplier_M")
    assert witness.moment_normalization == "uniform_multiplier_M"
    assert witness.upper_bound == F(2, 9)


@pytest.mark.parametrize("z", [F(1, 2), F(2), F(3)])
def test_geometric_rejects_invalid_supplied_witness(z):
    with pytest.raises(ValueError, match="witness requires"):
        certified_geometric_chernoff(F(1, 2), 1, 3, z=z)


def test_geometric_unit_and_positive_supplied_witnesses():
    unit = certified_geometric_chernoff(F(1, 2), 1, 3, z=1)
    positive = certified_geometric_chernoff(F(1, 2), 1, 3, z=F(3, 2))
    assert (unit.chosen_z, unit.upper_bound) == (1, 1)
    assert (positive.chosen_z, positive.upper_bound) == (F(3, 2), F(16, 27))
    assert not positive.optimal_over_checked_grid


def test_geometric_grid_filters_points_past_pole_and_ties_keep_first():
    points = [1 + F(j, 1024) for j in range(512)]
    valid = [z for z in points if z**2 < 2]
    assert len(valid) < len(points)
    expected = min((min(1, z**2 / ((2 - z**2) * z**8)), z) for z in valid)
    result = certified_geometric_chernoff(F(1, 2), 2, 7)
    assert (result.upper_bound, result.chosen_z) == expected
    assert result.optimal_over_checked_grid
    assert certified_geometric_chernoff(F(1, 2), 2, 0).chosen_z == 1


def test_truncated_mass_is_unnormalized_and_first_moment_can_be_unbounded():
    dist = {2: F(1, 4), 3: F(1, 4)}
    bounds = truncated_distribution_bounds(dist, 2, F(3, 4))
    assert bounds.missing_mass == F(1, 4)
    assert bounds.expected_cost == (F(5, 4), None)
    assert bounds.tail_prob == (F(1, 4), F(1, 2))
    bounded = truncated_distribution_bounds(dist, 2, F(3, 4), omitted_moment_upper=F(5, 4))
    assert bounded.expected_cost == (F(5, 4), F(5, 2))
    with pytest.raises(ValueError, match="atom mass"):
        truncated_distribution_bounds(dist, 2, F(1, 4))


def test_fallback_law_zero_trials_and_coincident_atoms():
    assert bocharov_fallback_distribution(0, fallback_cost=5) == {5: F(1)}
    assert bocharov_fallback_distribution(2, F(1, 2), 3, 4) == {
        3: F(1, 2), 6: F(1, 4), 10: F(1, 4),
    }
    assert bocharov_fallback_distribution(2, F(1, 2), 3, 0) == {3: F(1, 2), 6: F(1, 2)}


def test_stage_convolution_requires_conditional_law_and_preserves_subprobability():
    laws = [{0: F(1, 4), 1: F(1, 4)}, {0: F(1, 2), 1: F(1, 2)}]
    with pytest.raises(ValueError, match="proved conditional law"):
        conditional_stage_convolution(laws)
    assert conditional_stage_convolution(laws, proved_conditional_law=True) == {
        0: F(1, 8), 1: F(1, 4), 2: F(1, 8),
    }
    assert conditional_stage_convolution([], proved_conditional_law=True) == {0: F(1)}


def _candidate(name, mean, tail, **kwargs):
    return CandidateEvaluation(name, mean, tail, F(1), F(1), **kwargs)


def _select(*candidates):
    return select_candidate(candidates, budget=2, alpha=F(1, 4))


def test_feasible_alpha_equality_and_expected_cost_first():
    result = _select(_candidate("safe", F(3), F(0)), _candidate("cheap", F(2), F(1, 4)))
    assert result["feasibility_established"] is True
    assert result["selected_candidate"] == "cheap"
    assert result["candidates"][0]["tail_status"] == "feasible"


def test_equal_means_use_tail_then_lexicographic_order():
    safer = _candidate("z", F(2), F(0))
    riskier = _candidate("a", F(2), F(1, 4))
    equally_safe = _candidate("b", F(2), F(0))
    assert _select(riskier, safer)["selected_candidate"] == "z"
    assert _select(safer, riskier, equally_safe)["selected_candidate"] == "b"


def test_infeasible_fallback_uses_tail_upper_then_mean_then_candidate_id():
    a = _candidate("a", F(3), (F(1, 2), F(3, 4)))
    b = _candidate("b", F(4), F(1, 2))
    c = _candidate("c", F(2), F(1, 2))
    d = _candidate("d", F(2), F(1, 2))
    assert _select(a, b)["selected_candidate"] == "b"
    result = _select(d, a, c, b)
    assert result["selected_candidate"] == "c"
    assert result["feasibility_established"] is False


@pytest.mark.parametrize("mean", [(F(1), F(3)), (F(1), F(2)), (F(1), None)])
def test_overlapping_expected_cost_intervals_are_unresolved(mean):
    result = _select(_candidate("lead", mean, F(0)), _candidate("other", F(2), F(1, 4)))
    assert result["decision_status"] == "UNRESOLVED"
    assert result["unresolved_reasons"] == ["overlapping_expected_cost_intervals"]


def test_disjoint_expected_cost_intervals_can_be_ordered():
    result = _select(
        _candidate("lead", (F(1), F(2)), F(1, 4)), _candidate("other", (F(3), None), F(0)),
    )
    assert result["selected_candidate"] == "lead"


@pytest.mark.parametrize("hi", [F(1, 2), None])
@pytest.mark.parametrize("other_tail", [F(0), F(1, 2)])
def test_ambiguous_tail_blocks_both_feasible_selection_and_fallback(hi, other_tail):
    result = _select(
        _candidate("ambiguous", F(1), (F(1, 4), hi)), _candidate("other", F(2), other_tail),
    )
    assert result["decision_status"] == "UNRESOLVED"
    assert "ambiguous_tail_feasibility" in result["unresolved_reasons"]


def test_fallback_requires_a_finite_tail_upper_bound():
    result = _select(_candidate("no_upper", F(2), (F(1, 2), None)))
    assert result["decision_status"] == "UNRESOLVED"
    assert result["unresolved_reasons"] == ["missing_tail_upper_bound"]


def test_mixed_conventions_cannot_be_ranked_by_expected_cost():
    output = _candidate("output", F(1), F(0), expectation_convention="terminating_output")
    control = _candidate("control", F(2), F(0))
    assert _select(output, control)["unresolved_reasons"] == ["mixed_expectation_conventions"]


@pytest.mark.parametrize("status", ["unsupported", "oom", "timeout", "not_run"])
def test_uncertified_candidate_status_and_supported_only_selection(status):
    unknown = _candidate("unknown", F(1), F(1), status=status)
    result = _select(unknown, _candidate("certified", F(3), F(0)))
    assert result["strict_status"] == "UNRESOLVED"
    assert result["selected_candidate"] is None
    assert result["supported_only_selection"] == "certified"
    assert result["candidates"][1]["tail_status"] == status


def test_all_unsupported_candidates_are_unresolved():
    result = _select(_candidate("a", F(1), F(1), status="unsupported"))
    assert result["decision_status"] == "UNRESOLVED"
    assert result["supported_only_selection"] is None
    assert result["feasibility_established"] is False


def test_abort_cost_and_mass_ledger_do_not_double_count_atoms():
    kwargs = {"abort_dist": {3: F(1, 4)}, "input_trace": F(3, 4)}
    executed = CandidateEvaluation.from_distributions("cost", {3: F(1, 2)}, 2, **kwargs)
    terminating = CandidateEvaluation.from_distributions(
        "output", {3: F(1, 2)}, 2, expectation_convention="terminating_output", **kwargs,
    )
    assert executed.expected_cost == (F(9, 4), F(9, 4))
    assert executed.tail_prob == (F(3, 4), F(3, 4))
    assert terminating.expected_cost == (F(3, 2), F(3, 2))
    assert terminating.tail_prob == (F(1, 2), F(1, 2))
    assert (executed.terminating_mass, executed.abort_mass) == (F(1, 2), F(1, 4))
    assert executed.nonterm_mass == executed.unclassified_residual == 0
    with pytest.raises(ValueError, match="sum to input_trace"):
        _candidate("double_count", F(1), F(0), abort_mass=F(1, 4))


def test_nontermination_and_unclassified_mass_are_distinct():
    candidate = CandidateEvaluation.from_distributions(
        "partial", {1: F(1, 2)}, 0, abort_dist={0: F(1, 8)}, nonterm_mass=F(1, 8),
    )
    assert candidate.nonterm_mass == F(1, 8)
    assert candidate.unclassified_residual == F(1, 4)
    assert candidate.expected_cost == (F(1, 2), None)
    assert candidate.tail_prob == (F(1, 2), F(7, 8))


def test_decide_cli_sweep_recomputes_laws_and_keeps_certificate_budget(tmp_path, capsys):
    source = tmp_path / "candidates.json"
    source.write_text(
        '{"candidates":[{"candidate_id":"law","distribution":{"1":0.9,"2":"1/10"}},'
        '{"candidate_id":"static","expected_cost":"2","tail_prob":"1/10",'
        '"input_trace":1,"terminating_mass":1}]}',
        encoding="utf-8",
    )
    argv = ["decide", "--input", str(source), "--budget", "1", "--alpha", "0.10", "--sweep"]
    assert cli.main(argv) == 0
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["selected_candidate"] == "law"
    assert report["candidates"][0]["tail_prob"] == ["1/10", "1/10"]
    assert len(report["sweep"]) == 40
    case = next(r for r in report["sweep"] if r["budget"] == 2 and r["alpha"] == "1/10")
    assert case["candidates"][0]["tail_prob"] == ["0", "0"]
    assert case["candidates"][1]["tail_prob"] == ["0", None]
    assert case["decision_status"] == "UNRESOLVED"
    assert cli.main(argv) == 0
    assert capsys.readouterr().out == output


def test_decide_cli_rejects_invalid_input(tmp_path: Path, capsys):
    source = tmp_path / "candidates.json"
    source.write_text('{"candidates":[],"candidates":[]}', encoding="utf-8")
    assert cli.main(["decide", "--input", str(source), "--budget", "1", "--alpha", "1/4"]) == 2
    assert "duplicate JSON object key" in capsys.readouterr().err


def test_compare_cli_brs_with_synthetic_reference_candidates(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_BRS_DETERMINISTIC_COST", 2)
    monkeypatch.setattr(
        cli, "bocharov_fallback_distribution",
        lambda k: bocharov_fallback_distribution(k, F(1, 2), 3, 5),
    )
    assert cli.main(["compare", "--family", "brs", "--budget", "2", "--alpha", "1/4"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["family"] == "brs"
    assert report["selected_candidate"] == "detSynth"
    assert len(report["candidates"]) == 6
    assert report["candidates"][0]["cert_metadata"]["grid_policy"] == "finite_513"


def test_compare_cli_msd_with_synthetic_rate_and_control_costs(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_MSD_SUCCESS", F(1, 2))
    monkeypatch.setattr(cli, "_MSD_CONTROL_COSTS", ((0, 1), (2, 3)))
    assert cli.main(["compare", "--family", "msd", "--budget", "6", "--alpha", "1/2"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["family"] == "msd"
    cheaper, costlier = report["control_cost_sweep"]
    assert cheaper["feasibility_established"] is True
    assert costlier["feasibility_established"] is False
    assert cheaper["candidates"][0]["expected_cost"] == ["10", "10"]
    assert costlier["candidates"][0]["expected_cost"] == ["14", "14"]


def test_demo_rus_large_budget_never_underflows_below_exact_and_rejects_invalid(capsys):
    assert cli.main(["demo", "rus", "--budget", "800", "--cost-per-attempt", "1"]) == 0
    report = json.loads(capsys.readouterr().out)
    exact = F(report["exact_exceed_prob"])
    bound_exact = F(report["chernoff_mgf_bound_exact"])
    assert exact == F(3, 8) ** 800 > 0
    assert bound_exact >= exact
    assert float(report["chernoff_mgf_bound"]) > 0.0
    assert F(float(report["chernoff_mgf_bound"])) >= bound_exact

    assert cli.main(["demo", "rus", "--budget", "-1", "--cost-per-attempt", "1"]) == 2
    assert "nonnegative" in capsys.readouterr().err
    assert cli.main(["demo", "rus", "--budget", "3", "--cost-per-attempt", "0"]) == 2
    assert "positive" in capsys.readouterr().err
    assert cli.main(["demo", "equal-mean", "--budget", "-1"]) == 2
    assert "nonnegative" in capsys.readouterr().err


def test_decide_cli_honors_enclosing_budget_and_rejects_conflicts_and_unknown_keys(tmp_path: Path, capsys):
    # Enclosing top-level budget=12 must NOT satisfy CLI --budget 10
    enclosed = tmp_path / "enclosed.json"
    enclosed.write_text(
        json.dumps({
            "budget": 12,
            "candidates": [{
                "candidate_id": "c12",
                "expected_cost": "12",
                "tail_prob": "0",
                "input_trace": "1",
                "terminating_mass": "1",
            }],
        }),
        encoding="utf-8",
    )
    assert cli.main(["decide", "--input", str(enclosed), "--budget", "10", "--alpha", "0.05"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["decision_status"] == "UNRESOLVED"
    assert report["feasibility_established"] is False
    assert report["candidates"][0]["tail_prob"] == ["0", None]

    # Conflicting top-level and candidate budget must fail closed (exit 2)
    conflict = tmp_path / "conflict.json"
    conflict.write_text(
        json.dumps({
            "budget": 12,
            "candidates": [{
                "candidate_id": "c12",
                "budget": 10,
                "expected_cost": "12",
                "tail_prob": "0",
                "input_trace": "1",
                "terminating_mass": "1",
            }],
        }),
        encoding="utf-8",
    )
    assert cli.main(["decide", "--input", str(conflict), "--budget", "10", "--alpha", "0.05"]) == 2
    assert "conflicting" in capsys.readouterr().err

    # Unknown top-level key must fail closed (exit 2)
    unknown = tmp_path / "unknown.json"
    unknown.write_text(json.dumps({"candidates": [], "bogus": 1}), encoding="utf-8")
    assert cli.main(["decide", "--input", str(unknown), "--budget", "10", "--alpha", "0.05"]) == 2
    assert "unsupported top-level keys" in capsys.readouterr().err


def test_select_candidate_rejects_unmatched_input_trace_unless_explicitly_opted_in(tmp_path: Path, capsys):
    small_trace = CandidateEvaluation("small", F(1), F(1, 100), F(1, 100), F(1, 100))
    unit_trace = CandidateEvaluation("unit", F(2), F(0), F(1), F(1))
    with pytest.raises(ValueError, match="same input_trace"):
        select_candidate([small_trace, unit_trace], budget=10, alpha=F(1, 20))
    opted_in = select_candidate(
        [small_trace, unit_trace], budget=10, alpha=F(1, 20), allow_unmatched_input_trace=True,
    )
    assert opted_in["selected_candidate"] == "small"

    src = tmp_path / "unmatched.json"
    src.write_text(
        json.dumps({
            "candidates": [
                {"candidate_id": "small", "distribution": {"100": "1/100"}, "input_trace": "1/100"},
                {"candidate_id": "unit", "distribution": {"2": "1"}, "input_trace": "1"},
            ],
        }),
        encoding="utf-8",
    )
    assert cli.main(["decide", "--input", str(src), "--budget", "10", "--alpha", "0.05"]) == 2
    assert "same input_trace" in capsys.readouterr().err
    assert cli.main([
        "decide", "--input", str(src), "--budget", "10", "--alpha", "0.05",
        "--allow-unmatched-input-trace",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["selected_candidate"] == "small"


def _parse_exact_rational(text: str) -> F:
    if text.startswith("0x"):
        num, _, den = text.partition("/")
        return F(int(num, 16), int(den, 16) if den else 1)
    return F(text)


def test_python_api_certificate_budget_binding_prevents_false_feasibility():
    ev = CandidateEvaluation.from_distributions("x", {12: 1}, 12)
    assert ev.certificate_budget == 12
    assert ev.tail_prob == (F(0), F(0))
    mismatched = select_candidate([ev], budget=10, alpha=F(1, 20))
    assert mismatched["decision_status"] == "UNRESOLVED"
    assert mismatched["feasibility_established"] is False
    assert mismatched["selected_candidate"] is None
    assert mismatched["supported_only_selection"] is None
    assert mismatched["candidates"][0]["tail_prob"] == (F(0), None)
    assert mismatched["candidates"][0]["certificate_budget"] == 12
    matched = select_candidate([ev], budget=12, alpha=F(1, 20))
    assert matched["decision_status"] == "SELECTED"
    assert matched["feasibility_established"] is True
    assert matched["selected_candidate"] == "x"


def test_rus_certain_success_and_large_budget_beyond_decimal_digit_limit(capsys):
    below = geometric_rus_tail_report("certain", F(1), cost_per_attempt=2, budget=1)
    at_cost = geometric_rus_tail_report("certain", F(1), cost_per_attempt=2, budget=2)
    assert below["exact_exceed_prob"] == "1"
    assert below["chernoff_mgf_bound"] == 1.0
    assert below["chernoff_bound_policy"] == "deterministic_exact"
    assert at_cost["exact_exceed_prob"] == "0"
    assert at_cost["chernoff_mgf_bound"] == 0.0
    assert at_cost["chernoff_bound_policy"] == "deterministic_exact"

    assert cli.main(["demo", "rus", "--budget", "2000", "--cost-per-attempt", "1"]) == 0
    report = json.loads(capsys.readouterr().out)
    exact = _parse_exact_rational(report["exact_exceed_prob"])
    bound_exact = _parse_exact_rational(report["chernoff_mgf_bound_exact"])
    assert exact == F(3, 8) ** 2000 > 0
    assert bound_exact >= exact
    assert float(report["chernoff_mgf_bound"]) > 0.0
    assert F(float(report["chernoff_mgf_bound"])) >= bound_exact
    assert report["chernoff_bound_optimality"] == "optimal_over_checked_grid"


def test_finite_chernoff_no_underflow_no_overflow_and_rejects_misapplied_attempt_cost(capsys):
    assert cli.main(["demo", "correlated", "--budget", "800"]) == 0
    corr = json.loads(capsys.readouterr().out)
    assert corr["exact_exceed_prob"] == "0"
    assert float(corr["chernoff_mgf_bound"]) > 0.0
    assert _parse_exact_rational(corr["chernoff_mgf_bound_exact"]) > 0
    assert corr["chernoff_bound_optimality"] == "optimal_over_checked_grid"

    high = analyze_cost_distribution("high_cost", {150: F(1)}, budget=149)
    assert high.exact_exceed_prob == F(1)
    assert high.chernoff_mgf_bound == 1.0

    assert cli.main(["demo", "correlated", "--budget", "1", "--cost-per-attempt", "0"]) == 2
    assert "rus" in capsys.readouterr().err


def test_serialized_api_certificate_round_trips_through_cli_safely(tmp_path: Path, capsys):
    ev = CandidateEvaluation.from_distributions("x", {12: 1}, 12)
    serialized = tmp_path / "api_cert.json"
    serialized.write_text(json.dumps({"candidates": [asdict(ev)]}, default=str), encoding="utf-8")

    # Mismatched CLI budget=10 must NOT reuse the budget-12 tail [0, 0]
    assert cli.main(["decide", "--input", str(serialized), "--budget", "10", "--alpha", "1/20"]) == 0
    mismatched = json.loads(capsys.readouterr().out)
    assert mismatched["decision_status"] == "UNRESOLVED"
    assert mismatched["feasibility_established"] is False
    assert mismatched["selected_candidate"] is None
    assert mismatched["candidates"][0]["certificate_budget"] == 12
    assert mismatched["candidates"][0]["tail_prob"] == ["0", None]

    # Positive control: matching CLI budget=12 selects x
    assert cli.main(["decide", "--input", str(serialized), "--budget", "12", "--alpha", "1/20"]) == 0
    matched = json.loads(capsys.readouterr().out)
    assert matched["decision_status"] == "SELECTED"
    assert matched["feasibility_established"] is True
    assert matched["selected_candidate"] == "x"
    assert matched["candidates"][0]["certificate_budget"] == 12
    assert matched["candidates"][0]["tail_prob"] == ["0", "0"]

    # Conflicting budget alias and certificate_budget must fail closed (exit 2)
    conflict = tmp_path / "conflict_cert_budget.json"
    bad = asdict(ev)
    bad["budget"] = 10
    conflict.write_text(json.dumps({"candidates": [bad]}, default=str), encoding="utf-8")
    assert cli.main(["decide", "--input", str(conflict), "--budget", "10", "--alpha", "1/20"]) == 2
    assert "conflicting" in capsys.readouterr().err

    # Conflicting enclosing top-level budget and certificate_budget must fail closed (exit 2)
    top_conflict = tmp_path / "top_conflict.json"
    top_conflict.write_text(
        json.dumps({"budget": 10, "candidates": [asdict(ev)]}, default=str),
        encoding="utf-8",
    )
    assert cli.main(["decide", "--input", str(top_conflict), "--budget", "10", "--alpha", "1/20"]) == 2
    assert "conflicting" in capsys.readouterr().err

    # Distribution candidate with certificate_budget must fail closed (exit 2)
    dist_bad = tmp_path / "dist_cert_budget.json"
    dist_bad.write_text(
        json.dumps({"candidates": [{"candidate_id": "d", "distribution": {"1": "1"}, "certificate_budget": 1}]}),
        encoding="utf-8",
    )
    assert cli.main(["decide", "--input", str(dist_bad), "--budget", "1", "--alpha", "1/20"]) == 2
    assert "certificate_budget" in capsys.readouterr().err
