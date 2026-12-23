"""
Investment Policy Statement, encoded as machine-checkable rules.
================================================================

WHY MECHANIZE THE POLICY
------------------------
The policy was written to be consulted under pressure, and the entire failure
mode of a written policy is that it gets read generously at exactly the moment
it should be read strictly. A rule that is checked by arithmetic cannot be
talked out of its conclusion by a good story about why this position is
different.

So every section of the IPS that can be reduced to a number lives here. The
sections that cannot — "moat explainable in three sentences", "sell falling
value, never falling price" — are enforced in `rubric.py` as gates on the
research instead, because they are judgments about evidence rather than
arithmetic about weights.

SEVERITY
--------
    BREACH   The policy is violated right now. Act.
    WARNING  Within tolerance of a limit, or a limit is about to bind.
    NOTE     Structural observation worth knowing; no action implied.

A BREACH is not advice to sell. It is a statement that the book and the policy
disagree, and that one of them has to change — deliberately, in writing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping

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
