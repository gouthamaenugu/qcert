"""Preregistered selection from exact cost and tail certificates."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from fractions import Fraction
from typing import Literal, cast

from qcert.analysis.tail_sim import (
    Interval,
    Rational,
    _atoms,
    _natural,
    _rational,
    truncated_distribution_bounds,
)

ExpectationConvention = Literal["terminating_output", "executed_control_cost"]
CandidateStatus = Literal["certified", "unsupported", "oom", "timeout", "not_run"]
MASS_FIELDS = (
    "input_trace", "terminating_mass", "abort_mass", "nonterm_mass", "unclassified_residual",
)
UNKNOWN_INTERVAL = (Fraction(0), None)


def _interval(value: Rational | Interval, name: str) -> Interval:
    lo, hi = value if isinstance(value, (list, tuple)) else (value, value)
    lo = _rational(lo, name)
    hi = None if hi is None else _rational(hi, name)
    if lo < 0 or (hi is not None and hi < lo):
        raise ValueError(f"invalid {name} interval")
    return lo, hi


@dataclass(frozen=True)
class CandidateEvaluation:
    """Cost bounds and a disjoint mass ledger for one candidate at one budget."""

    candidate_id: str
    expected_cost: Fraction | Interval
    tail_prob: Fraction | Interval
    input_trace: Fraction
    terminating_mass: Fraction
    abort_mass: Fraction = Fraction(0)
    nonterm_mass: Fraction = Fraction(0)
    unclassified_residual: Fraction = Fraction(0)
    expectation_convention: ExpectationConvention = "executed_control_cost"
    status: CandidateStatus = "certified"
    cert_metadata: dict[str, object] = field(default_factory=dict)
    certificate_budget: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.candidate_id, str) or not self.candidate_id.strip():
            raise ValueError("candidate_id must be a nonempty string")
        if self.status not in ("certified", "unsupported", "oom", "timeout", "not_run"):
            raise ValueError("unknown candidate status")
        if self.expectation_convention not in ("terminating_output", "executed_control_cost"):
            raise ValueError("unknown expectation convention")
        if self.certificate_budget is not None:
            _natural(self.certificate_budget, "certificate_budget")
        for name in MASS_FIELDS:
            mass = _rational(getattr(self, name), name)
            if not 0 <= mass <= 1:
                raise ValueError(f"{name} must be in [0, 1]")
            object.__setattr__(self, name, mass)
        classified_mass = self.terminating_mass + self.abort_mass + self.nonterm_mass
        if classified_mass + self.unclassified_residual != self.input_trace:
            raise ValueError("classified and unclassified masses must sum to input_trace")
        mean = _interval(self.expected_cost, "expected_cost")
        tail = _interval(self.tail_prob, "tail_prob")
        if tail[0] > self.input_trace or (tail[1] is not None and tail[1] > 1):
            raise ValueError("tail bounds must be consistent with probability mass")
        object.__setattr__(self, "expected_cost", mean)
        object.__setattr__(self, "tail_prob", tail)

    @classmethod
    def from_distributions(
        cls,
        candidate_id: str,
        terminating_dist: Mapping[int, Rational],
        budget: int,
        *,
        abort_dist: Mapping[int, Rational] | None = None,
        input_trace: Rational = Fraction(1),
        nonterm_mass: Rational = Fraction(0),
        omitted_moment_upper: Rational | None = None,
        expectation_convention: ExpectationConvention = "executed_control_cost",
        cert_metadata: dict[str, object] | None = None,
    ) -> CandidateEvaluation:
        """Account for disjoint terminal and abort atoms and bound unknown costs.

        The terminating-output convention uses only terminating paths. The
        executed-cost convention includes costs incurred on paths that abort.
        """
        atoms = _atoms(terminating_dist)
        terminating = sum(atoms.values(), Fraction(0))
        aborted = _atoms(abort_dist or {})
        abort = sum(aborted.values(), Fraction(0))
        trace = _rational(input_trace, "input_trace")
        nonterm = _rational(nonterm_mass, "nonterm_mass")
        residual = trace - terminating - abort - nonterm
        if residual < 0:
            raise ValueError("classified mass exceeds input_trace")
        bound_mass = trace
        if expectation_convention == "terminating_output":
            bound_mass -= abort + nonterm
        else:
            for cost, mass in aborted.items():
                atoms[cost] = atoms.get(cost, Fraction(0)) + mass
        bounds = truncated_distribution_bounds(
            atoms, budget, bound_mass, omitted_moment_upper=omitted_moment_upper,
        )
        return cls(
            candidate_id, bounds.expected_cost, bounds.tail_prob, trace, terminating,
            abort, nonterm, residual, expectation_convention,
            cert_metadata={} if cert_metadata is None else cert_metadata,
            certificate_budget=budget,
        )

    @property
    def mean_interval(self) -> Interval:
        return cast(Interval, self.expected_cost)

    @property
    def tail_interval(self) -> Interval:
        return cast(Interval, self.tail_prob)


def _tail_status(candidate: CandidateEvaluation, alpha: Fraction) -> str:
    if candidate.status != "certified":
        return candidate.status
    lo, hi = candidate.tail_interval
    if hi is not None and hi <= alpha:
        return "feasible"
    return "infeasible" if lo > alpha else "ambiguous"


def _compare_expected_cost(
    candidates: list[CandidateEvaluation],
) -> tuple[str | None, str | None]:
    if len({candidate.expectation_convention for candidate in candidates}) > 1:
        return None, "mixed_expectation_conventions"
    leader, *others = sorted(
        candidates,
        key=lambda c: (c.mean_interval[0], c.tail_interval[1], c.candidate_id),
    )
    lo, hi = leader.mean_interval
    for other in others:
        other_lo, other_hi = other.mean_interval
        exact_tie = lo == hi == other_lo == other_hi
        if not exact_tie and (hi is None or hi >= other_lo):
            return None, "overlapping_expected_cost_intervals"
    return leader.candidate_id, None


def select_candidate(
    candidates: Iterable[CandidateEvaluation],
    *,
    budget: int,
    alpha: Rational,
    allow_unmatched_input_trace: bool = False,
) -> dict[str, object]:
    """Select a certified feasible candidate or apply the tail-minimizing fallback.

    All candidates must share the same `input_trace` unless
    `allow_unmatched_input_trace=True` is explicitly passed; unnormalized
    expectations and exceedance masses are only directly comparable under
    matched input traces, initial states, and cost models.
    """
    _natural(budget, "budget")
    alpha = _rational(alpha, "alpha")
    if not 0 <= alpha <= 1:
        raise ValueError("alpha must be in [0, 1]")
    ordered = sorted(candidates, key=lambda c: c.candidate_id)
    if len({c.candidate_id for c in ordered}) != len(ordered):
        raise ValueError("candidate_id values must be unique")
    if not allow_unmatched_input_trace and len({c.input_trace for c in ordered}) > 1:
        raise ValueError(
            "candidates must share the same input_trace (pass allow_unmatched_input_trace=True to override)"
        )
    # Bind each candidate's tail certificate strictly to its declared certificate_budget.
    evaluated = [
        replace(c, tail_prob=UNKNOWN_INTERVAL)
        if c.certificate_budget is not None and c.certificate_budget != budget
        else c
        for c in ordered
    ]
    labels = {c.candidate_id: _tail_status(c, alpha) for c in evaluated}

    certified = [c for c in evaluated if c.status == "certified"]
    feasible = [c for c in certified if labels[c.candidate_id] == "feasible"]
    supported_selection = None
    if not certified:
        reason = "no_certified_candidates"
    elif any(labels[c.candidate_id] == "ambiguous" for c in certified):
        reason = "ambiguous_tail_feasibility"
    elif feasible:
        supported_selection, reason = _compare_expected_cost(feasible)
    elif any(c.tail_interval[1] is None for c in certified):
        reason = "missing_tail_upper_bound"
    else:
        best_tail = min(c.tail_interval[1] for c in certified)
        tied = [c for c in certified if c.tail_interval[1] == best_tail]
        supported_selection, reason = _compare_expected_cost(tied)

    reasons = [reason] if reason else []
    if len(certified) != len(evaluated):
        reasons.append("uncertified_candidates")
    strict_status = "UNRESOLVED" if reasons else "SELECTED"
    return {
        "budget": budget,
        "alpha": alpha,
        "decision_status": strict_status,
        "strict_status": strict_status,
        "selected_candidate": supported_selection if not reasons else None,
        "supported_only_selection": supported_selection,
        "feasibility_established": bool(feasible),
        "unresolved_reasons": reasons,
        "candidates": [
            {
                **asdict(c),
                "tail_status": labels[c.candidate_id],
                "feasibility_established": labels[c.candidate_id] == "feasible",
            }
            for c in evaluated
        ],
    }
