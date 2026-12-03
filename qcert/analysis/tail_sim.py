"""Exact rational cost-distribution oracle & Chernoff-MGF tail optimizer.

Provides an independent, hand-inspectable reference implementation using exact
`fractions.Fraction` arithmetic for calibration benchmarks, plus continuous
Chernoff-Cramer MGF optimization:
    Pr(C > B) <= inf_{t > 0} exp(-t * B) * E[exp(t * C)]
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction


@dataclass(frozen=True)
class TailReport:
    """Exact and Chernoff-MGF resource risk profile for a discrete cost distribution."""

    name: str
    budget: int
    distribution: dict[int, Fraction]
    total_mass: Fraction
    expected_cost: Fraction
    max_cost: int
    exact_exceed_prob: Fraction
    markov_bound: float
    chernoff_mgf_bound: float
    chernoff_optimal_t: float

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "budget": self.budget,
            "distribution": {str(k): str(v) for k, v in sorted(self.distribution.items())},
            "total_mass": str(self.total_mass),
            "expected_cost": str(self.expected_cost),
            "expected_cost_float": float(self.expected_cost),
            "max_cost": self.max_cost,
            "exact_exceed_prob": str(self.exact_exceed_prob),
            "exact_exceed_prob_float": float(self.exact_exceed_prob),
            "markov_bound": self.markov_bound,
            "chernoff_mgf_bound": self.chernoff_mgf_bound,
            "chernoff_optimal_t": self.chernoff_optimal_t,
        }


def analyze_cost_distribution(
    name: str, dist: dict[int, Fraction], budget: int
) -> TailReport:
    """Compute exact P(C > B), E[C], Markov bound, and optimal Chernoff-MGF bound."""
    if not dist:
        raise ValueError("Cost distribution cannot be empty")
    total_mass = sum(dist.values(), Fraction(0))
    expected = sum((Fraction(k) * p for k, p in dist.items()), Fraction(0))
    max_cost = max(dist.keys())
    exact_exceed = sum((p for k, p in dist.items() if k > budget), Fraction(0))

    # Markov bound for strict > B: Pr(C >= B + 1) <= E[C] / (B + 1)
    markov = min(1.0, float(expected) / (budget + 1))

    # Chernoff bound via MGF: Pr(C > B) = Pr(C >= B + 1) <= inf_{t >= 0} exp(-t * (B + 1)) * E[exp(t * C)]
    best_bound = 1.0
    best_t = 0.0
    # Grid + golden-section refinement over t in [0, 5]
    for i in range(1, 501):
        t = i * 0.01
        mgf = sum(float(p) * math.exp(t * k) for k, p in dist.items())
        bound = math.exp(-t * (budget + 1)) * mgf
        if bound < best_bound:
            best_bound = bound
            best_t = t

    # Local refinement around best_t
    lo = max(0.0, best_t - 0.02)
    hi = best_t + 0.02
    phi = (1 + math.sqrt(5)) / 2
    for _ in range(40):
        c1 = hi - (hi - lo) / phi
        c2 = lo + (hi - lo) / phi
        f1 = math.exp(-c1 * (budget + 1)) * sum(float(p) * math.exp(c1 * k) for k, p in dist.items())
        f2 = math.exp(-c2 * (budget + 1)) * sum(float(p) * math.exp(c2 * k) for k, p in dist.items())
        if f1 < f2:
            hi = c2
        else:
            lo = c1
    t_opt = (lo + hi) / 2
    f_opt = math.exp(-t_opt * (budget + 1)) * sum(
        float(p) * math.exp(t_opt * k) for k, p in dist.items()
    )
    if f_opt < best_bound:
        best_bound = f_opt
        best_t = t_opt

    return TailReport(
        name=name,
        budget=budget,
        distribution=dist,
        total_mass=total_mass,
        expected_cost=expected,
        max_cost=max_cost,
        exact_exceed_prob=exact_exceed,
        markov_bound=markov,
        chernoff_mgf_bound=min(1.0, best_bound),
        chernoff_optimal_t=best_t,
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
    - Exact:   Pr(C > B) = (1 - p)^floor(B / c)
    - Closed-form MGF for t with (1 - p) * exp(t * c) < 1:
               E[exp(t * C)] = p * exp(t * c) / (1 - (1 - p) * exp(t * c))
    """
    if not (0 < success_prob <= 1):
        raise ValueError("success_prob must be in (0, 1]")
    if cost_per_attempt <= 0:
        raise ValueError("cost_per_attempt must be > 0")
    fail_prob = Fraction(1) - success_prob
    k_allowed = budget // cost_per_attempt
    exact_exceed = fail_prob ** k_allowed
    expected_cost = Fraction(cost_per_attempt) / success_prob

    # Optimal closed-form Chernoff bound for geometric MGF
    p_f = float(success_prob)
    q_f = float(fail_prob)
    c = cost_per_attempt
    # t_max where q * exp(t * c) < 1  => t < -ln(q) / c
    t_sup = -math.log(q_f) / c if q_f > 0 else 10.0
    best_chernoff = 1.0
    best_t = 0.0
    for i in range(1, 1000):
        t = (i / 1000.0) * t_sup * 0.999
        exp_tc = math.exp(t * c)
        mgf = (p_f * exp_tc) / (1.0 - q_f * exp_tc)
        bound = math.exp(-t * (budget + 1)) * mgf
        if bound < best_chernoff:
            best_chernoff = bound
            best_t = t

    truncated_dist: dict[int, Fraction] = {}
    for attempt in range(1, max_attempts_exact + 1):
        truncated_dist[attempt * cost_per_attempt] = (fail_prob ** (attempt - 1)) * success_prob

    return {
        "name": name,
        "success_prob": str(success_prob),
        "cost_per_attempt": cost_per_attempt,
        "budget": budget,
        "attempts_within_budget": k_allowed,
        "expected_cost": str(expected_cost),
        "expected_cost_float": float(expected_cost),
        "exact_exceed_prob": str(exact_exceed),
        "exact_exceed_prob_float": float(exact_exceed),
        "chernoff_mgf_bound": min(1.0, best_chernoff),
        "chernoff_optimal_t": best_t,
        "truncated_mass_covered": str(sum(truncated_dist.values(), Fraction(0))),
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
