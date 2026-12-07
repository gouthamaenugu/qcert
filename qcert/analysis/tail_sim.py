"""Exact rational cost-distribution oracle & Chernoff-MGF tail optimizer.

Provides an independent, hand-inspectable reference implementation using exact
`fractions.Fraction` arithmetic for calibration benchmarks, plus continuous
Chernoff-Cramer MGF optimization:
    Pr(C > B) <= inf_{t > 0} exp(-t * B) * E[exp(t * C)]
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

Rational = int | Fraction
Interval = tuple[Fraction, Fraction | None]
MomentNormalization = Literal["fixed_input_unnormalized", "uniform_multiplier_M"]


def _rational(value: Rational, name: str) -> Fraction:
    if not isinstance(value, Fraction) and type(value) is not int:
        raise ValueError(f"{name} must be an exact rational")
    return Fraction(value)


def _natural(value: int, name: str) -> None:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")


def _atoms(dist: Mapping[int, Rational]) -> dict[int, Fraction]:
    atoms = {}
    for cost, mass in dist.items():
        _natural(cost, "cost")
        atoms[cost] = _rational(mass, "mass")
        if atoms[cost] < 0:
            raise ValueError("atom mass must be nonnegative")
    return atoms


@dataclass(frozen=True)
class ChernoffWitness:
    upper_bound: Fraction
    chosen_z: Fraction
    moment_normalization: MomentNormalization
    grid_policy: str
    optimal_over_checked_grid: bool


def certified_discrete_chernoff(
    dist: Mapping[int, Rational],
    budget: int,
    *,
    moment_normalization: MomentNormalization = "fixed_input_unnormalized",
) -> ChernoffWitness:
    """Bound strict budget exceedance on the 513-point rational grid.

    Fixed-input atoms carry their original mass. For a uniform multiplier,
    each coefficient bounds the corresponding atom mass per unit input trace.
    """
    _natural(budget, "budget")
    atoms = _atoms(dist)
    if moment_normalization == "fixed_input_unnormalized":
        if sum(atoms.values()) > 1:
            raise ValueError("fixed-input atom mass cannot exceed one")
    elif moment_normalization != "uniform_multiplier_M":
        raise ValueError("unknown moment normalization")

    def evaluate(z: Fraction) -> tuple[Fraction, Fraction]:
        moment = sum((mass * z**cost for cost, mass in atoms.items()), Fraction(0))
        return min(Fraction(1), moment / z ** (budget + 1)), z

    bound, z = min(evaluate(1 + Fraction(k, 64)) for k in range(513))
    return ChernoffWitness(bound, z, moment_normalization, "finite_513", True)


def certified_geometric_chernoff(
    success_prob: Rational,
    cost_per_attempt: int,
    budget: int,
    *,
    z: Rational | None = None,
) -> ChernoffWitness:
    """Bound the cost of geometric attempts, starting at one attempt."""
    p = _rational(success_prob, "success_prob")
    _natural(budget, "budget")
    _natural(cost_per_attempt, "cost_per_attempt")
    if not 0 < p < 1 or cost_per_attempt == 0:
        raise ValueError("require 0 < success_prob < 1 and cost_per_attempt >= 1")
    q = 1 - p

    def evaluate(z: Fraction, z_to_c: Fraction) -> tuple[Fraction, Fraction]:
        moment = p * z_to_c / (1 - q * z_to_c)
        return min(Fraction(1), moment / z ** (budget + 1)), z

    if z is not None:
        z = _rational(z, "z")
        if z < 1 or q * z**cost_per_attempt >= 1:
            raise ValueError("witness requires z >= 1 and q * z**cost_per_attempt < 1")
        bound, z = evaluate(z, z**cost_per_attempt)
        return ChernoffWitness(bound, z, "fixed_input_unnormalized", "provided", False)

    scale = (1 / q - 1) / cost_per_attempt
    grid = (1 + Fraction(j, 512) * scale for j in range(512))
    powers = ((point, point**cost_per_attempt) for point in grid)
    bound, z = min(evaluate(point, power) for point, power in powers if q * power < 1)
    return ChernoffWitness(bound, z, "fixed_input_unnormalized", "geometric_512", True)


def bocharov_fallback_distribution(
    K: int,
    p_success: Rational = Fraction(3, 4),
    attempt_cost: int = 6,
    fallback_cost: int = 12,
) -> dict[int, Fraction]:
    """Return the exact cost atoms for at most K attempts and a fallback."""
    _natural(K, "K")
    _natural(attempt_cost, "attempt_cost")
    _natural(fallback_cost, "fallback_cost")
    p = _rational(p_success, "p_success")
    if not 0 <= p <= 1:
        raise ValueError("p_success must be in [0, 1]")
    atoms: defaultdict[int, Fraction] = defaultdict(Fraction)
    remaining = Fraction(1)
    for attempt in range(1, K + 1):
        atoms[attempt_cost * attempt] += remaining * p
        remaining *= 1 - p
    atoms[attempt_cost * K + fallback_cost] += remaining
    return {cost: mass for cost, mass in atoms.items() if mass}


def conditional_stage_convolution(
    stage_dists: Iterable[Mapping[int, Rational]],
    *,
    proved_conditional_law: bool = False,
) -> dict[int, Fraction]:
    """Compose stage laws proved to hold conditional on reaching each stage and prior costs."""
    if proved_conditional_law is not True:
        raise ValueError("stage convolution requires a proved conditional law")
    result = {0: Fraction(1)}
    for dist in stage_dists:
        atoms = _atoms(dist)
        if sum(atoms.values()) > 1:
            raise ValueError("stage atom mass cannot exceed one")
        convolved: defaultdict[int, Fraction] = defaultdict(Fraction)
        for prior_cost, prior_mass in result.items():
            for cost, mass in atoms.items():
                convolved[prior_cost + cost] += prior_mass * mass
        result = dict(convolved)
    return result


@dataclass(frozen=True)
class DistributionBounds:
    expected_cost: Interval
    tail_prob: Interval
    missing_mass: Fraction


def truncated_distribution_bounds(
    dist: Mapping[int, Rational],
    budget: int,
    total_input_mass: Rational,
    *,
    omitted_moment_upper: Rational | None = None,
) -> DistributionBounds:
    """Bound the missing mass and its unnormalized first-moment contribution."""
    _natural(budget, "budget")
    atoms = _atoms(dist)
    total = _rational(total_input_mass, "total_input_mass")
    missing = total - sum(atoms.values())
    if not 0 <= missing <= total <= 1:
        raise ValueError("require atom mass <= total_input_mass <= 1")
    if omitted_moment_upper is not None:
        omitted_moment_upper = _rational(omitted_moment_upper, "omitted_moment_upper")
        if omitted_moment_upper < 0:
            raise ValueError("omitted_moment_upper must be nonnegative")
    mean = sum((mass * cost for cost, mass in atoms.items()), Fraction(0))
    tail = sum((mass for cost, mass in atoms.items() if cost > budget), Fraction(0))
    mean_hi = mean if not missing else (
        None if omitted_moment_upper is None else mean + omitted_moment_upper
    )
    return DistributionBounds((mean, mean_hi), (tail, tail + missing), missing)


def _format_exact_fraction(value: Fraction) -> str:
    """Format an exact Fraction losslessly, falling back to hex rationals past Python's decimal digit limit."""
    try:
        return str(value)
    except ValueError:
        if value.denominator == 1:
            return hex(value.numerator)
        return f"{hex(value.numerator)}/{hex(value.denominator)}"


@dataclass(frozen=True)
class TailReport:
    """Exact and certified grid-searched Chernoff-MGF resource risk profile for a discrete cost distribution."""

    name: str
    budget: int
    distribution: dict[int, Fraction]
    total_mass: Fraction
    expected_cost: Fraction
    max_cost: int
    exact_exceed_prob: Fraction
    markov_bound: float
    chernoff_mgf_bound: float
    chernoff_grid_t: float
    chernoff_mgf_bound_exact: Fraction
    chernoff_witness_z: Fraction
    chernoff_bound_policy: str = "finite_513"
    chernoff_bound_optimality: str = "optimal_over_checked_grid"

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "budget": self.budget,
            "distribution": {str(k): _format_exact_fraction(v) for k, v in sorted(self.distribution.items())},
            "total_mass": _format_exact_fraction(self.total_mass),
            "expected_cost": _format_exact_fraction(self.expected_cost),
            "expected_cost_float": float(self.expected_cost),
            "max_cost": self.max_cost,
            "exact_exceed_prob": _format_exact_fraction(self.exact_exceed_prob),
            "exact_exceed_prob_float": _round_up_float(self.exact_exceed_prob),
            "markov_bound": self.markov_bound,
            "chernoff_mgf_bound": self.chernoff_mgf_bound,
            "chernoff_mgf_bound_exact": _format_exact_fraction(self.chernoff_mgf_bound_exact),
            "chernoff_witness_z": _format_exact_fraction(self.chernoff_witness_z),
            "chernoff_bound_policy": self.chernoff_bound_policy,
            "chernoff_bound_optimality": self.chernoff_bound_optimality,
            "chernoff_grid_t": self.chernoff_grid_t,
        }


def _round_up_float(value: Fraction) -> float:
    """Conservatively round a nonnegative Fraction upward to IEEE-754 float.

    Never underflows a strictly positive rational probability or bound to 0.0.
    """
    if value <= 0:
        return 0.0
    approx = float(value)
    if approx == 0.0:
        return math.nextafter(0.0, math.inf)
    if math.isfinite(approx) and Fraction(approx) < value:
        return math.nextafter(approx, math.inf)
    return approx


def analyze_cost_distribution(
    name: str, dist: dict[int, Fraction], budget: int
) -> TailReport:
    """Compute exact P(C > B), E[C], Markov bound, and certified grid-searched Chernoff-MGF bound."""
    _natural(budget, "budget")
    if not dist:
        raise ValueError("Cost distribution cannot be empty")
    atoms = _atoms(dist)
    total_mass = sum(atoms.values(), Fraction(0))
    expected = sum((Fraction(k) * p for k, p in atoms.items()), Fraction(0))
    max_cost = max(atoms.keys())
    exact_exceed = sum((p for k, p in atoms.items() if k > budget), Fraction(0))

    # Markov bound for strict > B: Pr(C >= B + 1) <= E[C] / (B + 1)
    markov = min(1.0, _round_up_float(expected / Fraction(budget + 1)))

    # Certified rational Chernoff-MGF witness (outward-rounded; never overflows or underflows to 0.0)
    cert = certified_discrete_chernoff(atoms, budget)
    cert_upper_f = min(1.0, max(_round_up_float(exact_exceed), _round_up_float(cert.upper_bound)))
    grid_t = math.log(float(cert.chosen_z)) if cert.chosen_z > 1 else 0.0

    return TailReport(
        name=name,
        budget=budget,
        distribution=atoms,
        total_mass=total_mass,
        expected_cost=expected,
        max_cost=max_cost,
        exact_exceed_prob=exact_exceed,
        markov_bound=markov,
        chernoff_mgf_bound=cert_upper_f,
        chernoff_grid_t=grid_t,
        chernoff_mgf_bound_exact=cert.upper_bound,
        chernoff_witness_z=cert.chosen_z,
        chernoff_bound_policy=cert.grid_policy,
        chernoff_bound_optimality="optimal_over_checked_grid" if cert.optimal_over_checked_grid else "provided",
    )


def geometric_rus_tail_report(
    name: str,
    success_prob: Fraction,
    cost_per_attempt: int,
    budget: int,
    max_attempts_exact: int = 30,
) -> dict[str, object]:
    """Exact & MGF closed-form tail analysis for an unbounded Repeat-Until-Success `qWhile` loop.

    Each attempt costs `cost_per_attempt` and succeeds independently with probability `p`.
    Total attempts N ~ Geometric(p) on {1, 2, ...}, total cost C = N * cost_per_attempt.
    - Exact:   Pr(C > B) = (1 - p)^floor(B / c) for 0 < p < 1, and 1[c > B] for p = 1.
    - Closed-form MGF for 0 < p < 1 and z = exp(t) >= 1 with (1 - p) * z^c < 1:
               E[z^C] = p * z^c / (1 - (1 - p) * z^c)
    """
    _natural(budget, "budget")
    p = _rational(success_prob, "success_prob")
    if not (0 < p <= 1):
        raise ValueError("success_prob must be in (0, 1]")
    if type(cost_per_attempt) is not int or cost_per_attempt <= 0:
        raise ValueError("cost_per_attempt must be a positive integer")
    fail_prob = Fraction(1) - p
    k_allowed = budget // cost_per_attempt
    expected_cost = Fraction(cost_per_attempt) / p

    if p == 1:
        exact_exceed = Fraction(1) if cost_per_attempt > budget else Fraction(0)
        exact_upper = exact_exceed
        rounded_upper = float(exact_exceed)
        witness_z_out: str | None = None
        bound_policy = "deterministic_exact"
        bound_optimality = "exact"
        grid_t: float | None = None
        truncated_dist: dict[int, Fraction] = {cost_per_attempt: Fraction(1)}
    else:
        exact_exceed = fail_prob ** k_allowed
        cert = certified_geometric_chernoff(p, cost_per_attempt, budget)
        exact_upper = cert.upper_bound
        rounded_upper = min(1.0, max(_round_up_float(exact_exceed), _round_up_float(exact_upper)))
        witness_z_out = _format_exact_fraction(cert.chosen_z)
        bound_policy = cert.grid_policy
        bound_optimality = "optimal_over_checked_grid" if cert.optimal_over_checked_grid else "provided"
        grid_t = math.log(float(cert.chosen_z)) if cert.chosen_z > 1 else 0.0
        truncated_dist = {
            attempt * cost_per_attempt: (fail_prob ** (attempt - 1)) * p
            for attempt in range(1, max_attempts_exact + 1)
        }

    return {
        "name": name,
        "success_prob": _format_exact_fraction(p),
        "cost_per_attempt": cost_per_attempt,
        "budget": budget,
        "attempts_within_budget": k_allowed,
        "expected_cost": _format_exact_fraction(expected_cost),
        "expected_cost_float": float(expected_cost),
        "exact_exceed_prob": _format_exact_fraction(exact_exceed),
        "exact_exceed_prob_float": _round_up_float(exact_exceed),
        "chernoff_mgf_bound": rounded_upper,
        "chernoff_mgf_bound_exact": _format_exact_fraction(exact_upper),
        "chernoff_witness_z": witness_z_out,
        "chernoff_bound_policy": bound_policy,
        "chernoff_bound_optimality": bound_optimality,
        "chernoff_grid_t": grid_t,
        "truncated_mass_covered": _format_exact_fraction(sum(truncated_dist.values(), Fraction(0))),
    }


def benchmark_equal_mean_circuits(budget: int = 10) -> tuple[TailReport, TailReport]:
    """Canonical decision-reversal benchmark: identical mean (8) & max (12), different P(C > 10)."""
    dist_a = {4: Fraction(1, 2), 12: Fraction(1, 2)}
    dist_b = {4: Fraction(1, 4), 8: Fraction(1, 2), 12: Fraction(1, 4)}
    return (
        analyze_cost_distribution("Circuit_A_bimodal", dist_a, budget=budget),
        analyze_cost_distribution("Circuit_B_concentrated", dist_b, budget=budget),
    )


def benchmark_correlated_bit(budget: int = 1) -> TailReport:
    """Reusing one measured fair bit twice yields {0: 1/2, 2: 1/2}, never {0:1/4, 1:1/2, 2:1/4}."""
    dist = {0: Fraction(1, 2), 2: Fraction(1, 2)}
    return analyze_cost_distribution("Correlated_Bit_Reuse", dist, budget=budget)
