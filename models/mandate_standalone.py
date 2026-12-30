"""
mandate — single-file build. GENERATED; do not edit by hand.

Source of truth is the mandate/ package. Edit there and re-run
build_standalone.py, or your changes are lost on the next build.

Open this file in Spyder and press F5. It needs numpy and pandas and
nothing else — the portfolio is embedded below.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import numpy as np
import pandas as pd
import re
import sys
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Mapping, Sequence


# Embedded portfolio, used when no JSON file sits beside this script.
_EMBEDDED_PORTFOLIO_JSON = r"""
{
  "_comment": [
    "TEMPLATE. Copy to portfolio.json and put your own figures in.",
    "portfolio.json is gitignored -- your holdings never get committed.",
    "",
    "shares: optional. Needed only if you want `python -m mandate.fetch",
    "--values` to recompute market_value from live prices.",
    "",
    "Easier: export your positions from your broker and run",
    "    python -m mandate.broker --fidelity Portfolio_Positions.csv",
    "which writes portfolio.json for you, no typing and no network."
  ],
  "as_of": "YYYY-MM-DD",
  "annual_contribution": 0.0,
  "cash": 0.0,
  "cash_purpose": "",
  "cash_decision_date": "",
  "positions": [
    {
      "ticker": "GOOGL",
      "cost_basis": 0.0,
      "market_value": null,
      "shares": null,
      "theme": "ai_platform",
      "sleeve": "core"
    },
    {
      "ticker": "SNPS",
      "cost_basis": 0.0,
      "market_value": null,
      "shares": null,
      "theme": "eda",
      "sleeve": "core"
    }
  ]
}
"""
_EMBEDDED_PORTFOLIO = json.loads(_EMBEDDED_PORTFOLIO_JSON)


# ----------------------------------------------------------------------------
# Module aliases
# ----------------------------------------------------------------------------
# In the package, review.py does `from . import risk, scenarios` and then
# calls risk.concentration(...). Here everything shares one namespace, so
# those relative imports were stripped -- which left the FUNCTIONS defined
# but the MODULE names undefined, and every qualified call raised
# NameError at runtime rather than at import.
#
# This shim resolves attribute lookups straight into this file's globals.
# __getattr__ runs at call time, so names defined further down are found
# even though the alias is created up here.


class _ModuleAlias:
    """Makes `risk.concentration` resolve to the flat global of that name."""

    def __getattr__(self, name: str):
        try:
            return globals()[name]
        except KeyError:
            raise AttributeError(
                f'{name!r} is not defined in this single-file build'
            ) from None


factors = policy = risk = rubric = scenarios = valuation = _ModuleAlias()


# ============================================================================
# MODULE: valuation.py
# ============================================================================
# Intrinsic value — DCF, reverse DCF, sensitivity, and multiple convergence.
# ==========================================================================
#
# THE PROBLEM WITH DCF, STATED PLAINLY
# ------------------------------------
# For a growth company, 70-85% of the present value a DCF produces sits in the
# TERMINAL VALUE — a number derived from assumptions about year 11 onward that
# nobody can verify. The explicit forecast period, where all the apparent work
# happens, usually drives less than a third of the answer.
#
# This means a forward DCF is mostly a restatement of your terminal assumptions
# with extra arithmetic in front of it. Change terminal growth by 100bp and the
# "intrinsic value" moves 20-30%. That is not a valuation; it is an opinion
# wearing a spreadsheet.
#
# So this module does three things differently from a stock DCF:
#
#   1. It REPORTS the terminal value share and warns loudly above 75%. If most
#      of your answer comes from year 11+, you should know that before you act
#      on it.
#
#   2. It leads with REVERSE DCF. Instead of "my model says $X so the stock is
#      cheap", it asks "what growth does today's price require, and is that
#      plausible?" That question is falsifiable. The forward one mostly is not.
#
#   3. It cross-checks against MULTIPLE CONVERGENCE, which needs no terminal
#      assumption at all:
#
#          annualized return ~= EPS growth + annualized multiple change
#
#      This is the framework that showed SNPS at ~22%/yr against CDNS at
#      ~15%/yr. CORRECTED 4 Dec 2026: this comment used to claim ~7%/yr for
#      CDNS "on identical EPS growth," and both halves were wrong. The growth
#      rates are NOT identical -- Synopsys guides ~22% FY2027 EPS growth and
#      Cadence ~18% -- and once CDNS was actually added to ESTIMATES rather
#      than asserted in a comment, it came out at 14.9%, not 7%. The lesson is
#      the one this module exists to enforce: a number written in prose is not
#      an estimate. ~4 points of the 6.8-point gap is the starting multiple
#      (31.3x vs 21.6x forward) and ~4 points is the growth; both inputs
#      happen to favour Synopsys, which is why the gap survives every terminal
#      multiple from 7x to 35x instead of closing.
#
# WHEN A DCF IS THEATRE
# ---------------------
# `dcf()` refuses to run on negative free cash flow. A DCF on a pre-profit
# company values the terminal assumption and nothing else, and dressing that up
# as intrinsic value is how people talk themselves into Cerebras at 32x sales.
# Use reverse DCF or multiple convergence there instead, and be honest that you
# are underwriting a story.
#
# ASSUMPTIONS CARRY SOURCES
# -------------------------
# Same discipline as factors.py: every assumption field has a `basis`. An
# unsourced WACC is a number someone liked the look of.






# ---------------------------------------------------------------------------
# Cost of capital
# ---------------------------------------------------------------------------


@dataclass
class WACCInputs:
    """Weighted average cost of capital, CAPM-based."""

    risk_free: float
    equity_risk_premium: float
    beta: float
    cost_of_debt: float = 0.05
    tax_rate: float = 0.21
    debt_weight: float = 0.0
    basis: str = ""

    def cost_of_equity(self) -> float:
        return self.risk_free + self.beta * self.equity_risk_premium

    def value(self) -> float:
        equity_weight = 1.0 - self.debt_weight
        return (
            equity_weight * self.cost_of_equity()
            + self.debt_weight * self.cost_of_debt * (1 - self.tax_rate)
        )

    def validate(self) -> list[str]:
        problems: list[str] = []
        if not self.basis.strip():
            problems.append("WACC has no basis recorded.")
        if not 0.0 <= self.debt_weight < 1.0:
            problems.append(f"debt_weight {self.debt_weight} outside [0, 1).")
        if self.beta <= 0:
            problems.append(f"beta {self.beta} must be positive.")
        if self.value() > 0.20:
            problems.append(
                f"WACC {self.value():.1%} above 20%. Possible, but at this level "
                "the discount rate dominates every other assumption — check it."
            )
        return problems


# ---------------------------------------------------------------------------
# DCF
# ---------------------------------------------------------------------------


@dataclass
class DCFAssumptions:
    """Everything a DCF needs, with the reasoning that set each number."""

    ticker: str
    base_fcf: float               # trailing twelve-month free cash flow
    shares_diluted: float
    net_debt: float               # positive = net debt, negative = net cash
    initial_growth: float         # year-1 FCF growth
    terminal_growth: float        # perpetuity growth, year N+1 onward
    years: int = 10
    wacc: WACCInputs | None = None
    basis: dict[str, str] = field(default_factory=dict)

    # Set ONLY by reverse_dcf's bisection. The solver sweeps growth across
    # [-50%, +150%] and lands on exactly 0.00 whenever the implied rate is
    # below 50%, which is the common case. Without this flag the placeholder
    # guard below rejects the solver's own trial point and the reverse DCF
    # reports "not solvable" for almost every real company. Never set it by
    # hand: it exists to tell a machine's probe apart from a human's omission.
    solver_probe: bool = False

    def validate(self) -> list[str]:
        problems: list[str] = []
        if self.wacc is None:
            problems.append("no WACC supplied.")
        else:
            problems.extend(self.wacc.validate())
            if self.terminal_growth >= self.wacc.value():
                problems.append(
                    f"terminal growth {self.terminal_growth:.1%} >= WACC "
                    f"{self.wacc.value():.1%}. The perpetuity formula diverges: "
                    "a company growing forever faster than its discount rate "
                    "has infinite value, which is why this is always an input "
                    "error and never a finding."
                )
        if self.initial_growth == 0.0 and not self.solver_probe:
            problems.append(
                "initial_growth is exactly 0.00, which is the scaffold's "
                "placeholder. The model will still run and produce a number, "
                "and that number will be meaningless -- it is the only "
                "judgment in the whole DCF. Set it before reading the output."
            )
        if self.terminal_growth > 0.04:
            problems.append(
                f"terminal growth {self.terminal_growth:.1%} exceeds ~4%. In "
                "perpetuity this means outgrowing global GDP forever and "
                "eventually becoming the entire economy. Nominal GDP growth "
                "(2.5-3.5%) is the honest ceiling."
            )
        for key in ("base_fcf", "initial_growth", "terminal_growth"):
            if key not in self.basis or not self.basis[key].strip():
                problems.append(f"{key}: no basis recorded.")
        if self.shares_diluted <= 0:
            problems.append("shares_diluted must be positive.")
        return problems


@dataclass
class DCFResult:
    ticker: str
    per_share: float
    enterprise_value: float
    equity_value: float
    pv_explicit: float
    pv_terminal: float
    projected_fcf: list[float]
    discount_rate: float

    @property
    def terminal_share(self) -> float:
        total = self.pv_explicit + self.pv_terminal
        return self.pv_terminal / total if total else 0.0

    def upside(self, price: float) -> float:
        return self.per_share / price - 1.0 if price > 0 else float("nan")

    def honesty_note(self) -> str:
        share = self.terminal_share
        if share > 0.85:
            return (
                f"TERMINAL VALUE IS {share:.0%} OF THE ANSWER. This is not a "
                "valuation of the business, it is a valuation of your "
                "perpetuity assumption. The explicit forecast is decoration. "
                "Do not act on the point estimate — read the sensitivity grid."
            )
        if share > 0.75:
            return (
                f"Terminal value is {share:.0%} of present value. Most of this "
                "number comes from years you cannot forecast. Treat the point "
                "estimate as the midpoint of a wide range, never as a target."
            )
        if share > 0.60:
            return (
                f"Terminal value is {share:.0%} of present value — normal for a "
                "growth business, and still the dominant assumption."
            )
        return (
            f"Terminal value is {share:.0%} of present value. Unusually low; "
            "the explicit forecast is doing real work here."
        )


def _growth_path(initial: float, terminal: float, years: int) -> np.ndarray:
    """Linear fade from initial growth to terminal growth.

    Real businesses do not grow at one rate then step down to another. A fade
    is the standard convention and it matters: a flat-then-cliff model
    overstates value by front-loading growth that a maturing company is
    already losing.
    """
    return np.linspace(initial, terminal, years)


def dcf(assumptions: DCFAssumptions) -> DCFResult:
    """Unlevered DCF with a linear growth fade and perpetuity terminal value."""
    problems = assumptions.validate()
    blocking = [p for p in problems if "no basis" not in p]
    if blocking:
        raise ValueError("DCF assumptions invalid:\n  " + "\n  ".join(blocking))
    if assumptions.base_fcf <= 0:
        raise ValueError(
            f"{assumptions.ticker}: base FCF is {assumptions.base_fcf:,.0f}. A "
            "DCF on negative free cash flow values the terminal assumption and "
            "nothing else. Use reverse_dcf() or multiple_convergence() and be "
            "explicit that you are underwriting a story, not a cash flow."
        )

    assert assumptions.wacc is not None
    r = assumptions.wacc.value()
    g_path = _growth_path(
        assumptions.initial_growth, assumptions.terminal_growth, assumptions.years
    )

    fcf: list[float] = []
    current = assumptions.base_fcf
    for g in g_path:
        current = current * (1 + g)
        fcf.append(current)

    discounts = np.array([(1 + r) ** t for t in range(1, assumptions.years + 1)])
    pv_explicit = float(np.sum(np.array(fcf) / discounts))

    terminal_fcf = fcf[-1] * (1 + assumptions.terminal_growth)
    terminal_value = terminal_fcf / (r - assumptions.terminal_growth)
    pv_terminal = terminal_value / discounts[-1]

    enterprise_value = pv_explicit + pv_terminal
    equity_value = enterprise_value - assumptions.net_debt

    return DCFResult(
        ticker=assumptions.ticker,
        per_share=equity_value / assumptions.shares_diluted,
        enterprise_value=enterprise_value,
        equity_value=equity_value,
        pv_explicit=pv_explicit,
        pv_terminal=pv_terminal,
        projected_fcf=fcf,
        discount_rate=r,
    )


# ---------------------------------------------------------------------------
# Reverse DCF — the one worth leading with
# ---------------------------------------------------------------------------


def reverse_dcf(
    assumptions: DCFAssumptions,
    price: float,
    lo: float = -0.50,
    hi: float = 1.50,
    tolerance: float = 1e-5,
) -> float:
    """Solve for the year-1 FCF growth the current price requires.

    This inverts the usual question. Rather than producing a target price from
    assumptions you chose, it extracts the assumption the market is already
    making, which you can then judge against what the company has actually
    done. "Is 24% plausible for a business that grew 19% last year?" is a
    question with an answer. "Is my $340 target right?" is not.

    Bisection, because the value function is monotonic in growth and bisection
    cannot diverge the way Newton's method can near the perpetuity asymptote.
    """
    assert assumptions.wacc is not None
    target_equity = price * assumptions.shares_diluted + assumptions.net_debt

    def value_at(g: float) -> float:
        trial = DCFAssumptions(
            ticker=assumptions.ticker,
            base_fcf=assumptions.base_fcf,
            shares_diluted=assumptions.shares_diluted,
            net_debt=assumptions.net_debt,
            initial_growth=g,
            terminal_growth=assumptions.terminal_growth,
            years=assumptions.years,
            wacc=assumptions.wacc,
            basis=assumptions.basis,
            solver_probe=True,
        )
        result = dcf(trial)
        return result.equity_value + assumptions.net_debt - target_equity

    f_lo, f_hi = value_at(lo), value_at(hi)
    if f_lo * f_hi > 0:
        raise ValueError(
            f"price {price:,.2f} is not reachable with growth in "
            f"[{lo:.0%}, {hi:.0%}]. Either the price embeds assumptions outside "
            "any plausible range, or base FCF is wrong."
        )

    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = value_at(mid)
        if abs(f_mid) < tolerance * target_equity:
            return mid
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


# ---------------------------------------------------------------------------
# Sensitivity
# ---------------------------------------------------------------------------


def sensitivity(
    assumptions: DCFAssumptions,
    wacc_range: tuple[float, ...] = (-0.01, -0.005, 0.0, 0.005, 0.01),
    growth_range: tuple[float, ...] = (-0.01, -0.005, 0.0, 0.005, 0.01),
) -> tuple[list[float], list[float], np.ndarray]:
    """WACC x terminal-growth grid of per-share values.

    The grid is the real output of any DCF. A single number implies a precision
    the method does not have; the grid shows how fast the answer moves when two
    unverifiable inputs move by amounts well inside estimation error.
    """
    assert assumptions.wacc is not None
    base_wacc = assumptions.wacc.value()
    base_growth = assumptions.terminal_growth

    waccs = [base_wacc + d for d in wacc_range]
    growths = [base_growth + d for d in growth_range]
    grid = np.full((len(waccs), len(growths)), np.nan)

    for i, w in enumerate(waccs):
        for j, g in enumerate(growths):
            if g >= w:
                continue  # perpetuity diverges
            trial_wacc = WACCInputs(
                risk_free=assumptions.wacc.risk_free,
                equity_risk_premium=assumptions.wacc.equity_risk_premium,
                beta=assumptions.wacc.beta,
                cost_of_debt=assumptions.wacc.cost_of_debt,
                tax_rate=assumptions.wacc.tax_rate,
                debt_weight=assumptions.wacc.debt_weight,
                basis=assumptions.wacc.basis,
            )
            # Override the computed WACC by solving beta back out is fragile;
            # simplest honest approach is a thin shim that returns w directly.
            trial_wacc.value = lambda w=w: w  # type: ignore[method-assign]
            trial = DCFAssumptions(
                ticker=assumptions.ticker,
                base_fcf=assumptions.base_fcf,
                shares_diluted=assumptions.shares_diluted,
                net_debt=assumptions.net_debt,
                initial_growth=assumptions.initial_growth,
                terminal_growth=g,
                years=assumptions.years,
                wacc=trial_wacc,
                basis=assumptions.basis,
            )
            grid[i, j] = dcf(trial).per_share

    return waccs, growths, grid


# ---------------------------------------------------------------------------
# Multiple convergence — no terminal assumption required
# ---------------------------------------------------------------------------


@dataclass
class ConvergenceResult:
    ticker: str
    years: int
    eps_growth: float
    current_multiple: float
    target_multiple: float
    multiple_drag: float
    total_return: float

    def __str__(self) -> str:
        return (
            f"{self.ticker}: {self.eps_growth:+.1%} EPS growth "
            f"{self.multiple_drag:+.1%} multiple change = "
            f"{self.total_return:+.1%}/yr over {self.years}y "
            f"({self.current_multiple:.1f}x -> {self.target_multiple:.1f}x)"
        )


def years_to_recover(annual_return: float, drawdown: float) -> float | None:
    """Years of compounding needed to climb back out of a one-time loss.

    WHY THIS EXISTS, AND WHY IT BEATS `ret/risk`
    --------------------------------------------
    The ret/risk ratio printed elsewhere in this package divides an ANNUAL
    rate by a ONE-TIME loss. Those are different units -- %/year over %/event
    -- so the quotient is not a dimensionless quality score and comparing it
    to any textbook threshold is meaningless. It also has no risk-free rate
    in it, so unlike a Sharpe ratio it never asks whether you are being paid
    for the risk at all. Its one legitimate use is ranking names against each
    other inside one scenario set on one day.

    This function converts both quantities into the same unit -- TIME -- and
    the result is directly comparable to the holding period:

        (1 + r) ** years = 1 / (1 + drawdown)

    The ordering is not even the same. CORT scores 0.46 on ret/risk against
    GOOGL's 0.41, yet takes 3.4 years to recover where GOOGL takes 3.3,
    because the ratio rewards a small denominator more than it rewards a
    large numerator. When the two disagree, trust this one.

    Against a ten-year horizon, five years is the number that matters: past
    it, one bad event consumes half the runway and the position has to be
    right about timing as well as direction.

    Returns None when recovery is impossible: a total loss, or no growth.
    """
    if drawdown <= -1.0:
        return None          # wiped out; no rate of return recovers it
    if annual_return <= 0.0:
        return None          # never recovers by compounding
    if drawdown >= 0.0:
        return 0.0           # nothing to recover
    return math.log(1.0 / (1.0 + drawdown)) / math.log(1.0 + annual_return)


def multiple_convergence(
    ticker: str,
    eps_growth: float,
    current_multiple: float,
    target_multiple: float,
    years: int = 10,
) -> ConvergenceResult:
    """Expected annualized return decomposed into growth and re-rating.

    No terminal value, no WACC, no perpetuity. Just: earnings compound at one
    rate, the multiple travels from here to there, and the two combine.

        total = (1 + g) * (target/current)^(1/N) - 1

    The virtue is that both inputs are observable. You can check EPS growth
    against guidance and the multiple against a decade of history. Neither
    requires a view about the year 2041.
    """
    if current_multiple <= 0 or target_multiple <= 0:
        raise ValueError(
            f"{ticker}: multiples must be positive. For a loss-making company, "
            "P/E is undefined and this framework does not apply — use price/"
            "sales convergence with an explicit margin assumption instead."
        )
    drag = (target_multiple / current_multiple) ** (1 / years) - 1
    total = (1 + eps_growth) * (1 + drag) - 1
    return ConvergenceResult(
        ticker=ticker,
        years=years,
        eps_growth=eps_growth,
        current_multiple=current_multiple,
        target_multiple=target_multiple,
        multiple_drag=drag,
        total_return=total,
    )


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def report(assumptions: DCFAssumptions, price: float) -> str:
    """Full valuation writeup: reverse DCF first, then DCF, then sensitivity."""
    lines: list[str] = []
    rule = "=" * 72
    assert assumptions.wacc is not None

    lines.append(rule)
    lines.append(f"INTRINSIC VALUE — {assumptions.ticker}   (price ${price:,.2f})")
    lines.append(rule)

    soft = [p for p in assumptions.validate() if "no basis" in p]
    if soft:
        lines.append("\nUNSOURCED ASSUMPTIONS (the model runs; trust it less):")
        lines.extend(f"  ! {p}" for p in soft)

    lines.append(f"\nWACC {assumptions.wacc.value():.2%}")
    lines.append(
        f"  cost of equity {assumptions.wacc.cost_of_equity():.2%} "
        f"= {assumptions.wacc.risk_free:.2%} rf "
        f"+ {assumptions.wacc.beta:.2f} beta x "
        f"{assumptions.wacc.equity_risk_premium:.2%} ERP"
    )
    if assumptions.wacc.basis:
        lines.append(f"  basis: {assumptions.wacc.basis}")

    # 1. Reverse DCF
    lines.append(f"\n{'-' * 72}\n1. REVERSE DCF — what the price already assumes\n{'-' * 72}")
    try:
        implied = reverse_dcf(assumptions, price)
        lines.append(
            f"  Today's price requires year-1 FCF growth of {implied:+.1%}, "
            f"fading to {assumptions.terminal_growth:.1%} over "
            f"{assumptions.years} years."
        )
        lines.append(
            f"  Your assumption is {assumptions.initial_growth:+.1%}. "
            f"Gap: {assumptions.initial_growth - implied:+.1%}."
        )
        if implied > assumptions.initial_growth:
            lines.append(
                "  The market requires MORE growth than you forecast. For this "
                "to work out, the market has to be wrong in your favour — which "
                "is a bet on sentiment, not on the business."
            )
        else:
            lines.append(
                "  The market requires LESS growth than you forecast. If your "
                "number is right you are paid for the difference. Now go and "
                "argue the other side of your own forecast."
            )
    except ValueError as exc:
        lines.append(f"  not solvable: {exc}")

    # 2. Forward DCF
    lines.append(f"\n{'-' * 72}\n2. DCF\n{'-' * 72}")
    try:
        result = dcf(assumptions)
        lines.append(f"  Enterprise value     ${result.enterprise_value:,.0f}")
        lines.append(f"  Less net debt        ${assumptions.net_debt:,.0f}")
        lines.append(f"  Equity value         ${result.equity_value:,.0f}")
        lines.append(f"  Per share            ${result.per_share:,.2f}")
        lines.append(f"  Upside to price      {result.upside(price):+.1%}")
        lines.append(
            f"\n  PV of explicit years  ${result.pv_explicit:,.0f} "
            f"({1 - result.terminal_share:.0%})"
        )
        lines.append(
            f"  PV of terminal value  ${result.pv_terminal:,.0f} "
            f"({result.terminal_share:.0%})"
        )
        lines.append(f"\n  {result.honesty_note()}")
    except ValueError as exc:
        lines.append(f"  NOT RUN: {exc}")

    # 3. Sensitivity
    lines.append(f"\n{'-' * 72}\n3. SENSITIVITY — per-share value\n{'-' * 72}")
    try:
        waccs, growths, grid = sensitivity(assumptions)
        header = "  WACC \\ g   " + "".join(f"{g:>9.2%}" for g in growths)
        lines.append(header)
        for i, w in enumerate(waccs):
            row = f"  {w:>8.2%}   "
            for j in range(len(growths)):
                val = grid[i, j]
                row += "        -" if np.isnan(val) else f"{val:>9,.0f}"
            lines.append(row)
        finite = grid[~np.isnan(grid)]
        if finite.size:
            lines.append(
                f"\n  Range ${finite.min():,.0f} to ${finite.max():,.0f} — a "
                f"{finite.max() / finite.min() - 1:.0%} spread from moving two "
                "inputs by 100bp. That spread is the honest width of the answer."
            )
    except (ValueError, AssertionError) as exc:
        lines.append(f"  not computed: {exc}")

    lines.append(f"\n{rule}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Expected return estimates, paired with risk
# ---------------------------------------------------------------------------


@dataclass
class ReturnEstimate:
    """A defensible expected-return view on one name, with its reasoning.

    Deliberately built on multiple convergence rather than a DCF, because both
    inputs are observable: you can check EPS growth against guidance and the
    multiple against a decade of history. Neither needs a view about 2041.

        annualized return ~= EPS growth + annualized multiple change + yield

    `applicable` is False where the framework simply does not work — a company
    with no earnings has no P/E, and pretending otherwise by substituting
    price-to-sales smuggles in a margin assumption without stating it.
    """

    ticker: str
    eps_growth: float
    current_multiple: float
    target_multiple: float
    dividend_yield: float = 0.0
    years: int = 10
    applicable: bool = True
    basis: str = ""
    caveat: str = ""

    @property
    def multiple_drag(self) -> float | None:
        if not self.applicable or self.current_multiple <= 0:
            return None
        return (self.target_multiple / self.current_multiple) ** (1 / self.years) - 1

    @property
    def total_return(self) -> float | None:
        drag = self.multiple_drag
        if drag is None:
            return None
        return (1 + self.eps_growth) * (1 + drag) - 1 + self.dividend_yield

    def validate(self) -> list[str]:
        problems: list[str] = []
        if not self.basis.strip():
            problems.append(f"{self.ticker}: return estimate has no basis.")
        if self.applicable and self.eps_growth > 0.40:
            problems.append(
                f"{self.ticker}: {self.eps_growth:.0%} EPS growth sustained for "
                f"{self.years} years compounds to "
                f"{(1+self.eps_growth)**self.years:.0f}x. Almost nothing does "
                "this. Check it against a longer-run rate."
            )
        return problems

# ============================================================================
# MODULE: factors.py
# ============================================================================
# Risk factors and position exposures — the assumption layer.
# ===========================================================
#
# WHY THIS FILE EXISTS, AND WHY IT IS DATA AND NOT CODE
# -----------------------------------------------------
# Every scenario number this package produces is a consequence of the exposures
# declared here. The arithmetic downstream is trivial; the judgment is all in
# this file. That is deliberate and it mirrors how a real risk desk works: the
# model is a calculator, the assumptions are the work product.
#
# So each exposure carries a `basis` string. If you cannot write the basis, you
# do not know the exposure, and you should not pretend to by leaving a number in
# the dictionary. `validate()` refuses exposures with an empty basis.
#
# THE FACTOR MODEL
# ----------------
# A position's return under a scenario is a linear combination of factor shocks:
#
#     r_i = sum_f  exposure[i][f] * shock[f]
#
# `exposure` is an elasticity, not a correlation:
#
#     1.0   full pass-through — a shock that costs a pure-play 10% costs this 10%
#     0.5   half pass-through
#     0.0   no transmission
#    -0.4   inverse — the position *gains* when this factor is shocked adversely
#
# `shock[f]` is expressed as the equity impact on a hypothetical pure-play with
# exposure 1.0. So `ai_capex: -0.30` means "a pure AI-capex play loses 30%."
#
# WHAT THIS MODEL CANNOT DO
# -------------------------
# It is linear and single-period. It will not capture convexity, contagion,
# second-order effects, or the fact that correlations go to 1 in a crisis. It is
# a structured way to ask "what breaks, and roughly how much" — not a VaR engine,
# and emphatically not a forecast.
#
# CALIBRATION NOTE
# ----------------
# Exposures below were set from the research in this repo and the reasoning in
# the advisory record. They are opinions with sources attached, not measurements.
# Re-derive them when the thesis changes; that is what `basis` is for.




# ---------------------------------------------------------------------------
# Factor taxonomy
# ---------------------------------------------------------------------------

FACTORS: dict[str, str] = {
    "ai_capex": (
        "Revenue depends on AI data-center buildout — servers, accelerators, "
        "power, the physical plant. This is somebody's CAPITAL budget, which "
        "means it is approved in lumps, deferred in downturns, and whipsawed."
    ),
    "semi_rd": (
        "Revenue depends on semiconductor R&D budgets. This is OPERATING "
        "expense: it funds engineers and the tools they use, and it is cut only "
        "in a genuine industry recession, long after capex has been cut."
    ),
    "china_policy": (
        "Revenue exposed to US-China export controls, licensing regimes, or "
        "retaliation. Distinct from general regulatory risk: the mechanism is "
        "an administrative action that can land without warning."
    ),
    "rates_duration": (
        "Valuation sensitivity to long real rates. A high multiple is a long "
        "duration asset; its present value falls hardest when discount rates "
        "rise. Proxy the exposure off the forward multiple, not the business."
    ),
    "enterprise_it": (
        "Revenue depends on corporate software and IT budgets — seat counts, "
        "renewal rates, and the willingness of a CFO to sign a multi-year deal."
    ),
    "ad_cycle": (
        "Revenue depends on advertising spend, which is the most cyclical line "
        "item in most marketing budgets and leads GDP down and up."
    ),
    "regulatory": (
        "Antitrust, forced divestiture, or political intervention that "
        "constrains how the business is permitted to operate."
    ),
    "gov_appropriation": (
        "Revenue depends on government budgets — defense, civil space, or "
        "industrial policy. Distinct from `regulatory`, which constrains how a "
        "business operates: this one IS the demand. Appropriation risk cuts "
        "both ways, because criticality puts a floor under the equity and a "
        "ceiling over the multiple: the state's objectives (onshoring, "
        "redundancy, domestic price restraint) are not shareholder returns."
    ),
    "saas_disintermediation": (
        "Revenue depends on per-seat software pricing surviving agentic AI. "
        "The mechanism is seat compression, not product replacement: if agents "
        "do the work of three people, the customer buys fewer seats. Leads "
        "through cRPO roughly four quarters before it reaches revenue, which "
        "is why profitability metrics miss it entirely."
    ),
    "digital_services_tax": (
        "Exposure to sales/use tax extension onto SaaS and digital products. "
        "Borne by the BUYER, not the seller, so the transmission is demand "
        "elasticity rather than margin. Small in isolation; the risk is "
        "precedent spreading across states and stacking with seat compression "
        "on the same budget line."
    ),
    "clinical_regulatory": (
        "Binary approval risk at a drug or device regulator. Distinct from "
        "`regulatory`, which constrains HOW a business may operate: this one "
        "decides WHETHER a product may be sold at all. The defining features "
        "are that it is binary, dated (a PDUFA action date), and essentially "
        "unhedgeable — no amount of operating excellence changes the answer, "
        "and the outcome is not correlated with anything else in a portfolio."
    ),
    "financing_cost": (
        "Exposure to the cost and availability of debt. Distinct from "
        "`rates_duration`, which is a VALUATION effect on the discount rate: "
        "this one hits the INCOME STATEMENT through interest expense, and in "
        "the extreme determines whether maturities can be rolled at all. A "
        "company funding depreciating assets with debt has fixed obligations "
        "against revenue that is not fixed, which is the oldest way to go "
        "broke while growing."
    ),
    "memory_cycle": (
        "Where the SEMICONDUCTOR MEMORY industry sits in its capacity cycle. "
        "The mechanism is supply, not demand: peak margins fund the fabs that "
        "destroy them, with a two-to-three-year lag between the capex decision "
        "and the fab coming online. The signature is gross margin far above "
        "the long-run mean plus an industry-wide capex increase. A low P/E on "
        "peak earnings is not cheapness, it is the market discounting earnings "
        "it does not believe. "
        "SPLIT OUT OF `commodity_cycle` after a coverage audit: the memory "
        "scenario was shocking every holding that carried the old combined "
        "factor, so a DRAM glut registered as a loss against an LNG exporter "
        "and a turbine maker. Two unrelated supply cycles sharing one factor "
        "is a correlation the model asserts and the world does not."
    ),
    "commodity_cycle": (
        "Exposure to PHYSICAL commodity prices — energy, metals, castings — on "
        "either side of the income statement: as an input cost, or as the "
        "price of what is sold. Now distinct from `memory_cycle`, which is the "
        "semiconductor capacity cycle and moves for entirely different "
        "reasons. Use this one for a gas exporter whose spreads compress as "
        "global liquefaction capacity arrives, or a manufacturer whose steel "
        "and copper bill rises. Do NOT use it for a fab."
    ),
    "consumer_spending": (
        "Revenue scales with household consumption — retail sales, travel, "
        "discretionary purchases. Distinct from `market_beta`, which is a "
        "valuation effect: this one moves the actual revenue line. Softer and "
        "more persistent than a capital budget, because consumption falls a "
        "little in a recession rather than stopping outright the way a "
        "deferred factory does."
    ),
    "market_volatility": (
        "Exposure to realized volatility itself, separate from market "
        "direction. Positive loading = hurt by rising volatility (most "
        "businesses, via demand uncertainty and deal deferral). NEGATIVE "
        "loading = helped by it. Exchanges, brokers and clearing houses earn "
        "per contract traded, and volume spikes precisely when everything else "
        "is falling. This factor exists because genuine ballast is not merely "
        "low beta — it is a business whose revenue moves the other way."
    ),
    "market_beta": (
        "Undifferentiated exposure to a broad equity de-rating. Everything has "
        "some; nothing is immune."
    ),
}


# ---------------------------------------------------------------------------
# Exposure records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Exposure:
    """One position's loading on one factor, with the reasoning that set it."""

    factor: str
    beta: float
    basis: str

    def __post_init__(self) -> None:
        if self.factor not in FACTORS:
            raise ValueError(
                f"unknown factor {self.factor!r}; known: {sorted(FACTORS)}"
            )
        if not -2.0 <= self.beta <= 2.0:
            raise ValueError(
                f"{self.factor}: beta {self.beta} outside [-2, 2]. Elasticities "
                "beyond full double pass-through are almost always an error."
            )


@dataclass
class ExposureSet:
    """The complete factor profile for one ticker."""

    ticker: str
    thesis: str
    exposures: list[Exposure] = field(default_factory=list)

    # Two-letter domicile of the ISSUER, not of its listing or operations.
    # Added because the account is a ROTH IRA, where this is not a preference
    # but an arithmetic fact: foreign withholding on a dividend is UNRECOVERABLE
    # here. In a taxable account it returns as a foreign tax credit; a Roth has
    # no US tax liability to credit it against, so the withheld amount is a
    # permanent leak spent purely on the account type.
    #
    # The rule does NOT bite uniformly, which is why this is a field rather
    # than a blanket ban:
    #   - A foreign issuer that pays NO dividend costs nothing extra.
    #   - Canada exempts IRAs from dividend withholding under Article XXI of
    #     the US-Canada treaty, treating them as pension plans. CA is the
    #     friendliest foreign domicile for this account.
    #   - France, Switzerland and most of Europe withhold 15% under treaty and
    #     25-35% statutory if the broker does not apply the treaty rate.
    # Domicile also surprises: a company can be US-listed, S&P-500-included and
    # US-operated while being incorporated abroad. Garmin is Swiss. Check the
    # 10-K cover page, not the head office address.
    domicile: str = "US"
    pays_dividend: bool = True

    def as_map(self) -> dict[str, float]:
        return {e.factor: e.beta for e in self.exposures}

    def roth_withholding_note(self) -> str | None:
        """Why this issuer's domicile costs the account money, or None."""
        if self.domicile == "US":
            return None
        if not self.pays_dividend:
            return (
                f"{self.ticker} is domiciled in {self.domicile}, but pays no "
                "dividend, so there is nothing to withhold and the foreign "
                "domicile costs this account nothing today. It would start to "
                "cost if a dividend were ever initiated."
            )
        if self.domicile == "CA":
            return (
                f"{self.ticker} is domiciled in Canada. Article XXI of the "
                "US-Canada treaty exempts IRAs from dividend withholding, so "
                "the usual Roth leak does not apply. Currency remains an "
                "unhedged second bet."
            )
        return (
            f"{self.ticker} is domiciled in {self.domicile} and pays a "
            "dividend. Withholding on it is UNRECOVERABLE in a Roth: ~15% at "
            "the treaty rate, 25-35% if the broker applies the statutory rate, "
            "and there is no US tax liability to claim a foreign tax credit "
            "against. On a 2% yield that is 30-70bp a year, permanently, plus "
            "unhedged currency and a wider spread if it trades as an ADR."
        )

    def validate(self) -> list[str]:
        """Return a list of problems. Empty list means the profile is usable."""
        problems: list[str] = []
        if not self.thesis.strip():
            problems.append(f"{self.ticker}: no thesis recorded")
        seen: set[str] = set()
        for exp in self.exposures:
            if not exp.basis.strip():
                problems.append(
                    f"{self.ticker}/{exp.factor}: beta {exp.beta} has no basis. "
                    "An exposure you cannot justify is a guess with a decimal "
                    "point on it."
                )
            if exp.factor in seen:
                problems.append(f"{self.ticker}: duplicate factor {exp.factor}")
            seen.add(exp.factor)
        if "market_beta" not in seen:
            problems.append(
                f"{self.ticker}: no market_beta declared. Nothing is immune to a "
                "broad de-rating; declare it even if it is low."
            )
        return problems


# ---------------------------------------------------------------------------
# The book, as currently understood
# ---------------------------------------------------------------------------

BOOK: dict[str, ExposureSet] = {
    "GOOGL": ExposureSet(
        ticker="GOOGL",
        thesis=(
            "Advertising and cloud franchise with a self-funded AI program. "
            "Owns distribution (Search, YouTube, Android, Chrome) and the "
            "silicon (TPU), so it does not pay the NVIDIA toll on its own "
            "training. Earnings are real and the multiple is the lowest in the "
            "AI complex."
        ),
        exposures=[
            Exposure(
                "ad_cycle",
                0.75,
                "Advertising is still the majority of revenue and effectively "
                "all of near-term operating profit. This, not AI, is what "
                "actually moves the earnings line.",
            ),
            Exposure(
                "ai_capex",
                -0.20,
                "INVERSE and deliberately so. Alphabet is a BUYER of AI "
                "infrastructure, not a seller. A capex winter cuts its own "
                "~41%-of-revenue spend and frees cash flow. Offsetting that, "
                "the market reads a capex cut as evidence AI demand is "
                "softening and compresses the multiple — so the net is a small "
                "negative, not the large one a supplier would take.",
            ),
            Exposure(
                "regulatory",
                0.60,
                "Live antitrust exposure in search and ad tech. The September "
                "2025 remedies ruling avoided a Chrome divestiture, which "
                "capped the tail, but the structural risk has not gone away and "
                "a Democratic Congress raises the ambient temperature.",
            ),
            Exposure(
                "rates_duration",
                0.45,
                "Trades at a modest forward multiple relative to the complex, "
                "so it carries less duration than NOW or SNPS. Real earnings "
                "today discount less painfully than earnings promised in 2032.",
            ),
            Exposure(
                "china_policy",
                0.10,
                "Minimal direct China revenue. The exposure is indirect, via "
                "hardware supply chains and the general tech-policy climate.",
            ),
            Exposure("market_beta", 1.00, "Mega-cap index constituent; moves with the tape."),
        ],
    ),
    "SNPS": ExposureSet(
        ticker="SNPS",
        thesis=(
            "A take-rate on global semiconductor R&D. Sells the tools used to "
            "design chips, so it is indifferent to which chip designer wins — "
            "NVIDIA, AMD, Broadcom, and every hyperscaler custom-silicon team "
            "are all customers. Requalification cost makes the toolchain "
            "extremely sticky once a design starts."
        ),
        exposures=[
            Exposure(
                "semi_rd",
                0.80,
                "This IS the business: EDA revenue is approximately a 9-12% "
                "take-rate on semiconductor R&D spending, and if those budgets "
                "shrink the take-rate business shrinks regardless of share. "
                "REVISED DOWN from 0.95 on 4 Dec 2026, and the reason is the "
                "ANSYS ACQUISITION, which my 0.95 predated in reasoning even "
                "though it postdated it in time. Ansys contributed $622.2M in "
                "Q3 FY2026 alone -- roughly $2.5B annualised against FY2026 "
                "revenue guided to ~$9.7B, so about 26% of the company is now "
                "SIMULATION (mechanical, fluids, electromagnetics) sold to "
                "aerospace, automotive and industrial customers whose spending "
                "has nothing to do with semiconductor R&D budgets. "
                "0.95 implied near-full pass-through for a company that is now "
                "roughly three-quarters semiconductor. Not cut proportionally "
                "to 0.70, because Ansys also sells chip thermal and "
                "electromagnetic simulation into the same semiconductor "
                "customers -- which is why Synopsys bought it. 0.80 splits the "
                "difference and is defensible; 0.95 was not.",
            ),
            Exposure(
                "ai_capex",
                0.15,
                "Low BY CONSTRUCTION, and this is the central reason to own it. "
                "Synopsys sells into R&D opex, not buildout capex. Chip design "
                "continues whether or not a specific data center gets permitted. "
                "Not zero — a severe enough capex winter eventually reaches R&D "
                "budgets — but the transmission is slow and heavily damped. "
                "CHALLENGED AND UPHELD, 4 Dec 2026. The challenge came from "
                "Cadence failing a screen on criterion 4: its Palladium and "
                "Protium emulation hardware is an estimated 12-15% of revenue, "
                "a CAPITAL purchase sold on the AI cycle, and Synopsys sells "
                "the same product line (ZeBu emulation, HAPS prototyping). So "
                "0.15 looked too low. "
                "THE EVIDENCE CUT THE OTHER WAY. (1) Synopsys does NOT disclose "
                "hardware revenue -- it sits inside Design Automation with no "
                "product-level split, so the channel cannot be sized from the "
                "filings and is NOT estimated here. (2) Design IP is the most "
                "directly AI-levered segment, since interface IP such as HBM "
                "controllers and SerDes earns per-unit royalties on shipped AI "
                "accelerators rather than on R&D budgets -- and it FELL 5.8% "
                "YoY in Q2 FY2026, was guided to 'muted growth' for the year, "
                "and only returned to growth in Q3. If AI capex were driving "
                "this company, that is the line that would have been booming. "
                "(3) Ansys is now ~26% of revenue with no AI linkage at all. "
                "Net: 0.15 stands. The residual above zero is the undisclosed "
                "hardware plus the IP royalty channel; it is not larger because "
                "the royalty channel visibly did not fire.",
            ),
            Exposure(
                "china_policy",
                0.70,
                "ALREADY REALIZED ONCE. BIS 'is-informed' letter of 29 May 2025 "
                "imposed a license requirement on EDA exports to China. China "
                "was ~$1B / ~16% of FY2024 revenue; FY2025 China revenue fell "
                "22% YoY and Synopsys cited disrupted design starts hitting "
                "Design IP. EDA is the highest-leverage chokepoint in the "
                "semiconductor stack, which makes it a standing policy target.",
            ),
            Exposure(
                "rates_duration",
                0.80,
                "High forward multiple (~22-23x) against a long runway. Long "
                "duration asset; re-rates hard on real-rate moves.",
            ),
            Exposure("market_beta", 1.05, "Semi-adjacent; amplifies broad moves modestly."),
        ],
    ),
    "NOW": ExposureSet(
        ticker="NOW",
        thesis=(
            "Workflow system of record for enterprise IT and increasingly for "
            "HR, finance and customer service. Switching cost is the moat: "
            "ripping it out means re-implementing the processes it encodes. "
            "cRPO leads revenue by roughly four quarters."
        ),
        exposures=[
            Exposure(
                "enterprise_it",
                0.90,
                "Subscription revenue tied directly to corporate IT budgets and "
                "seat expansion. DBNR around 109% means growth depends on both "
                "new logos and existing customers expanding.",
            ),
            Exposure(
                "rates_duration",
                1.00,
                "The highest-duration asset in the book. Premium SaaS multiple "
                "means most of the present value sits in distant cash flows, "
                "which is precisely what a rate shock discounts hardest.",
            ),
            Exposure(
                "ai_capex",
                -0.10,
                "Slightly INVERSE. ServiceNow consumes compute, it does not "
                "build it. Cheaper, more available compute in a capex winter "
                "lowers its cost of goods; scarce compute raises it.",
            ),
            Exposure(
                "saas_disintermediation",
                0.85,
                "THE live risk, and it was missing from this model until now. "
                "ServiceNow prices per seat; agentic AI compresses seat counts. "
                "Stock -44% over one year on this thesis while Q3 2026 "
                "subscription revenue still grew 21% and FCF margin guidance "
                "ROSE 35%->36% — the damage is entirely in the multiple so far. "
                "Partial offsets: >50% of new business is consumption/outcome "
                "priced, and agentic consumption in production rose 13x. The "
                "tell is cRPO, which Q4 guidance already shows decelerating.",
            ),
            Exposure(
                "digital_services_tax",
                0.60,
                "California SB 122 (signed 29 June 2026, effective 1 January "
                "2027) extends sales and use tax to SaaS at ~9% all-in. Borne "
                "by the customer, not ServiceNow, and applied equally to every "
                "competitor — so it is a price-level change, not a competitive "
                "disadvantage. Estimated direct revenue impact ~0.4%. The "
                "exposure is set well above that because the real risk is other "
                "states copying a $1.4B revenue idea, and because it stacks "
                "with seat compression on the same budget line.",
            ),
            Exposure(
                "regulatory",
                0.10,
                "Minimal. No antitrust exposure of consequence; data-residency "
                "rules are a compliance cost, not a structural threat.",
            ),
            Exposure("market_beta", 1.15, "High-multiple software; beta above 1 is the norm."),
        ],
    ),
    # SPCX moved here from CANDIDATES on 15 Nov 2026: bought 13 Nov, so it is
    # a HOLDING now. The scenario engine requires every position in
    # portfolio.json to have a profile in BOOK, and a held name left in
    # CANDIDATES raises KeyError rather than silently scoring zero -- which is
    # the right failure, but it has to be fixed when a purchase is recorded.
    "SPCX": ExposureSet(
        ticker="SPCX",
        thesis=(
            "Launch and satellite broadband operator that has become, by "
            "revenue, an AI infrastructure company. Q3 2026: 'Super "
            "Intelligence' revenue $7.6B of $14.6B total — 52%, outselling "
            "Starlink for the first time."
        ),
        exposures=[
            Exposure(
                "ai_capex",
                0.85,
                "52% of revenue is AI, and Q4 capex guided to $35-40B against "
                "$14.6B quarterly revenue (~250% of revenue). The capex "
                "commitment is itself a leveraged bet on AI demand continuing.",
            ),
            Exposure(
                "rates_duration",
                1.10,
                "~32.5x price/sales, one quarter into profitability, funding a "
                "capex program far larger than revenue. Extreme duration and "
                "extreme financing sensitivity.",
            ),
            Exposure(
                "regulatory",
                0.35,
                "Spectrum, launch licensing, and orbital-debris rules. Also a "
                "major government contractor, which cuts both ways.",
            ),
            Exposure("market_beta", 1.45, "Staggered lockup releases still in progress."),
        ],
    ),
    # AMD moved here from CANDIDATES on 15 Nov 2026: bought, so it is a
    # HOLDING. Every ticker in portfolio.json needs a profile in BOOK or the
    # scenario engine raises KeyError rather than scoring it zero.
    "AMD": ExposureSet(
        ticker="AMD",
        thesis=(
            "The credible second source for AI accelerators. Q3 2026 data "
            "center revenue $8.5B, +97% YoY, segment operating margin 34% up "
            "from 25%. OpenAI agreement covers up to 6GW. Management guides "
            "data center to exceed 80% of total revenue in 2027."
        ),
        exposures=[
            Exposure(
                "ai_capex",
                0.90,
                "Guided to 80%+ of revenue from data center in 2027. The "
                "client, gaming and embedded segments that once provided "
                "ballast are becoming rounding errors. AMD is becoming LESS "
                "diversified as it grows, not more.",
            ),
            Exposure(
                "china_policy",
                0.55,
                "Accelerator export licensing applies to AMD as it does to "
                "NVIDIA. Less China revenue already embedded in guidance than "
                "NVIDIA had, so arguably more left to lose.",
            ),
            Exposure(
                "semi_rd",
                0.15,
                "A consumer of EDA, not a seller. Its own R&D is a cost, so "
                "an industry R&D recession is mildly favourable to margin and "
                "unfavourable to the roadmap. Small net exposure.",
            ),
            Exposure(
                "rates_duration",
                0.75,
                "High forward multiple on earnings that are expected to "
                "roughly double. Substantial duration.",
            ),
            Exposure("market_beta", 1.40, "High-beta semiconductor; amplifies the tape."),
        ],
    ),
}


# ---------------------------------------------------------------------------
# Candidates under consideration — same discipline, no position taken
# ---------------------------------------------------------------------------

CANDIDATES: dict[str, ExposureSet] = {
    "SNDK": ExposureSet(
        ticker="SNDK",
        thesis=(
            "Sandisk. Pure-play NAND flash, spun out of Western Digital in "
            "February 2025; WD kept the hard-disk business. No DRAM, and "
            "therefore no HBM -- HBM is stacked DRAM, so this is structurally "
            "impossible for Sandisk, not merely absent. "
            "THE NUMBERS ARE THE MOST VIOLENT CYCLE TURN IN THE FILE. FY2025 "
            "(June): revenue $7.36B, gross margin 30.1%, an operating LOSS of "
            "$1.38B and a net LOSS of $1.64B. FY2026: revenue $20.25B, gross "
            "margin 71.5%, operating income $12.39B, net income $11.43B. "
            "Quarterly gross margin ran 29.8%, 50.9%, 78.4%, 84.6%, 85.0% "
            "across five quarters. Q1 FY2027 (Sep 2026) alone: revenue $11.03B "
            "(+378% YoY), gross margin 85.0%, operating income $8.78B, "
            "non-GAAP EPS $49.51 against $44-46 guided. Q2 guided to $12.2-12.6B "
            "of revenue, 84.5-85.5% margin, $55-57 EPS pre-split. An 8-for-1 "
            "split takes effect for trading on 20 November 2026. "
            "THE FINDING THAT MATTERS, AND IT CUTS AGAINST BOTH NAMES: Sandisk "
            "grew 378% with an 85% gross margin while owning NO DRAM and NO "
            "HBM. Micron grew 379% with an 87% gross margin. If the AI/HBM "
            "story were the driver, the tight DRAM oligopoly (3 players) would "
            "be dramatically outperforming the fragmented NAND market (6 "
            "players: Samsung, SK Hynix/Solidigm, Kioxia, Sandisk, Micron, "
            "YMTC). It is not. The worst-structured memory market on earth is "
            "matching the best one almost exactly, which means this is a "
            "SHORTAGE rather than a structural re-rating -- and shortages are "
            "cured by capacity. "
            "DEMAND DESTRUCTION IS ALREADY VISIBLE in the mix: data-centre "
            "revenue rose 61% sequentially to $4.8B, 44% of the total, while "
            "CONSUMER revenue FELL 29% sequentially to $397M as, in "
            "management's framing, the market absorbs higher prices. Customers "
            "buying less because it costs too much is the classic late-cycle "
            "signal, and the data-centre strength is masking it. It also means "
            "Sandisk's mix is shifting TOWARD the AI-levered end, so it is "
            "becoming more cyclical, not less. "
            "CAPITAL ALLOCATION IS THE REAL DIFFERENCE FROM MICRON. Sandisk is "
            "harvesting: $5.0B of stock repurchased in ONE quarter against a "
            "~$150B market cap (3.3% of the company in 90 days), $5.1B of cash, "
            "NO debt, and gross capex guided to a mid-single-digit percentage "
            "of FY2027 revenue. Micron is reinvesting: capex was $27.37B on "
            "$133.19B of revenue, ~20.6%, and guided higher. One company is "
            "behaving as though it is at a peak; the other as though the peak "
            "is the new level. CAVEAT: Sandisk's fab capacity sits in joint "
            "ventures with Kioxia, so its own reported capex understates the "
            "capacity actually being added on its behalf. Do not read "
            "mid-single-digit capex as 'not adding supply'. "
            "AND THE MARKET IS VOTING. Both stocks are FALLING on record "
            "results. Sandisk fell ~13% after this print and is reported down "
            "roughly 42% from its high, around $920 pre-split. Micron reached "
            "a $1 trillion market cap on 26 May 2026 and trades near $720 for "
            "~$815B. Forward multiples on guided earnings are ~4.1-4.6x for "
            "Sandisk and ~4.7x for Micron. That is not cheapness. That is the "
            "market declining to capitalise earnings it does not believe will "
            "persist -- the exact condition the memory_cycle factor exists to "
            "flag."
        ),
        exposures=[
            Exposure(
                "memory_cycle",
                1.30,
                "HIGHER than Micron's 1.25, for three reasons. NAND has six "
                "credible suppliers against DRAM's three, so pricing "
                "discipline is historically worse and returns structurally "
                "lower. Sandisk is a pure play with no second product to "
                "cushion a NAND correction. And an 85% gross margin in a "
                "business that earned 7.1% in FY2023 and 16.1% in FY2024 is "
                "not a franchise margin -- it is a shortage margin, with a "
                "date on it that nobody knows.",
            ),
            Exposure(
                "ai_capex",
                0.70,
                "Data-centre is 44% of revenue and grew 61% sequentially, "
                "while consumer FELL 29%. Below Micron's 1.00 because there is "
                "no HBM here, but rising every quarter as the mix shifts: "
                "enterprise SSD demand for AI storage tiers is the growth, and "
                "the historic consumer base is shrinking under the price rises.",
            ),
            Exposure(
                "china_policy",
                0.35,
                "YMTC is a state-backed Chinese NAND competitor and the "
                "swing factor in future supply; export controls cut both ways; "
                "and China is a large end market for consumer flash.",
            ),
            Exposure(
                "rates_duration",
                0.30,
                "Low. Earnings are enormous and present, the multiple is ~4x "
                "forward, and there is no debt. Duration is not this "
                "position's problem -- the cycle is.",
            ),
            Exposure(
                "market_beta",
                1.60,
                "Very high. A pure-play commodity producer at a cycle peak, "
                "already down ~42% from its high while reporting the best "
                "numbers in its history.",
            ),
        ],
    ),
    "CDNS": ExposureSet(
        ticker="CDNS",
        thesis=(
            "Cadence Design Systems. The other half of the EDA duopoly, added "
            "4 Dec 2026 to answer why its expected return comes out below "
            "Synopsys's. The answer is the multiple, not the business. "
            "Price ~$307 (2 Dec 2026), ~$84B cap, trailing P/E 61.0x on TTM "
            "EPS of $5.03, forward P/E ~31.3x. FY2026 guidance: revenue "
            "$6,260-6,340M (~19% growth) and non-GAAP EPS $8.05-8.15. Q3 2026 "
            "revenue $1.63B (+22%), backlog $8.2B. Next report 18 Feb 2027. "
            "AGAINST SYNOPSYS AT ~21.6x FORWARD: Cadence is 39% more "
            "expensive while guiding SLOWER EPS growth (18-21% against ~22%). "
            "Both inputs favour Synopsys, which is the whole reason the "
            "returns differ. "
            "WHY THE MARKET PAYS THE PREMIUM, and it is not irrational: "
            "Cadence is the CLEANER business. No Ansys -- Synopsys paid ~$35B "
            "and took ~$10B of debt for a simulation business now ~26% of "
            "revenue, and this file's own scorecard put SNPS at 7.7% blended "
            "ROIC against 26.7% ex-goodwill, so the deal is not yet earning "
            "its cost of capital. Cadence has no equivalent digestion "
            "problem. The 39% premium is payment for that cleanliness. "
            "WHETHER IT IS THE RIGHT SIZE OF PREMIUM IS THE ACTUAL QUESTION, "
            "and this file does not answer it."
        ),
        exposures=[
            Exposure("semi_rd", 0.95,
                     "HIGHER than Synopsys's revised 0.80, and that is the "
                     "point: Cadence has no Ansys. It is close to a pure "
                     "semiconductor-R&D take-rate business, where roughly a "
                     "quarter of Synopsys is now simulation sold to aerospace, "
                     "automotive and industrial customers. Cadence is the more "
                     "concentrated bet on chip design budgets."),
            Exposure("ai_capex", 0.30,
                     "DOUBLE Synopsys's 0.15, and for a reason Synopsys's "
                     "disclosure hides. Cadence's Palladium emulation and "
                     "Protium prototyping hardware is estimated at 12-15% of "
                     "revenue and sets record quarters on the AI design cycle "
                     "-- an emulator is a CAPITAL purchase, not an R&D "
                     "licence. Synopsys sells the same category in ZeBu and "
                     "HAPS but does not break it out, so its 0.15 reflects "
                     "what can be verified rather than what is certainly "
                     "there. Treat the gap between these two numbers as a "
                     "disclosure difference, not a confirmed business "
                     "difference."),
            Exposure("china_policy", 0.70,
                     "Same BIS export-licence exposure as Synopsys from the "
                     "May 2025 'is-informed' letters. EDA is the highest-"
                     "leverage chokepoint in the semiconductor stack, which "
                     "makes both companies standing policy targets."),
            Exposure("rates_duration", 0.95,
                     "HIGHER than Synopsys's 0.80 purely because of price: "
                     "31.3x forward against 21.6x means more of the value sits "
                     "in distant cash flows and more of it is lost to a "
                     "re-rating. The expensive twin carries the duration."),
            Exposure("market_beta", 1.05,
                     "Same as Synopsys. Large-cap, profitable, high-quality."),
        ],
    ),
    "ORCL": ExposureSet(
        ticker="ORCL",
        thesis=(
            "Oracle Corporation. A database and ERP annuity that is in the "
            "middle of converting itself into a leveraged data-centre landlord, "
            "and the market has spent 2026 repricing it accordingly: $94 "
            "against a 52-week range of $92.27-$250.25, so roughly 62% off the "
            "high and sitting essentially ON the low.\n\n"
            "Q1 FY2027 (quarter to 31 Aug 2026, reported Sept): revenue $19.34B "
            "+30%, OCI $7.4B +121%, non-GAAP EPS $1.92 +30.6%, GAAP EPS $1.56. "
            "RPO $664B against $455B a year earlier. FY2027 guided to at least "
            "$90B revenue and $8.10 non-GAAP EPS.\n\n"
            "THE NUMBER THAT MATTERS IS NOT THE BACKLOG. IT IS DEPRECIATION, "
            "WHICH WENT FROM 9.1% OF REVENUE TO 16.3% IN ONE YEAR. That is the "
            "capex bill beginning to arrive, and it has barely started: FY2027 "
            "gross capex is guided to ~$92.5B ($90-95B), which depreciated over "
            "five or six years adds something like $15-18B a year of D&A "
            "against a ~$90B revenue base. Those charges land mechanically, on "
            "a schedule, whether or not the revenue they were meant to serve "
            "shows up. Blended gross margin has already fallen ~7 points YoY to "
            "~60%, while non-GAAP operating margin is reported 'flat' at 42.1% "
            "-- the gap between those two sentences is the whole story, and it "
            "is why GAAP EPS is 23% below non-GAAP and the spread is widening "
            "rather than closing.\n\n"
            "CASH FLOW IS THE OPPOSITE OF THE EARNINGS. Q1 capex of $28.5B put "
            "free cash flow at -$5.4B. FY2026 FCF was -$23.7B. S&P projects the "
            "FY2027 free operating cash flow deficit widening to nearly -$42B, "
            "and Oracle has given NO date for FCF turning positive. Management "
            "expects to raise about $40B of debt and equity in FY2027, "
            "including a $20B common stock programme. Net debt is ~$88B after "
            "that equity raise.\n\n"
            "COMPARE THIS DIRECTLY WITH GE VERNOVA, because the mechanism is "
            "identical and the diagnosis inverts. At GEV the FCF/net-income "
            "ratio of 6.73x was flagged WEAK by this engine's own rubric "
            "precisely because the cash was arriving from customer prepayments "
            "on a growing order book rather than from profit. Oracle runs the "
            "same prepayment mechanism -- 'net capex ~$70B AFTER customer "
            "prepayments' means customers are paying ahead -- and Oracle's FCF "
            "is still deeply negative WITH that help. GEV's prepayments made "
            "cash flow look better than the profit. Oracle's prepayments cannot "
            "drag cash flow up to zero.\n\n"
            "THE HIDDEN NECESSARY CONDITION, in the sense used for the subprime "
            "work earlier in this engagement, where the real condition was that "
            "house prices had to keep RISING rather than merely stay flat: "
            "Oracle's condition is not 'AI has to work'. It is that OPENAI HAS "
            "TO KEEP BEING ABLE TO RAISE CAPITAL. OpenAI committed to roughly "
            "$300B of Oracle compute from 2027 -- close to half the RPO -- and "
            "OpenAI is not cash-flow positive; it pays from money it raises. So "
            "Oracle borrows to build for a customer who funds itself by issuing "
            "securities. S&P names that concentration a key credit risk by "
            "name. $664B of RPO measures what somebody has PROMISED to pay, not "
            "what they are able to pay, and 7.4 years of revenue in backlog is "
            "only an asset if the counterparty survives the seven years.\n\n"
            "BBB-/A-3, cut from BBB/A-2. One notch above junk, while needing "
            "~$20B a year of new debt. A further downgrade is the closest thing "
            "in this book to a dated mechanical trigger: leaving investment "
            "grade forces a whole class of IG-only mandates to sell, "
            "non-discretionarily, at the same moment the remaining funding gets "
            "more expensive.\n\n"
            "WHY THE 11.6x IS NOT OBVIOUSLY CHEAP: it is cheap FOR SOFTWARE. "
            "Oracle is becoming something else. A software dollar carries 80%+ "
            "gross margin and almost no capital intensity; a GPU-hosting dollar "
            "carries perhaps 30-40% and enormous capital intensity. OCI growing "
            "121% while total revenue grows 30% means the mix is shifting "
            "quickly toward the lower-quality dollar. The move from $250 to $94 "
            "is better read as the market RECLASSIFYING the company than as the "
            "market making an error about its growth rate. Whether 11.6x is a "
            "bargain depends entirely on which kind of company you think is "
            "being priced, and that is a judgement, not a calculation."
        ),
        exposures=[
            Exposure("ai_capex", 0.80,
                     "NOTE THAT ORACLE SITS ON THE OPPOSITE SIDE OF THIS FACTOR "
                     "FROM EVERY OTHER NAME THAT CARRIES IT. ASML, Vertiv, GEV "
                     "and EME are PAID when the capex happens. Oracle PAYS when "
                     "the capex happens and is paid back over the following "
                     "decade. That makes its exposure delayed and asymmetric "
                     "rather than immediate: in a buildout pause Oracle's own "
                     "spending stops, which HELPS cash flow, while the assets "
                     "already built still have to be monetised and the "
                     "contracted RPO may not convert. So the damage arrives "
                     "through utilisation and collectability, not through an "
                     "order book going quiet. 0.80 rather than ASML's 1.05 "
                     "because roughly two thirds of revenue is still legacy "
                     "database, ERP and Fusion applications, which is genuinely "
                     "defensive and does not care about GPU demand."),
            Exposure("financing_cost", 0.60,
                     "REVISED DOWN FROM 1.00 ON FIRST RUN. At 1.00 the "
                     "credit_tightening scenario produced a -90.4% worst case, "
                     "i.e. the model said a $295B company with $90B of revenue "
                     "and 42% operating margins goes to ~$28B on a credit "
                     "event. That is not credible and the first number was "
                     "wrong.\n"
                     "0.60 places Oracle clearly ABOVE the customer-financed "
                     "names -- EME and VRT at 0.45, GEV and LNG at 0.40, where "
                     "the exposure runs through the CUSTOMER'S project "
                     "financing -- because Oracle's runs through ORACLE'S OWN "
                     "balance sheet, which is the more direct transmission. And "
                     "clearly BELOW CoreWeave's 1.30, which is a pure-play "
                     "levered GPU landlord with no annuity underneath. Oracle "
                     "must raise ~$40B in FY2027 at BBB-, one notch above junk, "
                     "with no date given for positive FCF; it also has the "
                     "stickiest enterprise software on earth servicing that "
                     "debt.\n"
                     "A KNOWN MODEL LIMITATION, STATED RATHER THAN FUDGED: even "
                     "at 0.60 the worst case runs near -66%, because Oracle "
                     "carries three factors that credit_tightening fires at "
                     "once (financing_cost, ai_capex, market_beta) and the "
                     "linear model adds them with NO VALUATION FLOOR. Oracle "
                     "has one: the legacy database and ERP business is roughly "
                     "two thirds of revenue at high margin, and its standalone "
                     "value bounds the downside somewhere around -45% to -55%, "
                     "not -66%. The right fix is a floor in the model, not a "
                     "beta chosen to produce a comfortable total -- lowering "
                     "this number further to make the output look sensible "
                     "would be corrupting an input to repair an output, which "
                     "is the one thing this file exists to prevent. Read the "
                     "tail as directionally right and quantitatively too "
                     "severe."),
            Exposure("enterprise_it", 0.45,
                     "The legacy two thirds. Database and ERP are the stickiest "
                     "software on earth -- migrating a production Oracle "
                     "database is a multi-year project nobody volunteers for -- "
                     "but renewals still ride corporate IT budgets."),
            Exposure("rates_duration", 0.40,
                     "DELIBERATELY LOW, and the reason is worth stating because "
                     "it is easy to get backwards. At ~11.6x forward Oracle is "
                     "not a long-duration MULTIPLE; there is little re-rating "
                     "premium left to lose, which is exactly what this factor "
                     "measures (proxy it off the forward multiple, not the "
                     "business). Oracle's rate sensitivity is real but it lives "
                     "on the BALANCE SHEET, through interest expense and "
                     "refinancing, and that belongs to `financing_cost` at "
                     "1.00. Putting it here as well would double-count the same "
                     "risk in two factors and make every rate scenario "
                     "overstate the damage."),
            Exposure("market_beta", 1.20,
                     "Mega-cap, but it has traded violently all year -- a 62% "
                     "drawdown from the high is not mega-cap behaviour."),
        ],
    ),
    "VOO": ExposureSet(
        ticker="VOO",
        thesis=(
            "Vanguard S&P 500 ETF. The benchmark, and therefore the only "
            "honest comparison for a concentrated book. Price ~$680, trailing "
            "dividend yield 1.07-1.09%, expense ratio 0.03%. "
            "VALUATION IS THE WHOLE STORY AND IT IS NOT FLATTERING. The "
            "Shiller CAPE read 37.3 on 27 Nov 2026 against a long-run median "
            "of 16.6 -- higher than 97.3% of months since 1881. Forward P/E "
            "~21.5x against a 10-year average of 18.8x. Dividend yield ~1.1%, "
            "near multi-decade lows. "
            "FORECASTS AT THESE LEVELS: Goldman's CAPE-based model projected "
            "3% nominal annualised; sell-side consensus averaged 6% (range "
            "4-7%); the historical relationship for starting CAPE above 35 is "
            "a ~3% median 10-year nominal CAGR with a very wide spread. "
            "THE NON-OBVIOUS POINT FOR THIS PORTFOLIO: buying VOO does not "
            "escape AI exposure. The Magnificent Seven is roughly a third of "
            "the index, so you are buying NVDA, AAPL, MSFT, AMZN, GOOGL, META "
            "and AVGO whether you want them or not -- including MORE GOOGL, "
            "which this book already holds at 33% of equity."
        ),
        exposures=[
            Exposure("market_beta", 1.00,
                     "1.00 by definition. This IS the market factor."),
            Exposure("ai_capex", 0.15,
                     "NOT zero, and this is the least certain number in the "
                     "entry -- it is built up from approximate index weights "
                     "rather than a holdings file. NVDA at ~8% of the index "
                     "times ~1.10, plus AVGO and the semi complex, contribute "
                     "roughly +0.16; the hyperscalers that SPEND AI capex "
                     "(MSFT, AMZN, GOOGL, META, ~16% combined at -0.15 to "
                     "-0.20) offset about -0.03. Net ~0.15. Verify against "
                     "actual sector weights before relying on it."),
            Exposure("rates_duration", 0.55,
                     "High for a diversified index, because the index itself "
                     "is long-duration at 21.5x forward and a 37 CAPE. In 2022 "
                     "the S&P fell ~25% on multiple compression with earnings "
                     "still growing."),
            Exposure("consumer_spending", 0.30,
                     "Consumer discretionary and staples, plus the "
                     "advertising-funded platforms, make household "
                     "consumption a real revenue driver for ~20% of the index."),
            Exposure("ad_cycle", 0.08,
                     "GOOGL and META are ~6.5% of the index and most of their "
                     "revenue is advertising."),
            Exposure("regulatory", 0.20,
                     "Antitrust on the platforms, drug pricing on healthcare, "
                     "capital rules on financials. Diversified, so no single "
                     "action is decisive."),
        ],
    ),
    "SCHD": ExposureSet(
        ticker="SCHD",
        thesis=(
            "Schwab US Dividend Equity ETF. Screens the Dow Jones US Dividend "
            "100 for ten years of dividend payments plus quality (ROE, cash "
            "flow to debt, dividend growth), then weights by yield. Price "
            "$35.49 (3 Dec 2026), forward yield 3.00%, P/E ~19.2x, expense "
            "ratio 0.06%. "
            "WHY IT IS THE BETTER DIVERSIFIER THAN VOO FOR THIS BOOK: the "
            "ten-year dividend-history screen mechanically excludes most of "
            "the Magnificent Seven -- NVDA, AMZN, GOOGL and META either fail "
            "the history test or carry negligible weight -- so the AI "
            "concentration that comes free with VOO largely is not here. The "
            "weight sits in energy, financials, consumer staples, "
            "industrials and healthcare instead. "
            "THE COST OF THAT: it is why SCHD has lagged. Underweighting the "
            "thing that went up is the mechanism of both its "
            "diversification and its underperformance, and those are the same "
            "fact. At 19.2x against the index's 21.5x, with a 3.00% yield "
            "against 1.1%, more of its return arrives as cash and less as "
            "multiple expansion."
        ),
        exposures=[
            Exposure("market_beta", 0.85,
                     "Below 1. Value and quality tilt, high current yield, "
                     "and a lower starting multiple all damp the beta."),
            Exposure("ai_capex", 0.05,
                     "Near zero, and for a structural reason rather than by "
                     "intent: the ten-year dividend-history screen excludes "
                     "companies that did not pay dividends through the 2010s, "
                     "which is most of the AI complex."),
            Exposure("consumer_spending", 0.45,
                     "The highest of any holding in this file. Consumer "
                     "staples and discretionary are large weights, and the "
                     "dividend screen selects mature consumer-facing firms."),
            Exposure("commodity_cycle", 0.35,
                     "Energy is a persistent large weight in yield-weighted "
                     "US dividend screens. This is physical commodity "
                     "exposure, not the semiconductor capacity cycle."),
            Exposure("rates_duration", 0.35,
                     "Lower than VOO's 0.55. A 19.2x multiple and a 3% yield "
                     "mean less of the value sits in distant cash flows -- "
                     "but a high-yield equity basket also competes with bonds, "
                     "which cuts the other way."),
            Exposure("regulatory", 0.20,
                     "Diversified across sectors; no single rule is decisive."),
        ],
    ),
    "KO": ExposureSet(
        ticker="KO",
        thesis=(
            "Coca-Cola. Concentrate sold to a bottler network, plus brands. "
            "The classic quality compounder, and the question here is price, "
            "not quality. Price ~$99.19 against $86.59 on 6 August 2026 and a "
            "then-52-week range of $65.35-$90.92 -- so the current figure is "
            "ABOVE that range and comes from one undated source. VERIFY IT. "
            "Trailing diluted EPS ~$3.33, forward annual dividend $2.12 for a "
            "~2.14% yield. "
            "AT ~30x TRAILING EARNINGS THIS IS THE MOST EXPENSIVE THING IN "
            "PORTFOLIO A relative to its own history. Coca-Cola has typically "
            "traded 20-26x. A 6% earnings grower at 30x is the "
            "quality-at-any-price trap: the business is excellent, the "
            "dividend has risen for six decades, and the entry multiple still "
            "does most of the work on a ten-year return."
        ),
        exposures=[
            Exposure("ai_capex", 0.00,
                     "None. Nobody's capital budget buys Coca-Cola."),
            Exposure("consumer_spending", 0.35,
                     "Real but the most defensive form of it. A $2 beverage "
                     "is the last discretionary purchase a household cuts, "
                     "and emerging-market volume growth is the actual driver."),
            Exposure("rates_duration", 0.60,
                     "HIGH, and it is the main risk. A 30x multiple on a 6% "
                     "grower is a bond proxy: most of the value is in distant "
                     "cash flows, and a staple yielding 2.1% competes directly "
                     "with Treasuries at 4%+."),
            Exposure("regulatory", 0.30,
                     "Sugar taxes, labelling rules and GLP-1 drugs suppressing "
                     "calorie consumption. Slow-moving, not binary."),
            Exposure("commodity_cycle", 0.20,
                     "Sweetener, aluminium and PET input costs, largely "
                     "hedged and passed through over time."),
            Exposure("market_beta", 0.60,
                     "Low. The textbook defensive equity."),
        ],
    ),
    "EME": ExposureSet(
        ticker="EME",
        thesis=(
            "EMCOR Group. Mechanical and electrical construction plus a "
            "building-services segment, sold to commercial, institutional, "
            "healthcare, industrial and -- increasingly -- data-centre "
            "customers. THE ONLY NAME TO PASS ALL SEVEN TESTS of a screen "
            "across ~114 US-listed candidates for growth plus rising margins "
            "plus a sub-30x GAAP multiple plus beta under 1.3. "
            "Delaware-incorporated, verified from the 10-K cover page. "
            "FY2025 revenue $16.99B (+16.6%, organic +7.9%); Q3 2026 $5.54B "
            "(+28.8%, ORGANIC +25.5%). GAAP operating margin 7.0% -> 9.2% -> "
            "10.1%, and 9.8% in Q3 against 9.4% a year earlier. Stripping the "
            "$144.9M UK divestiture gain, FY2025 was 9.4% against FY2024's "
            "9.2% -- the rise holds either way. Price $634.85 (16 Nov 2026), "
            "~$29.0B cap, 21.7-23.8x trailing GAAP, 18.1x forward on company "
            "adjusted guidance. Beta 1.12-1.17 across four sources. "
            "IT PASSED THE TEST GE VERNOVA FAILED, which is why it is here. "
            "Nine-month CFO $1,086.6M against nine-month net income of "
            "$1,110M -- a ratio of 0.98, with the 10-Q attributing the rise "
            "'mainly to higher net income' and working capital a net DRAG "
            "over nine months. Compare GEV's $17.1B of trailing FCF against "
            "$3.7B for all of FY2025, funded by customer prepayments. Caveat: "
            "Q3 alone was helped by $359M of contract liabilities, so it is "
            "not spotless. "
            "AI EXPOSURE IS SIZED FROM DISCLOSURE, not asserted: data-centre "
            "remaining performance obligations are $8.74B of $18.57B total "
            "RPO -- 47%, more than doubled year over year and +13% "
            "sequentially. Data centres are roughly a third of YTD revenue "
            "and approaching half of construction revenue."
        ),
        exposures=[
            Exposure("ai_capex", 0.60,
                     "Well above GEV's 0.35, and the reason is structural. "
                     "EMCOR is PROJECT construction with no services annuity "
                     "on an installed base to cushion a pause -- GEV has $93B "
                     "of services backlog paid whether or not another data "
                     "centre is built, and EMCOR has nothing equivalent. Data "
                     "centre is 47% of RPO and ~1/3 of revenue. The offset is "
                     "genuine diversification into healthcare, institutional, "
                     "manufacturing and commercial HVAC work, which is why "
                     "this is 0.60 and not 1.0."),
            Exposure("financing_cost", 0.45,
                     "Customers finance multi-year construction programmes, "
                     "and a developer's cost of capital sets its build rate. "
                     "Note Comfort Systems -- a direct peer -- disclosed it is "
                     "'increasing credit scrutiny of newer data center "
                     "counterparties' and warned bookings could lighten. That "
                     "is a builder saying its customers' credit is worsening."),
            Exposure("commodity_cycle", 0.25,
                     "Copper, steel, switchgear and skilled electrical labour. "
                     "Real on a 10% operating margin, where a few points of "
                     "input cost is a large share of profit."),
            Exposure("regulatory", 0.20,
                     "Permitting, interconnection queues and local "
                     "data-centre siting politics determine when a project "
                     "starts, which is when EMCOR gets paid."),
            Exposure("consumer_spending", 0.10,
                     "Minimal. Commercial and institutional end markets, not "
                     "households."),
            Exposure("market_beta", 1.15,
                     "Four independent sources cluster at 1.12-1.17, which is "
                     "why this number is trustworthy where Powell "
                     "Industries' (0.82 to 2.38 across providers) was not."),
        ],
    ),
    "PLXS": ExposureSet(
        ticker="PLXS",
        thesis=(
            "Plexus Corp. Contract design and manufacturing for medical "
            "devices, semiconductor capital equipment, aerospace and defence. "
            "WISCONSIN-incorporated, verified from the 10-K cover page. "
            "Cleared six of seven screen tests across a 44-name "
            "semiconductor and hardware universe; the only failure is that "
            "its AI exposure cannot be SIZED because the company does not "
            "disclose one. "
            "FY2026 revenue $4.965B against $4.033B = +23.1%, and ORGANIC -- "
            "Plexus bought nothing, making it the only double-digit grower in "
            "that universe whose growth is not acquisition-fed, in a cycle "
            "where Sanmina's 79% was mostly ZT Systems, HPE's 34% was "
            "Juniper, Lattice's 118% included AMI and SiTime's 257% was TPD. "
            "Q4 FY2026 revenue $1.427B (+35%). GAAP operating margin 4.2% -> "
            "5.0% -> 5.3%, rising again to 6.0% in Q4. Price $208.73 (19 Nov "
            "2026), ~$5.6B cap, 28.2x trailing GAAP, ~22-24x on annualised Q1 "
            "FY2027 GAAP guidance. Beta 0.89 on two sources, 1.07-1.08 on a "
            "third, with 40+ years of trading history behind it. "
            "THE CRITICAL THING TO UNDERSTAND BEFORE BUYING IT: GROSS MARGIN "
            "IS 10.2%. This is a contract manufacturer, structurally. It "
            "satisfies 'rising margins' and emphatically not 'large margins' "
            "-- it would have failed the earlier 60%-gross-margin screen by "
            "fifty points. The operating leverage on a 10% gross margin is "
            "powerful in both directions: a 1-point move in input costs or "
            "pricing is a fifth of operating profit. "
            "AI EXPOSURE IS REAL BUT SECOND-DERIVATIVE AND UNSIZED: Industrial "
            "is 45% of Q3 revenue and grew 41.9%, and within it management "
            "names the semiconductor capital equipment subsector plus a new "
            "win building a battery energy storage system for data centres. "
            "Plexus builds other people's AI tools. It publishes no AI "
            "percentage, and that is the honest gap."
        ),
        exposures=[
            Exposure("ai_capex", 0.30,
                     "Indirect and second-derivative. Plexus manufactures "
                     "semiconductor capital equipment for the companies that "
                     "sell into the buildout, plus data-centre power gear. An "
                     "AI capex pause reaches it with a lag and through a "
                     "customer's order book, not directly. Set at 0.30 rather "
                     "than higher because Healthcare/Life Sciences (37%) and "
                     "Aerospace/Defence (18%) are more than half the company "
                     "and have no AI linkage at all."),
            Exposure("commodity_cycle", 0.30,
                     "Amplified by the thin margin. Components, freight and "
                     "tariffs pass through a 10.2% gross margin, so an input "
                     "shock that a software company would not notice is "
                     "material here."),
            Exposure("regulatory", 0.25,
                     "FDA quality systems for the medical-device work (37% of "
                     "revenue) and ITAR/defence-programme funding for "
                     "Aero/Defence (18%). Qualification barriers also cut the "
                     "other way: they are the moat."),
            Exposure("consumer_spending", 0.15,
                     "Low. Almost no consumer end market; the cyclicality "
                     "comes from customers' capital programmes."),
            Exposure("market_beta", 0.89,
                     "The LOWEST beta of anything that passed any test in "
                     "either screen. Two sources agree at 0.89 on 40+ years "
                     "of history, so it is a meaningful number rather than a "
                     "short-window artefact."),
        ],
    ),
    "VRSN": ExposureSet(
        ticker="VRSN",
        thesis=(
            "Verisign. Sole registry operator for .com and .net under "
            "contracts with ICANN and the US Commerce Department. Registrars "
            "pay a fixed fee per domain-year. The most consistent margin in "
            "the screened universe: gross margin 86.8 / 87.7 / 88.2 / 88.8%, "
            "operating margin 67.0 / 67.9 / 67.7 / 66.9% -- inside a 67-68.5% "
            "band for five consecutive years. FY2025 revenue $1,657M (+6.4%), "
            "Q3 2026 $443M (+5.7%). Price $306.45 (19 Nov 2026), ~$28B cap, "
            "33.1x trailing EPS of $9.29, dividend $3.24/yr for a 1.06% yield. "
            "THE FLAT MARGIN IS CONTRACTUAL, NOT STALLED -- which is the point "
            "of owning it. THE RISK IS NOT COMPETITIVE, IT IS POLITICAL: this "
            "is a government-granted monopoly on one contract, with "
            "price-increase caps set by agreement rather than by the market. "
            "There is no second business."
        ),
        exposures=[
            Exposure("ai_capex", 0.00,
                     "None. Domain registrations have no channel to data "
                     "centre construction in either direction."),
            Exposure("regulatory", 0.55,
                     "THE WHOLE RISK, and it is high. The .com registry "
                     "agreement is renewed with ICANN and reviewed by the "
                     "Commerce Department; permitted price increases are "
                     "capped by that agreement. A hostile review or a cap "
                     "freeze hits the only revenue line there is. Competitive "
                     "risk is near zero; political risk is not."),
            Exposure("consumer_spending", 0.20,
                     "Small-business and speculative domain renewals are "
                     "discretionary at the margin, though renewal rates have "
                     "held in past recessions."),
            Exposure("rates_duration", 0.45,
                     "33x trailing earnings on a 6% grower. The multiple, not "
                     "the business, is what a rate move repriccs."),
            Exposure("market_beta", 0.70,
                     "Low. Contractual revenue, no cyclicality in the demand "
                     "driver, and a dividend."),
        ],
    ),
    "MSCI": ExposureSet(
        ticker="MSCI",
        thesis=(
            "MSCI. Index licences (asset-based fees on fund AUM plus "
            "subscriptions), analytics, private-capital and sustainability "
            "data, sold to asset managers and owners on multi-year recurring "
            "contracts. Gross margin 82.3 / 82.0 / 82.4 / 82.9%, operating "
            "margin 54.8 / 53.5 / 54.7 / 56.3% -- flat-to-rising, with the "
            "March dip a recurring seasonal comp-expense quarter. FY2025 "
            "revenue +9.7%, Q3 2026 $892M (+12.5%). Price $656.72 (11 Nov "
            "2026), ~$46B cap, 34.2x trailing EPS of $18.92, dividend "
            "$8.20/yr for a 1.25% yield. "
            "THE NON-OBVIOUS RISK: a meaningful share of revenue is "
            "ASSET-BASED fees that scale with the AUM of funds tracking MSCI "
            "indices. A market drawdown therefore cuts REVENUE and the "
            "MULTIPLE at the same time. It is less defensive than a "
            "subscription business looks, and that is why market_beta is above "
            "1 here despite the recurring-revenue label."
        ),
        exposures=[
            Exposure("ai_capex", 0.00,
                     "None. Index and analytics licences are paid from asset "
                     "managers' operating budgets."),
            Exposure("market_beta", 1.05,
                     "Above 1, deliberately. Asset-based index fees are levered "
                     "to index LEVELS, so a drawdown hits the revenue line and "
                     "the multiple together -- the double-dip the recurring "
                     "label hides."),
            Exposure("rates_duration", 0.50,
                     "34x earnings. High-quality, but priced as such."),
            Exposure("regulatory", 0.25,
                     "EU sustainability-disclosure and benchmark regulation "
                     "cuts both ways: compliance burden on clients drives "
                     "demand for MSCI's data, while index-provider oversight "
                     "is a standing risk."),
            Exposure("market_volatility", 0.15,
                     "Mildly negative for revenue: volatility drives flows out "
                     "of the passive equity funds the asset-based fees track."),
        ],
    ),
    "FTNT": ExposureSet(
        ticker="FTNT",
        thesis=(
            "Fortinet. Network and endpoint security -- FortiGate appliances "
            "plus subscription security services -- sold to enterprise and SMB "
            "IT security budgets. The strongest fundamentals of the five "
            "screened names: gross margin 76.7 / 80.6 / 80.5 / 79.0%, GAAP "
            "operating margin 23.4 / 30.3 / 30.7 / 33.9%, rising annually AND "
            "across all four trailing quarters, on Q3 2026 revenue of $2,078M "
            "(+20.5%). "
            "TWO PROBLEMS. Price $132.94 on 19 Nov 2026 puts the market cap at "
            "~$97.7B -- the screen's ceiling was $100B, so headroom is now "
            "~2.4%, having been ~8% when the screen ran a week earlier. And "
            "roughly a third of revenue is PRODUCT: an appliance is a capital "
            "purchase, which is the budget type this portfolio is trying to "
            "reduce, even though security capex is among the last lines cut. "
            "43.2x trailing EPS of $3.07; no dividend."
        ),
        exposures=[
            Exposure("ai_capex", 0.25,
                     "LOW but not zero. Security appliances for data centres "
                     "ride some of the buildout, and ~1/3 of revenue is "
                     "hardware bought from a capital budget. Far below the "
                     "0.90-1.40 of the portfolio's existing AI names."),
            Exposure("enterprise_it", 0.75,
                     "The main driver. Enterprise and SMB security spend, "
                     "which is defended in a downturn but not immune -- "
                     "refresh cycles slip."),
            Exposure("rates_duration", 0.60,
                     "43x trailing on a decelerating grower. The highest "
                     "multiple risk of the five."),
            Exposure("saas_disintermediation", 0.10,
                     "Low. Priced per device and per protected seat of "
                     "infrastructure, not per human analyst, and AI adoption "
                     "expands the attack surface rather than shrinking it."),
            Exposure("market_beta", 1.15,
                     "Above market. It fell ~31% in late October and has since "
                     "rallied 5.9% in a day -- not a low-volatility holding."),
        ],
    ),
    "FFIV": ExposureSet(
        ticker="FFIV",
        thesis=(
            "F5. Application delivery controllers, load balancing, and "
            "application and API security, sold to enterprise and telco IT and "
            "security budgets. Gross margin 80.2 / 81.4 / 81.9% RISING, GAAP "
            "operating margin 23.4 / 24.8 / 23.9% FLAT, on FY2026 revenue of "
            "$3,417M (+11%) with PRODUCT revenue +23% in Q4. Price $321.04 (17 "
            "Nov 2026), ~$18.2B cap, 25.3x trailing EPS of $12.71, no dividend. "
            "WHY IT IS INTERESTING FOR THIS BOOK: direct AI bookings were "
            "~$100M of $3,417M in all of FY2026 -- about 3%. So AI is genuine "
            "UPSIDE here rather than the dependency the screen was built to "
            "avoid, and the multiple at 25x is the lowest of the five, which "
            "means the least to lose to compression. "
            "WATCH: operating margin slipped 90bp in FY2026. Inside a flat "
            "band, but the direction is the one thing the screen tests."
        ),
        exposures=[
            Exposure("ai_capex", 0.15,
                     "Minimal. ~3% of FY2026 bookings were AI-attributed. The "
                     "revenue base is enterprise application delivery, not "
                     "anyone's buildout."),
            Exposure("enterprise_it", 0.80,
                     "The driver. Application delivery and API security sit in "
                     "enterprise IT and security budgets; a hardware refresh "
                     "component makes it somewhat lumpier than pure software."),
            Exposure("rates_duration", 0.35,
                     "The LOWEST of the five. 25x trailing earnings leaves far "
                     "less multiple to lose than FTNT at 43x or DSGX at 44x."),
            Exposure("market_beta", 0.95,
                     "Roughly market. Mature, profitable, buying back stock."),
        ],
    ),
    "DSGX": ExposureSet(
        ticker="DSGX",
        domicile="CA",
        pays_dividend=False,
        thesis=(
            "Descartes Systems Group. Logistics network software -- customs "
            "and security filing, trade content, route planning, ecommerce "
            "shipping -- sold to shippers, carriers and customs brokers. "
            "Ontario-domiciled, NASDAQ-listed. The cleanest margin series in "
            "the screened software universe: gross margin 75.9 / 75.6 / 77.1 / "
            "77.9%, GAAP operating margin 24.9 / 27.8 / 30.2% and then pinned "
            "at ~33% for four consecutive quarters. FY2026 revenue +12.0%, Q2 "
            "FY2027 $201M (+11.7%). Price ~$94.70 (9 Nov 2026), ~$8.0B cap, "
            "43.7x trailing EPS of $2.15, no dividend. "
            "WHY THE REVENUE IS UNUSUALLY WELL-SHAPED: it scales with "
            "SHIPMENTS AND CUSTOMS DECLARATIONS, not with customer headcount "
            "and not with any capital budget. Automating customs brokerage IS "
            "the product, so AI agents are the business model rather than the "
            "threat. Goodwill is $1,026M against $1,619M of equity -- 63%, "
            "with no impairments across FY2024-26, which is conservative for a "
            "serial acquirer. "
            "DOMICILE: Canadian, and it pays no dividend, so the Roth "
            "withholding leak that disqualifies a European issuer does not "
            "apply. Canada also exempts IRAs under Article XXI. The cost of "
            "the foreign domicile here is unhedged CAD exposure and nothing "
            "else."
        ),
        exposures=[
            Exposure("ai_capex", 0.00,
                     "None. Revenue is per-shipment and per-declaration."),
            Exposure("regulatory", 0.40,
                     "Tariff and trade-regime policy is the direct driver, and "
                     "it cuts BOTH ways: more trade complexity means more "
                     "customs declarations to file, which is revenue. A "
                     "collapse in trade VOLUMES is the bad case, not a rise in "
                     "trade friction."),
            Exposure("consumer_spending", 0.30,
                     "Ecommerce parcel volumes and global goods trade. The "
                     "real cyclical exposure: shipments fall in a recession."),
            Exposure("rates_duration", 0.55,
                     "43.7x trailing earnings. High, and the main thing a rate "
                     "move would reprice."),
            Exposure("market_beta", 1.00,
                     "Market-like. An $8B mid-cap on a high multiple."),
        ],
    ),
    "NFLX": ExposureSet(
        ticker="NFLX",
        thesis=(
            "Netflix. Streaming subscriptions in ~190 countries, plus an "
            "ad-supported tier and a live-events push. "
            "THE FIRST THING TO KNOW IS THAT YOU CANNOT ANALYSE IT ON "
            "SUBSCRIBERS ANY MORE. Netflix announced in April 2024 that from "
            "Q1 2025 it would stop disclosing quarterly subscriber additions, "
            "and it dropped average revenue per user at the same time. "
            "Management's reason is defensible: with password-sharing "
            "conversions and a cheap ad tier, a $7.99 account and a $24.99 "
            "account stopped being the same unit, so counting them identically "
            "had become misleading. The consequence is still that the metric "
            "the market tracked for fifteen years is gone. The last official "
            "count was 269.6M at the end of March 2024. Investors were "
            "explicitly redirected to revenue and operating margin. "
            "AND THE MARGIN IS THE REAL STORY: operating margin went 17.8% in "
            "FY2022, 20.6% in FY2023, 26.7% in FY2024, 29.5% in FY2025, and "
            "31.3% on a trailing-twelve-month basis, on revenue compounding "
            "15-16%. TTM revenue $49.7B (+14.7%), operating income $15.6B. "
            "Q3 2026: revenue $12.87B (+12%), operating margin 34.6% against "
            "28.2% a year earlier, diluted EPS $0.87 against $0.59, and a "
            "RECORD $4.80B of buyback in the quarter. "
            "TWO THINGS NOT TO MISREAD. Q4 2026 is guided to a 26.0% operating "
            "margin, which looks like a collapse from 34.6% and is not: Q4 is "
            "seasonally the weakest quarter (22.2% in 2024, 24.5% in 2025), so "
            "26.0% is an improvement, and it carries ~120bp of drag from "
            "announced headcount reductions. And TTM reported net income of "
            "$14.77B is overstated -- Q1 2026 booked $5.28B of NET income on "
            "$3.96B of OPERATING income, a ~$1.3B non-operating item. "
            "Operating income taxed at ~15% implies clean TTM earnings nearer "
            "$13.2B. "
            "WHY IT MATTERS FOR THIS BOOK: ai_capex 0.00. Netflix's costs are "
            "PROGRAMMING, which is semi-fixed and discretionary, not a capital "
            "budget being deferred in lumps by four committees. It is the only "
            "name on this list with a genuine consumer-subscription annuity "
            "and no exposure to the AI capital cycle in either direction. "
            "Price ~$65.78 on a single third-party source -- VERIFY IT. That "
            "is consistent with ~4,211M shares (backed out of $3,664M of Q3 "
            "net income at $0.87 diluted), ~$277B of market cap and ~19x "
            "trailing reported earnings. The 10-for-1 split took effect 17 Nov "
            "2025 at ~$111, so the stock is down roughly 41% in a year."
        ),
        exposures=[
            Exposure(
                "ai_capex",
                0.00,
                "None, in either direction. The second name in this file with "
                "zero AI linkage, after CORT. Netflix buys compute like any "
                "large company but its revenue does not come out of anyone's "
                "AI capital budget and its costs are not set by GPU prices.",
            ),
            Exposure(
                "consumer_spending",
                0.45,
                "Discretionary, but the most defensible kind. Streaming is "
                "cheap entertainment that historically holds up in downturns, "
                "and the mechanism is churn rather than a cancelled order. The "
                "ad tier gives price-sensitive households somewhere to go DOWN "
                "to instead of out, which blunts this further.",
            ),
            Exposure(
                "ad_cycle",
                0.30,
                "The ad tier is real but still small -- FY2026 advertising "
                "revenue is around $2.7-3.0B against ~$50B of total revenue, "
                "roughly 6%, and the guidance was reportedly trimmed from ~$3B "
                "toward $2.7B. Growing fast enough that this exposure rises "
                "each year. Second name after GOOGL to carry it, which now "
                "matters because an advertising-recession scenario exists.",
            ),
            Exposure(
                "digital_services_tax",
                0.25,
                "Operates in ~190 countries and is a standing target for "
                "digital services taxes and local content quotas, especially "
                "in the EU. A margin tax rather than a demand shock.",
            ),
            Exposure(
                "rates_duration",
                0.55,
                "~19-21x earnings is not a demanding multiple, which caps "
                "this. But a subscription annuity is long-duration by "
                "construction and content is partly debt-funded.",
            ),
            Exposure(
                "market_beta",
                1.10,
                "Slightly above market. Mega-cap and profitable, but it has "
                "fallen ~41% in a year on guidance and ad-revenue "
                "disappointments, so it is not a low-volatility holding.",
            ),
        ],
    ),
    "VRT": ExposureSet(
        ticker="VRT",
        thesis=(
            "Vertiv. Data-centre power and thermal: UPS, busway, switchgear, "
            "and the liquid cooling that high-density AI racks require. Spun "
            "out of Emerson Network Power via SPAC in 2020. Q3 2026: revenue "
            "$4.31B (+61%, +55% organic), GAAP operating margin 22.8%, "
            "adjusted operating profit $1.09B (+83%), adjusted EPS $2.21. TTM "
            "revenue $13.12B (+35%), operating margin 20.1%, net income "
            "$2.10B. FY2026 guided to ~$14.65B. Backlog was $15.0B (+109%) as "
            "of Q2. Price $202.07 on 13 Nov 2026, ~385.1M shares, ~$77.8B cap, "
            "37.1x trailing earnings. "
            "TWO THINGS TO WEIGH. Management said it is 'not planning to share "
            "orders data going forward' -- a company in a boom withdrawing its "
            "own leading indicator, which removes the number that would have "
            "told you first when demand turned. And the stock went $240.51 on "
            "28 October, the day it beat and raised, to $202.07 by 13 "
            "November: -16% in two weeks on no news. That is what owning the "
            "purest version of this trade feels like."
        ),
        exposures=[
            Exposure(
                "ai_capex",
                1.10,
                "THE WHOLE POSITION. There is no second business here. Vertiv "
                "sells into the data-centre capital budget and essentially "
                "nothing else, which puts it level with NVDA and above AMD on "
                "this factor. Compare GEV at 0.35, where roughly half the "
                "backlog is services on installed turbines. Buying VRT is not "
                "diversifying an AI book, it is concentrating it.",
            ),
            Exposure(
                "rates_duration",
                0.70,
                "37x trailing earnings on a capital-goods order book. The "
                "earnings are real and present, which caps this below a "
                "pre-profit name, but the multiple assumes the ramp continues.",
            ),
            Exposure(
                "regulatory",
                0.25,
                "Data-centre siting and interconnection. State-level "
                "moratoriums and local permitting fights bite the builder's "
                "schedule, and Vertiv's revenue is that schedule.",
            ),
            Exposure(
                "financing_cost",
                0.45,
                "Hyperscalers self-fund, but the neoclouds and colocation "
                "developers that make up a growing share of the customer base "
                "are financed, and their cost of capital sets their build rate.",
            ),
            Exposure(
                "commodity_cycle",
                0.20,
                "Copper and steel in busway, switchgear and enclosures. Real "
                "but second-order against a 38% gross margin.",
            ),
            Exposure(
                "market_beta",
                1.55,
                "High. A momentum name with a 37x multiple and a single end "
                "market. The -16% fortnight after a beat is the evidence.",
            ),
        ],
    ),
    "SBGSY": ExposureSet(
        ticker="SBGSY",
        domicile="FR",
        pays_dividend=True,
        thesis=(
            "Schneider Electric, via the US ADR. Energy management (power "
            "distribution, 3-phase UPS under the APC brand, prefabricated "
            "data-centre modules, cooling) plus industrial automation. Q3 "
            "2026: record revenue ~EUR 11.5B, +17% organic. Energy Management "
            "is 84% of the group and grew 18.8% organic, driven by data "
            "centre, where growth was triple-digit for a third consecutive "
            "quarter. Industrial Automation grew only 8.1% to ~EUR 1.85B. "
            "FY2026 organic growth guidance raised to 12-14%. "
            "GENUINELY MORE DIVERSIFIED than Vertiv -- buildings, "
            "infrastructure, residential, industry and utilities are real end "
            "markets here, not a rounding error -- but data centre is the "
            "swing factor in the segment that is five-sixths of the company. "
            "ROTH-SPECIFIC COST, see the ai_capex and dividend notes: French "
            "withholding on the dividend is UNRECOVERABLE in this account."
        ),
        exposures=[
            Exposure(
                "ai_capex",
                0.45,
                "Higher than GEV's 0.35, not lower. Data centre is ~20-25% of "
                "group revenue and the dominant growth driver of the 84% "
                "segment, where it is compounding at triple digits. The offset "
                "is that Schneider carries a ~27x multiple against GEV's ~42x, "
                "so there is less multiple to lose, and no progress-payment "
                "cash flow dynamic to reverse.",
            ),
            Exposure(
                "rates_duration",
                0.40,
                "Mid. A ~27x multiple on a diversified industrial compounder "
                "with real current earnings.",
            ),
            Exposure(
                "consumer_spending",
                0.15,
                "Residential and light-commercial buildings. Small, and the "
                "only name on this list with any direct household link.",
            ),
            Exposure(
                "regulatory",
                0.25,
                "European energy-efficiency mandates cut the other way here -- "
                "they are a tailwind. Netted against data-centre siting and "
                "EU industrial policy, roughly ordinary exposure.",
            ),
            Exposure(
                "commodity_cycle",
                0.25,
                "Copper, aluminium, steel and electrical steel for "
                "transformers. A genuine input-cost exposure on a ~40% gross "
                "margin.",
            ),
            Exposure(
                "market_beta",
                1.00,
                "Market-like. EUR 130B+ of market cap, four end markets, a "
                "dividend, and a century of operating history. The lowest beta "
                "of the three electrification names.",
            ),
        ],
    ),
    "GEV": ExposureSet(
        ticker="GEV",
        thesis=(
            "GE Vernova. Spun out of GE in April 2024. Three segments: Power "
            "(gas turbines and the services book on ~7,000 installed units), "
            "Wind (onshore and offshore, the loss-maker), and Electrification "
            "(grid equipment, transformers, switchgear). Q3 2026: revenue "
            "$12.64B (+27%, +18% organic), operating income $1.39B for an 11.0% "
            "margin against 3.7% a year earlier, orders $29.3B (+96% organic), "
            "backlog ~$197B of which ~$104B equipment and ~$93B services. "
            "FY2026 guided to $46.5-47.5B of revenue, 13.5-14.5% adjusted "
            "EBITDA margin, $16-17B of free cash flow. Buyback authorization "
            "doubled to $20B; $1.6B repurchased in the quarter. "
            "TWO FIGURES IN THE FILINGS ARE TRAPS. (1) TTM GAAP net income is "
            "$10.37B, but ~$7.1B of it is non-recurring: a ~$4.5B pre-tax "
            "remeasurement gain on buying the remaining 50% of Prolec GE in "
            "Q1 2026, plus a $2.57B tax benefit in Q4 2025. GAAP EPS that "
            "quarter was $17.44 against $1.98 adjusted. (2) TTM free cash flow "
            "is $17.1B against $3.7B for the whole of FY2025 -- a 4.6x jump on "
            "17% revenue growth. Current liabilities exceed current assets by "
            "$11.8B, so the business is funded by customer progress payments on "
            "the order book. That inflow is real cash but it is not earnings, "
            "and it stops when order growth stops."
        ),
        exposures=[
            Exposure(
                "ai_capex",
                0.35,
                "REVISED DOWN from 0.55 against the company's own disclosure. "
                "Data centres were ~$1.4B of $29.3B of Q3 orders (4.8%) and "
                ">$6B year to date, and they are ~20% of Electrification's "
                "~100-customer base against 80% traditional utility and "
                "industrial. Of the ~$197B backlog, ~$93B (47%) is services on "
                "an already-installed base -- annuity revenue paid whether or "
                "not another data centre is built -- and Wind has no AI link "
                "at all. Even the gas turbine demand that IS load-driven sits "
                "on US load growth of which data centres are a third to a "
                "half, with the rest reshored manufacturing, transport and "
                "building electrification, and coal retirements needing "
                "replacement capacity. Revenue-weighted AI linkage is more "
                "like 15-20%. "
                "0.35 rather than 0.20 because the EQUITY is more AI-levered "
                "than the revenue: at ~42x annualized Q3 earnings the multiple "
                "prices continued order growth, and the $17.1B of trailing "
                "free cash flow is progress payments on a rising order book, "
                "so an order slowdown reverses the cash dynamic rather than "
                "merely slowing revenue. The beta is an elasticity on the "
                "share price, not a revenue share.",
            ),
            Exposure(
                "regulatory",
                0.45,
                "High, and it is the Wind segment. Offshore permitting, "
                "production and investment tax credits, and interconnection "
                "queues have whipsawed this business into losses. Policy is a "
                "first-order driver here, not background noise.",
            ),
            Exposure(
                "financing_cost",
                0.40,
                "Customers are utilities and independent power producers "
                "financing multi-billion-dollar projects. Higher rates delay "
                "final investment decisions, which shows up as orders not "
                "booked rather than as revenue lost.",
            ),
            Exposure(
                "rates_duration",
                0.50,
                "Earnings are present and growing, which caps this. But the "
                "stock is ~42x annualized Q3 earnings, and the thesis is a "
                "margin ramp years out, so a rate move still compresses it.",
            ),
            Exposure(
                "commodity_cycle",
                0.30,
                "Input costs -- steel, copper, castings -- and, on the demand "
                "side, gas prices setting the economics of gas generation "
                "against alternatives.",
            ),
            Exposure(
                "market_beta",
                1.30,
                "Above 1. Capital goods with a high multiple and a cyclical "
                "order book. The equity has been volatile since the spin.",
            ),
        ],
    ),
    "CORT": ExposureSet(
        ticker="CORT",
        thesis=(
            "Cortisol modulation. Korlym plus its authorized generic treats "
            "Cushing's syndrome; Lifyorli (relacorilant) was approved March "
            "2026 for platinum-resistant ovarian cancer, more than three "
            "months early. Q3 2026: revenue $340.5M (+64% YoY) — Korlym "
            "$249.1M, Lifyorli $91.4M — and net income $126.8M against $19.7M "
            "a year earlier. FY2026 guided $1.1-1.2B. Management targets $2B+ "
            "of Cushing's revenue by the end of the decade, $3-5B if "
            "relacorilant is approved for it. NOTE THE DATE: relacorilant's "
            "Cushing's PDUFA is 17 December 2026, after an earlier complete "
            "response letter, with labeling around a liver-injury signal "
            "unresolved."
        ),
        exposures=[
            Exposure(
                "clinical_regulatory",
                0.85,
                "A dated binary event 32 days out. The earlier CRL and the "
                "unresolved liver-injury labeling question mean this is not a "
                "formality. Approval unlocks the $3-5B case; rejection leaves a "
                "still-profitable company growing 64% on two approved drugs.",
            ),
            Exposure(
                "rates_duration",
                0.45,
                "Low for a biotech, because the earnings are real and present — "
                "$126.8M of net income in the quarter, not a pipeline promise.",
            ),
            Exposure(
                "regulatory",
                0.30,
                "Drug pricing policy and the authorized-generic dynamic on "
                "Korlym. Ordinary pharma exposure.",
            ),
            Exposure(
                "ai_capex",
                0.00,
                "None. This is the first candidate in this file with zero "
                "connection to AI capital spending in either direction.",
            ),
            Exposure(
                "market_beta",
                0.75,
                "Below 1. Cushing's patients are treated regardless of the "
                "index, and the revenue is reimbursed rather than discretionary.",
            ),
        ],
    ),
    "LNG": ExposureSet(
        ticker="LNG",
        thesis=(
            "Cheniere Energy. LNG liquefaction and export from Sabine Pass and "
            "Corpus Christi, sold mostly on long-term take-or-pay contracts "
            "where the fixed fee is paid whether or not the cargo lifts. Q3 "
            "2026: adjusted EBITDA ~$1.9B, distributable cash flow ~$1.2B, net "
            "income ~$1.2B, a record 188 cargoes (+17% YoY). FY2026 EBITDA "
            "guidance RAISED a third consecutive time to $8.75-9.25B, DCF to "
            "$6.05-6.55B. Dividend raised over 12% to $0.625 quarterly, with a "
            "buyback authorization above $10B."
        ),
        exposures=[
            Exposure(
                "commodity_cycle",
                0.45,
                "The real risk, and it is a SUPPLY story. Qatar's expansion and "
                "a wave of US projects add global liquefaction capacity through "
                "2028, compressing spreads on uncontracted volumes. The "
                "contracted book is insulated — the fixed fee is paid "
                "regardless — so this bites the marginal cargo, not the base.",
            ),
            Exposure(
                "financing_cost",
                0.40,
                "A levered infrastructure business, but term-financed against "
                "contracted cash flows rather than funding capex out of "
                "spot revenue. Management targets ~7x capex/EBITDA and 10% "
                "unlevered contracted returns.",
            ),
            Exposure(
                "regulatory",
                0.40,
                "FERC and DOE export authorizations, environmental permitting. "
                "Slow-moving, and the same barriers are why a competitor cannot "
                "simply build a terminal.",
            ),
            Exposure(
                "rates_duration",
                0.35,
                "Low. Cash flows are contracted and near-term, returned through "
                "a growing dividend and large buybacks rather than promised.",
            ),
            Exposure(
                "ai_capex",
                0.10,
                "Small and POSITIVE in direction: data center power demand is "
                "lifting US gas consumption. Real but second-order next to the "
                "export contracts.",
            ),
            Exposure(
                "market_beta",
                0.75,
                "Below 1. Contracted take-or-pay revenue does not track the "
                "equity market.",
            ),
        ],
    ),
    "CRDO": ExposureSet(
        ticker="CRDO",
        thesis=(
            "Credo Technology. High-speed connectivity for AI data centers — "
            "active electrical cables, SerDes IP, retimers — with roughly 93% "
            "share of the AEC niche. Q1 FY2027: revenue ~$479M (+115% YoY, "
            "+10% sequential), Q2 guided $525-535M, FY2027 guided to grow more "
            "than 85%. THE RISK IS NAMEABLE: the top four customers were 84% of "
            "Q1 revenue (33%, 28%, 13%, 10%), and none is bound by a long-term "
            "purchase commitment."
        ),
        exposures=[
            Exposure(
                "ai_capex",
                1.05,
                "Sells into the interconnect layer of AI data center builds. "
                "Above full pass-through on operating leverage.",
            ),
            Exposure(
                "rates_duration",
                1.00,
                "High multiple on hypergrowth earnings. Long duration.",
            ),
            Exposure(
                "china_policy",
                0.30,
                "Components for AI infrastructure sit inside the export-control "
                "perimeter, though less directly than an accelerator.",
            ),
            Exposure(
                "market_volatility",
                0.35,
                "It has already fallen 30% once on a single print. Concentrated "
                "revenue plus a rich multiple makes for violent repricing.",
            ),
            Exposure(
                "market_beta",
                1.50,
                "High-beta small cap in the most crowded theme in the market.",
            ),
        ],
    ),
    "CRWV": ExposureSet(
        ticker="CRWV",
        thesis=(
            "GPU cloud. Buys NVIDIA accelerators with borrowed money and rents "
            "them on contract. Q3 2026: revenue $3,661M (+168% YoY), backlog "
            "$132.5B, FY2026 guided $13-13.3B. Adjusted operating income $379M "
            "beat guidance of $200-260M. But capex was $14,511M in the quarter "
            "— 396% of revenue — interest expense $846M (23% of revenue) "
            "guided to $1.05-1.15B in Q4, and the GAAP net loss widened to "
            "$709M from $110M a year earlier. Only 26% of the backlog converts "
            "within 24 months."
        ),
        exposures=[
            Exposure(
                "ai_capex",
                1.40,
                "The highest loading in this file. CoreWeave does not merely "
                "sell into AI capex — it IS AI capex, financed with debt. "
                "Capex at 396% of revenue in a single quarter is a leveraged "
                "bet that demand for rented compute persists long enough to "
                "repay it.",
            ),
            Exposure(
                "financing_cost",
                1.30,
                "THE position risk, and the reason the factor was added. "
                "Interest is already 23% of revenue and guided higher. "
                "Annualized $3.4B of interest implies roughly $31-38B of debt "
                "at 9-11%. The obligations are fixed; GPU rental rates are not, "
                "and they fall as each new generation ships. Any tightening of "
                "credit, or a single missed refinancing window, is existential "
                "rather than merely expensive.",
            ),
            Exposure(
                "rates_duration",
                1.15,
                "Separate from financing_cost and stacked on top of it. The "
                "equity is a long-duration claim on the residual after debt "
                "service, which is the most rate-sensitive position in a "
                "capital structure.",
            ),
            Exposure(
                "market_volatility",
                0.70,
                "High. A company that must continuously raise debt and equity "
                "to fund capex depends on markets staying open. Volatility "
                "closes the window precisely when the next tranche is due.",
            ),
            Exposure(
                "china_policy",
                0.15,
                "Indirect. Export controls affect GPU supply and pricing, but "
                "CoreWeave sells compute in permitted jurisdictions.",
            ),
            Exposure(
                "market_beta",
                1.75,
                "Among the highest in the file. Leveraged, recently public, "
                "narrative-sensitive.",
            ),
        ],
    ),
    "MU": ExposureSet(
        ticker="MU",
        thesis=(
            "DRAM, NAND and — the reason anyone cares now — HBM for AI "
            "accelerators. FQ4 FY2026 (ended 3 Sept): revenue $54.2B (+379% "
            "YoY), gross margin 87%, adjusted EPS $33.42. FY2026: revenue "
            "$133.2B (+256%), gross margin 81.1% against ABOUT 40% in FY2025. "
            "FQ1 FY2027 guided to $61.5B revenue, 86.25% gross margin, $38.15 "
            "adjusted EPS. Cloud Memory (including HBM) $16.3B, +18% "
            "sequentially, with most of calendar 2027 HBM bit supply already "
            "contracted at significantly higher prices. Capex $27.37B in "
            "FY2026 and guided higher for FY2027. Price $798.44 on 12 Nov 2026."
        ),
        exposures=[
            Exposure(
                "memory_cycle",
                1.25,
                "THE WHOLE POSITION, and the reason the factor was added. "
                "UPDATE 19 Nov 2026: the single strongest piece of evidence "
                "for this exposure now comes from OUTSIDE Micron. Sandisk -- "
                "pure-play NAND, no DRAM, no HBM, in a SIX-supplier market -- "
                "grew revenue 378% YoY with an 85.0% gross margin in the same "
                "window Micron grew 379% with 87.0%. If HBM and the AI mix "
                "were doing the work, the three-player DRAM oligopoly would be "
                "crushing the fragmented NAND market. It is not. The "
                "worst-structured memory market on earth is matching the best "
                "one, which means a SHORTAGE is doing the work, not a "
                "structural re-rating. That is the bear case stated with a "
                "control group. An "
                "87% gross margin in a commodity industry whose long-run "
                "mid-cycle margin is 25-35% is not a new normal; it is a peak "
                "with a date on it. Memory has all five boom ingredients — "
                "fungible product, fixed short-run capacity, inelastic demand, "
                "extreme operating leverage, spot pricing — which is exactly "
                "why margins went from 40% to 81% in one year and exactly why "
                "they will go back. The $27.37B of FY2026 capex, guided higher "
                "still, IS the mechanism of reversal: it arrives as supply in "
                "2028-29. Above full pass-through because operating leverage "
                "amplifies the move in both directions.",
            ),
            Exposure(
                "ai_capex",
                1.00,
                "HBM is sold into accelerator bills of materials, so demand is "
                "the AI buildout. Partially mitigated by multi-year contracted "
                "pricing — most of CY2027 HBM is already committed — which is "
                "a genuine difference from spot DRAM and the strongest part of "
                "the structural case.",
            ),
            Exposure(
                "china_policy",
                0.50,
                "Memory export licensing, plus the separate and underrated "
                "threat of Chinese domestic capacity (CXMT) entering "
                "commodity DRAM with state funding and no return requirement.",
            ),
            Exposure(
                "rates_duration",
                0.25,
                "GENUINELY LOW, and the number most likely to be misread. "
                "Almost all of Micron's present value sits in the next two or "
                "three years rather than in 2040, so a discount-rate shock "
                "barely touches it. That is a statement about WHEN the value "
                "is, not about whether it is safe — the risk here is the "
                "commodity cycle, not the yield curve.",
            ),
            Exposure(
                "market_volatility",
                0.20,
                "Modest. The equity is volatile, but the business does not "
                "depend on markets staying open: it is funding capex from "
                "enormous current cash flow, not from issuance.",
            ),
            Exposure(
                "semi_rd",
                0.10,
                "A consumer of EDA, not a seller. Minor.",
            ),
            Exposure(
                "market_beta",
                1.55,
                "Among the highest-beta large caps. Memory equities have "
                "historically drawn down 60-80% peak to trough across a full "
                "cycle, with revenue still positive throughout.",
            ),
        ],
    ),
    "NVDA": ExposureSet(
        ticker="NVDA",
        thesis=(
            "The AI accelerator standard, and CUDA is the moat rather than the "
            "silicon. Q2 FY2027: revenue $96.22B (+106% YoY), data center "
            "$89.0B (+117%). Q3 guided to $108B +/-2% at 74% gross margin, "
            "EXPLICITLY excluding all China data center compute. SOLD from this "
            "book on 12 Nov 2026 when the written tripwire fired on Huang's "
            "resignation. Held here to monitor the re-entry conditions, not as "
            "a candidate."
        ),
        exposures=[
            Exposure(
                "ai_capex",
                1.10,
                "Above full pass-through. It sells the single most expensive "
                "line item in the AI buildout, with operating leverage that "
                "amplifies the factor in both directions.",
            ),
            Exposure(
                "china_policy",
                0.40,
                "LOWER than it looks, and this is the counterintuitive part. "
                "The $108B guide already excludes all China data center "
                "revenue, so the loss is realized rather than pending. China "
                "is now upside optionality. The residual exposure is the "
                "regime tightening further on allied jurisdictions.",
            ),
            Exposure(
                "regulatory",
                0.70,
                "Elevated sharply after the resignation. Bipartisan calls for a "
                "federal probe, Warren and Coons demanding record preservation, "
                "and the Chip Security Act and AI Overwatch Act moving through "
                "the NDAA. The company lost its most effective lobbyist against "
                "export controls and gained an investigation in the same week.",
            ),
            Exposure(
                "rates_duration",
                0.65,
                "Enormous current earnings relative to the multiple, which "
                "keeps duration below the pre-profit names despite the growth.",
            ),
            Exposure(
                "semi_rd",
                0.20,
                "A heavy consumer of EDA rather than a seller. An industry R&D "
                "recession would ease competition and slow its own roadmap.",
            ),
            Exposure("market_beta", 1.45, "The highest-weight stock in the index complex."),
        ],
    ),
    "IONQ": ExposureSet(
        ticker="IONQ",
        thesis=(
            "Trapped-ion quantum computing, now with a semiconductor "
            "manufacturing arm after the SkyWater acquisition. Q3 2026: revenue "
            "$173.8M (+336% YoY), of which the platform business was $90.3M. "
            "RPO ~$1.2B. FY2026 guided $505-515M. READ THE PROFIT LINE "
            "CAREFULLY: GAAP net income of ~$564M (EPS $1.42) includes an $896M "
            "NON-CASH gain from marking warrant liabilities to market. The "
            "operating loss was ~$433M for the quarter and nine-month operating "
            "cash flow was about -$570M."
        ),
        exposures=[
            Exposure(
                "gov_appropriation",
                0.60,
                "National labs, defense research and allied-government "
                "contracts are the bulk of credible near-term quantum demand. "
                "Commercial production use remains thin.",
            ),
            Exposure(
                "ai_capex",
                0.30,
                "Partially coupled. Quantum sits in the same speculative "
                "research budgets that AI enthusiasm inflated, so sentiment "
                "transmits even though the technology does not compete.",
            ),
            Exposure(
                "rates_duration",
                1.35,
                "The highest in this file, and deservedly. Burning ~$570M of "
                "operating cash over nine months against a commercial payoff "
                "that is years away means essentially all value is terminal "
                "value. This is the definition of maximum duration, and it is "
                "why a rate shock hurts speculative technology hardest.",
            ),
            Exposure(
                "market_volatility",
                0.55,
                "Positive and high. A pre-commercial company funded by equity "
                "issuance depends on markets staying open — it raised ~$2B in "
                "October. Volatility closes that window precisely when cash is "
                "needed.",
            ),
            Exposure("market_beta", 1.80, "The highest beta in the file. Narrative-driven."),
        ],
    ),
    "CBRS": ExposureSet(
        ticker="CBRS",
        thesis=(
            "Wafer-scale inference accelerators. The engineering "
            "differentiation on latency is genuine. REWRITTEN 18 Nov 2026 "
            "after the Q3 print: the earlier entry said 'pre-profit' and put "
            "UAE concentration at ~43%, and both were wrong. "
            "IPO 14 May 2026 at $185, popped 68% to ~$311, traded $108.72 on "
            "13 Nov -- -41% from the IPO price, ~-65% from the peak, ~$28B of "
            "market cap against ~$48B at listing. "
            "ON PROFITABILITY: FY2025 reported net income of +$237.8M on "
            "$510M of revenue, and that is not profit. Operating income was "
            "NEGATIVE $145.3M. The gap is ~$390M of non-operating gains, "
            "almost all in Q2 2025 (+$309.5M net against a $57.2M operating "
            "loss) -- a pre-IPO fair-value mark on preferred and warrant "
            "liabilities, an accounting entry rather than cash earned. "
            "Cerebras has never had a profitable year on the operating line. "
            "Nine months of 2026: revenue $584.3M, operating income -$716.3M. "
            "ON THE GROSS MARGIN, which is the real finding: 44.6% in Q1 "
            "2026, 14.2% in Q2, 20.0% in Q3. It halved. The cause is a mix "
            "shift -- Q3 cloud services revenue rose 265% to $142M while "
            "direct hardware system sales FELL 29% to $69M. "
            "READ THAT CORRECTLY: falling hardware REVENUE is not falling "
            "hardware PRODUCTION. The WSE-3 is in production and shipping more "
            "silicon per rack than ever -- the CS-4 system launched August 2026 "
            "packs THREE overclocked WSE-3 Turbo wafers into one rack, and "
            "265% cloud growth requires more installed wafers, not fewer. What "
            "changed is who owns them. Selling a system books revenue once at "
            "a ~40-45% hardware margin and leaves the customer holding the "
            "depreciation; renting compute on a fleet you own books revenue "
            "over years while YOU carry the depreciation through COGS, which "
            "compresses gross margin until utilization catches up. The margin "
            "collapse is a revenue-recognition and asset-ownership change, not "
            "evidence the product got worse. Whether it REVERSES depends on "
            "utilization and on what Cerebras charges per MW, which is the "
            "number to find in the filings. "
            "Cerebras is converting itself from a chip vendor into a cloud "
            "operator, "
            "absorbing depreciation on its own fleet, and has taken on debt to "
            "do it (~$75M/yr of interest expense against zero pre-IPO). That "
            "makes it a neocloud, the most leveraged link in the AI capital "
            "chain. "
            "ON CONCENTRATION: it rotated, it did not fall. G42 went from 85% "
            "of 2024 revenue to 24% of 2025, but MBZUAI -- also Abu Dhabi -- "
            "was 62% of 2025, so the two together were ~86%. By Q3 2026 it was "
            "MBZUAI ~38% plus OpenAI ~34%: ~72% in two names. "
            "Q3 revenue $210.8M (+55%), core revenue $230.9M (+70%), GAAP net "
            "loss $161M, core net income ~$30M, the difference being stock "
            "compensation. FY2026 core revenue guided $940-960M; management "
            "expects revenue to triple in 2027. Backlog ~$26B, including a "
            "750MW OpenAI agreement valued above $20B -- which makes the "
            "backlog a CREDIT question about OpenAI, not a demand question. "
            "ON THE AWS RELATIONSHIP, which is more substantial than a "
            "marketplace listing and also more double-edged: it is "
            "DISAGGREGATED INFERENCE. Announced March 2026, definitive "
            "agreement June 2026. AWS deploys CS-3 systems inside AWS data "
            "centres, offered through Bedrock, with TRAINIUM 3 doing the "
            "PREFILL and the CS-3 doing the DECODE. Those two halves have "
            "opposite hardware requirements: prefill processes the whole "
            "prompt at once and is compute-bound, which suits cheap parallel "
            "FLOPs; decode emits one token at a time and must re-read the "
            "model's weights for each one, so it is memory-bandwidth-bound. "
            "The WSE-3 holds weights in ~44GB of on-die SRAM at ~21 PB/s "
            "against an H100's ~3.35 TB/s of HBM, so Amazon rents Cerebras "
            "for the half where its own silicon is bandwidth-starved. Cerebras "
            "is not displacing Trainium; it is being bolted onto it. "
            "THE TERMS CUT THE OTHER WAY, THOUGH. Per the 10-Q the agreement "
            "carries an initial multi-year LEASE of Cerebras systems, options "
            "for future procurement, pricing commitments, exclusivity, minimum "
            "manufacturing capacity guarantees, and -- in the filing's own "
            "words -- 'certain other protections in favor of Amazon'. "
            "Exclusivity and capacity floors running toward the CUSTOMER is a "
            "counterparty with leverage, not a partner on equal footing, and "
            "Cerebras separately warns that Amazon 'may represent a material "
            "percentage of our revenue'. So AWS is a step away from "
            "sovereign-adjacent concentration and simultaneously the third "
            "rotation of the same concentration problem. Terms undisclosed. "
            "ON THE ROADMAP: there is no WSE-4. The CS-4 is an overclock of "
            "the same 5nm WSE-3 silicon launched in March 2024, now in its "
            "third year, against competitors shipping a new architecture "
            "roughly annually. A systems-level upgrade on old silicon is a "
            "cheaper way to add performance and also a sign of where the "
            "engineering budget is going. WSE-4 is expected no earlier than "
            "2027 and was unannounced as of September 2026."
        ),
        exposures=[
            Exposure(
                "ai_capex",
                1.30,
                "Above full pass-through. Revenue is 100% dependent on new AI "
                "capacity being built AND energized, with no other segment to "
                "cushion a pause. A pure-play with operating leverage amplifies "
                "the factor rather than tracking it.",
            ),
            Exposure(
                "china_policy",
                0.45,
                "Accelerator export regime applies, and the counterparty "
                "concentration sits inside the same review process. CORRECTED: "
                "the Abu Dhabi share is far higher than the ~43% this basis "
                "once claimed. MBZUAI was 62% of FY2025 revenue and G42 24%, "
                "about 86% between two related entities, and G42 is also an "
                "investor. By Q3 2026 MBZUAI was ~38%. Sovereign-adjacent "
                "demand from one emirate, reviewable by CFIUS and the export "
                "regime, is a political exposure wearing a customer's clothes.",
            ),
            Exposure(
                "rates_duration",
                1.20,
                "No operating profit in any year. Essentially all value is "
                "terminal value, which is the definition of maximum duration.",
            ),
            Exposure(
                "financing_cost",
                0.95,
                "ADDED 18 Nov 2026. Cerebras is becoming a cloud operator, not "
                "just a chip vendor: Q3 cloud revenue +265% to $142M while "
                "hardware sales fell 29%, gross margin halved to 20%, and "
                "interest expense is now ~$75M/yr against zero before the IPO. "
                "Owning the fleet means funding the fleet. That puts it in the "
                "neocloud layer, where floating-rate paper is secured on "
                "depreciating accelerators -- and its largest forward "
                "counterparty, OpenAI, is itself not cash-flow positive. The "
                "~$26B backlog is only worth what the counterparties can pay. "
                "Amazon is the exception that proves the rule: it can pay, and "
                "the price of having it as a customer was exclusivity and "
                "minimum capacity guarantees in ITS favour.",
            ),
            Exposure("market_beta", 1.60, "Recent IPO, thin float, lockup supply still clearing. Already -65% from its post-IPO peak."),
        ],
    ),
    "RKLB": ExposureSet(
        ticker="RKLB",
        thesis=(
            "Small-launch operator (Electron) plus a larger Space Systems "
            "components business, with medium-lift Neutron in development. "
            "Q3 2026: revenue $267.8M +73% YoY, record backlog $3.57B +52% "
            "sequentially, 117 launches booked. Neutron slipped to 2027 at the "
            "earliest, and the GAAP loss widened to $79.7M from $18.3M."
        ),
        exposures=[
            Exposure(
                "gov_appropriation",
                0.65,
                "NASA, Space Force and defense programs are the anchor demand, "
                "alongside commercial constellation operators. This is the "
                "FIRST candidate in this file whose primary demand driver is "
                "not AI — which is precisely what the book is missing.",
            ),
            Exposure(
                "ai_capex",
                0.10,
                "Near-zero direct linkage. Some satellite demand traces back to "
                "data infrastructure, but launch cadence is set by constellation "
                "schedules and government programs, not by hyperscaler capital "
                "budgets.",
            ),
            Exposure(
                "rates_duration",
                0.95,
                "Pre-profit with a widening loss, and Neutron — the entire "
                "medium-lift thesis — is a 2027+ event. Nearly all value is "
                "terminal value, which is maximum duration.",
            ),
            Exposure(
                "regulatory",
                0.25,
                "FAA launch licensing, range access, orbital debris rules. Real "
                "but routine for an established operator.",
            ),
            Exposure("market_beta", 1.50, "Pre-profit small cap; amplifies the tape sharply."),
        ],
    ),
    # -- Ballast candidates -------------------------------------------------
    # Screened on the OPPOSITE properties to everything above: profitable now,
    # cash-generative now, modest duration, low beta, and a demand driver with
    # no connection to AI. These are structurally boring, and the boringness
    # is the entire function.
    "CME": ExposureSet(
        ticker="CME",
        thesis=(
            "Derivatives exchange and clearing house. Earns a fee per contract "
            "traded across rates, equities, FX, energy, metals and agriculture. "
            "Q3 2026: record revenue $1.74B (+13%), ADV 29.4M contracts (+16%), "
            "double-digit growth in all six asset classes. Market data revenue "
            "$243M, its 34th consecutive quarter of growth. Q1 2026 set an ADV "
            "record of 36.2M (+22%) during a volatile quarter. Dividend yield "
            "roughly 3.9% at $316."
        ),
        exposures=[
            Exposure(
                "market_volatility",
                -0.70,
                "THE REASON TO OWN IT. Revenue is a toll per contract traded, "
                "and volume spikes when markets are frightened. Q1 2026 proved "
                "it: record ADV +22% in a volatile quarter. This is the only "
                "negative volatility loading available in this file, and the "
                "book's single worst scenario is a broad drawdown.",
            ),
            Exposure(
                "market_beta",
                0.55,
                "The STOCK still falls in a selloff — ballast is not a hedge. "
                "But it falls roughly half as hard as the book does, and the "
                "earnings move the other way, which is the combination that "
                "actually dampens a drawdown.",
            ),
            Exposure(
                "rates_duration",
                0.30,
                "Lowest duration of any name considered. Profits are real, "
                "near-term and largely returned as dividends and buybacks, so "
                "little value sits in distant cash flows for a discount rate to "
                "destroy.",
            ),
            Exposure(
                "regulatory",
                0.35,
                "CFTC oversight, clearing-capital rules, position limits, and "
                "periodic political interest in a transaction tax. Real, slow-"
                "moving, and the same barriers are why a new exchange cannot "
                "simply appear.",
            ),
            Exposure("ai_capex", 0.00, "No connection. Volume is driven by hedging need."),
        ],
    ),
    "V": ExposureSet(
        ticker="V",
        thesis=(
            "A toll on global card payment volume. Visa does not lend or carry "
            "credit risk; it runs the network and takes a fee per transaction. "
            "FY2026 (ended 30 Sept): net revenue $45.9B (+15%, +14% constant "
            "currency), payments volume +9% cc, cross-border volume +15% ex "
            "intra-Europe, GAAP EPS $12.32 (+21%), non-GAAP $13.27. The moat "
            "is a two-sided network effect: merchants accept it because "
            "cardholders carry it, and vice versa, which is close to "
            "impossible to rebuild from scratch."
        ),
        exposures=[
            Exposure(
                "consumer_spending",
                0.75,
                "The business IS a percentage of consumption. Payments volume "
                "+9% and cross-border +15% in FY2026 are the revenue line, not "
                "a proxy for it. Cross-border carries the highest take rate, "
                "which makes international travel the swing factor.",
            ),
            Exposure(
                "regulatory",
                0.65,
                "The largest risk by some distance, and the reason this is not "
                "a sleep-easy holding. Interchange fee caps, the proposed "
                "Credit Card Competition Act, and ongoing antitrust attention "
                "to network routing all attack the take rate directly. A "
                "legislated fee cap would hit revenue without touching volume.",
            ),
            Exposure(
                "market_beta",
                0.95,
                "Large-cap, lower volatility than the tech complex, but it "
                "still trades with the index.",
            ),
            Exposure(
                "rates_duration",
                0.55,
                "Moderate. Earnings are real and present rather than promised, "
                "so duration is well below NOW or SNPS — but the multiple is "
                "not cheap and this is NOT a low-duration asset. Visa is a "
                "quality compounder, not ballast.",
            ),
            Exposure(
                "market_volatility",
                0.10,
                "Slight. Consumers spend marginally less when frightened, but "
                "the effect is small next to the volume trend.",
            ),
            Exposure("ai_capex", 0.00, "No linkage. Volume is driven by consumption."),
        ],
    ),
    "WM": ExposureSet(
        ticker="WM",
        thesis=(
            "Solid waste collection and disposal. The moat is permitted "
            "landfill capacity, which is close to impossible to replicate "
            "because new permits are rarely granted, combined with route "
            "density that makes a competing truck uneconomic. Q3 2026: revenue "
            "+6.3% on core pricing +5.8%. FY2026 FCF guided $3.75-3.85B at the "
            "high end, EBITDA $8.15-8.25B."
        ),
        exposures=[
            Exposure(
                "market_beta",
                0.70,
                "Demand is the most inelastic there is — waste is generated "
                "whether or not the economy is growing. The cyclical part is "
                "construction and industrial volumes, not households.",
            ),
            Exposure(
                "rates_duration",
                0.45,
                "Steady contracted cash flows, but the multiple is not cheap "
                "and the ~1.5% yield leaves limited cushion if pricing power "
                "fades. Lower duration than the book, not dramatically so.",
            ),
            Exposure(
                "gov_appropriation",
                0.15,
                "Municipal collection contracts are government revenue, but "
                "they are essential-service budgets rather than discretionary "
                "appropriations. Low exposure.",
            ),
            Exposure(
                "regulatory",
                0.30,
                "Environmental rules cut both ways: compliance is a cost, and "
                "it is also exactly why nobody can open a competing landfill.",
            ),
            Exposure(
                "market_volatility",
                0.10,
                "Near-zero. Nothing about contracted waste collection responds "
                "to market volatility.",
            ),
            Exposure("ai_capex", 0.05, "Negligible; some data-center construction waste."),
        ],
    ),
    "PGR": ExposureSet(
        ticker="PGR",
        thesis=(
            "Auto insurer with a data and pricing advantage. Invests a $99.2B "
            "float at a 4.3% recurring book yield, 3.6-year duration. WARNING: "
            "the underwriting cycle is turning against it. Combined ratio drifted "
            "from 87.3 in Q2 2026 to 88.7 in Q3; the clean ratio worsened ~4 "
            "points YoY; premium per policy is FALLING; and written premium "
            "growth slowed to 6% in H1 2026 from 15% in H1 2025."
        ),
        exposures=[
            Exposure(
                "rates_duration",
                -0.35,
                "NEGATIVE, and the structural reason to look here. An insurer "
                "reinvests its float at prevailing yields, so higher rates "
                "raise earnings over time — the opposite of every other "
                "position in the book. Caveat: short-run mark-to-market still "
                "hurts (Q3 2026 total portfolio return was -1.5% on Treasury "
                "moves). The negative loading is right for a ten-year horizon "
                "and wrong for a quarter.",
            ),
            Exposure(
                "market_beta",
                0.45,
                "Low. People insure their cars regardless of the index.",
            ),
            Exposure(
                "regulatory",
                0.30,
                "State rate approval. Insurers must petition to raise prices, "
                "which delays recovery when loss costs rise — part of why the "
                "combined ratio is drifting now.",
            ),
            Exposure(
                "market_volatility",
                0.05,
                "Essentially none, beyond mark-to-market on the bond portfolio.",
            ),
            Exposure("ai_capex", 0.00, "No connection whatsoever."),
        ],
    ),
    "LUNR": ExposureSet(
        ticker="LUNR",
        thesis=(
            "Lunar landers and space infrastructure services, pivoting toward "
            "national security and commercial work. Q3 2026 (12 Nov): revenue "
            "$269M, gross margin 26%, adjusted EBITDA +$8M, FREE CASH FLOW "
            "+$33M, net loss only $4.0M. Backlog $1.87B against $213M at "
            "December 2025, though $645M of that came from the Lanteris and "
            "Goonhilly acquisitions. FY2026 guided $920-950M. National security "
            "revenue went from 3% to 30% of the mix year over year."
        ),
        exposures=[
            Exposure(
                "gov_appropriation",
                0.55,
                "Backlog is ~32% civil and ~25% defense, so ~57% government "
                "against 43% commercial. Lower government dependence than its "
                "NASA-lander reputation implies, and the defense share is "
                "rising fast.",
            ),
            Exposure(
                "ai_capex",
                0.05,
                "Essentially none. Demand comes from lunar programs, space "
                "communications and defense, not from hyperscaler budgets.",
            ),
            Exposure(
                "rates_duration",
                0.85,
                "REVISED UP from 0.70. The original basis was that LUNR is "
                "'already FCF-positive', which does not survive inspection. "
                "Q3's +$33M was CFO $66M less capex $33M, and the CFO "
                "attributed it to improved collections, cash from new contract "
                "wins and the absence of Q2's unfavourable timing — i.e. "
                "working capital, not earnings. 'Cash from new contract wins' "
                "means customer advances against a backlog that went from "
                "$213M to $1.9B: a liability, which reverses as the work is "
                "performed. Year-to-date FCF is about -$112M. Still below "
                "RKLB's 0.95, because a $4.0M net loss and +$8M adjusted "
                "EBITDA are genuinely closer to breakeven than a $79.7M loss "
                "that quadrupled — but this is not a cash-generative business.",
            ),
            Exposure(
                "regulatory",
                0.20,
                "Launch licensing and ITAR, routine for an established "
                "contractor.",
            ),
            Exposure(
                "market_beta",
                1.45,
                "Small-cap space name; high beta, though less extreme than a "
                "pre-revenue developer.",
            ),
        ],
    ),
    "INTC": ExposureSet(
        ticker="INTC",
        thesis=(
            "Domestic foundry turnaround on 18A/18A-P, underwritten by "
            "industrial policy. The US government bought 433M shares at $20.47 "
            "in August 2025 (~10%, no board seat). Q3 2026 Foundry segment: "
            "$6.7B revenue but $6.3B of that intersegment — EXTERNAL revenue "
            "was $411M and came from a non-recurring contract. Segment "
            "operating loss $1.9B."
        ),
        exposures=[
            Exposure(
                "gov_appropriation",
                0.70,
                "Industrial policy IS the thesis. The government is a ~10% "
                "shareholder and the strategic rationale for domestic leading-"
                "edge capacity is what funds the attempt. Note the trap: this "
                "is the 'strategically critical' profile — a floor under the "
                "equity and a ceiling over the multiple.",
            ),
            Exposure(
                "ai_capex",
                0.35,
                "Moderate. Foundry capacity utilisation depends partly on AI "
                "silicon demand, but the binding constraint today is winning "
                "external customers at all, not end-market strength.",
            ),
            Exposure(
                "china_policy",
                0.45,
                "Meaningful China revenue in the products business, plus export "
                "licensing on advanced nodes.",
            ),
            Exposure(
                "semi_rd",
                0.20,
                "Spends heavily on R&D rather than selling into it; an industry "
                "R&D recession would ease competitive pressure while worsening "
                "the roadmap gap.",
            ),
            Exposure(
                "rates_duration",
                0.60,
                "Value depends on foundry profitability years out. Long "
                "duration, though tempered by a real products business "
                "generating revenue today.",
            ),
            Exposure("market_beta", 1.25, "Large-cap semiconductor with turnaround volatility."),
        ],
    ),
}


def validate_all(sets: Mapping[str, ExposureSet]) -> list[str]:
    """Validate every profile in a mapping; empty result means all are usable."""
    problems: list[str] = []
    for exposure_set in sets.values():
        problems.extend(exposure_set.validate())
    return problems


# ---------------------------------------------------------------------------
# Expected-return views, to be read alongside the risk numbers
# ---------------------------------------------------------------------------
#
# Same discipline as the exposures above: these are sourced opinions, not
# measurements, and every one carries a basis. Where the framework does not
# apply -- a company with no earnings has no P/E -- `applicable=False` says so
# rather than substituting price-to-sales and hiding a margin assumption
# inside it.


ESTIMATES: dict[str, ReturnEstimate] = {
    "SNDK": ReturnEstimate(
        "SNDK", eps_growth=0.0, current_multiple=0.0, target_multiple=0.0,
        applicable=False,
        basis="DELIBERATELY NOT COMPUTED. Multiple convergence needs a "
              "multiple that means something, and ~4.1-4.6x forward does not: "
              "it is a low number on peak-cycle earnings, which the engine's "
              "own memory_cycle note calls 'the market discounting earnings it "
              "does not believe'. Running the arithmetic would produce a "
              "spectacular expected return by assuming an 85% gross margin "
              "persists for a decade in a six-supplier commodity market that "
              "earned a 7.1% gross margin in FY2023. The honest output is a "
              "refusal. If you want to underwrite this, the question is not "
              "the multiple -- it is what mid-cycle NAND gross margin is "
              "(history says 25-35%) and what EPS looks like there.",
        caveat="Same treatment as MU and for the same reason. To value either, "
               "normalize the margin first and then decide what to pay for "
               "normalized earnings. Anything else is extrapolating a shortage.",
    ),
    "CDNS": ReturnEstimate(
        "CDNS", eps_growth=0.18, current_multiple=31.3, target_multiple=24.0,
        basis="18% EPS growth from FY2026 guidance of $8.05-8.15 non-GAAP on "
              "~19% revenue growth, assuming modest deceleration. 31.3x is the "
              "forward P/E at ~$307. Target 24x is a mature premium-EDA "
              "multiple, giving -2.6%/yr of compression. Total ~15.4%. "
              "THE COMPARISON THAT MATTERS: Synopsys comes out at 21.8% on 22% "
              "guided EPS growth at 22.5x with essentially NO compression "
              "assumed, because 22.5x is already near its own ten-year "
              "average. Cadence loses 6.4 points to Synopsys and the entire "
              "gap is 4 points of slower growth plus 2.4 points of multiple "
              "drag. Force Cadence to Synopsys's 22x target and it falls "
              "further, to ~14.5%.",
        caveat="This is a RELATIVE conclusion and it is only as good as the "
               "two multiples, both of which came from quote aggregators "
               "rather than filings. Synopsys reports FQ4 on 8 Dec 2026, which "
               "will reset its forward figure. And note what the 21.8% for "
               "SNPS assumes: that its discount to Cadence NEVER closes. If "
               "Ansys integrates and SNPS re-rates toward Cadence, SNPS does "
               "better than modelled; if the discount is deserved, it persists. "
               "That is the live question and neither estimate answers it.",
    ),
    "ORCL": ReturnEstimate(
        "ORCL", eps_growth=0.10, current_multiple=14.3, target_multiple=14.0,
        dividend_yield=0.0212,
        basis="DELIBERATELY BUILT ON GAAP, NOT ON THE $8.10 NON-GAAP GUIDE, and "
              "that choice is most of the answer. At ~$94 the non-GAAP number "
              "gives 11.6x, which is the figure every screen will show. But Q1 "
              "FY2027 GAAP EPS was $1.56 against $1.92 non-GAAP -- a 23% gap -- "
              "so the GAAP FY2027 run-rate is nearer $6.60 and the multiple is "
              "~14.3x. Using non-GAAP for a company whose capex is exploding "
              "excludes depreciation, which IS the cost of the strategy. "
              "Depreciation went from 9.1% to 16.3% of revenue in one year. "
              "Adjusting it away is adjusting away the thing being tested. "
              "10% EPS growth is a deliberate haircut to the ~28-30% the "
              "company is currently printing, because ~$92.5B of FY2027 capex "
              "depreciated over 5-6 years adds roughly $15-18B a year of D&A "
              "against a ~$90B revenue base, and the revenue mix is shifting "
              "from 80%-margin software to 30-40%-margin hosting at the same "
              "time. Growth and margin move in opposite directions here. "
              "Target 14x is flat -- no re-rating assumed in either direction. "
              "Dividend 2.12% ($0.50 quarterly, $2.00 annual), US domiciled, so "
              "no withholding leak. "
              "Total ~11.9%, which lands it beside ASML's 11.0% and well below "
              "Synopsys's 21.7%.",
        caveat="THIS IS THE NAME WHERE THE FRAMEWORK ITSELF IS WEAKEST, and the "
               "caveat matters more than the number. Multiple convergence "
               "assumes EPS is a fair proxy for value creation. For Synopsys it "
               "is: FCF roughly equals net income. For Oracle it is NOT. Oracle "
               "reports positive EPS while free cash flow was -$5.4B in Q1 and "
               "-$23.7B in FY2026, with S&P projecting a FY2027 deficit near "
               "-$42B. Capex is capitalised and depreciated over years while "
               "the revenue is booked now, so EPS can look fine for a long time "
               "in a business that is consuming cash. Treat 11.9% as ONE CASE, "
               "not an estimate. "
               "THE BRACKET, which is the honest output: "
               "(a) non-GAAP $8.10 at 11.6x with 13% growth and a 14x target -> "
               "~17%; (b) GAAP ~$6.60 at 14.3x with 10% growth, flat target -> "
               "~11.9% (modelled); (c) depreciation outruns the mix shift, "
               "growth 6%, multiple to 12x -> ~8.5%; (d) the RPO does not "
               "convert, EPS flat, multiple to 9x -> ~-0.4%. A 17.7-point "
               "spread, and the input that moves it most is not the multiple "
               "but whether $664B of backlog becomes cash. "
               "TWO HARD DATES. Fiscal Q2 2027 reports around 14 Dec 2026, "
               "roughly a week after this entry was written, which means every "
               "figure here has a known expiry -- and last year's Q2 took the "
               "stock down ~11% on a revenue miss. Guidance for the quarter is "
               "revenue +30-34%, cloud +65-71%, non-GAAP EPS $1.85-1.93. "
               "Second, the BBB- rating: a further cut pushes Oracle out of "
               "investment grade and forces IG-only mandates to sell "
               "non-discretionarily while the remaining ~$20B/yr of funding "
               "reprices. "
               "ALSO UNVERIFIED: the depreciation percentages, the GAAP/non-GAAP "
               "split and the S&P deficit projection all came from secondary "
               "analyses rather than the 10-Q, because sec.gov is unreachable "
               "from the session that wrote this. The 10-Q and the Q2 release "
               "should both be read before acting on any of it.",
    ),
    "VOO": ReturnEstimate(
        "VOO", eps_growth=0.065, current_multiple=21.5, target_multiple=18.8,
        dividend_yield=0.0110,
        basis="6.5% is long-run nominal S&P 500 EPS growth, which has run "
              "6-7% across cycles. 21.5x is the forward P/E; 18.8x is the "
              "stated 10-year average, so -1.3%/yr of compression. Yield 1.1%. "
              "Total ~6.3%. "
              "BE AWARE THIS IS THE OPTIMISTIC END. It reverts the forward P/E "
              "to a 10-YEAR mean. Reverting the CAPE of 37.3 toward its "
              "century median of 16.6 instead would give a materially negative "
              "multiple contribution, which is why Goldman's CAPE model says "
              "3% and the historical record for CAPE above 35 says ~3% median. "
              "Sell-side consensus is 6%. Treat 6.3% as the upper half of a "
              "3-7% band, not a point estimate.",
        caveat="The index is the benchmark, so this number is the hurdle every "
               "single-stock judgment in this file has to clear. If the "
               "concentrated book's 17.9% is right, it beats this by 11 points "
               "a year. The question is not which number is bigger -- it is "
               "how much confidence each deserves, and this one rests on two "
               "observable inputs while that one rests on five separate "
               "company forecasts.",
    ),
    "SCHD": ReturnEstimate(
        "SCHD", eps_growth=0.055, current_multiple=19.2, target_multiple=17.0,
        dividend_yield=0.0300,
        basis="5.5% EPS growth: below the index because the dividend-history "
              "screen excludes the fastest-growing companies by construction. "
              "19.2x to 17.0x is -1.2%/yr -- the mildest compression of the "
              "four Portfolio A names, because it starts cheapest. The 3.00% "
              "forward yield does the heavy lifting: more than half the "
              "expected return arrives as cash rather than as a re-rating.",
        caveat="Its diversification and its underperformance are the SAME "
               "FACT -- underweighting the AI complex is what makes it a "
               "diversifier and what made it lag. Do not expect one without "
               "the other.",
    ),
    "KO": ReturnEstimate(
        "KO", eps_growth=0.06, current_multiple=29.8, target_multiple=22.0,
        dividend_yield=0.0214,
        basis="6% reported EPS growth. Management guides 7-9% comparable "
              "currency-neutral, but FX has persistently clipped reported "
              "growth below that. 29.8x is ~$99.19 over trailing diluted EPS "
              "of $3.33. Target 22x is the middle of Coca-Cola's own long-run "
              "20-26x range, giving -3.0%/yr of compression -- the STEEPEST "
              "drag in Portfolio A. Net ~5.1%, the lowest expected return of "
              "the four.",
        caveat="PRICE IS UNVERIFIED. $99.19 is one undated source and sits "
               "ABOVE the 52-week high of $90.92 recorded on 6 August 2026, "
               "when the stock was $86.59. At $86.59 the multiple is 26.0x and "
               "the expected return rises to ~7.3%. Check the live quote: this "
               "single input moves the answer by two points a year.",
    ),
    "EME": ReturnEstimate(
        "EME", eps_growth=0.14, current_multiple=22.5, target_multiple=16.0,
        dividend_yield=0.0015,
        basis="Revenue grew 16.6% in FY2025 and 28.8% in Q3 2026 with organic "
              "at 25.5%, while GAAP operating margin climbed 7.0% -> 9.2% -> "
              "10.1%. 14% assumes revenue decelerates to low double digits "
              "and margin plateaus near 10% -- construction margins do not "
              "compound indefinitely. 22.5x is the midpoint of the 21.7-23.8x "
              "trailing GAAP range at $634.85. Target 16x because a "
              "mechanical and electrical contractor has historically traded "
              "12-18x and today's 22.5x embeds data-centre demand; that is "
              "-3.4%/yr of compression.",
        caveat="The cyclicality is in the ORDER BOOK, not the income "
               "statement, and it will not show up in a margin series until "
               "after it matters. Data-centre RPO is 47% of total. Watch two "
               "things: whether contract liabilities keep flattering quarterly "
               "cash flow (Q3 was +$359M), and peer commentary on "
               "data-centre counterparty credit, where Comfort Systems has "
               "already tightened scrutiny and warned on bookings.",
    ),
    "PLXS": ReturnEstimate(
        "PLXS", eps_growth=0.14, current_multiple=28.2, target_multiple=18.0,
        basis="FY2026 revenue +23.1% ORGANIC with GAAP operating margin 4.2% "
              "-> 5.0% -> 5.3% and 6.0% in Q4. 14% assumes revenue slows to "
              "low double digits with modest further margin gain; on a 10% "
              "gross margin, operating leverage delivers EPS growth well "
              "above revenue growth while it lasts. 28.2x is $208.73 over "
              "FY2026 GAAP diluted EPS of $7.41. Target 18x -- EMS has "
              "historically traded 12-20x, so 28.2x is a full price for a "
              "contract manufacturer and implies -4.4%/yr of compression, the "
              "largest drag of any name that passed either screen. No "
              "dividend.",
        caveat="TWO THINGS. The price is date-sensitive: undated aggregator "
               "snapshots at $264-270 would imply ~36x rather than 28.2x, and "
               "the 28.2x uses the dated 19 Nov close. And the AI exposure is "
               "unsized by the company, so test 7 is unmet -- you are buying "
               "a second-derivative beneficiary on inference, not disclosure. "
               "The 10.2% gross margin is the real risk: it is the thinnest "
               "of anything in this file by a factor of six.",
    ),
    "VRSN": ReturnEstimate(
        "VRSN", eps_growth=0.09, current_multiple=33.1, target_multiple=26.0,
        dividend_yield=0.0106,
        basis="Revenue compounds only ~6% (FY25 +6.4%, Q3 26 +5.7%) and the "
              "operating margin is flat by contract, so EPS growth comes "
              "mostly from the buyback shrinking the share count. 9% = ~6% "
              "revenue plus ~3% share reduction. 33.1x is $306.45 over trailing "
              "EPS of $9.29. Target 26x, the low end of its own decade range, "
              "because 33x for a 6% grower is the richest thing about it -- "
              "that is -2.4%/yr of compression.",
        caveat="Quality does not equal return here. This is the BEST business "
               "in the screen and the LOWEST expected return of the five, "
               "because a 6% grower at 33x has nowhere to go but the dividend "
               "and the buyback. Same arithmetic that ruled out CME.",
    ),
    "MSCI": ReturnEstimate(
        "MSCI", eps_growth=0.13, current_multiple=34.2, target_multiple=28.0,
        dividend_yield=0.0125,
        basis="Revenue +12.5% in Q3 26 and +9.7% in FY25, operating margin "
              "rising ~50bp/yr toward 56%, plus a modest buyback. 13% blends "
              "low-double-digit revenue with continued margin gain and assumes "
              "deceleration. 34.2x is $656.72 over trailing EPS of $18.92. "
              "Target 28x, still a premium multiple for a 12% grower with 56% "
              "operating margins -- -2.0%/yr of compression.",
        caveat="Asset-based index fees scale with the AUM tracking MSCI "
               "indices, so a market drawdown cuts revenue AND the multiple "
               "together. Less defensive than the recurring-revenue label "
               "suggests.",
    ),
    "FTNT": ReturnEstimate(
        "FTNT", eps_growth=0.17, current_multiple=43.2, target_multiple=25.0,
        basis="The strongest operating momentum of the five: revenue +20.5% in "
              "Q3 26 with GAAP operating margin up 23.4% -> 33.9% over three "
              "years. 17% assumes revenue decelerates to mid-teens while "
              "margin expansion continues more slowly. 43.2x is $132.94 over "
              "trailing EPS of $3.07. Target 25x for a mature security "
              "franchise, which is -5.3%/yr of compression -- the steepest "
              "drag of the five and why the best business momentum does not "
              "produce the best expected return.",
        caveat="Market cap ~$97.7B at $132.94 against the screen's $100B "
               "ceiling: ~2.4% of headroom, down from ~8% a week earlier. And "
               "~1/3 of revenue is appliance PRODUCT, a capital purchase.",
    ),
    "FFIV": ReturnEstimate(
        "FFIV", eps_growth=0.11, current_multiple=25.3, target_multiple=20.0,
        basis="FY2026 revenue +11% with product revenue +23%, gross margin "
              "rising, operating margin flat at ~24%, and a steady buyback. "
              "11% = high-single-digit revenue plus share-count reduction. "
              "25.3x is $321.04 over trailing EPS of $12.71 -- the LOWEST "
              "multiple of the five, so only -2.3%/yr of assumed compression "
              "to 20x. No dividend.",
        caveat="Operating margin slipped 90bp in FY2026. Still inside a flat "
               "band, but direction is exactly what the screen tests, so this "
               "is the number to re-check next print.",
    ),
    "DSGX": ReturnEstimate(
        "DSGX", eps_growth=0.15, current_multiple=43.7, target_multiple=25.0,
        basis="Revenue +12% with GAAP operating margin up 24.9% -> 33.2%, plus "
              "tuck-in acquisitions funded from cash flow. 15% assumes the "
              "margin expansion slows once it plateaus near its current level. "
              "43.7x is ~$94.70 over trailing EPS of $2.15. Target 25x for a "
              "low-teens grower, which is -5.4%/yr of compression -- the "
              "steepest of the five alongside FTNT.",
        caveat="Canadian-domiciled, which is a stated preference against. The "
               "tax cost is ZERO (no dividend, and IRAs are exempt under "
               "US-Canada treaty Art. XXI); the real cost is unhedged CAD. "
               "Also note 43.7x is a demanding multiple for a business levered "
               "to global shipment volumes.",
    ),
    "NFLX": ReturnEstimate(
        "NFLX", eps_growth=0.16, current_multiple=20.9, target_multiple=20.0,
        basis="Revenue compounds low-to-mid teens (TTM +14.7%) and operating "
              "margin has added roughly 350bp a year since 2022 (17.8% -> "
              "31.3%), so EPS grows faster than revenue; FY2025 net income rose "
              "26% on 15.9% revenue growth. A record $4.80B of buyback in Q3 "
              "alone adds per-share accretion on top. 16% assumes that "
              "decelerates -- margin expansion cannot run at 350bp/yr forever. "
              "20.9x is CLEAN earnings (~$13.2B, operating income taxed at "
              "~15%), deliberately NOT the 19.0x on reported TTM net income, "
              "which is flattered by a ~$1.3B non-operating item in Q1 2026. "
              "Target 20x assumes essentially NO further compression, which is "
              "the whole bull case: a 31%-margin consumer annuity growing "
              "low-teens is already AT a mature multiple, having historically "
              "traded 30-50x. No dividend; capital returns come as buyback.",
        caveat="The subscriber count is gone and so is ARPU. You are taking "
               "management's word on the composition of the revenue -- how "
               "much is price rises versus new accounts versus ad-tier mix -- "
               "and there is no longer a public number to check it against. "
               "Same pattern as Vertiv withdrawing orders data, with a better "
               "stated reason. Judge it on revenue and margin, which is what "
               "they asked for, and accept that you cannot see underneath.",
    ),
    "VRT": ReturnEstimate(
        "VRT", eps_growth=0.20, current_multiple=37.1, target_multiple=22.0,
        basis="TTM revenue grew 35.3% and Q3 alone 61%, with operating margin "
              "at 20.1% TTM against 22.8% in the quarter, so margin is still "
              "expanding. 20% long-run EPS growth is well below the current "
              "ramp and assumes the AI buildout keeps going without "
              "accelerating. 37.1x is $77.8B over $2.10B of TTM net income -- "
              "clean, with no non-recurring items to strip. 22x is a mature "
              "industrial-technology multiple, implying -5.1%/yr of "
              "compression. No dividend.",
        caveat="Management WITHDREW orders disclosure this quarter. In a "
               "demand boom the order book is the leading indicator, and it "
               "is now the one number you cannot see. Treat the $15.0B Q2 "
               "backlog as the last hard datapoint. Separately, the stock fell "
               "16% in the fortnight after beating and raising, which is the "
               "volatility you are signing up for at ai_capex 1.10.",
    ),
    "SBGSY": ReturnEstimate(
        "SBGSY", eps_growth=0.13, current_multiple=27.0, target_multiple=22.0,
        dividend_yield=0.0153,
        basis="FY2026 organic revenue growth guided to 12-14%; 13% EPS growth "
              "assumes that holds with modest margin expansion and the "
              "buyback. 27x to 22x over ten years is -2.0%/yr of compression, "
              "the mildest of the three electrification names because the "
              "starting multiple is the lowest. "
              "DIVIDEND IS NET, NOT GROSS. The gross yield is ~1.8%; 1.53% is "
              "what reaches a Roth after 15% French treaty withholding. In a "
              "TAXABLE account that 27bp would come back as a foreign tax "
              "credit. In a Roth there is no US tax liability to credit it "
              "against, so it is a permanent, unrecoverable leak -- and if the "
              "broker applies the 25% statutory rate instead of the treaty "
              "rate, the leak is 45bp/yr. Over a decade that is roughly 3-4.5% "
              "of cumulative value, spent purely on the account type.",
        caveat="A EUR-denominated ADR traded OTC. Currency is an unhedged "
               "second bet, the spread is wider than a listed US name, and ADR "
               "custody fees run ~1-3c/share/yr on top of the withholding. "
               "None of that is in the return estimate.",
    ),
    "GEV": ReturnEstimate(
        "GEV", eps_growth=0.22, current_multiple=42.0, target_multiple=28.0,
        dividend_yield=0.0025,
        basis="22% is the margin ramp, not revenue growth: Q3 2026 operating "
              "margin was 11.0% against 3.7% a year earlier, on revenue up "
              "18% organically, and FY2026 is guided to a 13.5-14.5% adjusted "
              "EBITDA margin. Revenue alone compounds mid-teens against a "
              "$197B backlog (4.5 years booked); margin does the rest. 42x is "
              "ANNUALIZED Q3 GAAP EPS of $4.81 -- deliberately NOT the TTM P/E "
              "of 20.8x, which is flattered by $7.1B of non-recurring Prolec "
              "and tax items. 28x is a premium capital-goods multiple a decade "
              "out, which still assumes -4.0%/yr of compression.",
        caveat="The DCF is NOT resolvable from public figures, and that is the "
               "finding. Reverse DCF on reported TTM FCF of $17.1B says the "
               "price requires -2.7% growth; on FCF with the working-capital "
               "inflow stripped out ($1.4B) it requires +63.7%. A 66-point "
               "spread on one input. Everything depends on how much of the "
               "$17.1B is customer progress payments rather than earnings, and "
               "the press release line items needed to settle it were not "
               "reachable. Read the 10-Q cash flow statement yourself.",
    ),
    "SNPS": ReturnEstimate(
        "SNPS", eps_growth=0.22, current_multiple=22.5, target_multiple=22.0,
        basis="Guided ~22% EPS CAGR. Multiple held flat: 22.5x is near its own "
              "ten-year average, so no re-rating is assumed in either direction.",
    ),
    "GOOGL": ReturnEstimate(
        "GOOGL", eps_growth=0.16, current_multiple=22.0, target_multiple=21.0,
        dividend_yield=0.004,
        basis="RAISED from 14% growth / 20x target on 16 Nov 2026. The original "
              "estimate priced advertising plus cloud and gave no weight to TPU "
              "as an EXTERNAL hardware business, which is now a real line: Meta "
              "signed a multi-year multibillion deal to rent TPUs (~Feb 2026, "
              "neither party confirming terms), Google runs a JV leasing TPUs to "
              "outside customers, and Alphabet's CFO has said some TPU hardware "
              "revenue lands in 2026 with the larger impact in 2027. Press "
              "reports an internal Google Cloud aspiration to capture ~10% of "
              "NVIDIA's annual revenue (~$200B) through TPU sales -- that figure "
              "is an aspiration, not guidance, and is NOT in this estimate. 16% "
              "and a near-flat multiple is the conservative read: it credits TPU "
              "as additive without pricing the aspiration.",
        caveat="Antitrust remains unresolved. TPU upside is deliberately "
               "under-weighted rather than excluded.",
    ),
    "NOW": ReturnEstimate(
        "NOW", eps_growth=0.18, current_multiple=30.0, target_multiple=24.0,
        basis="21% subscription growth, but the multiple has already compressed "
              "~44% over one year on seat-compression fears and the de-rating "
              "may not be finished.",
        caveat="Highest uncertainty in the book. Q4 cRPO is the test.",
    ),
    "CME": ReturnEstimate(
        "CME", eps_growth=0.08, current_multiple=24.0, target_multiple=22.0,
        dividend_yield=0.039,
        basis="Volume growth plus pricing; 13% revenue growth does not flow "
              "fully to EPS. Most of the return is the dividend, which is why "
              "this is a risk decision rather than a return decision.",
    ),
    "AMD": ReturnEstimate(
        "AMD", eps_growth=0.22, current_multiple=36.6, target_multiple=25.0,
        basis="$585.30 against ~$16.00 of 2027 consensus EPS. Target 25x still "
              "a premium. Note this UNDERSTATES the drag: up to 320M warrant "
              "shares for Meta and OpenAI vest on delivery, ~19% dilution, "
              "taking the entry multiple to 43.5x fully diluted.",
        caveat="Needs the multiple to hold near 36.6x to match SNPS.",
    ),
    "V": ReturnEstimate(
        "V", eps_growth=0.12, current_multiple=30.0, target_multiple=26.0,
        dividend_yield=0.007,
        basis="Low-teens EPS growth on payment volume plus buybacks. Mild "
              "compression for interchange and routing-antitrust risk.",
    ),
    "CORT": ReturnEstimate(
        "CORT", eps_growth=0.25, current_multiple=20.0, target_multiple=18.0,
        basis="Net income $126.8M in Q3 against $19.7M a year earlier; FY2026 "
              "guided $1.1-1.2B of revenue. 25% is a conservative long-run EPS "
              "rate well below the current ramp. Mild compression assumed. This "
              "EXCLUDES the relacorilant Cushing's decision on 17 Dec 2026 -- "
              "approval opens a $3-5B revenue case that no multiple here "
              "reflects, and the estimate deliberately does not price it.",
        caveat="Binary PDUFA event 32 days out. Size as if it can go either way.",
    ),
    "LNG": ReturnEstimate(
        "LNG", eps_growth=0.07, current_multiple=14.0, target_multiple=14.0,
        dividend_yield=0.028,
        basis="Contracted take-or-pay cash flows, FY2026 EBITDA guidance raised "
              "three consecutive quarters to $8.75-9.25B, DCF $6.05-6.55B. "
              "Dividend raised 12%+ and a $10B buyback shrinking the count, so "
              "per-share growth exceeds EBITDA growth. Multiple held flat: "
              "infrastructure does not re-rate much in either direction.",
    ),
    "CRDO": ReturnEstimate(
        "CRDO", eps_growth=0.30, current_multiple=60.0, target_multiple=30.0,
        basis="FY2027 guided to grow 85%+, so 30% is a long-run rate far below "
              "the current ramp. Target 30x still rich. The multiple does most "
              "of the work here, and the top four customers at 84% of revenue "
              "with no purchase commitments is why it could compress fast.",
        caveat="Customer concentration is the thesis risk, not a footnote.",
    ),
    "CRWV": ReturnEstimate(
        "CRWV", eps_growth=0.0, current_multiple=0.0, target_multiple=0.0,
        applicable=False,
        basis="GAAP net loss $709M, widened from $110M. Interest alone is 23% "
              "of revenue and rising. There is no earnings base to converge "
              "from, and the $132.5B backlog is a gross revenue figure with no "
              "debt service netted against it.",
    ),
    "MU": ReturnEstimate(
        "MU", eps_growth=0.0, current_multiple=0.0, target_multiple=0.0,
        applicable=False,
        basis="NOT APPLICABLE ON PURPOSE. The convergence framework assumes the "
              "current multiple sits on sustainable earnings. Micron's 87% "
              "gross margin against a 25-35% mid-cycle mean means the "
              "denominator is a peak, so a 5.2x forward P/E is a warning rather "
              "than an input. Value this off mid-cycle earnings or not at all.",
    ),
    "CBRS": ReturnEstimate(
        "CBRS", eps_growth=0.0, current_multiple=0.0, target_multiple=0.0,
        applicable=False, basis="Pre-profit. No P/E exists.",
    ),
    "IONQ": ReturnEstimate(
        "IONQ", eps_growth=0.0, current_multiple=0.0, target_multiple=0.0,
        applicable=False,
        basis="Pre-profit. Reported GAAP income is an $896M warrant "
              "mark-to-market against a $433M quarterly operating loss.",
    ),
    "RKLB": ReturnEstimate(
        "RKLB", eps_growth=0.0, current_multiple=0.0, target_multiple=0.0,
        applicable=False, basis="Pre-profit; loss widened to $79.7M.",
    ),
    "LUNR": ReturnEstimate(
        "LUNR", eps_growth=0.0, current_multiple=0.0, target_multiple=0.0,
        applicable=False, basis="Net loss $4.0M. Near breakeven but no "
                                "meaningful earnings base yet.",
    ),
    "SPCX": ReturnEstimate(
        "SPCX", eps_growth=0.0, current_multiple=0.0, target_multiple=0.0,
        applicable=False,
        basis="One quarter into profitability at ~108x annualized earnings and "
              "~32.5x sales, funding capex at ~250% of revenue. No stable "
              "earnings base to converge from.",
    ),
    "INTC": ReturnEstimate(
        "INTC", eps_growth=0.0, current_multiple=0.0, target_multiple=0.0,
        applicable=False,
        basis="Foundry segment operating loss $1.9B with external revenue of "
              "$411M from a non-recurring contract. A turnaround has no "
              "normalized earnings to grow from.",
    ),
    "WM": ReturnEstimate(
        "WM", eps_growth=0.09, current_multiple=30.0, target_multiple=26.0,
        dividend_yield=0.015,
        basis="Core pricing +5.8% driving high-single-digit EPS growth. Mild "
              "compression; the ~1.5% yield gives little cushion.",
    ),
    "PGR": ReturnEstimate(
        "PGR", eps_growth=0.07, current_multiple=16.0, target_multiple=15.0,
        dividend_yield=0.020,
        basis="Underwriting cycle turning against it -- combined ratio drifting "
              "87.3 to 88.7, premium per policy falling, written premium growth "
              "15% to 6%. Float income rises with rates and partly offsets.",
        caveat="Low multiple reflects a deteriorating underwriting cycle.",
    ),
}

# ============================================================================
# MODULE: policy.py
# ============================================================================
# Investment Policy Statement, encoded as machine-checkable rules.
# ================================================================
#
# WHY MECHANIZE THE POLICY
# ------------------------
# The policy was written to be consulted under pressure, and the entire failure
# mode of a written policy is that it gets read generously at exactly the moment
# it should be read strictly. A rule that is checked by arithmetic cannot be
# talked out of its conclusion by a good story about why this position is
# different.
#
# So every section of the IPS that can be reduced to a number lives here. The
# sections that cannot — "moat explainable in three sentences", "sell falling
# value, never falling price" — are enforced in `rubric.py` as gates on the
# research instead, because they are judgments about evidence rather than
# arithmetic about weights.
#
# SEVERITY
# --------
#     BREACH   The policy is violated right now. Act.
#     WARNING  Within tolerance of a limit, or a limit is about to bind.
#     NOTE     Structural observation worth knowing; no action implied.
#
# A BREACH is not advice to sell. It is a statement that the book and the policy
# disagree, and that one of them has to change — deliberately, in writing.




# ---------------------------------------------------------------------------
# Policy constants — edit here, not in the checks
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Parameters, tuned for a ROTH IRA
# ---------------------------------------------------------------------------
#
# WHAT IS DIFFERENT ABOUT A ROTH, and what it changes here:
#
#   No tax on sales.          Rebalancing is free. Nothing in this policy is
#                             tax-motivated, and "trim on weight, never on
#                             gain" is a discipline rule, not a tax rule.
#                             Tax-loss harvesting does not apply.
#   Dividends compound        A dividend here is worth more than the same
#   tax-free.                 dividend in a taxable account.
#   Contributions are CAPPED. $7,500 for 2026. Capital cannot be replaced
#                             freely, which is the whole reason the §5
#                             rebuild-time logic is the right test.
#   Unused room EXPIRES.      Headroom not used by the filing deadline is
#                             gone permanently. Tracked below, because it is
#                             usually the largest number in the system.
#   No withdrawals to 59.5.   So the horizon is real. A 23-year-old has 36+
#                             years and no liquidity need, which is what
#                             makes concentration affordable.
#   No margin, no shorting.   Leverage is not available, so a total loss is
#                             the floor. Scenario impacts are capped at -100%.

# --- §4 position limits ----------------------------------------------------
MAX_SINGLE_POSITION = 0.40
# 0.25 -> 0.35 -> 0.40 on 17 Nov 2026, tuned for a 23-year-old Roth seeking
# growth. 25% was unreachable: with four positions equal-weighted you are AT
# the cap and any winner puts you through it, producing a permanent breach the
# owner learned to step past -- worse than no rule. 40% lets a genuine winner
# run, which is the single largest source of return in a concentrated book
# held for decades, while still catching a position that has become the
# portfolio. The cap exists to stop ONE mistake being fatal, not to stop
# concentration.

# The core/satellite line is PROPORTIONAL, not a fixed dollar figure.
# This fixes a real bug. A fixed $1,500 minimum against a percentage-based
# satellite cap created a DEAD ZONE -- at a $16,000 book, anything between
# $800 and $1,500 breached either way, too big for a satellite and too small
# to qualify as core. Making both proportional closes the gap at every size.
CORE_MINIMUM_PCT = 0.08             # >= 8% of the book is a core position
CORE_MINIMUM_FLOOR = 500.0          # but never call anything under $500 core

# --- §3 sleeve limits ------------------------------------------------------
MAX_SATELLITE_SLEEVE = 0.15
MAX_SINGLE_SATELLITE = 0.08         # raised from 0.05 to meet CORE_MINIMUM_PCT
# These two now MEET rather than leaving a gap: under 8% is a satellite, 8%
# and over is core. No position can be non-compliant on size alone.

TARGET_COST_BASIS = 5_000.0         # equal-cost-basis structure
EDA_BAND = (0.20, 0.35)             # widened; SNPS alone can exceed 30%
WARN_TOLERANCE = 0.03

# --- §3 theme ceiling, now conditional -------------------------------------
# The 60% AI ceiling was unconditional and permanently breached. It is now
# tied to §5, like the non-correlated floor it mirrors: concentration in one
# theme is affordable for exactly as long as concentration generally is.
# Below the first expiry rung there is no ceiling; above it, the ceiling
# binds. That makes the rule say what the owner actually believes.
# REWRITTEN AS RATIOS 23 Dec 2026, for the same reason the non-correlated
# floor was. The comment above says this ceiling "is now tied to §5, like the
# non-correlated floor it mirrors" -- but it was keyed to hardcoded dollars,
# $40,000 and $75,000, which are the SAME two back-fitted numbers §5 used
# ($40,000/$27,400 = 1.46, $75,000/$27,400 = 2.74). Once §5's floor became a
# real derivation these stopped being tied to anything, and the comment
# describing them as tied became false. They now key off the same
# affordable_book() the floor does, so funding the account raises this
# ceiling exactly as it raises the concentration headroom -- which is what
# "mirrors the non-correlated floor" was supposed to mean.
#
# The ratios 1.5 and 2.75 are KEPT DELIBERATELY and are not claimed to be
# derived. They are a judgment about how fast a single-theme ceiling should
# tighten, and unlike the §5 floor there is no test they can be checked
# against -- nothing says what share of a book one theme may occupy. Labelled
# as a judgment rather than dressed up as arithmetic.
AI_COMPLEX_CEILING_BY_RATIO: tuple[tuple[float, float], ...] = (
    (0.00, 1.00),   # at or below the affordable book: no ceiling
    (1.50, 0.75),
    (2.75, 0.60),
)

# --- §5 concentration expiry, DERIVED rather than tabled ------------------
#
# The principle: concentration is affordable while annual contributions can
# rebuild a 50% drawdown inside five years. Past that, TIME rather than money
# becomes the binding constraint and diversification stops being optional.
#
# The old version hardcoded dollar thresholds ($20k, $40k, $75k) that were
# computed off a $2,740 contribution rate. That is backwards: the thresholds
# are a CONSEQUENCE of the contribution rate, so they should move when it
# does. Deriving them means that funding the account buys concentration
# headroom, which is the correct incentive and the right answer for someone
# whose contributions will rise.
#
#     affordable book = rebuild_years_limit x annual_contribution / drawdown
#
# At $2,740/yr:  5 x 2,740 / 0.5 = $27,400 before ballast is required.
# At $7,500/yr:  5 x 7,500 / 0.5 = $75,000.
#
# So maxing the Roth nearly triples the book value you can run concentrated.
# --- the two JUDGMENTS this section rests on -------------------------------
#
# Everything downstream is derived, but these two are asserted. Saying so
# matters, because the headline "$27,400 of concentration headroom" is LINEAR
# IN BOTH, and across defensible values it ranges from $12,646 to $54,800 --
# a 4.3x spread on a number the report states to the dollar. Use
# `threshold_sensitivity()` to print that grid rather than trusting the point
# estimate.
#
# DRAWDOWN_ASSUMPTION is deliberately HARSHER than the engine's own modelled
# book-level worst case, which sits near -36%. The two have never been
# reconciled and should not be: the scenario set covers the shocks that were
# thought of, and 50% is the allowance for the one that was not.
DRAWDOWN_ASSUMPTION = 0.50
REBUILD_YEARS_LIMIT = 5.0

# What a "non-correlated" holding actually loses in the same event. NOT zero.
# Added 23 Dec 2026 after the CME review: the equity names this account can
# reach do not behave like ballast when it matters. CME fell ~70% peak-to-
# trough in 2008 against the S&P's ~51% -- WORSE than the market, in the one
# crisis its revenue model was supposed to hedge -- and roughly in line in
# 2020 and 2022. A diversified dividend ETF was measured making the modelled
# drawdown slightly WORSE. So 0.10 is generous, not conservative: it assumes
# access to something closer to Treasuries than to an exchange operator. If
# the ballast sleeve is filled with equities, this number is wrong and the
# floor it produces is too low.
BALLAST_DRAWDOWN = 0.10

# Cap on the derived floor. The rebuild test below has a DOMAIN OF VALIDITY:
# it assumes contributions are the repair mechanism. Once the book is large
# relative to contributions that stops being true -- drawdowns are then
# repaired by compounding, not by saving -- and the formula runs away,
# demanding 80% ballast at 2.75x and 94% at 4x. Those are not answers, they
# are the test being extrapolated past its own assumption. The cap is where
# the rule stops pretending to know.
MAX_REQUIRED_NON_CORRELATED = 0.35

# A LAST-RESORT FALLBACK, not an assumption the model is entitled to make.
# Renamed from ASSUMED_ANNUAL_CONTRIBUTION on 23 Dec 2026. The old name let it
# sit as a silent default on audit(), four lines below a comment congratulating
# this file for deriving thresholds instead of hardcoding them. Using it now
# raises a WARNING, because every §5 and §9 figure is keyed off it.
FALLBACK_ANNUAL_CONTRIBUTION = 2_740.0


def affordable_book(annual_contribution: float) -> float:
    """Book value at which a full drawdown still rebuilds inside the limit."""
    return REBUILD_YEARS_LIMIT * annual_contribution / DRAWDOWN_ASSUMPTION


def required_non_correlated(book_total: float, annual_contribution: float) -> float:
    """Non-correlated floor DERIVED from the rebuild test, not tabled.

    REPLACED A BACK-FITTED TABLE on 23 Dec 2026. The previous version used
    rungs of (1.0, 0%), (1.5, 20%), (2.75, 30%) and the file described them as
    derived ratios that had replaced hardcoded dollar thresholds. They were
    not derived. The old thresholds were $40,000 and $75,000, and:

        $40,000 / $27,400 = 1.46  ->  rung 1.5
        $75,000 / $27,400 = 2.74  ->  rung 2.75

    The rungs WERE the old dollar table divided by the new denominator. That
    is not the sin, though; the sin is that they do not satisfy the principle
    the section claims to enforce. Checked against their own five-year test:

        book     ratio   old f   blended dd   rebuild yrs
        $27,400   1.00      0%        50.0%           5.0   OK
        $41,100   1.50     20%        42.0%           6.3   FAILS
        $75,350   2.75     30%        38.0%          10.4   FAILS

    A rule that breaches its own stated test at two of its three rungs is
    worse than no rule, by this file's own argument about the 25% position cap.

    The derivation. Hold fraction `f` in something that falls BALLAST_DRAWDOWN
    while the rest falls DRAWDOWN_ASSUMPTION. Require the blended loss to
    still rebuild inside REBUILD_YEARS_LIMIT:

        book x [(1-f)*d_risk + f*d_ballast] <= limit x contribution

    Solving for f:

        f >= (book*d_risk - limit*contribution) / (book*(d_risk - d_ballast))

    This is continuous rather than stepped, it holds the rebuild test exactly
    until the cap binds, and it is STRICTER than the table it replaces -- 21%
    at $32,880 where the old rungs asked for nothing, and 35% by $38,056.
    That tightening is the point: the old numbers were lenient because they
    were reverse-engineered from a table, not computed from the test.

    At today's $14,563 against a $27,400 threshold (0.53x) this returns 0.00,
    exactly as the old version did. The fix creates no new breach, which was
    a hard requirement -- this file documents twice that a permanently
    breached rule teaches its owner to step past rules.
    """
    if annual_contribution <= 0:
        return MAX_REQUIRED_NON_CORRELATED
    spread = DRAWDOWN_ASSUMPTION - BALLAST_DRAWDOWN
    if spread <= 0:
        # Ballast that falls as hard as everything else cannot fix a rebuild
        # time, at any weight. Say so rather than dividing by zero.
        return MAX_REQUIRED_NON_CORRELATED
    numerator = (book_total * DRAWDOWN_ASSUMPTION
                 - REBUILD_YEARS_LIMIT * annual_contribution)
    if numerator <= 0:
        return 0.0
    floor = numerator / (book_total * spread)
    return min(max(floor, 0.0), MAX_REQUIRED_NON_CORRELATED)


def threshold_sensitivity(
    annual_contribution: float,
    drawdowns: tuple[float, ...] = (0.35, 0.50, 0.65),
    year_limits: tuple[float, ...] = (3.0, 5.0, 7.0),
) -> str:
    """Print the affordable-book threshold across the two asserted constants.

    Exists because §5 reports a single dollar figure to the dollar, and that
    figure is the product of two judgments. Anyone acting on the threshold
    should see its width first.
    """
    header = f"  {'limit':>7}" + "".join(f"{f'dd={d:.2f}':>12}" for d in drawdowns)
    lines = [
        f"  affordable book = REBUILD_YEARS_LIMIT x ${annual_contribution:,.0f} "
        f"/ DRAWDOWN_ASSUMPTION",
        f"  live setting: {REBUILD_YEARS_LIMIT:.0f}yr / {DRAWDOWN_ASSUMPTION:.2f} "
        f"= ${affordable_book(annual_contribution):,.0f}",
        "",
        header,
        "  " + "-" * (7 + 12 * len(drawdowns)),
    ]
    for yrs in year_limits:
        row = f"  {yrs:>6.0f}y"
        for dd in drawdowns:
            row += f"{yrs * annual_contribution / dd:>12,.0f}"
        lines.append(row)
    return "\n".join(lines)


# --- turnover, the one documented behavioural flaw -------------------------
#
# Between August and November 2026 this account saw roughly ten position
# changes against a stated ten-year horizon: VST out, NEE out, INTC in and
# out, CDNS out, NVDA in and out at a realized -$400, SPCX out then back in,
# AMD in, NOW trimmed. One measured loss; the rest cost in ways nobody can
# measure.
#
# For a growth strategy the enemy is not volatility -- it is churn. These
# limits are deliberately the TIGHTEST parameters in the policy, because they
# govern the thing that has actually gone wrong rather than the thing that
# might.
MAX_POSITION_CHANGES_PER_YEAR = 4   # excludes contributions and DCA
MIN_HOLDING_EARNINGS_REPORTS = 2    # hold a new position through two prints
                                    # unless a written tripwire fires

# --- Roth contribution headroom --------------------------------------------
# 2026 limit per IRS Notice 2025-67. Update each year.
ROTH_LIMIT = 7_500.0
ROTH_CATCHUP_50 = 1_100.0
ROTH_DEADLINE = "15 April of the following year"


class Severity(Enum):
    BREACH = "BREACH"
    WARNING = "WARNING"
    NOTE = "NOTE"


@dataclass(frozen=True)
class Finding:
    severity: Severity
    section: str
    message: str
    remedy: str = ""

    def __str__(self) -> str:
        head = f"[{self.severity.value}] §{self.section}: {self.message}"
        return f"{head}\n    -> {self.remedy}" if self.remedy else head


@dataclass
class Position:
    ticker: str
    cost_basis: float
    market_value: float
    theme: str
    sleeve: str = "core"       # "core" | "satellite"

    def __post_init__(self) -> None:
        if self.sleeve not in ("core", "satellite"):
            raise ValueError(f"{self.ticker}: sleeve must be core or satellite")

    @property
    def unrealized(self) -> float:
        return self.market_value - self.cost_basis

    @property
    def basis_gap(self) -> float:
        """Dollars still needed to reach the equal-cost-basis target."""
        return max(0.0, TARGET_COST_BASIS - self.cost_basis)


@dataclass
class Book:
    positions: list[Position] = field(default_factory=list)
    cash: float = 0.0
    cash_purpose: str = ""
    cash_decision_date: str = ""

    @property
    def equity_value(self) -> float:
        return sum(p.market_value for p in self.positions)

    @property
    def total_value(self) -> float:
        return self.equity_value + self.cash

    def weights(self, include_cash: bool = False) -> dict[str, float]:
        base = self.total_value if include_cash else self.equity_value
        if base <= 0:
            return {}
        return {p.ticker: p.market_value / base for p in self.positions}

    def theme_weights(self, include_cash: bool = False) -> dict[str, float]:
        base = self.total_value if include_cash else self.equity_value
        if base <= 0:
            return {}
        out: dict[str, float] = {}
        for p in self.positions:
            out[p.theme] = out.get(p.theme, 0.0) + p.market_value / base
        return out

    def funding_plan(self) -> list[tuple[str, float]]:
        """Largest-gap-first ordering for reaching equal cost basis."""
        gaps = [(p.ticker, p.basis_gap) for p in self.positions if p.basis_gap > 0]
        return sorted(gaps, key=lambda kv: kv[1], reverse=True)


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def _check_position_limits(book: Book) -> list[Finding]:
    findings: list[Finding] = []
    for ticker, weight in book.weights().items():
        if weight > MAX_SINGLE_POSITION:
            findings.append(
                Finding(
                    Severity.BREACH,
                    "4",
                    f"{ticker} is {weight:.1%} of equity, above the "
                    f"{MAX_SINGLE_POSITION:.0%} single-position cap.",
                    "Either direct new contributions elsewhere until the weight "
                    "falls, or amend §4 in writing. Do not trim a winner purely "
                    "because it won — trim on weight, never on gain.",
                )
            )
        elif weight > MAX_SINGLE_POSITION - WARN_TOLERANCE:
            findings.append(
                Finding(
                    Severity.WARNING,
                    "4",
                    f"{ticker} is {weight:.1%}, within {WARN_TOLERANCE:.0%} of "
                    f"the {MAX_SINGLE_POSITION:.0%} cap.",
                    "Next contributions should go elsewhere.",
                )
            )
    return findings


def _check_structural_consistency(book: Book) -> list[Finding]:
    """The equal-cost-basis structure and the §4 cap constrain each other."""
    n = len(book.positions)
    if n == 0:
        return []
    implied = 1.0 / n
    if implied > MAX_SINGLE_POSITION:
        minimum_positions = int(1 / MAX_SINGLE_POSITION + 0.999)
        return [
            Finding(
                Severity.BREACH,
                "3/4",
                f"Equal-weight across {n} positions implies {implied:.0%} each, "
                f"which exceeds the {MAX_SINGLE_POSITION:.0%} cap. The "
                "equal-cost-basis structure and §4 are mathematically "
                f"incompatible below {minimum_positions} positions.",
                f"Hold at least {minimum_positions} positions, or raise the §4 "
                "cap deliberately. This is not a drift problem — it is the two "
                "rules contradicting each other, and it will not resolve itself.",
            )
        ]
    return []


def _check_themes(book: Book, annual_contribution: float) -> list[Finding]:
    # Took only `book` until 23 Dec 2026, which is precisely why the AI ceiling
    # was keyed to hardcoded dollars: the function had no way to compute
    # affordable_book(), so the thresholds could not be derived even in
    # principle. The missing parameter was the cause, not the symptom.
    findings: list[Finding] = []
    themes = book.theme_weights()

    ai_complex = sum(w for t, w in themes.items() if t in ("ai_hardware", "ai_platform", "eda"))
    threshold = affordable_book(annual_contribution)
    ratio = book.total_value / threshold if threshold > 0 else float("inf")
    ceiling = 1.00
    binds_at = None
    for rung, limit in AI_COMPLEX_CEILING_BY_RATIO:
        if ratio >= rung:
            ceiling = limit
    for rung, limit in AI_COMPLEX_CEILING_BY_RATIO:
        if limit < 1.0:
            binds_at = rung * threshold
            break
    if ai_complex > ceiling:
        findings.append(
            Finding(
                Severity.BREACH,
                "3",
                f"AI/semiconductor complex is {ai_complex:.1%} of equity, above "
                f"the {ceiling:.0%} ceiling that applies at {ratio:.2f}x the "
                f"${threshold:,.0f} affordable book "
                f"(book value ${book.total_value:,.0f}).",
                "New money goes to non-correlated names until this clears.",
            )
        )
    elif ceiling >= 1.0:
        findings.append(
            Finding(
                Severity.NOTE,
                "3",
                f"AI/semiconductor complex is {ai_complex:.1%}. No ceiling "
                f"applies below ${binds_at:,.0f} — 1.50x the ${threshold:,.0f} "
                f"affordable book, so raising contributions raises this ceiling "
                f"too. Single-theme concentration is affordable for as long as "
                f"concentration generally is, per §5.",
            )
        )

    eda = themes.get("eda", 0.0)
    low, high = EDA_BAND
    if eda and not (low <= eda <= high):
        direction = "below" if eda < low else "above"
        findings.append(
            Finding(
                Severity.WARNING,
                "3",
                f"EDA sleeve is {eda:.1%}, {direction} the {low:.0%}-{high:.0%} band.",
                "Correct with contributions rather than trades where possible.",
            )
        )

    floor = core_minimum(book.total_value)
    for p in book.positions:
        w = book.weights().get(p.ticker, 0.0)
        if p.sleeve == "core" and p.market_value < floor:
            findings.append(
                Finding(
                    Severity.WARNING,
                    "4",
                    f"{p.ticker} is classified core at ${p.market_value:,.0f} "
                    f"but the core minimum at this book size is ${floor:,.0f}.",
                    "Reclassify as satellite, or add to it.",
                )
            )

    satellites = [p for p in book.positions if p.sleeve == "satellite"]
    sleeve_weight = sum(book.weights().get(p.ticker, 0.0) for p in satellites)
    if sleeve_weight > MAX_SATELLITE_SLEEVE:
        findings.append(
            Finding(
                Severity.BREACH,
                "3",
                f"Satellite sleeve is {sleeve_weight:.1%}, above "
                f"{MAX_SATELLITE_SLEEVE:.0%}.",
                "Stop adding to speculative names.",
            )
        )
    for p in satellites:
        w = book.weights().get(p.ticker, 0.0)
        if w > MAX_SINGLE_SATELLITE:
            findings.append(
                Finding(
                    Severity.BREACH,
                    "3",
                    f"Satellite {p.ticker} is {w:.1%}, above the "
                    f"{MAX_SINGLE_SATELLITE:.0%} single-satellite cap.",
                    "A satellite that grew into a core position is either "
                    "promoted on its merits, in writing, or trimmed.",
                )
            )
    return findings


def _check_concentration_expiry(
    book: Book, annual_contribution: float
) -> list[Finding]:
    """§5 — concentration is affordable only while contributions can rebuild it."""
    findings: list[Finding] = []
    total = book.total_value
    required = required_non_correlated(total, annual_contribution)
    threshold = affordable_book(annual_contribution)
    non_correlated = book.theme_weights(include_cash=False).get("non_correlated", 0.0)

    # Was a bare 0.5, duplicating DRAWDOWN_ASSUMPTION four lines from the
    # constant itself. Changing the constant would have moved the threshold
    # and the floor while this sentence went on saying "50%".
    drawdown = total * DRAWDOWN_ASSUMPTION
    rebuild_years = drawdown / annual_contribution if annual_contribution > 0 else float("inf")

    findings.append(
        Finding(
            Severity.NOTE,
            "5",
            f"Portfolio ${total:,.0f}. A {DRAWDOWN_ASSUMPTION:.0%} drawdown costs "
            f"${drawdown:,.0f} and "
            f"takes {rebuild_years:.1f} years to rebuild at "
            f"${annual_contribution:,.0f}/yr. Concentration stays affordable to "
            f"${threshold:,.0f} at this contribution rate — "
            f"${affordable_book(ROTH_LIMIT):,.0f} if the Roth were maxed. "
            f"Required non-correlated floor: {required:.0%}. Actual: "
            f"{non_correlated:.0%}.",
        )
    )

    if non_correlated < required:
        findings.append(
            Finding(
                Severity.BREACH,
                "5",
                f"Non-correlated sleeve is {non_correlated:.0%} against a "
                f"{required:.0%} floor at this portfolio size.",
                "Fund the ballast sleeve before adding to the complex.",
            )
        )
    elif total > threshold:
        findings.append(
            Finding(
                Severity.WARNING,
                "5",
                f"Book ${total:,.0f} is past the ${threshold:,.0f} affordable at "
                f"${annual_contribution:,.0f}/yr, though not yet far enough to "
                "require a floor.",
                "Either raise contributions — which raises the threshold — or "
                "start the ballast sleeve.",
            )
        )
    return findings


def core_minimum(book_total: float) -> float:
    """The core/satellite threshold in dollars, at this book size."""
    return max(CORE_MINIMUM_FLOOR, book_total * CORE_MINIMUM_PCT)


def _check_sizing_dead_zone(book: Book) -> list[Finding]:
    """Confirm the satellite cap and the core minimum still meet.

    They are both proportional now, so there should be no gap. This check
    survives as a regression guard: if someone edits one constant and not the
    other, a dead zone reappears silently and every subsequent purchase in it
    looks non-compliant for no visible reason.
    """
    total = book.total_value
    if total <= 0:
        return []
    cap = total * MAX_SINGLE_SATELLITE
    floor = core_minimum(total)
    if cap >= floor - 1.0:
        return [
            Finding(
                Severity.NOTE,
                "3/4",
                f"Sizing is continuous: satellite below ${cap:,.0f}, core at "
                f"${floor:,.0f}+. No dead zone — any position size is "
                f"classifiable.",
            )
        ]
    return [
        Finding(
            Severity.WARNING,
            "3/4",
            f"DEAD ZONE REOPENED: ${cap:,.0f}-${floor:,.0f}. The satellite cap "
            f"and core minimum no longer meet, so a position in that range "
            f"breaches either way. Someone changed one constant without the "
            f"other.",
            "Set MAX_SINGLE_SATELLITE equal to CORE_MINIMUM_PCT.",
        )
    ]


def _check_roth_headroom(book: Book, annual_contribution: float) -> list[Finding]:
    """Unused Roth contribution room, which expires permanently.

    This is usually the largest number in the whole report and it has nothing
    to do with security selection. It is in the policy because a limit you do
    not use is not carried forward.
    """
    gap = ROTH_LIMIT - annual_contribution
    if gap <= 0:
        return [
            Finding(
                Severity.NOTE,
                "9",
                f"Roth contributions at or above the ${ROTH_LIMIT:,.0f} limit. "
                "No headroom being lost.",
            )
        ]

    def fv(pmt: float, rate: float, years: int) -> float:
        return pmt * (((1 + rate) ** years - 1) / rate)

    ten_year = fv(gap, 0.15, 10)
    return [
        Finding(
            Severity.NOTE,
            "9",
            f"ROTH HEADROOM: ${gap:,.0f}/yr unused against the "
            f"${ROTH_LIMIT:,.0f} limit (${gap / 26:,.0f} per biweekly "
            f"paycheck). At 15% that unused room is worth ~${ten_year:,.0f} "
            f"over ten years — typically more than any allocation decision in "
            f"this report. Unused room expires on {ROTH_DEADLINE} and is not "
            f"carried forward.",
        )
    ]


def _check_cash(book: Book) -> list[Finding]:
    """§3 — cash is permitted only with a purpose AND a date."""
    if book.cash <= 0:
        return []
    weight = book.cash / book.total_value if book.total_value else 0.0
    missing = []
    if not book.cash_purpose.strip():
        missing.append("purpose")
    if not book.cash_decision_date.strip():
        missing.append("decision date")
    if missing:
        return [
            Finding(
                Severity.BREACH,
                "3",
                f"${book.cash:,.0f} cash ({weight:.0%}) with no "
                f"{' and no '.join(missing)} recorded.",
                "Cash is a position. Undated cash is a decision being avoided, "
                "and it compounds at nothing while you avoid it.",
            )
        ]
    return [
        Finding(
            Severity.NOTE,
            "3",
            f"${book.cash:,.0f} cash ({weight:.0%}) held for "
            f"'{book.cash_purpose}', decision due {book.cash_decision_date}.",
        )
    ]


def _check_funding(book: Book) -> list[Finding]:
    plan = book.funding_plan()
    if not plan:
        return []
    total_gap = sum(gap for _, gap in plan)
    lines = ", ".join(f"{t} +${g:,.0f}" for t, g in plan)
    findings = [
        Finding(
            Severity.NOTE,
            "9",
            f"${total_gap:,.0f} needed to bring all positions to the "
            f"${TARGET_COST_BASIS:,.0f} cost-basis target. Largest gap first: {lines}.",
        )
    ]
    if book.cash >= total_gap:
        findings.append(
            Finding(
                Severity.WARNING,
                "9",
                f"Cash (${book.cash:,.0f}) fully covers the ${total_gap:,.0f} "
                "funding gap, yet the gap is still open.",
                "This is a decision already made and not executed. Free cash "
                f"after funding: ${book.cash - total_gap:,.0f}.",
            )
        )
    return findings


def audit(book: Book, annual_contribution: float | None = None) -> list[Finding]:
    """Run the full policy audit, most severe first.

    `annual_contribution` DEFAULTED TO A HARDCODED 2,740.0 until 23 Dec 2026,
    which was the one remaining instance of the bug §5's own comment claims to
    have eliminated. The threshold, the required floor and the Roth-headroom
    finding all key off this number. A stale default did not fail loudly -- it
    produced a confident, wrong dollar figure and the report stated it to the
    dollar. The default is now None, and falling back is itself a finding.
    """
    findings: list[Finding] = []
    if annual_contribution is None:
        annual_contribution = FALLBACK_ANNUAL_CONTRIBUTION
        findings.append(
            Finding(
                Severity.WARNING,
                "5",
                f"No contribution rate supplied, so §5 and §9 fell back to "
                f"${FALLBACK_ANNUAL_CONTRIBUTION:,.0f}/yr. Every threshold below "
                f"is derived from it — the ${affordable_book(FALLBACK_ANNUAL_CONTRIBUTION):,.0f} "
                f"affordable book, the required non-correlated floor, and the "
                f"Roth headroom. Pass the real figure (portfolio.json → "
                f"annual_contribution) before acting on any of them.",
                "A threshold derived from a guessed input is a guess with a dollar sign on it.",
            )
        )
    findings += _check_structural_consistency(book)
    findings += _check_position_limits(book)
    findings += _check_themes(book, annual_contribution)
    findings += _check_concentration_expiry(book, annual_contribution)
    findings += _check_sizing_dead_zone(book)
    findings += _check_roth_headroom(book, annual_contribution)
    findings += _check_cash(book)
    findings += _check_funding(book)

    order = {Severity.BREACH: 0, Severity.WARNING: 1, Severity.NOTE: 2}
    return sorted(findings, key=lambda f: order[f.severity])

# ============================================================================
# MODULE: rubric.py
# ============================================================================
# The research gate — what an agent must establish before a BUY is admissible.
# ============================================================================
#
# WHAT THIS IS FOR
# ----------------
# This is the part of "let agents pick stocks" that is actually tractable. No
# script can tell you which company wins over ten years. What a script can do is
# refuse to let a recommendation through until the uncomfortable questions have
# been answered with sources attached.
#
# That is not a consolation prize. The dominant failure mode in concentrated
# investing is not bad analysis — it is *incomplete* analysis that felt complete
# because the parts that were easy to research were researched thoroughly and the
# parts that were hard were skipped. A gate that fails on missing evidence
# converts that silent failure into a loud one.
#
# HOW TO USE IT WITH AN AGENT
# ---------------------------
# Hand the agent `brief()` as its instructions. It returns a Brief with every
# field filled and a source per field. Run `Brief.gate()`. If the gate fails,
# the recommendation is not admissible — not "weak", not "needs work".
# Inadmissible. Send it back.
#
# THE TEN-YEAR DISCIPLINE
# -----------------------
# Three fields exist specifically because the horizon is ten years and nothing
# else in a normal writeup addresses that span:
#
#     terminal_question   What must be true in 2036 for this to have worked?
#     obsolescence_path   What technology or business model replaces this?
#     budget_line         Whose budget pays, and is it capital or operating?
#
# The third is the one most writeups omit and the one that most reliably predicts
# how a position behaves in a downturn. Revenue that sits in somebody's capital
# budget gets deferred in lumps. Revenue in an operating budget does not.





class BudgetLine(Enum):
    CAPEX = "capital"
    OPEX = "operating"
    CONSUMER = "consumer discretionary"
    GOVERNMENT = "government appropriation"
    MIXED = "mixed"


class MoatType(Enum):
    REQUALIFICATION = "requalification cost"
    SWITCHING_COST = "switching cost"
    NETWORK_EFFECT = "network effect"
    SCALE = "scale economics"
    REGULATORY = "regulatory barrier"
    BRAND = "brand"
    NONE = "none identified"


@dataclass
class Evidenced:
    """A claim with the source that supports it. Both are required."""

    claim: str
    source: str

    def is_complete(self) -> bool:
        return bool(self.claim.strip()) and bool(self.source.strip())


@dataclass
class Brief:
    """The completed research brief for one candidate."""

    ticker: str
    revenue_model: Evidenced
    budget_line: BudgetLine
    budget_line_evidence: Evidenced
    moat_type: MoatType
    moat_argument: Evidenced
    customer_concentration: Evidenced
    top_customer_pct: float
    tam_claim: Evidenced
    tam_reality_check: Evidenced
    terminal_question: Evidenced
    obsolescence_path: Evidenced
    ways_to_lose: list[Evidenced] = field(default_factory=list)
    tripwires: list[str] = field(default_factory=list)
    correlation_to_book: Evidenced | None = None
    proposed_sleeve: str = "satellite"

    # -- gates ------------------------------------------------------------

    def gate(self) -> tuple[bool, list[str]]:
        """Binary admissibility. Returns (passed, reasons_for_failure)."""
        failures: list[str] = []

        required = {
            "revenue_model": self.revenue_model,
            "budget_line_evidence": self.budget_line_evidence,
            "moat_argument": self.moat_argument,
            "customer_concentration": self.customer_concentration,
            "tam_claim": self.tam_claim,
            "tam_reality_check": self.tam_reality_check,
            "terminal_question": self.terminal_question,
            "obsolescence_path": self.obsolescence_path,
        }
        for name, ev in required.items():
            if ev is None or not ev.is_complete():
                failures.append(
                    f"{name}: missing claim or source. An unsourced assertion is "
                    "not research."
                )

        if len(self.ways_to_lose) < 3:
            failures.append(
                f"ways_to_lose: {len(self.ways_to_lose)} given, 3 required. If you "
                "cannot name three ways to lose money you have not finished "
                "looking — you have finished wanting to look."
            )
        for i, w in enumerate(self.ways_to_lose):
            if not w.is_complete():
                failures.append(f"ways_to_lose[{i}]: missing claim or source.")

        if len(self.tripwires) < 2:
            failures.append(
                f"tripwires: {len(self.tripwires)} given, 2 required. A position "
                "without a written exit condition is a position you will hold "
                "through the thing that should have ended it."
            )
        for i, t in enumerate(self.tripwires):
            if _looks_like_price_rule(t):
                failures.append(
                    f"tripwires[{i}]: {t!r} is a price rule. §7 sells falling "
                    "VALUE, never falling price. A tripwire must name a business "
                    "fact that can be observed independently of the quote."
                )

        if self.moat_type is MoatType.NONE:
            failures.append(
                "moat_type: none identified. §4 requires a moat explainable in "
                "three sentences for any core position."
            )

        if self.correlation_to_book is None or not self.correlation_to_book.is_complete():
            failures.append(
                "correlation_to_book: missing. A candidate must be assessed "
                "against what is already owned, not in isolation."
            )

        if self.proposed_sleeve not in ("core", "satellite"):
            failures.append("proposed_sleeve: must be 'core' or 'satellite'.")

        return (not failures, failures)

    # -- scoring ----------------------------------------------------------

    def quality_flags(self) -> list[str]:
        """Non-blocking observations about the shape of the business."""
        flags: list[str] = []

        if self.top_customer_pct >= 0.30:
            flags.append(
                f"CONCENTRATION: top customer is {self.top_customer_pct:.0%} of "
                "revenue. At this level the customer relationship IS the thesis, "
                "and it should be underwritten as such."
            )
        elif self.top_customer_pct >= 0.15:
            flags.append(
                f"Top customer {self.top_customer_pct:.0%} of revenue — material; "
                "track renewal risk explicitly."
            )

        if self.budget_line is BudgetLine.CAPEX:
            flags.append(
                "CYCLICALITY: revenue sits in a capital budget. Expect lumpy "
                "orders, deferral in downturns, and a far deeper trough than the "
                "end-demand decline implies."
            )
        elif self.budget_line is BudgetLine.OPEX:
            flags.append(
                "Revenue sits in an operating budget — structurally steadier "
                "through a downturn than any capex-funded supplier."
            )
        elif self.budget_line is BudgetLine.GOVERNMENT:
            flags.append(
                "GOVERNMENT-FUNDED: appropriation risk, procurement cycles, and "
                "political exposure. Criticality is a floor under the equity and "
                "a ceiling over the multiple."
            )

        if self.moat_type in (MoatType.REQUALIFICATION, MoatType.SWITCHING_COST):
            flags.append(
                f"Moat type '{self.moat_type.value}' is the most durable kind for "
                "a ten-year hold — it compounds with customer tenure rather than "
                "decaying with competition."
            )
        elif self.moat_type is MoatType.BRAND:
            flags.append(
                "Brand moats erode quietly and are the hardest to monitor. "
                "Tripwires matter more here, not less."
            )

        return flags


def _looks_like_price_rule(text: str) -> bool:
    lowered = text.lower()
    price_words = ("falls", "drops", "declines", "below $", "down ", "%", "price")
    business_words = (
        "revenue", "margin", "guidance", "customer", "budget", "ceo", "license",
        "backlog", "retention", "share", "contract", "approval", "ruling",
    )
    if any(b in lowered for b in business_words):
        return False
    return any(p in lowered for p in price_words)


# ---------------------------------------------------------------------------
# The instruction text handed to a research agent
# ---------------------------------------------------------------------------


def brief(ticker: str, horizon_years: int = 10) -> str:
    """Return the research instructions for one candidate."""
    return f"""\
RESEARCH BRIEF — {ticker}
Horizon: {horizon_years} years. Account: tax-advantaged, no tax friction on sales.

Complete EVERY field. Each requires a specific source — a filing, a transcript,
a dated release. "Analysts expect" and "it is widely believed" are not sources.
If a field cannot be completed, say so explicitly; do not approximate and move
on. An incomplete brief is inadmissible, not weak.

1. REVENUE MODEL
   One sentence: who pays, for what, how often.

2. BUDGET LINE  [capital | operating | consumer | government | mixed]
   Whose budget does this revenue come out of? Cite the customer type.
   This single field predicts downturn behaviour better than any valuation
   metric. Capital budgets get deferred in lumps; operating budgets do not.

3. MOAT  [requalification | switching cost | network effect | scale |
          regulatory | brand | none]
   State it in three sentences. Then answer: what would a well-funded
   competitor have to do to take a major customer, and how long would it take?

4. CUSTOMER CONCENTRATION
   Top customer as % of revenue. Top three combined. Name them. Disclose any
   related-party relationship — a customer who is also an investor is not an
   arm's-length customer.

5. TAM, WITH A REALITY CHECK
   State the published TAM. Then divide the incumbent's actual revenue by it.
   If the ratio is implausible, the TAM study is marketing. Report both numbers.

6. TERMINAL QUESTION
   What must be true in {2026 + horizon_years} for this to have worked? Write it
   as a falsifiable statement, not an aspiration.

7. OBSOLESCENCE PATH
   What technology or business model replaces this, and what would the first
   evidence of it look like? "Nothing" is not an acceptable answer.

8. THREE WAYS TO LOSE MONEY
   Named, specific, sourced. Not "competition" — which competitor, attacking
   which segment, with what. If you cannot find three, you have stopped looking
   rather than finished looking.

9. FACTOR EXPOSURES
   Assign a loading from -1 to +1 for each factor in factors.FACTORS, with a
   one-line basis for each. These feed the scenario engine directly, so a
   careless number here silently corrupts every downstream risk estimate.

10. TWO TRIPWIRES
    Falsifiable business conditions that would end the thesis. NOT price levels.
    §7 sells falling value, never falling price. Each must be observable from a
    filing, a release, or a regulatory action.

11. CORRELATION TO THE EXISTING BOOK
    Against current holdings: what does this add that is not already owned?
    If the answer is "more of the same factor", say so plainly. The purpose of
    a new position is to carry a risk the book does not already carry.

12. PROPOSED SLEEVE  [core | satellite]
    Core requires >= $1,500 and a moat explainable in three sentences.
    Satellite is < $1,500 and an expected outcome of either zero or several
    multiples. Size follows conviction AND durability, not conviction alone.
"""


def gate_report(briefs: Sequence[Brief]) -> str:
    """Human-readable admissibility report across several candidates."""
    lines: list[str] = []
    for b in briefs:
        passed, failures = b.gate()
        status = "ADMISSIBLE" if passed else "INADMISSIBLE"
        lines.append(f"\n{b.ticker}: {status}")
        for f in failures:
            lines.append(f"  FAIL  {f}")
        for flag in b.quality_flags():
            lines.append(f"  FLAG  {flag}")
    return "\n".join(lines)

# ============================================================================
# MODULE: company.py
# ============================================================================
# Single-company evaluation — quality, durability, and what you are paying.
# =========================================================================
#
# WHERE THIS SITS
# ---------------
# `valuation.py` answers "what is it worth". This answers the five questions you
# should settle BEFORE caring what it is worth, because a cheap business that
# destroys capital is not cheap:
#
#   1. Does it create value?      ROIC vs WACC
#   2. Is the growth real?        FCF conversion, accrual quality
#   3. Can it survive?            leverage, interest coverage
#   4. Am I being diluted?        share count trend
#   5. What am I paying?          multiples, in context
#
# THE ONE THAT MATTERS MOST
# -------------------------
#     ROIC - WACC  =  the value-creation spread
#
# If a business earns 8% on invested capital and its capital costs 9%, then every
# dollar it reinvests destroys a cent of value, and GROWTH MAKES IT WORSE. This
# single comparison separates a compounder from a treadmill, and it is absent
# from most retail analysis because it requires reconstructing invested capital
# rather than reading a ratio off a screen.
#
#     NOPAT            = EBIT x (1 - tax rate)
#     Invested capital = total debt + equity - cash
#     ROIC             = NOPAT / invested capital
#
# EARNINGS QUALITY
# ----------------
#     FCF conversion = free cash flow / net income
#
# Sustained conversion below ~0.8 means reported profit is not turning into cash.
# Sometimes that is heavy growth capex, which is fine and temporary. Sometimes it
# is receivables stretching, capitalised costs, or revenue recognised before cash
# arrives, which is neither. The ratio does not tell you which — it tells you
# where to look.
#
# NO DATA FEED
# ------------
# Inputs are entered by hand from filings, same as everywhere else in this
# package. That is a feature: pulling six numbers off an income statement forces
# you to see the statement. Every field names where it comes from.





class Verdict(Enum):
    STRONG = "STRONG"
    ADEQUATE = "ADEQUATE"
    WEAK = "WEAK"
    FAIL = "FAIL"


@dataclass
class Fundamentals:
    """One company, one period. All figures in the same currency and units.

    Source of each field, from the 10-K or 10-Q:
        revenue, revenue_prior   income statement, current and year-ago
        gross_profit             income statement
        ebit                     income statement (operating income)
        net_income               income statement (attributable to common)
        interest_expense         income statement, or the debt footnote
        tax_rate                 effective rate, or 0.21 US federal default
        cfo                      cash flow statement (operating activities)
        capex                    cash flow statement (purchases of PP&E)
        total_debt               balance sheet, short-term + long-term
        cash                     balance sheet, cash + short-term investments
        equity                   balance sheet, total stockholders' equity
        shares_diluted           income statement, diluted weighted average
        shares_diluted_prior     the same, year-ago
        price                    market
    """

    ticker: str
    revenue: float
    revenue_prior: float
    gross_profit: float
    ebit: float
    net_income: float
    cfo: float
    capex: float
    total_debt: float
    cash: float
    equity: float
    shares_diluted: float
    shares_diluted_prior: float
    price: float
    goodwill: float = 0.0
    interest_expense: float = 0.0
    tax_rate: float = 0.21
    wacc: float | None = None
    basis: dict[str, str] = field(default_factory=dict)

    # -- derived ----------------------------------------------------------

    @property
    def fcf(self) -> float:
        """Capex is reported as a negative in the cash flow statement; abs()
        makes the sign convention irrelevant to how the caller enters it."""
        return self.cfo - abs(self.capex)

    @property
    def nopat(self) -> float:
        return self.ebit * (1 - self.tax_rate)

    @property
    def invested_capital(self) -> float:
        return self.total_debt + self.equity - self.cash

    @property
    def invested_capital_ex_goodwill(self) -> float:
        return self.invested_capital - self.goodwill

    @property
    def roic(self) -> float | None:
        """ROIC on TOTAL invested capital, goodwill included.

        For an acquisitive company this answers "was the purchase price worth
        paying", because goodwill is literally the premium paid above book.
        """
        ic = self.invested_capital
        return self.nopat / ic if ic > 0 else None

    @property
    def roic_ex_goodwill(self) -> float | None:
        """ROIC on capital excluding goodwill.

        This answers a DIFFERENT question: are the underlying operations any
        good. Conflating the two is the most common error in analysing a serial
        acquirer. A software company with no factories has enormous returns on
        tangible capital while its balance sheet is mostly goodwill from
        deals — and a low blended ROIC then says the deals were expensive,
        not that the business is bad.

        Read them as a pair:
            ex-GW high,  incl-GW low   -> good business, dear acquisition
            both high                  -> good business bought well
            ex-GW low                  -> the operations themselves do not work
        """
        ic = self.invested_capital_ex_goodwill
        return self.nopat / ic if ic > 0 else None

    @property
    def value_spread(self) -> float | None:
        """ROIC minus WACC. Positive means reinvestment creates value."""
        if self.roic is None or self.wacc is None:
            return None
        return self.roic - self.wacc

    @property
    def value_spread_ex_goodwill(self) -> float | None:
        if self.roic_ex_goodwill is None or self.wacc is None:
            return None
        return self.roic_ex_goodwill - self.wacc

    @property
    def gross_margin(self) -> float:
        return self.gross_profit / self.revenue if self.revenue else 0.0

    @property
    def operating_margin(self) -> float:
        return self.ebit / self.revenue if self.revenue else 0.0

    @property
    def fcf_margin(self) -> float:
        return self.fcf / self.revenue if self.revenue else 0.0

    @property
    def revenue_growth(self) -> float:
        return self.revenue / self.revenue_prior - 1 if self.revenue_prior else 0.0

    @property
    def fcf_conversion(self) -> float | None:
        return self.fcf / self.net_income if self.net_income > 0 else None

    @property
    def net_debt(self) -> float:
        return self.total_debt - self.cash

    @property
    def ebitda_proxy(self) -> float:
        """EBIT is used as an EBITDA stand-in when D&A is not supplied.

        This understates EBITDA and therefore OVERSTATES leverage, which is
        the direction an honest default should err in.
        """
        return self.ebit

    @property
    def net_debt_to_ebitda(self) -> float | None:
        if self.ebitda_proxy <= 0:
            return None
        return self.net_debt / self.ebitda_proxy

    @property
    def interest_coverage(self) -> float | None:
        if self.interest_expense <= 0:
            return None
        return self.ebit / self.interest_expense

    @property
    def share_change(self) -> float:
        if not self.shares_diluted_prior:
            return 0.0
        return self.shares_diluted / self.shares_diluted_prior - 1

    @property
    def market_cap(self) -> float:
        return self.price * self.shares_diluted

    @property
    def enterprise_value(self) -> float:
        return self.market_cap + self.net_debt

    @property
    def pe(self) -> float | None:
        if self.net_income <= 0:
            return None
        return self.market_cap / self.net_income

    @property
    def p_fcf(self) -> float | None:
        return self.market_cap / self.fcf if self.fcf > 0 else None

    @property
    def ev_ebit(self) -> float | None:
        return self.enterprise_value / self.ebit if self.ebit > 0 else None

    @property
    def p_sales(self) -> float:
        return self.market_cap / self.revenue if self.revenue else 0.0

    def validate(self) -> list[str]:
        problems: list[str] = []
        if self.revenue <= 0:
            problems.append("revenue must be positive")
        if self.invested_capital <= 0:
            problems.append(
                "invested capital is zero or negative (debt + equity < cash). "
                "ROIC is undefined. This happens at net-cash-rich companies and "
                "means capital intensity is not the binding question for them."
            )
        if self.wacc is None:
            problems.append(
                "no WACC supplied, so the value-creation spread cannot be "
                "computed — and that spread is the most important number here. "
                "Build one with WACCInputs and pass wacc=w.value()."
            )
        for key in ("revenue", "cfo", "total_debt"):
            if key not in self.basis:
                problems.append(f"{key}: no source recorded")
        return problems


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


@dataclass
class Check:
    name: str
    value: str
    verdict: Verdict
    note: str


def _grade(
    value: float | None,
    strong: float,
    adequate: float,
    weak: float,
    higher_is_better: bool = True,
) -> Verdict:
    if value is None:
        return Verdict.FAIL
    thresholds = (
        [(strong, Verdict.STRONG), (adequate, Verdict.ADEQUATE), (weak, Verdict.WEAK)]
        if higher_is_better
        else [(strong, Verdict.STRONG), (adequate, Verdict.ADEQUATE), (weak, Verdict.WEAK)]
    )
    for threshold, verdict in thresholds:
        if (higher_is_better and value >= threshold) or (
            not higher_is_better and value <= threshold
        ):
            return verdict
    return Verdict.FAIL


def scorecard(f: Fundamentals) -> list[Check]:
    """The five questions, graded."""
    checks: list[Check] = []

    # 1. Value creation
    spread = f.value_spread
    if spread is None:
        checks.append(
            Check(
                "ROIC vs WACC",
                "not computable",
                Verdict.FAIL,
                "Supply wacc= and ensure invested capital is positive. Without "
                "this you cannot tell a compounder from a treadmill.",
            )
        )
    else:
        ex_gw = f.value_spread_ex_goodwill
        if f.goodwill > 0 and ex_gw is not None and ex_gw > 0 and spread <= 0:
            checks.append(
                Check(
                    "ROIC vs WACC",
                    f"{f.roic:.1%} incl goodwill vs {f.roic_ex_goodwill:.1%} "
                    f"ex-goodwill, WACC {f.wacc:.1%}",
                    Verdict.ADEQUATE,
                    f"SPLIT VERDICT. On total capital the spread is "
                    f"{spread:+.1%}; excluding ${f.goodwill:,.0f} of goodwill "
                    f"it is {ex_gw:+.1%}. The operations earn well above the "
                    "cost of capital; the ACQUISITION PRICE is what drags the "
                    "blended figure down. The question is not whether the "
                    "business is good — it is whether the deal was worth it, "
                    "and that is answered by the blended ROIC rising over the "
                    "next few years as acquired earnings scale into a fixed "
                    "capital base. Flat or falling two years on means it was not.",
                )
            )
        else:
            checks.append(
            Check(
                "ROIC vs WACC",
                f"{f.roic:.1%} vs {f.wacc:.1%} = {spread:+.1%}",
                _grade(spread, 0.10, 0.03, 0.0),
                "THE test. Positive means reinvested capital creates value and "
                "growth compounds. Negative means growth destroys value and "
                "the company should be returning cash instead."
                if spread > 0
                else "NEGATIVE SPREAD. Every dollar reinvested destroys value. "
                "Growth makes this worse, not better. A low multiple here is "
                "not cheapness, it is the market pricing a treadmill.",
            )
        )

    # 2. Earnings quality
    conv = f.fcf_conversion
    if conv is None:
        _conv_verdict = Verdict.WEAK
        _conv_note = (
            "FCF / net income. Net income is negative, so the ratio carries no "
            "information rather than bad information."
        )
    elif conv > 2.0:
        # The low side of this ratio catches profit that is not becoming cash.
        # The HIGH side catches the mirror image -- cash arriving that is not
        # profit -- and grading it STRONG was a false positive. Above ~2x the
        # usual causes are customer prepayments on a growing order book,
        # working-capital release, asset sales, or a depressed denominator.
        # None of them recur forever, and a DCF built on that FCF is wrong by
        # whatever share of it is non-recurring.
        _conv_verdict = Verdict.WEAK
        _conv_note = (
            "FCF / net income. IMPLAUSIBLY HIGH, which this check used to "
            "score as a pass. Above ~2x sustained, the cash is arriving from "
            "somewhere other than profit: customer prepayments on a growing "
            "order book, a working-capital release, asset sales, or a "
            "denominator depressed by charges. Each one is temporary, so DO "
            "NOT put this FCF into a DCF until you have read the cash flow "
            "statement's working-capital lines and know how much recurs."
        )
    else:
        _conv_verdict = _grade(conv, 1.0, 0.8, 0.6)
        _conv_note = (
            "FCF / net income. Below ~0.8 sustained means reported profit is "
            "not becoming cash. Could be growth capex (fine, temporary) or "
            "receivables and capitalised costs (not fine). The ratio says "
            "where to look, not which it is."
        )
    checks.append(
        Check(
            "FCF conversion",
            "n/a (loss-making)" if conv is None else f"{conv:.2f}x",
            _conv_verdict,
            _conv_note,
        )
    )

    # 3. Solvency
    nde = f.net_debt_to_ebitda
    if f.net_debt < 0:
        checks.append(
            Check(
                "Leverage",
                f"net CASH ${abs(f.net_debt):,.0f}",
                Verdict.STRONG,
                "Net cash. Survives a downturn without needing anyone's "
                "permission, which is the whole point of a balance sheet.",
            )
        )
    else:
        checks.append(
            Check(
                "Net debt / EBIT",
                "n/a" if nde is None else f"{nde:.1f}x",
                _grade(nde, 1.0, 2.5, 4.0, higher_is_better=False),
                "Uses EBIT as an EBITDA proxy, which overstates leverage — the "
                "safe direction to be wrong in. Above ~4x, refinancing risk "
                "starts driving the equity story.",
            )
        )

    cover = f.interest_coverage
    if cover is not None:
        checks.append(
            Check(
                "Interest coverage",
                f"{cover:.1f}x",
                _grade(cover, 8.0, 4.0, 2.0),
                "EBIT / interest expense. Below 2x, a bad year becomes a "
                "solvency question rather than an earnings question.",
            )
        )

    # 4. Dilution
    chg = f.share_change
    checks.append(
        Check(
            "Share count",
            f"{chg:+.1%} YoY",
            _grade(-chg, 0.01, -0.01, -0.03),
            "Buybacks shrink the count and raise per-share value. Steady "
            "issuance means your claim is being diluted — stock compensation "
            "is a real cost even though it never appears as cash.",
        )
    )

    # 5. Profitability
    checks.append(
        Check(
            "Operating margin",
            f"{f.operating_margin:.1%}",
            _grade(f.operating_margin, 0.25, 0.12, 0.05),
            "Pricing power and operating leverage. Compare within an industry "
            "only — a distributor at 5% can be excellent and a software "
            "company at 15% can be in trouble.",
        )
    )
    checks.append(
        Check(
            "Revenue growth",
            f"{f.revenue_growth:+.1%} YoY",
            _grade(f.revenue_growth, 0.15, 0.06, 0.0),
            "Growth is only good when the value spread is positive. Pair this "
            "check with the first one; never read it alone.",
        )
    )

    return checks


def multiples_block(f: Fundamentals) -> list[str]:
    lines = ["", "WHAT YOU ARE PAYING", "-" * 72]
    rows = [
        ("P/E", f.pe, "x"),
        ("P/FCF", f.p_fcf, "x"),
        ("EV/EBIT", f.ev_ebit, "x"),
        ("P/Sales", f.p_sales, "x"),
    ]
    for name, value, unit in rows:
        shown = "n/a (negative)" if value is None else f"{value:.1f}{unit}"
        lines.append(f"  {name:<10} {shown}")
    lines.append(f"  {'Market cap':<10} ${f.market_cap:,.0f}")
    lines.append(f"  {'EV':<10} ${f.enterprise_value:,.0f}")
    lines.append(
        "\n  A multiple is meaningless alone. It is only informative against "
        "this\n  company's own history and against the value spread above. "
        "A high\n  multiple on a wide positive spread can be cheap; a low one on "
        "a\n  negative spread is a value trap with a tidy ratio."
    )
    return lines


def evaluate(f: Fundamentals) -> str:
    """Full single-company report."""
    rule = "=" * 72
    out = [rule, f"COMPANY EVALUATION — {f.ticker}   (price ${f.price:,.2f})", rule]

    problems = f.validate()
    if problems:
        out.append("\nINPUT PROBLEMS:")
        out.extend(f"  ! {p}" for p in problems)

    out.append("")
    out.append("THE FIVE QUESTIONS")
    out.append("-" * 72)

    counts = {v: 0 for v in Verdict}
    for check in scorecard(f):
        counts[check.verdict] += 1
        out.append(f"\n  [{check.verdict.value:<8}] {check.name}: {check.value}")
        for line in _wrap(check.note, 66):
            out.append(f"             {line}")

    out.extend(multiples_block(f))

    out.append("")
    out.append("SUMMARY")
    out.append("-" * 72)
    out.append(
        f"  {counts[Verdict.STRONG]} strong, {counts[Verdict.ADEQUATE]} adequate, "
        f"{counts[Verdict.WEAK]} weak, {counts[Verdict.FAIL]} failing"
    )
    spread = f.value_spread
    ex_gw = f.value_spread_ex_goodwill
    if spread is not None and spread <= 0 and ex_gw is not None and ex_gw > 0:
        out.append(
            "\n  CONCLUSION: the blended spread is negative but the ex-goodwill\n"
            "  spread is positive. This is an acquisition-price question, not a\n"
            "  business-quality question. Monitor whether blended ROIC rises."
        )
    elif spread is not None and spread <= 0:
        out.append(
            "\n  OVERRIDING CONCLUSION: the value spread is negative. Whatever "
            "else\n  scores well, this business does not earn its cost of "
            "capital, and\n  growth therefore subtracts value. Treat every other "
            "metric as\n  secondary until that changes."
        )
    elif counts[Verdict.FAIL] or counts[Verdict.WEAK] >= 3:
        out.append(
            "\n  Multiple weak or failing checks. Not disqualifying on its own — "
            "a\n  turnaround looks exactly like this — but the thesis has to "
            "explain\n  each one explicitly rather than hope it resolves."
        )
    out.append(f"\n{rule}")
    return "\n".join(out)


def _wrap(text: str, width: int) -> list[str]:
    words, lines, current = text.split(), [], ""
    for word in words:
        if len(current) + len(word) + 1 > width:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        lines.append(current)
    return lines

# ============================================================================
# MODULE: scenarios.py
# ============================================================================
# Scenario transmission engine — "what breaks, and roughly how much".
# ===================================================================
#
# METHOD
# ------
# A scenario is a named vector of factor shocks plus the reasoning that justifies
# it. Position impact is the dot product of the position's factor exposures with
# the scenario's shock vector:
#
#     r_i = sum_f  exposure[i][f] * shock[f]
#
# Portfolio impact is the weight-average of position impacts. Because the mapping
# is linear, every number the engine prints can be decomposed back into "this
# much of the loss came from this factor", which is the only property that makes
# a risk model arguable rather than oracular.
#
# WHY SCENARIOS AND NOT VALUE-AT-RISK
# -----------------------------------
# VaR answers "how bad is a bad day" using the covariance of the recent past. It
# is useless for the risks that actually threaten a ten-year concentrated book,
# because those risks have no history in the sample: an export-control regime
# change, a founder leaving, a siting moratorium. Scenario analysis handles
# exactly these — you specify the shock rather than estimating it from returns
# that never contained one.
#
# The cost is that a scenario is only as good as its calibration, and calibration
# is judgment. Hence `rationale` and `analogue` on every scenario. A scenario
# without a historical analogue is a number someone made up.
#
# SEVERITY CONVENTION
# -------------------
# Shocks are the equity impact on a hypothetical PURE PLAY with exposure 1.0.
# They are deliberately severe — a scenario calibrated to a mild outcome tells
# you nothing you did not already know. These are "this is a bad year" levels,
# not "this is the end" levels, except where marked.






@dataclass(frozen=True)
class Scenario:
    """A named macro shock with its justification."""

    key: str
    name: str
    shocks: Mapping[str, float]
    rationale: str
    analogue: str
    probability_note: str = ""

    def __post_init__(self) -> None:
        for factor in self.shocks:
            if factor not in FACTORS:
                raise ValueError(f"{self.key}: unknown factor {factor!r}")
        if not self.analogue.strip():
            raise ValueError(
                f"{self.key}: no historical analogue. A scenario you cannot "
                "anchor to something that has actually happened is a number "
                "you invented."
            )


TOTAL_LOSS = -1.0


@dataclass
class PositionImpact:
    ticker: str
    weight: float
    raw_return: float
    by_factor: dict[str, float] = field(default_factory=dict)

    @property
    def total_return(self) -> float:
        """Impact floored at a total loss.

        The factor model is LINEAR and ADDITIVE, so a position loading heavily
        on several factors that a scenario all shocks at once can compute below
        -100%. That is arithmetically meaningless for a long equity position:
        you cannot lose more than you paid.

        It is also a warning about the method rather than a finding about the
        company. Real factor shocks to a single name are correlated, not
        additive — a memory price collapse IS partly a beta event for a memory
        company, so counting both at full weight double-counts. When a position
        hits this floor, read the scenario as "this position is probably a
        total loss here" and stop trying to read precision into the number.
        """
        return max(self.raw_return, TOTAL_LOSS)

    @property
    def floored(self) -> bool:
        return self.raw_return < TOTAL_LOSS

    @property
    def contribution(self) -> float:
        """This position's share of the portfolio-level move."""
        return self.weight * self.total_return

    def dominant_factor(self) -> tuple[str, float]:
        if not self.by_factor:
            return ("none", 0.0)
        return min(self.by_factor.items(), key=lambda kv: kv[1])


@dataclass
class ScenarioResult:
    scenario: Scenario
    positions: list[PositionImpact]
    portfolio_return: float

    def factor_attribution(self) -> dict[str, float]:
        """Decompose the portfolio move into weighted factor contributions."""
        out: dict[str, float] = {}
        for pos in self.positions:
            for factor, impact in pos.by_factor.items():
                out[factor] = out.get(factor, 0.0) + pos.weight * impact
        return dict(sorted(out.items(), key=lambda kv: kv[1]))

    def dollar_impact(self, portfolio_value: float) -> float:
        return portfolio_value * self.portfolio_return


# ---------------------------------------------------------------------------
# The scenario library
# ---------------------------------------------------------------------------

SCENARIOS: dict[str, Scenario] = {
    "ai_capex_winter": Scenario(
        key="ai_capex_winter",
        name="AI capex winter",
        shocks={"ai_capex": -0.40, "semi_rd": -0.10, "market_beta": -0.12},
        rationale=(
            "Hyperscalers cut AI capital spending ~30% after a year in which "
            "monetization disappoints relative to the buildout. Suppliers take "
            "the hit first and hardest; R&D budgets follow much later and much "
            "less, because design programs already underway are expensive to "
            "stop and restart."
        ),
        analogue=(
            "Telecom equipment 2001-02: carrier capex fell ~50% from peak and "
            "equipment vendors lost 70-90% while the services layer survived. "
            "Also memory 2019 and 2023, where capex cuts led revenue by "
            "two to three quarters."
        ),
        probability_note=(
            "Not a forecast. This is the single most likely way a concentrated "
            "AI book loses half its value, so it is the scenario that should "
            "set position sizing."
        ),
    ),
    "datacenter_moratorium": Scenario(
        key="datacenter_moratorium",
        name="Data-center siting moratorium wave",
        shocks={"ai_capex": -0.22, "regulatory": -0.08, "market_beta": -0.05},
        rationale=(
            "State and local siting restrictions spread materially. The binding "
            "constraint becomes permits and interconnection rather than capital "
            "or chips. Buildout slows without demand falling, which compresses "
            "supplier revenue while leaving the demand narrative intact — so "
            "multiples hold up better than in a true capex winter."
        ),
        analogue=(
            "Already in motion: New York EO 62 (14 July 2026) paused permits "
            "above 50MW; moratorium bills pending in PA (HB 2533), MI (SB "
            "1018/1020), OK, NH, SD; 16 states considered statewide measures in "
            "2026 per NCSL. Oregon and Virginia have enacted differential "
            "pricing and consumption taxes respectively."
        ),
        probability_note=(
            "Partially realized already. The question is magnitude, not whether."
        ),
    ),
    "eda_export_denial": Scenario(
        key="eda_export_denial",
        name="EDA export regime tightens to denial",
        shocks={"china_policy": -0.35, "semi_rd": -0.05},
        rationale=(
            "BIS moves EDA from license-required to effective license-denial "
            "for China, or expands restricted ECCNs. China revenue goes to "
            "approximately zero rather than merely declining, and Design IP "
            "takes a second hit as design starts stop."
        ),
        analogue=(
            "The 29 May 2025 'is-informed' letter already did a milder version "
            "of this: Synopsys China revenue fell 22% in FY2025 from a ~$1B / "
            "~16%-of-revenue base. Equipment precedent is harsher — the October "
            "2022 and 2023 rules took some tool vendors' China business down by "
            "more than half."
        ),
        probability_note=(
            "Elevated. Chip Security Act and AI Overwatch Act are moving "
            "through the NDAA; a Democratic Congress with subpoena power seats "
            "on 3 January 2027; the Huang affair has discredited the industry's "
            "principal lobbyist against controls."
        ),
    ),
    "semi_rd_recession": Scenario(
        key="semi_rd_recession",
        name="Semiconductor R&D recession",
        shocks={"semi_rd": -0.45, "ai_capex": -0.25, "market_beta": -0.15},
        rationale=(
            "Aggregate R&D spending at the top five semiconductor customers "
            "declines year over year. This is the scenario that actually breaks "
            "an EDA thesis, because a take-rate business shrinks with the base "
            "no matter how good the software or how high the share. It has "
            "historically required a genuine industry downturn, not merely a "
            "soft patch."
        ),
        analogue=(
            "2008-09 and 2001-02 are the only two periods in modern "
            "semiconductor history when aggregate industry R&D actually "
            "declined year over year. Even the 2019 and 2023 memory busts left "
            "R&D growing."
        ),
        probability_note=(
            "Low probability, high severity. This is the SNPS-2 tripwire: watch "
            "the budgets, not the stock price."
        ),
    ),
    "agentic_seat_compression": Scenario(
        key="agentic_seat_compression",
        name="Agentic AI compresses SaaS seat counts",
        shocks={
            "saas_disintermediation": -0.45,
            "digital_services_tax": -0.08,
            "enterprise_it": -0.15,
            "market_beta": -0.08,
        },
        rationale=(
            "Per-seat pricing breaks down as agents do work that previously "
            "required headcount. Customers renew at lower seat counts, and the "
            "vendor's migration to consumption pricing does not keep pace. "
            "State digital-services taxes add a parallel squeeze on the same "
            "budget line. Note that revenue keeps growing throughout the early "
            "phase — the damage shows in cRPO and in the multiple long before "
            "it reaches the income statement, which is what makes it so easy to "
            "dismiss as sentiment."
        ),
        analogue=(
            "Already in motion. ServiceNow is down ~44% over the year to "
            "November 2026 against the S&P up ~11%, while Q3 2026 subscription "
            "revenue grew 21% and FCF margin guidance ROSE to 36%. The entire "
            "decline to date is multiple compression on a forward thesis. "
            "Structural precedent: Nokia and BlackBerry kept growing revenue "
            "for several quarters after the iPhone made their pricing model "
            "obsolete."
        ),
        probability_note=(
            "Partially realized. The open question is whether consumption "
            "pricing substitutes for lost seats fast enough. Q4 cRPO is the "
            "test, not revenue and not margin."
        ),
    ),
    "gov_budget_squeeze": Scenario(
        key="gov_budget_squeeze",
        name="Government space and industrial-policy budget squeeze",
        shocks={"gov_appropriation": -0.35, "market_beta": -0.10},
        rationale=(
            "Appropriations tighten under divided government and deficit "
            "politics. Civil space, defense space and industrial-policy "
            "subsidies are discretionary and therefore first in line. Included "
            "specifically so that the ballast candidates are stressed on THEIR "
            "risk rather than only on the book's existing ones — a diversifier "
            "that is never stress-tested is just an unexamined position."
        ),
        analogue=(
            "NASA budget flatlined in real terms through most of the 2010s. "
            "Sequestration (2013) cut defense procurement ~8% across the board. "
            "CHIPS Act disbursement has repeatedly slipped against schedule."
        ),
    ),
    "memory_cycle_bust": Scenario(
        key="memory_cycle_bust",
        name="Memory capacity cycle turns",
        shocks={
            "memory_cycle": -0.55,
            "ai_capex": -0.15,
            "market_beta": -0.12,
            "semi_rd": -0.05,
        },
        rationale=(
            "The capacity funded at peak margins arrives. Gross margins "
            "normalize from the high 80s toward the long-run 25-35% "
            "mid-cycle level, and because operating leverage works both ways, "
            "earnings fall far more than revenue does. Note what this scenario "
            "does NOT require: no demand collapse, no thesis being wrong, no "
            "recession. It requires only that the industry does what peak "
            "margins have always caused it to do, which is build."
        ),
        analogue=(
            "Every memory cycle on record. 2017-19: DRAM contract prices fell "
            "roughly 60% from peak and Micron's gross margin went from ~61% to "
            "~20% in five quarters. 2021-23: a second round, with Micron "
            "posting negative gross margins at the trough. In both cases "
            "revenue stayed positive the whole way down while the equity fell "
            "60-80%. The lag from capex decision to new supply is two to three "
            "years, which is why the peak looks most durable right before it "
            "is not."
        ),
        probability_note=(
            "Not a forecast of timing. The scenario exists because an 87% "
            "gross margin in a fungible-product industry has a half-life, and "
            "the capex that ends it has already been committed."
        ),
    ),
    "credit_tightening": Scenario(
        key="credit_tightening",
        name="Credit tightens for AI infrastructure debt",
        shocks={
            "financing_cost": -0.60,
            "ai_capex": -0.20,
            "market_volatility": -0.25,
            "market_beta": -0.12,
        },
        rationale=(
            "Lenders reprice GPU-collateralized debt after questioning the "
            "assumed useful life of the hardware. Spreads widen, the "
            "refinancing window narrows, and companies funding depreciating "
            "assets with borrowed money face fixed obligations against falling "
            "rental rates. Note that this requires no fall in AI demand — only "
            "that creditors change their minds about collateral value."
        ),
        analogue=(
            "Fibre-optic capacity 2001-02: carriers financed infrastructure "
            "with debt against assumed demand, lenders withdrew, and Global "
            "Crossing and WorldCom failed with the fibre still in the ground "
            "and still useful. Also 2008 commercial mortgage REITs, where "
            "assets kept producing income while the financing disappeared."
        ),
        probability_note=(
            "The specific question is GPU depreciation schedules. If economic "
            "life is four years rather than six, the collateral is worth less "
            "than the loans against it and the equity is the first loss."
        ),
    ),
    "rate_shock_150bp": Scenario(
        key="rate_shock_150bp",
        name="Long-rate shock, +150bp on the 10Y",
        shocks={"rates_duration": -0.30, "market_beta": -0.10, "market_volatility": -0.20,
                "financing_cost": -0.35},
        rationale=(
            "Term premium expands on fiscal supply and a re-steepening curve. "
            "High-multiple equities de-rate in proportion to duration: the "
            "further out the cash flows, the harder the discounting bites. No "
            "earnings downgrade is required for this to hurt."
        ),
        analogue=(
            "2022: the 10Y rose roughly 230bp and the highest-multiple software "
            "names lost 50-70% with revenue still growing. Multiple compression "
            "alone did all of it."
        ),
    ),
    # Added after a coverage audit found clinical_regulatory and ad_cycle were
    # DEAD FACTORS: exposures written on real positions that no scenario
    # shocked. The effect was to flatter exactly the names carrying them --
    # CORT ranked first on return-per-unit-of-downside because the only risk
    # the engine could see was its beta of 0.75. A factor with no scenario is
    # not a conservative omission, it is a silent subsidy.
    "clinical_rejection": Scenario(
        key="clinical_rejection",
        name="Drug rejection or safety signal at a single-product biotech",
        shocks={"clinical_regulatory": -0.45, "regulatory": -0.15,
                "market_beta": -0.05, "rates_duration": -0.10},
        rationale=(
            "A dated FDA action goes the wrong way, or a label carries a "
            "warning severe enough to cap uptake. For a company whose value "
            "sits in one or two molecules this is not a derating, it is the "
            "removal of a branch of the tree. The shock is deliberately large "
            "because the event is binary and the downside is not diversified "
            "away inside the company."
        ),
        analogue=(
            "Corcept itself: the FDA issued a complete response letter on "
            "relacorilant for hypercortisolism in late 2025, and the stock "
            "fell from roughly $115 at the end of September 2026 to about $73 "
            "by mid-November -- around 37% in seven weeks, with the resubmitted "
            "PDUFA still pending on 17 December 2026. More broadly: Sarepta, "
            "Intercept and Amarin all lost 40-70% in a day on single "
            "regulatory decisions."
        ),
        probability_note=(
            "Not a tail event when a PDUFA is dated and the application has "
            "already drawn one CRL. Size the position as though this scenario "
            "and the approval case are both live."
        ),
    ),
    "ad_recession": Scenario(
        key="ad_recession",
        name="Advertising recession",
        shocks={"ad_cycle": -0.35, "consumer_spending": -0.20,
                "market_beta": -0.12, "market_volatility": -0.15},
        rationale=(
            "Advertising is the first line cut in a corporate budget squeeze "
            "and the first restored on recovery, which makes it violently "
            "cyclical while looking like a stable annuity in good years. This "
            "matters because the book's largest position still earns the "
            "majority of its revenue from ads, a fact the AI narrative "
            "obscures on both the way up and the way down."
        ),
        analogue=(
            "2008-09: US ad spending fell roughly 13% in a year. 2022: digital "
            "ad growth went from ~35% to near zero in three quarters and "
            "Alphabet fell about 39% peak to trough while still growing "
            "revenue and buying back stock."
        ),
    ),
    "broad_drawdown": Scenario(
        key="broad_drawdown",
        name="Broad equity drawdown, -25%",
        shocks={"market_beta": -0.25, "rates_duration": -0.10, "market_volatility": -0.30,
                "consumer_spending": -0.15, "commodity_cycle": -0.20},
        rationale=(
            "A garden-variety bear market with no thesis-specific cause. "
            "Included because it is the most likely large loss in any given "
            "decade and because it tests the concentration-expiry arithmetic "
            "without requiring anything in the book to be wrong."
        ),
        analogue=(
            "The S&P 500 has drawn down 20%+ roughly once every six years since "
            "1950. Over a ten-year horizon this is closer to a certainty than "
            "a scenario."
        ),
    ),
    "ai_leadership_crisis": Scenario(
        key="ai_leadership_crisis",
        name="Governance shock at an AI bellwether",
        shocks={"ai_capex": -0.15, "market_beta": -0.10, "regulatory": -0.15},
        rationale=(
            "A founder-dependent leader at a systemically important AI company "
            "departs abruptly under a cloud. Direct damage is modest and "
            "company-specific; the transmission is sentiment and an invitation "
            "to policymakers who were already looking for a reason to act."
        ),
        analogue=(
            "NVIDIA, November 2026: Huang resigned amid an alleged Chinese "
            "intelligence matter; the stock fell 11-12%, bipartisan calls for a "
            "federal probe followed, and lawmakers moved to attach the Chip "
            "Security Act and AI Overwatch Act to the NDAA."
        ),
        probability_note="Realized once already in this book's lifetime.",
    ),
}


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


def run_scenario(
    scenario: Scenario,
    exposures: Mapping[str, ExposureSet],
    weights: Mapping[str, float],
) -> ScenarioResult:
    """Apply one scenario to a weighted book."""
    impacts: list[PositionImpact] = []
    for ticker, weight in weights.items():
        profile = exposures.get(ticker)
        if profile is None:
            raise KeyError(
                f"no factor profile for {ticker!r}. Declare one in factors.py "
                "before putting it in the book — an undeclared position is an "
                "unmeasured risk."
            )
        betas = profile.as_map()
        by_factor = {
            factor: betas.get(factor, 0.0) * shock
            for factor, shock in scenario.shocks.items()
            if betas.get(factor, 0.0) != 0.0
        }
        impacts.append(
            PositionImpact(
                ticker=ticker,
                weight=weight,
                raw_return=sum(by_factor.values()),
                by_factor=by_factor,
            )
        )
    portfolio_return = sum(i.contribution for i in impacts)
    return ScenarioResult(scenario, impacts, portfolio_return)


def run_all(
    exposures: Mapping[str, ExposureSet],
    weights: Mapping[str, float],
    keys: Sequence[str] | None = None,
) -> list[ScenarioResult]:
    """Run the full library (or a named subset), worst outcome first."""
    chosen = [SCENARIOS[k] for k in keys] if keys else list(SCENARIOS.values())
    results = [run_scenario(s, exposures, weights) for s in chosen]
    return sorted(results, key=lambda r: r.portfolio_return)

# ============================================================================
# MODULE: risk.py
# ============================================================================
# Concentration and correlation diagnostics — measuring what you cannot see.
# ==========================================================================
#
# THE PROBLEM THIS SOLVES
# -----------------------
# A book of three or four names *feels* diversified because it has more than one
# name in it. Whether it actually is depends on whether those names lose money
# for the same reason, and that is not something intuition is good at. These are
# the numbers that answer it.
#
# EFFECTIVE NUMBER OF POSITIONS (inverse Herfindahl)
# --------------------------------------------------
#     HHI  = sum_i w_i^2
#     N_eff = 1 / HHI
#
# Four equal positions give N_eff = 4. Four positions weighted 70/10/10/10 give
# N_eff = 2.0 — you own four things and carry the concentration of two. N_eff
# counts *weights only*; it says nothing about whether the positions are alike.
#
# EFFECTIVE NUMBER OF BETS (correlation-adjusted)
# -----------------------------------------------
#     DR    = (sum_i w_i * sigma_i) / sigma_portfolio
#     N_bet = DR^2
#
# The diversification ratio compares the weighted-average standalone volatility
# to the realized portfolio volatility. If positions were uncorrelated the
# portfolio vol would be much lower than the average, DR would be large, and
# N_bet would approach the position count. When everything moves together, DR
# approaches 1 and N_bet approaches 1 — you own one bet wearing several tickers.
#
# This is the number that matters for a thematic book, and it is almost always
# worse than the position count suggests.
#
# FACTOR CONCENTRATION
# --------------------
# Weight-average absolute factor exposure across the book. A book can look
# diversified by ticker, by sector, even by correlation over a quiet sample, and
# still have every position loading on the same factor. This catches that
# directly rather than inferring it from returns that may not contain a shock.
#
# DATA NOTE
# ---------
# Correlation requires a return history, which this package does not fetch for
# you. Supply a DataFrame of daily closes (dates x tickers) from whatever source
# you use. Without it, the weight-based metrics still work and the
# correlation-based ones are skipped rather than faked.






TRADING_DAYS = 252


@dataclass
class ConcentrationReport:
    n_positions: int
    hhi: float
    effective_positions: float
    largest_weight: float
    largest_ticker: str
    top_two_share: float

    def verdict(self) -> str:
        ratio = self.effective_positions / self.n_positions if self.n_positions else 0.0
        if ratio > 0.90:
            evenness = "Evenly weighted — weight concentration is not the issue."
        elif ratio > 0.70:
            evenness = "Mild weight concentration; tolerable."
        else:
            evenness = (
                f"Heavy weight concentration: {self.n_positions} positions "
                f"carrying the risk of {self.effective_positions:.1f}."
            )
        if self.n_positions < 4:
            evenness += (
                f" Separately: {self.n_positions} positions is a small absolute "
                "count. Even weighting does not help when a single thesis error "
                "costs a third of the book — and this metric cannot see whether "
                "the positions are alike. Read it with the factor table below."
            )
        return evenness


@dataclass
class CorrelationReport:
    tickers: list[str]
    matrix: pd.DataFrame
    average_pairwise: float
    diversification_ratio: float
    effective_bets: float
    portfolio_vol: float
    window_days: int

    def verdict(self) -> str:
        if self.average_pairwise > 0.75:
            quality = (
                "These are not separate positions in any risk sense. They are "
                "one bet with several tickers on it."
            )
        elif self.average_pairwise > 0.55:
            quality = (
                "Substantially the same bet. Diversification here is nominal, "
                "not economic."
            )
        elif self.average_pairwise > 0.35:
            quality = "Related but not identical. Some genuine spread of risk."
        else:
            quality = "Genuinely distinct risk drivers."
        return (
            f"Average pairwise correlation {self.average_pairwise:.2f} over "
            f"{self.window_days} days. Effective bets: {self.effective_bets:.1f} "
            f"across {len(self.tickers)} positions. {quality}"
        )


@dataclass
class FactorConcentration:
    loadings: dict[str, float]

    def dominant(self) -> tuple[str, float]:
        if not self.loadings:
            return ("none", 0.0)
        return max(self.loadings.items(), key=lambda kv: abs(kv[1]))

    def verdict(self) -> str:
        factor, load = self.dominant()
        if abs(load) > 0.70:
            return (
                f"Dominant factor '{factor}' at {load:+.2f} weighted loading. "
                "A single shock to this factor moves most of the book at once; "
                "position count is not protecting you."
            )
        if abs(load) > 0.45:
            return f"Concentrated in '{factor}' at {load:+.2f}; material but not extreme."
        return f"No single factor dominates; largest is '{factor}' at {load:+.2f}."


def concentration(weights: Mapping[str, float]) -> ConcentrationReport:
    if not weights:
        raise ValueError("no weights supplied")
    items = sorted(weights.items(), key=lambda kv: kv[1], reverse=True)
    w = np.array([v for _, v in items], dtype=float)
    total = w.sum()
    if not np.isclose(total, 1.0, atol=1e-6):
        w = w / total  # normalize rather than refuse; callers pass sub-books
    hhi = float(np.sum(w**2))
    return ConcentrationReport(
        n_positions=len(items),
        hhi=hhi,
        effective_positions=1.0 / hhi,
        largest_weight=float(w[0]),
        largest_ticker=items[0][0],
        top_two_share=float(w[:2].sum()),
    )


def correlation(
    prices: pd.DataFrame, weights: Mapping[str, float]
) -> CorrelationReport:
    """Correlation diagnostics from a dates x tickers frame of closes."""
    tickers = [t for t in weights if t in prices.columns]
    missing = [t for t in weights if t not in prices.columns]
    if missing:
        raise KeyError(f"no price history for: {missing}")
    if len(tickers) < 2:
        raise ValueError("correlation needs at least two positions with history")

    # fill_method=None is explicit for cross-version pandas: 2.1+ deprecated
    # the old forward-filling default, and silently filling gaps would
    # manufacture zero-return days that bias correlation upward.
    rets = prices[tickers].pct_change(fill_method=None).dropna()
    if len(rets) < 60:
        raise ValueError(
            f"only {len(rets)} return observations; correlation estimated on "
            "less than a quarter of data is noise."
        )

    w = np.array([weights[t] for t in tickers], dtype=float)
    w = w / w.sum()

    corr = rets.corr()
    cov = rets.cov().to_numpy() * TRADING_DAYS
    vols = np.sqrt(np.diag(cov))

    port_var = float(w @ cov @ w)
    port_vol = float(np.sqrt(port_var))
    weighted_avg_vol = float(w @ vols)
    dr = weighted_avg_vol / port_vol if port_vol > 0 else 1.0

    n = len(tickers)
    upper = corr.to_numpy()[np.triu_indices(n, k=1)]

    return CorrelationReport(
        tickers=tickers,
        matrix=corr,
        average_pairwise=float(np.mean(upper)),
        diversification_ratio=dr,
        effective_bets=dr**2,
        portfolio_vol=port_vol,
        window_days=len(rets),
    )


def factor_concentration(
    exposures: Mapping[str, ExposureSet], weights: Mapping[str, float]
) -> FactorConcentration:
    """Weight-average factor loading across the book.

    RAISES ON AN UNKNOWN TICKER, as of 30 Dec 2026. It used to `continue`
    past one, and that silent skip corrupted a live report without anyone
    noticing. Real holdings were NVDA and IONQ; `BOOK` still listed AMD and
    had never heard of either, so both were dropped and the report printed:

        ai_capex  +0.06        (truth: +0.25)
        AI/semiconductor complex is 79.8%

    Those two lines contradict each other on their face -- a book that is
    four-fifths AI with no AI-capex loading -- and the contradiction survived
    because the wrong number was the reassuring one. `run_scenario` already
    raised in this situation; this function disagreed with it, so the same
    bad input crashed one section and quietly falsified another.

    The caller's job is to pass merged profiles, e.g. {**BOOK, **CANDIDATES}.
    """
    out: dict[str, float] = {}
    total = sum(weights.values()) or 1.0
    missing = [t for t in weights if t not in exposures]
    if missing:
        raise KeyError(
            f"no factor profile for {missing!r}. A position with no declared "
            "exposures is an unmeasured risk, and averaging the rest without "
            "it understates every loading it would have carried. Pass merged "
            "profiles ({**BOOK, **CANDIDATES}) or declare it in factors.py."
        )
    for ticker, weight in weights.items():
        for factor, beta in exposures[ticker].as_map().items():
            out[factor] = out.get(factor, 0.0) + beta * (weight / total)
    return FactorConcentration(dict(sorted(out.items(), key=lambda kv: -abs(kv[1]))))


def rebuild_years(
    portfolio_value: float, drawdown_pct: float, annual_contribution: float
) -> float:
    """Years of contributions required to replace a drawdown of given depth."""
    if annual_contribution <= 0:
        return float("inf")
    return (portfolio_value * drawdown_pct) / annual_contribution


def horizon_grid(
    portfolio_value: float,
    annual_contribution: float,
    depths: tuple[float, ...] = (0.25, 0.40, 0.50, 0.65),
) -> list[tuple[float, float, float]]:
    """(depth, dollars lost, years to rebuild) across a range of drawdowns.

    The point of the grid is that the ladder in §5 is a step function applied to
    a continuous problem. Seeing the whole curve makes it obvious where the
    policy's thresholds actually bite.
    """
    return [
        (d, portfolio_value * d, rebuild_years(portfolio_value, d, annual_contribution))
        for d in depths
    ]

# ============================================================================
# MODULE: review.py
# ============================================================================
# Portfolio review — the entry point that ties the package together.
# ==================================================================
#
# USAGE
# -----
#     python3.13 -m mandate.review
#     python3.13 -m mandate.review --portfolio portfolio.json
#     python3.13 -m mandate.review --prices closes.csv       # enables correlation
#     python3.13 -m mandate.review --candidate AMD           # add a hypothetical
#     python3.13 -m mandate.review --brief AMD               # print research brief
#
# `--prices` expects a CSV with a date index and one column per ticker of
# adjusted closes. Without it, correlation diagnostics are SKIPPED rather than
# estimated from nothing — a correlation number invented from no data is worse
# than no correlation number.
#
# `--candidate TICKER` re-runs the whole review with that candidate added at the
# equal-cost-basis target, so you can see what a position would do to the book
# BEFORE buying it rather than after.






# Every profile the engine knows, held or not. Added 30 Dec 2026.
#
# `BOOK` is a hand-maintained list of what is supposedly held, and it drifted:
# it still named AMD, which had been sold, and had never been given NVDA or
# IONQ, which were held. The actual holdings come from portfolio.json, so BOOK
# is metadata about the holdings rather than the holdings themselves -- and
# passing it where a PROFILE LOOKUP was wanted meant two real positions could
# not be found. `run_scenario` raised; `factor_concentration` silently skipped
# them and printed an ai_capex loading of +0.06 against a true +0.25.
#
# Nothing downstream wants "the profiles of things I think are held". It wants
# "the profile of this ticker", which is this.
PROFILES = {**BOOK, **CANDIDATES}

RULE = "=" * 78
THIN = "-" * 78


def load_book(path: Path) -> tuple[Book, float, bool]:
    """Load the portfolio file. Returns (book, annual_contribution, using_basis)."""
    data = json.loads(path.read_text())
    using_basis = False
    positions: list[Position] = []
    for row in data["positions"]:
        mv = row.get("market_value")
        if mv is None:
            mv = row["cost_basis"]
            using_basis = True
        positions.append(
            Position(
                ticker=row["ticker"],
                cost_basis=float(row["cost_basis"]),
                market_value=float(mv),
                theme=row["theme"],
                sleeve=row.get("sleeve", "core"),
            )
        )
    book = Book(
        positions=positions,
        cash=float(data.get("cash", 0.0)),
        cash_purpose=data.get("cash_purpose", ""),
        cash_decision_date=data.get("cash_decision_date", ""),
    )
    return book, float(data.get("annual_contribution", 2740.0)), using_basis


def section(title: str) -> None:
    print(f"\n{RULE}\n{title}\n{RULE}")


def report_assumptions() -> int:
    """Validate the assumption layer before trusting anything built on it."""
    section("0. ASSUMPTION INTEGRITY")
    problems = validate_all(BOOK) + validate_all(CANDIDATES)
    if problems:
        print("The factor layer has problems. Downstream numbers are unreliable:\n")
        for p in problems:
            print(f"  ! {p}")
        return 1
    n_book = len(BOOK)
    n_cand = len(CANDIDATES)
    print(
        f"  OK  {n_book} held + {n_cand} candidate profiles; every exposure "
        "carries a written basis."
    )
    print(
        "      Reminder: these are sourced opinions, not measurements. Every\n"
        "      scenario number below is downstream of them."
    )
    return 0


def report_policy(book: Book, contribution: float, using_basis: bool) -> None:
    section("1. POLICY AUDIT")
    if using_basis:
        print(
            "  NOTE  market_value is unset, so weights below are COST-BASIS\n"
            "        weights. That flatters concentration: winners are\n"
            "        understated. Fill in real values for the true picture.\n"
        )
    findings = audit(book, contribution)
    breaches = sum(1 for f in findings if f.severity is Severity.BREACH)
    warnings = sum(1 for f in findings if f.severity is Severity.WARNING)
    for f in findings:
        print(f"  {f}")
    print(f"\n  {breaches} breach(es), {warnings} warning(s).")

    # Domicile, which is an arithmetic question in a Roth rather than a
    # preference. Foreign withholding on a dividend is unrecoverable here:
    # there is no US tax liability for a foreign tax credit to offset. This
    # prints only when a HELD position is a non-US issuer, so it stays silent
    # for an all-US book instead of adding noise.
    profiles = PROFILES
    notes = [
        profiles[p.ticker].roth_withholding_note()
        for p in book.positions
        if p.ticker in profiles
        and profiles[p.ticker].roth_withholding_note() is not None
    ]
    if notes:
        print("\n  DOMICILE — foreign withholding is unrecoverable in a Roth")
        for n in notes:
            print(f"    ! {n}")
        print(
            "    A US-only rule is the right default for THIS account type, "
            "and it\n    over-excludes in exactly two cases: a foreign issuer "
            "paying no\n    dividend, and a Canadian one (IRAs are exempt "
            "under treaty Art. XXI)."
        )


def report_risk(book: Book, contribution: float, prices: pd.DataFrame | None) -> None:
    section("2. CONCENTRATION")
    weights = book.weights()
    conc = risk.concentration(weights)
    print(f"  Positions:            {conc.n_positions}")
    print(f"  Effective positions:  {conc.effective_positions:.2f}  (1 / HHI)")
    print(f"  Largest:              {conc.largest_ticker} at {conc.largest_weight:.1%}")
    print(f"  Top two combined:     {conc.top_two_share:.1%}")
    print(f"\n  {conc.verdict()}")

    section("3. FACTOR CONCENTRATION")
    fc = risk.factor_concentration(PROFILES, weights)
    for factor, load in fc.loadings.items():
        bar = "#" * int(abs(load) * 40)
        print(f"  {factor:<16} {load:+.2f}  {bar}")
    print(f"\n  {fc.verdict()}")

    if prices is not None:
        section("4. CORRELATION")
        try:
            cr = risk.correlation(prices, weights)
            print(cr.matrix.round(2).to_string())
            print(f"\n  Portfolio volatility:   {cr.portfolio_vol:.1%} annualized")
            print(f"  Diversification ratio:  {cr.diversification_ratio:.2f}")
            print(f"\n  {cr.verdict()}")
        except (KeyError, ValueError) as exc:
            print(f"  SKIPPED: {exc}")
    else:
        section("4. CORRELATION")
        print(
            "  SKIPPED — no price history supplied (--prices closes.csv).\n"
            "  Not estimated. A correlation invented from no data is worse than\n"
            "  an absent one, because it looks like a measurement."
        )

    section("5. DRAWDOWN RECOVERY (§5 concentration expiry)")
    print(f"  Contribution assumption: ${contribution:,.0f}/yr\n")
    print(f"  {'Drawdown':>10} {'Dollars lost':>14} {'Years to rebuild':>18}")
    for depth, dollars, years in risk.horizon_grid(book.total_value, contribution):
        flag = "  <-- past the 5-year limit" if years > 5 else ""
        print(f"  {depth:>9.0%} {dollars:>14,.0f} {years:>18.1f}{flag}")


def report_scenarios(book: Book) -> None:
    section("6. SCENARIO ANALYSIS")
    weights = book.weights()
    value = book.total_value
    results = scenarios.run_all(PROFILES, weights)

    print(f"  Portfolio ${value:,.0f} (equity ${book.equity_value:,.0f} + cash ${book.cash:,.0f})")
    print("  Equity impacts below; cash is unshocked, so whole-portfolio")
    print("  damage is proportionally smaller while the cash is uninvested.\n")
    width = max(len(r.scenario.name) for r in results)
    print(f"  {'Scenario':<{width}} {'Equity':>9} {'Dollars':>12}")
    print(f"  {THIN[:width + 23]}")
    for r in results:
        dollars = book.equity_value * r.portfolio_return
        print(f"  {r.scenario.name:<{width}} {r.portfolio_return:>8.1%} {dollars:>12,.0f}")

    worst = results[0]
    print(f"\n{THIN}")
    print(f"  WORST CASE: {worst.scenario.name}")
    print(f"{THIN}")
    print(f"  {worst.scenario.rationale}\n")
    print(f"  Analogue: {worst.scenario.analogue}\n")
    if worst.scenario.probability_note:
        print(f"  Note: {worst.scenario.probability_note}\n")

    print("  By position:")
    for pos in sorted(worst.positions, key=lambda p: p.total_return):
        factor, impact = pos.dominant_factor()
        flag = "  TOTAL LOSS (model floored; see note)" if pos.floored else ""
        print(
            f"    {pos.ticker:<7} {pos.total_return:>7.1%}   "
            f"(worst factor: {factor} at {impact:+.1%}){flag}"
        )
    if any(p.floored for p in worst.positions):
        print(
            "\n  NOTE: a position computed below -100% and was floored. The\n"
            "  factor model is additive, so heavy loadings on several factors\n"
            "  that one scenario shocks together overstate the loss — real\n"
            "  shocks to a single name are correlated, not additive. Read it\n"
            "  as 'probably a total loss here', not as a precise figure."
        )

    print("\n  Factor attribution of the portfolio move:")
    for factor, contribution in worst.factor_attribution().items():
        print(f"    {factor:<16} {contribution:+.2%}")


def report_candidate(book: Book, ticker: str, contribution: float) -> None:
    section(f"7. CANDIDATE TEST — {ticker} at ${TARGET_COST_BASIS:,.0f}")
    if ticker not in CANDIDATES and ticker not in BOOK:
        print(f"  No factor profile for {ticker}. Declare one in factors.py first.")
        print("  An undeclared position is an unmeasured risk.")
        return

    profile = CANDIDATES.get(ticker) or BOOK[ticker]
    theme_guess = "ai_hardware"
    hypothetical = Book(
        positions=book.positions
        + [
            Position(
                ticker=ticker,
                cost_basis=TARGET_COST_BASIS,
                market_value=TARGET_COST_BASIS,
                theme=theme_guess,
                sleeve="core",
            )
        ],
        cash=max(0.0, book.cash - TARGET_COST_BASIS),
        cash_purpose=book.cash_purpose,
        cash_decision_date=book.cash_decision_date,
    )

    print(f"  Thesis on file: {profile.thesis}\n")

    before = risk.factor_concentration(PROFILES, book.weights())
    merged = {**PROFILES, ticker: profile}
    after = risk.factor_concentration(merged, hypothetical.weights())

    print(f"  {'Factor':<16} {'before':>8} {'after':>8} {'change':>9}")
    print(f"  {THIN[:45]}")
    for factor in sorted(set(before.loadings) | set(after.loadings)):
        b = before.loadings.get(factor, 0.0)
        a = after.loadings.get(factor, 0.0)
        marker = "  <--" if abs(a) > abs(b) + 0.05 else ""
        print(f"  {factor:<16} {b:>+8.2f} {a:>+8.2f} {a - b:>+9.2f}{marker}")

    print(f"\n  {after.verdict()}")

    cb = risk.concentration(book.weights())
    ca = risk.concentration(hypothetical.weights())
    print(
        f"\n  Effective positions: {cb.effective_positions:.2f} -> "
        f"{ca.effective_positions:.2f}"
    )

    print("\n  Policy effect of the addition:")
    for f in audit(hypothetical, contribution):
        if f.severity is not Severity.NOTE:
            print(f"    {f}")


def script_dir() -> Path:
    """Directory of this file, or the working directory when run interactively.

    `__file__` is undefined when a function is called from an interactive
    console — Spyder's runfile sets it during execution and it is not present
    afterwards. Depending on it means `main()` works on F5 and raises
    NameError the moment someone calls it from the prompt, which is exactly
    the workflow this tool is meant to support.
    """
    try:
        return Path(__file__).resolve().parent
    except NameError:
        return Path.cwd()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    here = script_dir()
    parser.add_argument("--portfolio", type=Path, default=here / "portfolio.json")
    parser.add_argument("--prices", type=Path, default=None)
    parser.add_argument("--candidate", type=str, default=None)
    parser.add_argument("--brief", type=str, default=None)
    args = parser.parse_args(argv)

    if args.brief:
        print(brief(args.brief.upper()))
        return 0

    if not args.portfolio.exists():
        print(f"portfolio file not found: {args.portfolio}", file=sys.stderr)
        return 2

    book, contribution, using_basis = load_book(args.portfolio)

    prices = None
    if args.prices:
        prices = pd.read_csv(args.prices, index_col=0, parse_dates=True)

    print(RULE)
    print("PORTFOLIO REVIEW".center(78))
    print(RULE)

    if report_assumptions() != 0:
        return 1
    report_policy(book, contribution, using_basis)
    report_risk(book, contribution, prices)
    report_scenarios(book)
    if args.candidate:
        report_candidate(book, args.candidate.upper(), contribution)

    print(f"\n{RULE}")
    print("This report measures risk and enforces policy. It does not pick")
    print("stocks, and no part of it should be read as a recommendation.")
    print(RULE)
    return 0



# Capture this module's entry point before the next one shadows it.
review_main = main


# ============================================================================
# MODULE: broker.py
# ============================================================================
# Broker statement import — turn a positions export into portfolio.json.
# ======================================================================
#
# WHY THIS IS BETTER THAN FETCHING PRICES
# ---------------------------------------
# A broker export already contains shares, market value AND cost basis, all
# as of the same instant and all reconciled to the account. Fetching prices
# gives you one of those three and requires the share count you were trying to
# avoid typing. So this needs no network, no API key, and cannot drift out of
# sync with itself.
#
# It also keeps your holdings on your machine. Nothing here uploads anything.
#
# FIDELITY
# --------
# Positions > Download. You get `Portfolio_Positions_<date>.csv` with a header
# row, one row per holding, then several footer rows of disclaimer text that
# have to be skipped — they are not data and they are not consistently
# formatted.
#
# Columns used: Symbol, Quantity, Current Value, Cost Basis Total.
# Money arrives as "$4,664.58" and has to be unwrapped.
#
# SPAXX and similar sweep tickers are treated as CASH rather than a position,
# which is what they are.
#
# OTHER BROKERS
# -------------
# Schwab and Vanguard exports are close enough in shape that the same parser
# handles them with a different column map. If yours is not recognised, run with
# `--columns` and it prints what it found so a map can be added.
#
# WHAT IT WILL NOT DO
# -------------------
# It cannot know a position's `theme` or `sleeve` — those are judgments, not
# data. Existing values in portfolio.json are preserved; genuinely new tickers
# come in as theme "UNCLASSIFIED" and must be set by hand before the scenario
# engine will run, because an unclassified holding is an unmeasured risk.




# Sweep and money-market tickers that are cash, not holdings.
CASH_TICKERS = {"SPAXX", "FDRXX", "FZFXX", "SPRXX", "FCASH", "QACDS", "CORE"}

COLUMN_MAPS = {
    "fidelity": {
        "ticker": "Symbol",
        "shares": "Quantity",
        "market_value": "Current Value",
        "cost_basis": "Cost Basis Total",
    },
    "schwab": {
        "ticker": "Symbol",
        "shares": "Quantity",
        "market_value": "Market Value",
        "cost_basis": "Cost Basis",
    },
    "vanguard": {
        "ticker": "Symbol",
        "shares": "Shares",
        "market_value": "Total Value",
        "cost_basis": "Total Cost",
    },
}


@dataclass
class Holding:
    ticker: str
    shares: float
    market_value: float
    cost_basis: float


def _money(raw: str | None) -> float | None:
    """Unwrap "$4,664.58", "(1,234.00)", "--", "n/a" into a float or None.

    Parentheses are the accounting convention for negative, which a naive
    float() would silently mis-parse as an error rather than a sign.
    """
    if raw is None:
        return None
    text = raw.strip()
    if text in {"", "--", "n/a", "N/A", "-"}:
        return None
    negative = text.startswith("(") and text.endswith(")")
    cleaned = re.sub(r"[^0-9.\-]", "", text)
    if cleaned in {"", "-", "."}:
        return None
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return -value if negative else value


def _norm(name: str) -> str:
    """Normalize a column name for matching: lowercase, letters only.

    Fidelity exports "Current value"; the documentation shows "Current Value".
    Matching the exact string makes the parser fail on a real file for a reason
    that has nothing to do with the data.
    """
    return re.sub(r"[^a-z]", "", name.lower())


def read_positions(path: Path, flavour: str = "fidelity") -> tuple[list[Holding], float, list[str]]:
    """Parse a positions export. Returns (holdings, cash, notes)."""
    if flavour not in COLUMN_MAPS:
        raise ValueError(f"unknown flavour {flavour!r}; known: {sorted(COLUMN_MAPS)}")
    cols = COLUMN_MAPS[flavour]

    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = text.splitlines()

    # Find the header row: the first line containing the ticker column name.
    want = _norm(cols["ticker"])
    header_index = next(
        (i for i, line in enumerate(lines)
         if any(_norm(c) == want for c in line.split(","))), None
    )
    if header_index is None:
        raise ValueError(
            f"no column named {cols['ticker']!r} found. Run with --columns to see "
            "what the file actually contains."
        )

    reader = csv.DictReader(lines[header_index:])
    # Map our field names onto whatever this file actually calls them.
    actual = {_norm(f): f for f in (reader.fieldnames or [])}
    resolved = {k: actual.get(_norm(v)) for k, v in cols.items()}
    missing = [k for k, v in resolved.items() if v is None]
    if "ticker" in missing:
        raise ValueError(f"cannot locate the ticker column; found {reader.fieldnames}")
    holdings: list[Holding] = []
    cash = 0.0
    notes: list[str] = []

    for row in reader:
        raw_ticker = (row.get(resolved["ticker"]) or "").strip().upper()
        # Fidelity appends ** to sweep tickers (SPAXX**). Strip to letters and
        # dots before doing anything, including the length test -- otherwise
        # the cash row is thrown away as prose and the balance goes missing.
        ticker = re.sub(r"[^A-Z.]", "", raw_ticker)
        # Footer disclaimer rows have no ticker, or a sentence in the field.
        if not ticker or len(ticker) > 6:
            continue

        value = _money(row.get(resolved["market_value"]))
        if value is None:
            notes.append(f"{ticker}: no market value — skipped")
            continue

        if ticker in CASH_TICKERS:
            cash += value
            notes.append(f"{ticker}: ${value:,.2f} treated as CASH")
            continue

        shares = _money(row.get(resolved["shares"])) if resolved["shares"] else None
        cost = _money(row.get(resolved["cost_basis"])) if resolved["cost_basis"] else None
        if cost is None:
            notes.append(f"{ticker}: no cost basis in the export — recorded as 0")
        holdings.append(Holding(
            ticker=ticker, shares=shares or 0.0,
            market_value=value, cost_basis=cost or 0.0,
        ))

    return holdings, cash, notes


def merge_into_portfolio(
    holdings: list[Holding], cash: float, path: Path, dry_run: bool = False
) -> list[str]:
    """Write holdings into portfolio.json, preserving theme and sleeve.

    theme and sleeve are judgments that no export contains, so existing ones
    are kept and new tickers are marked UNCLASSIFIED rather than guessed at.
    """
    preserved: dict = {}
    if path.exists():
        data = json.loads(path.read_text())
        # Fields the export cannot carry. Losing annual_contribution is not
        # cosmetic: §5 divides by it, so a zero makes the rebuild time
        # infinite, the affordable book $0, and the ballast floor jump to its
        # maximum. The audit then reports a breach that does not exist.
        for key in ("annual_contribution", "cash_purpose", "cash_decision_date"):
            if key in data:
                preserved[key] = data[key]
    else:
        template = path.parent / "portfolio.example.json"
        data = json.loads(template.read_text()) if template.exists() else {
            "positions": [], "cash": 0.0, "annual_contribution": 0.0,
        }
        data["positions"] = []

    existing = {r["ticker"]: r for r in data.get("positions", [])}
    notes: list[str] = []
    rows = []

    for h in holdings:
        prior = existing.get(h.ticker, {})
        theme = prior.get("theme", "UNCLASSIFIED")
        sleeve = prior.get("sleeve", "core" if h.market_value >= 1500 else "satellite")
        if h.ticker not in existing:
            notes.append(
                f"{h.ticker}: NEW — theme set to UNCLASSIFIED. Set it, and add a "
                "factor profile in factors.py BOOK, before the scenarios will run."
            )
        rows.append({
            "ticker": h.ticker,
            "cost_basis": round(h.cost_basis, 2),
            "market_value": round(h.market_value, 2),
            "shares": h.shares,
            "theme": theme,
            "sleeve": sleeve,
        })

    gone = set(existing) - {h.ticker for h in holdings}
    for ticker in sorted(gone):
        notes.append(f"{ticker}: in portfolio.json but NOT in the export — removed")

    data["positions"] = rows
    data["cash"] = round(cash, 2)
    data.update(preserved)
    data.setdefault("annual_contribution", 0.0)
    data.setdefault("cash_purpose", "sweep balance from broker export")
    data.setdefault("cash_decision_date", "")
    data["_imported_from_broker"] = True

    if not data.get("annual_contribution"):
        notes.append(
            "annual_contribution is 0 — §5 divides by it, so the rebuild time "
            "will read as infinite and the ballast floor will jump to its "
            "maximum. Set it in portfolio.json before trusting the audit."
        )

    if not dry_run:
        path.write_text(json.dumps(data, indent=2) + "\n")
    return notes


def main(argv: list[str] | None = None) -> int:
    import argparse

    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("csv_path", type=Path, help="broker positions export")
    parser.add_argument("--flavour", default="fidelity", choices=sorted(COLUMN_MAPS))
    parser.add_argument("--portfolio", type=Path, default=here / "portfolio.json")
    parser.add_argument("--columns", action="store_true",
                        help="print the columns found and exit")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if not args.csv_path.exists():
        print(f"not found: {args.csv_path}")
        return 2

    if args.columns:
        text = args.csv_path.read_text(encoding="utf-8-sig", errors="replace")
        for i, line in enumerate(text.splitlines()[:12]):
            print(f"  {i}: {line[:150]}")
        return 0

    holdings, cash, parse_notes = read_positions(args.csv_path, args.flavour)
    print(f"Read {len(holdings)} holdings and ${cash:,.2f} of cash\n")
    for h in holdings:
        unreal = h.market_value - h.cost_basis
        print(f"  {h.ticker:<7}{h.shares:>12,.4f} sh  ${h.market_value:>11,.2f}  "
              f"cost ${h.cost_basis:>10,.2f}  {unreal:>+11,.2f}")
    for note in parse_notes:
        print(f"  note: {note}")

    print()
    for note in merge_into_portfolio(holdings, cash, args.portfolio, args.dry_run):
        print(f"  ! {note}")

    if args.dry_run:
        print("\n  dry run — nothing written")
    else:
        print(f"\n  wrote {args.portfolio}")
        print("  now run:  python -m mandate.review")
    return 0



# Capture this module's entry point before the next one shadows it.
broker_main = main


# ============================================================================
# MODULE: fetch.py
# ============================================================================
# Data fetching — prices from Yahoo, fundamentals from SEC XBRL.
# ==============================================================
#
# WHAT THIS FIXES
# ---------------
# Three gaps that have been open since the package was written:
#
#   1. Correlation was always SKIPPED, because no price history was supplied.
#      This writes closes.csv, which turns it on.
#   2. Market values had to be typed in by hand, so the weights drifted out of
#      date between sessions.
#   3. Balance-sheet fields in the watchlist sat at 0.0, which made ROIC
#      uncomputable for every candidate.
#
# NETWORK CODE IS UNTESTED IN THE AUTHORING SANDBOX
# -------------------------------------------------
# Both yahoo and data.sec.gov are blocked by the proxy where this file was
# written, so the HTTP paths here have NOT been executed. The parsing and the
# JSON handling were tested against saved fixtures; the requests themselves were
# not. Run `python -m mandate.fetch --check` first: it reports exactly which
# endpoints answer, so a failure is loud rather than silent.
#
# If something is wrong it will be in the request layer, not the arithmetic.
#
# TWO SOURCES, DELIBERATELY
# -------------------------
#     PRICES        yfinance. Free, no key, good enough for closes.
#     FUNDAMENTALS  SEC XBRL company-facts API. Authoritative, free, no key.
#                   Yahoo's fundamentals are inconsistent across tickers; the
#                   SEC's are the numbers the company actually filed.
#
# Nothing here needs an API key, so there is no credential to store.
#
# ON THE USER-AGENT
# -----------------
# The SEC asks automated clients to identify themselves. This sends a generic
# tool name and NO personal information. Do not put a real email address in it.





SEC_UA = "mandate-portfolio-tool/0.1 (personal research)"
SEC_TICKERS = "https://www.sec.gov/files/company_tickers.json"
SEC_FACTS = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/us-gaap/{tag}.json"

# CIK numbers for every ticker in the book and watchlist. These are stable
# identifiers; the SEC API takes them zero-padded to ten digits.
CIK = {
    "GOOGL": 1652044, "SNPS": 883241, "NOW": 1373715, "AMD": 2488,
    "CORT": 1088856, "CRDO": 1807794, "LNG": 3570, "CME": 1156375,
    "WM": 823768, "PGR": 80661, "V": 1403161, "MU": 723125,
    "NVDA": 1045810, "INTC": 50863, "RKLB": 1819994, "LUNR": 1844452,
    "IONQ": 1824920, "CRWV": 1769628, "CBRS": 2021728,
}

# XBRL tags for the fields company.py needs. A company may report under a
# different tag, in which case the fetch returns None for that field rather
# than guessing — a missing number is better than a wrong one.
TAGS = {
    "revenue": "RevenueFromContractWithCustomerExcludingAssessedTax",
    "net_income": "NetIncomeLoss",
    "ebit": "OperatingIncomeLoss",
    "cash": "CashAndCashEquivalentsAtCarryingValue",
    "equity": "StockholdersEquity",
    "goodwill": "Goodwill",
    "cfo": "NetCashProvidedByUsedInOperatingActivities",
    "shares_diluted": "WeightedAverageNumberOfDilutedSharesOutstanding",
    # Needed for the DCF: base FCF is CFO minus capex, and net debt is
    # total debt minus cash. Without these the intrinsic-value block cannot
    # be built, which was the gap.
    "capex": "PaymentsToAcquirePropertyPlantAndEquipment",
    "debt_long": "LongTermDebtNoncurrent",
    "debt_short": "LongTermDebtCurrent",
}


_CIK_CACHE: dict[str, int] = {}


def resolve_cik(ticker: str) -> int | None:
    """CIK for a ticker: the local map first, then the SEC's full directory.

    The hardcoded CIK map only ever covered the names discussed here, which
    made "look up any company" false in a way that was easy to miss -- the
    workbench's own example ticker was not in it. The SEC publishes the
    complete mapping, so fall back to that and cache it for the session.
    """
    ticker = ticker.upper()
    if ticker in CIK:
        return CIK[ticker]
    if ticker in _CIK_CACHE:
        return _CIK_CACHE[ticker]

    import urllib.request

    request = urllib.request.Request(SEC_TICKERS, headers={"User-Agent": SEC_UA})
    with urllib.request.urlopen(request, timeout=20) as response:
        directory = json.load(response)
    for entry in directory.values():
        _CIK_CACHE[entry["ticker"].upper()] = int(entry["cik_str"])
    return _CIK_CACHE.get(ticker)


# ---------------------------------------------------------------------------
# Prices
# ---------------------------------------------------------------------------


def fetch_closes(tickers: list[str], period: str = "3y") -> pd.DataFrame:
    """Daily adjusted closes as a dates x tickers frame.

    Three years is the practical minimum for correlation. A single quiet year
    tells you how things behaved while nothing happened, which is the opposite
    of what the measurement is for.
    """
    try:
        import yfinance as yf
    except ImportError as exc:
        raise RuntimeError(
            "yfinance is not installed. In an Anaconda Prompt:\n"
            "    pip install yfinance"
        ) from exc

    data = yf.download(tickers, period=period, progress=False, auto_adjust=True)
    if data is None or len(data) == 0:
        raise RuntimeError(
            "yfinance returned nothing. Usually a network block or a bad "
            "ticker. Try one ticker alone to isolate it."
        )
    closes = data["Close"] if "Close" in data else data
    if isinstance(closes, pd.Series):
        closes = closes.to_frame(tickers[0])
    return closes.dropna(how="all")


def fetch_quote(ticker: str) -> float | None:
    """Latest close for one ticker, or None if it cannot be had."""
    try:
        frame = fetch_closes([ticker], period="5d")
        series = frame[ticker].dropna()
        return float(series.iloc[-1]) if len(series) else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Fundamentals from SEC XBRL
# ---------------------------------------------------------------------------


@dataclass
class Fact:
    tag: str
    value: float
    period_end: str
    form: str
    frame: str


def fetch_sec_concept(ticker: str, tag: str, timeout: int = 20) -> Fact | None:
    """Most recent reported value of one XBRL tag, or None.

    Returns None rather than raising on a missing tag, because companies
    legitimately report under different tags and a gap is informative. It
    DOES raise on a network or auth failure, so a broken connection cannot be
    mistaken for a company that does not report the field.
    """
    import urllib.error
    import urllib.request

    cik = resolve_cik(ticker)
    if cik is None:
        raise KeyError(
            f"{ticker} is not in the SEC's ticker directory. Check the spelling, "
            "or the company may file under a different symbol."
        )

    url = SEC_FACTS.format(cik=cik, tag=tag)
    request = urllib.request.Request(url, headers={"User-Agent": SEC_UA})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None  # company does not report this tag
        raise RuntimeError(f"SEC returned HTTP {exc.code} for {ticker}/{tag}") from exc

    units = payload.get("units", {}).get("USD") or payload.get("units", {}).get("shares")
    if not units:
        return None

    # Prefer the most recent quarterly or annual figure that has a frame,
    # which filters out the restated and duplicated entries.
    framed = [u for u in units if u.get("frame")]
    chosen = max(framed or units, key=lambda u: u.get("end", ""))
    return Fact(
        tag=tag, value=float(chosen["val"]), period_end=chosen.get("end", ""),
        form=chosen.get("form", ""), frame=chosen.get("frame", ""),
    )


def fetch_fundamentals(ticker: str, pause: float = 0.15) -> dict[str, Fact | None]:
    """Every field in TAGS for one ticker.

    `pause` respects the SEC's rate guidance of roughly ten requests a second.
    """
    out: dict[str, Fact | None] = {}
    for field, tag in TAGS.items():
        out[field] = fetch_sec_concept(ticker, tag)
        time.sleep(pause)
    return out


# ---------------------------------------------------------------------------
# Updating the portfolio file
# ---------------------------------------------------------------------------


def update_market_values(path: Path, dry_run: bool = False) -> list[str]:
    """Recompute market_value as shares x latest close.

    REQUIRES a `shares` field on each position. Without it there is no way to
    turn a price into a market value, and the whole point of this function is
    to stop the weights going stale between sessions. Positions without
    `shares` are left exactly as they are and reported.
    """
    data = json.loads(path.read_text())
    notes: list[str] = []
    for row in data["positions"]:
        ticker = row["ticker"]
        shares = row.get("shares")
        if not shares:
            notes.append(f"{ticker}: no `shares` field — market_value left unchanged")
            continue
        price = fetch_quote(ticker)
        if price is None:
            notes.append(f"{ticker}: quote failed — market_value left unchanged")
            continue
        new_value = round(shares * price, 2)
        old_value = row.get("market_value")
        notes.append(
            f"{ticker}: {shares} x ${price:,.2f} = ${new_value:,.2f}"
            + (f"  (was ${old_value:,.2f})" if old_value else "")
        )
        if not dry_run:
            row["market_value"] = new_value
    if not dry_run:
        data["_fetched_at"] = time.strftime("%Y-%m-%d %H:%M")
        path.write_text(json.dumps(data, indent=2) + "\n")
    return notes


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def check() -> int:
    """Probe both endpoints and say plainly which work."""
    print("CONNECTIVITY CHECK\n")
    ok = 0

    print("  yfinance (prices)")
    try:
        price = fetch_quote("SNPS")
        if price:
            print(f"    OK   SNPS last close ${price:,.2f}")
            ok += 1
        else:
            print("    FAIL returned no data")
    except Exception as exc:
        print(f"    FAIL {type(exc).__name__}: {str(exc)[:90]}")

    print("\n  data.sec.gov (fundamentals)")
    try:
        fact = fetch_sec_concept("SNPS", TAGS["equity"])
        if fact:
            print(f"    OK   SNPS StockholdersEquity ${fact.value:,.0f}"
                  f" as of {fact.period_end} ({fact.form})")
            ok += 1
        else:
            print("    FAIL tag not reported (unexpected for this one)")
    except Exception as exc:
        print(f"    FAIL {type(exc).__name__}: {str(exc)[:90]}")

    print(f"\n  {ok}/2 sources reachable")
    if ok < 2:
        print("\n  A failure here is a network or install problem, not a bug in")
        print("  the arithmetic. pip install yfinance, and check whether a VPN or")
        print("  corporate proxy is blocking the hosts.")
    return 0 if ok == 2 else 1


def main(argv: list[str] | None = None) -> int:
    import argparse

    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Fetch prices and fundamentals.")
    parser.add_argument("--check", action="store_true", help="probe both endpoints")
    parser.add_argument("--prices", action="store_true", help="write closes.csv")
    parser.add_argument("--values", action="store_true", help="update market values")
    parser.add_argument("--facts", type=str, help="print SEC fundamentals for a ticker")
    parser.add_argument("--scaffold", type=str,
                        help="emit a paste-ready block for a new ticker")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--portfolio", type=Path, default=here / "portfolio.json")
    parser.add_argument("--out", type=Path, default=here.parent / "closes.csv")
    parser.add_argument("--period", type=str, default="3y")
    args = parser.parse_args(argv)

    if args.check:
        return check()

    if args.prices:
        data = json.loads(args.portfolio.read_text())
        tickers = [r["ticker"] for r in data["positions"]]
        print(f"fetching {args.period} of closes for {', '.join(tickers)} ...")
        frame = fetch_closes(tickers, args.period)
        frame.to_csv(args.out)
        print(f"wrote {args.out}  ({len(frame)} rows, {len(frame.columns)} tickers)")
        print("\nCorrelation now works:")
        print(f"  python -m mandate.review --prices {args.out}")
        return 0

    if args.values:
        for note in update_market_values(args.portfolio, dry_run=args.dry_run):
            print(f"  {note}")
        if args.dry_run:
            print("\n  dry run — nothing written")
        return 0

    if args.facts:
        ticker = args.facts.upper()
        print(f"SEC XBRL facts for {ticker}\n")
        for field, fact in fetch_fundamentals(ticker).items():
            if fact is None:
                print(f"  {field:<16} not reported under {TAGS[field]}")
            else:
                print(f"  {field:<16} {fact.value:>20,.0f}   {fact.period_end}  {fact.form}")
        print("\n  Paste these into a Fundamentals block. A 'not reported' line")
        print("  means the company files under a different tag — look it up in")
        print("  the filing rather than substituting a guess.")
        return 0

    if args.scaffold:
        print(scaffold(args.scaffold, fetch_quote(args.scaffold.upper())))
        return 0

    parser.print_help()
    return 0


# ---------------------------------------------------------------------------
# Scaffolding a new ticker
# ---------------------------------------------------------------------------


def scaffold(ticker: str, price: float | None = None) -> str:
    """Emit a paste-ready block for a new ticker, with real SEC figures in it.

    This is as far as automation honestly goes. It fills in everything that is
    a FACT — revenue, earnings, cash flow, the balance sheet, share count,
    straight from the company's own XBRL filings — and leaves every field that
    is a JUDGMENT marked REPLACE.

    The division is not arbitrary. A filing can tell you what a company earned.
    It cannot tell you whether its moat holds for ten years, whose budget its
    revenue comes out of, or what multiple it deserves. Those are the inputs
    that actually drive the output, and a tool that guessed at them would be
    producing confident numbers with nothing behind them.
    """
    ticker = ticker.upper()
    try:
        if resolve_cik(ticker) is None:
            return (
                f"# {ticker} is not in the SEC's ticker directory. Check the\n"
                f"# spelling, or the company may file under another symbol."
            )
    except Exception as exc:
        return (
            f"# Could not reach the SEC ticker directory: "
            f"{type(exc).__name__}.\n# Run fetch_main([\"--check\"]) to test "
            f"connectivity."
        )

    # The CIK lookup above is guarded; this is the call that actually pulls the
    # eleven XBRL concepts, and it is the one that fails on a dropped
    # connection, a proxy, or the SEC rate-limiting a burst of requests.
    # Without this guard a network blip prints a urllib traceback, which looks
    # like a bug in the tool rather than a bad moment on the wire.
    try:
        facts = fetch_fundamentals(ticker)
    except Exception as exc:
        return (
            f"# Reached the SEC ticker directory but could not pull {ticker}'s\n"
            f"# figures: {type(exc).__name__}: {exc}\n"
            f"#\n"
            f"# Nothing is wrong with your file. Try again in a minute -- the\n"
            f"# SEC throttles bursts -- or run fetch_main([\"--check\"]) to see\n"
            f"# which endpoint is unreachable."
        )

    def value(field: str) -> str:
        fact = facts.get(field)
        return f"{fact.value:_.0f}" if fact else "0.0  # NOT REPORTED — look it up"

    def dated(field: str) -> str:
        fact = facts.get(field)
        return f"{fact.period_end} {fact.form}" if fact else "missing"

    px = f"{price:.2f}" if price else "0.0  # REPLACE with the current price"
    px_plain = f"{price:.2f}" if price else "0.0"

    def _num(field: str) -> float | None:
        fact = facts.get(field)
        return fact.value if fact else None

    _cfo, _capex = _num("cfo"), _num("capex")
    fcf = (f"{_cfo - abs(_capex):_.0f}" if _cfo is not None and _capex is not None
           else "0.0  # CFO or capex not reported — compute by hand")

    capex_v = (f"{abs(_capex):_.0f}" if _capex is not None
               else "0.0  # NOT REPORTED — purchases of PP&E, look it up")

    _dl, _ds, _cash = _num("debt_long"), _num("debt_short"), _num("cash")
    debt_v = (f"{(_dl or 0) + (_ds or 0):_.0f}"
              if (_dl is not None or _ds is not None)
              else "0.0  # NOT REPORTED — short + long term debt, look it up")
    if _cash is not None and (_dl is not None or _ds is not None):
        _nd = (_dl or 0) + (_ds or 0) - _cash
        netdebt = f"{_nd:_.0f}"
    else:
        netdebt = "0.0  # debt or cash not reported — compute by hand"

    return f'''
# ===========================================================================
# {ticker} — scaffolded from SEC XBRL. Facts filled in; judgments marked.
# Revenue as of {dated("revenue")}.  Equity as of {dated("equity")}.
# ===========================================================================

# --- FACTS: straight from the filings. Spot-check the dates above. ---------
{ticker}_FUNDAMENTALS = Fundamentals(
    ticker="{ticker}",
    revenue={value("revenue")},
    revenue_prior=0.0,              # REPLACE: same period a year earlier
    gross_profit=0.0,               # REPLACE: not a standard XBRL tag
    ebit={value("ebit")},
    net_income={value("net_income")},
    interest_expense=0.0,           # REPLACE: from the debt footnote
    tax_rate=0.21,                  # REPLACE with the effective rate
    cfo={value("cfo")},
    capex={capex_v},
    total_debt={debt_v},
    cash={value("cash")},
    equity={value("equity")},
    goodwill={value("goodwill")},
    shares_diluted={value("shares_diluted")},
    shares_diluted_prior=0.0,       # REPLACE
    price={px},
    wacc=QUALITY_WACC.value(),
    basis={{"revenue": "SEC XBRL {dated("revenue")}",
           "cfo": "SEC XBRL {dated("cfo")}",
           "total_debt": "SEC XBRL long-term + short-term"}},
)

# --- JUDGMENTS: no filing contains these. They drive the whole output. -----
# Factor names: ai_capex semi_rd china_policy rates_duration enterprise_it
#   ad_cycle regulatory gov_appropriation saas_disintermediation
#   digital_services_tax consumer_spending commodity_cycle clinical_regulatory
#   financing_cost market_volatility market_beta   <- market_beta REQUIRED
# Beta is an elasticity: 1.0 = full pass-through, negative = position GAINS.

CANDIDATES["{ticker}"] = ExposureSet(
    ticker="{ticker}",
    thesis="REPLACE: what it does, who pays, latest hard numbers with dates.",
    exposures=[
        Exposure("market_beta", 1.00, "REPLACE: why this number."),
        # add three to five more
    ],
)

ESTIMATES["{ticker}"] = ReturnEstimate(
    "{ticker}", eps_growth=0.00, current_multiple=0.0, target_multiple=0.0,
    applicable=False,               # set True once the multiples are real
    basis="REPLACE: where the growth rate and target multiple come from.",
)

# --- 3. INTRINSIC VALUE: base_fcf and net_debt computed from the facts -----
# base_fcf = CFO - capex.  net_debt = long-term + short-term debt - cash.
# A NEGATIVE net_debt means net cash, which is correct and the code expects it.
# The growth rates are the only judgments here, and they drive everything.

{ticker}_WACC = WACCInputs(
    risk_free=0.0415,               # 10Y Treasury
    equity_risk_premium=0.045,
    beta=1.00,                      # REPLACE: match market_beta above
    cost_of_debt=0.050,
    tax_rate=0.21,
    debt_weight=0.00,               # REPLACE: debt / (debt + market cap)
    basis="REPLACE: where these came from.",
)

{ticker}_DCF = DCFAssumptions(
    ticker="{ticker}",
    base_fcf={fcf},
    shares_diluted={value("shares_diluted")},
    net_debt={netdebt},
    initial_growth=0.00,            # REPLACE: your year-1 FCF growth view
    terminal_growth=0.03,           # the code rejects anything above ~4%
    years=10,
    wacc={ticker}_WACC,
    basis={{"base_fcf": "SEC XBRL: CFO {dated("cfo")} less capex",
           "initial_growth": "REPLACE: my estimate",
           "terminal_growth": "~nominal GDP"}},
)

# --- then run ---------------------------------------------------------------
# All three levels at once. Pass the current price for the DCF upside.
# analyze("{ticker}", CANDIDATES["{ticker}"], {ticker}_FUNDAMENTALS,
#         {ticker}_DCF, price={px_plain})
#
# The DCF REFUSES to run on negative base_fcf, by design. For a pre-profit
# company use multiple_convergence() in cell 6 instead and be explicit that
# you are underwriting a story rather than a cash flow.
'''

# Capture this module's entry point before the next one shadows it.
fetch_main = main



# ============================================================================
# NAME RESTORATION
# ============================================================================
# `main` is whichever module defined it last. Point it back at the
# review, which is what every caller means by main().
main = review_main

# ============================================================================
# STANDALONE ENTRY POINT
# ============================================================================
#
# Writes the embedded portfolio to disk if no JSON is present, then runs
# the review. In Spyder: press F5. In a terminal: python <thisfile>.py


def _ensure_portfolio() -> Path:
    path = script_dir() / 'portfolio.json'
    if not path.exists():
        path.write_text(json.dumps(_EMBEDDED_PORTFOLIO, indent=2), encoding='utf-8')
        print(f'Wrote a starter portfolio to {path}')
        print('Edit it with your real market values, then run again.\n')
    return path


if __name__ == '__main__':
    main(['--portfolio', str(_ensure_portfolio())])
