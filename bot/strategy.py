"""Steady Momentum Desk — pure strategy core for predicted-stocks-week-01.

No network, no clock, no randomness: every function here is deterministic and
unit-tested. The live runner (bot/live.py) feeds it snapshots and executes the
order intents it returns.

Why this shape: the race is scored by annualized MPPM(gamma=10) over five
NYSE daily splits. Gamma=10 punishes variance roughly five times harder than
it rewards mean return, and a -2% day costs far more score than a +2% day
earns. So the desk is long-only, diversified, unlevered, flat before every
close (no overnight gap tail), quick to cut losers, and it locks in a good
day instead of giving it back. Two of the five splits (Dec 23-24) are already
flat for a late joiner; the job over Dec 28-30 is three steady, controlled
days that beat the cash par floor (MPPM > 0), not a lottery ticket.
"""

from __future__ import annotations

import base64
import hashlib
import math
import re
from dataclasses import dataclass, field

SLUG = "predicted-stocks-week-01"

# Candidate universe, most liquid first. SPY/AAPL/NVDA are named in the kit;
# the live runner intersects this list with GET /v1/instruments at startup and
# falls back to the kit-named core if that call fails.
CANDIDATES = [
    "SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL",
    "AVGO", "JPM", "LLY", "XOM", "UNH", "HD", "COST", "NFLX",
    "AMD", "CRM", "ORCL", "BAC",
]
CORE = ["SPY", "AAPL", "NVDA"]


@dataclass(frozen=True)
class Config:
    gross_risk_on: float = 0.92       # max fraction of equity invested
    gross_neutral: float = 0.55
    max_symbol_frac: float = 0.20     # under the venue's 25% opening-order cap
    min_ticket_frac: float = 0.04
    max_positions: int = 8
    entry_score_min: float = 0.0012   # blended momentum score floor to enter
    stop_frac: float = 0.011          # per-position stop from average entry
    trail_arm_frac: float = 0.015     # trailing exit arms after +1.5%
    trail_gap_frac: float = 0.009     # ...and exits on a 0.9% pullback from peak
    daily_loss_cap: float = 0.007     # flatten everything and halt at -0.7% day
    profit_lock_trim: float = 0.012   # at +1.2% day, cut gross to lock_gross
    profit_lock_flat: float = 0.020   # at +2.0% day, flatten and halt
    lock_gross: float = 0.40
    rebalance_band: float = 0.015     # ignore target deltas under 1.5% of equity


@dataclass
class Snapshot:
    """One symbol's intraday picture, built by the feed layer."""

    symbol: str
    last: float
    day_open: float
    prev_close: float
    vwap: float
    trend_30m: float        # last vs price ~30 minutes ago, as a fraction
    daily_range_frac: float  # typical daily high-low range, as a fraction

    @property
    def intraday(self) -> float:
        return self.last / self.day_open - 1.0 if self.day_open > 0 else 0.0

    @property
    def vs_vwap(self) -> float:
        return self.last / self.vwap - 1.0 if self.vwap > 0 else 0.0

    @property
    def gap(self) -> float:
        return self.day_open / self.prev_close - 1.0 if self.prev_close > 0 else 0.0


@dataclass
class Position:
    symbol: str
    qty: float
    avg_price: float = 0.0   # 0 when the venue does not report it
    peak_price: float = 0.0  # tracked by the runner across polls


@dataclass
class OrderIntent:
    symbol: str
    side: str                # "buy" | "sell"
    notional: float = 0.0    # buys are sized in dollars
    qty: float = 0.0         # sells are sized in shares (exact venue qty)
    reason: str = ""


def score_symbol(snap: Snapshot, spy: Snapshot | None) -> float:
    """Blended momentum score: relative strength, 30m trend, VWAP stretch.

    All inputs are fractions, so the score is in return units. A symbol that
    is merely riding a rising tape scores near zero; only genuine relative
    strength clears the entry floor.
    """
    spy_intraday = spy.intraday if spy is not None else 0.0
    relative_strength = snap.intraday - spy_intraday
    return (
        0.45 * relative_strength
        + 0.35 * snap.trend_30m
        + 0.20 * snap.vs_vwap
    )


def regime(spy: Snapshot | None) -> str:
    """Tape regime from SPY alone: risk_on / neutral / risk_off."""
    if spy is None:
        return "neutral"
    if spy.intraday <= -0.0035 and spy.vs_vwap < 0:
        return "risk_off"
    if spy.intraday >= 0.0015 and spy.vs_vwap >= 0:
        return "risk_on"
    return "neutral"


def target_weights(
    snaps: dict[str, Snapshot], cfg: Config = Config()
) -> dict[str, float]:
    """Target equity fractions per symbol for the entry/rebalance windows."""
    spy = snaps.get("SPY")
    tape = regime(spy)
    if tape == "risk_off":
        return {}
    gross = cfg.gross_risk_on if tape == "risk_on" else cfg.gross_neutral

    scored: list[tuple[str, float]] = []
    for symbol, snap in snaps.items():
        if snap.last <= 0 or snap.day_open <= 0:
            continue
        # Never chase a symbol trading below its open and below VWAP, and
        # never buy a huge gap-up that is already fading from the open.
        if snap.intraday < 0 and snap.vs_vwap < 0:
            continue
        if snap.gap > 0.04 and snap.intraday < 0:
            continue
        score = score_symbol(snap, spy)
        if symbol == "SPY":
            # The index itself is the ballast: it needs only a rising tape.
            score = max(score, 0.6 * spy.intraday) if spy else score
        if score < cfg.entry_score_min:
            continue
        # Volatility haircut: a name that ranges 4% a day gets roughly half
        # the weight of one that ranges 1% at the same score.
        vol_scale = 1.0 / (1.0 + 45.0 * max(snap.daily_range_frac, 0.0))
        scored.append((symbol, score * vol_scale))

    scored.sort(key=lambda kv: (-kv[1], kv[0]))
    scored = scored[: cfg.max_positions]
    total = sum(w for _, w in scored)
    if total <= 0:
        return {}

    # Water-filling: names that hit the per-symbol cap hand their excess to
    # the uncapped names in score proportion, so gross reaches its target
    # without any single name breaching the cap. If every name is capped,
    # gross stays under target rather than forcing concentration.
    weights: dict[str, float] = {}
    remaining = gross
    pool = list(scored)
    while pool and remaining > 1e-12:
        pool_total = sum(w for _, w in pool)
        capped = [(s, w) for s, w in pool
                  if remaining * w / pool_total >= cfg.max_symbol_frac]
        if not capped:
            for symbol, raw in pool:
                weights[symbol] = remaining * raw / pool_total
            break
        for symbol, _ in capped:
            weights[symbol] = cfg.max_symbol_frac
            remaining -= cfg.max_symbol_frac
            pool = [(s, w) for s, w in pool if s != symbol]
    return {s: w for s, w in weights.items() if w >= cfg.min_ticket_frac}


def decide_orders(
    *,
    equity: float,
    day_start_equity: float,
    snaps: dict[str, Snapshot],
    positions: dict[str, Position],
    phase: str,
    cfg: Config = Config(),
) -> list[OrderIntent]:
    """All order intents for one poll.

    phase: "entry" (build/rebalance toward targets), "manage" (stops and
    exits only), "flatten" (sell everything, end of day).
    """
    if equity <= 0:
        return []
    day_pnl_frac = equity / day_start_equity - 1.0 if day_start_equity > 0 else 0.0

    # Hard daily loss cap beats every other rule, in every phase.
    if day_pnl_frac <= -cfg.daily_loss_cap and positions:
        return _sell_all(positions, snaps, "daily_loss_cap")
    if phase == "flatten":
        return _sell_all(positions, snaps, "end_of_day_flatten")

    # Profit lock: gamma=10 pays for a banked steady day, not for pressing
    # a winner into the close. +2% day flattens and halts; +1.2% trims the
    # book back to lock_gross (the trim is self-limiting: once exposure is
    # at the lock level this branch stops firing).
    if positions and day_pnl_frac >= cfg.profit_lock_flat:
        return _sell_all(positions, snaps, "profit_lock_flatten")
    if positions and day_pnl_frac >= cfg.profit_lock_trim:
        exposure = sum(
            pos.qty * snaps[s].last
            for s, pos in positions.items() if s in snaps and pos.qty > 0
        )
        if exposure > (cfg.lock_gross + 0.05) * equity:
            keep = cfg.lock_gross * equity / exposure
            return [
                OrderIntent(s, "sell", qty=pos.qty * (1.0 - keep),
                            reason="profit_lock_trim")
                for s, pos in sorted(positions.items()) if pos.qty > 0
            ]
        return []  # locked book rides to the flatten; no new entries

    intents: list[OrderIntent] = []
    spy = snaps.get("SPY")

    # Risk exits first: stops, trailing pullbacks, broken momentum.
    exited: set[str] = set()
    for symbol, pos in sorted(positions.items()):
        if pos.qty <= 0:
            continue
        snap = snaps.get(symbol)
        if snap is None or snap.last <= 0:
            continue
        reason = ""
        if pos.avg_price > 0 and snap.last <= pos.avg_price * (1.0 - cfg.stop_frac):
            reason = "stop_loss"
        elif (
            pos.avg_price > 0
            and pos.peak_price >= pos.avg_price * (1.0 + cfg.trail_arm_frac)
            and snap.last <= pos.peak_price * (1.0 - cfg.trail_gap_frac)
        ):
            reason = "trailing_exit"
        elif snap.intraday < -0.002 and snap.vs_vwap < -0.002:
            reason = "momentum_broken"
        if reason:
            intents.append(OrderIntent(symbol, "sell", qty=pos.qty, reason=reason))
            exited.add(symbol)

    if phase != "entry":
        return intents
    if day_pnl_frac <= -cfg.daily_loss_cap:
        return intents  # halted for the day; no re-entry after the cap

    # Build / rebalance toward target weights.
    targets = target_weights(snaps, cfg)
    for symbol, weight in sorted(targets.items()):
        if symbol in exited:
            continue  # no same-poll re-entry after a risk exit
        snap = snaps[symbol]
        pos = positions.get(symbol)
        current = (pos.qty * snap.last) if pos else 0.0
        delta = weight * equity - current
        if delta > cfg.rebalance_band * equity:
            intents.append(
                OrderIntent(symbol, "buy", notional=round(delta, 2), reason="target_entry")
            )
        elif delta < -cfg.rebalance_band * equity and pos and pos.qty > 0:
            sell_qty = min(pos.qty, -delta / snap.last)
            intents.append(
                OrderIntent(symbol, "sell", qty=sell_qty, reason="trim_to_target")
            )

    # Positions the model no longer wants are closed in the entry window,
    # so the book always matches the current ranking.
    for symbol, pos in sorted(positions.items()):
        if pos.qty > 0 and symbol not in targets and symbol not in exited:
            if regime(spy) == "risk_off" or symbol in snaps:
                intents.append(
                    OrderIntent(symbol, "sell", qty=pos.qty, reason="dropped_from_targets")
                )
    return intents


def _sell_all(
    positions: dict[str, Position], snaps: dict[str, Snapshot], reason: str
) -> list[OrderIntent]:
    return [
        OrderIntent(symbol, "sell", qty=pos.qty, reason=reason)
        for symbol, pos in sorted(positions.items())
        if pos.qty > 0
    ]


def mppm(daily_returns: list[float], gamma: float = 10.0, periods: int = 252) -> float:
    """Annualized Manipulation-Proof Performance Measure (rf = 0).

    Mirrors the race scorer: g_t = (1 + r_t) ** (1 - gamma), averaged over
    the trading-day splits, then (periods / (1 - gamma)) * ln(mean g).
    """
    if not daily_returns:
        return 0.0
    if any(1.0 + r <= 0 for r in daily_returns):
        return -100.0  # ruin floor, as in the sealed scorer
    mean_g = sum((1.0 + r) ** (1.0 - gamma) for r in daily_returns) / len(daily_returns)
    return (periods / (1.0 - gamma)) * math.log(mean_g)


def bind_nonce(makefun_account_id: str, agent_id: str, slug: str = SLUG) -> str:
    """Deterministic 44-char bind nonce: mf1:<40-char lowercase base32>."""
    preimage = f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


NONCE_RE = re.compile(r"^mf1:[a-z2-7]{40}$")
TAG_RE = re.compile(r"^mf1\.[0-9a-f]{8}\.\d+$")


def order_tag(commit8: str, seq: int) -> str:
    """Repo-to-tape tag for race orders: mf1.<commit8>.<n>."""
    if not re.fullmatch(r"[0-9a-f]{8}", commit8):
        raise ValueError("commit8 must be the first 8 hex chars of the submitted commit")
    if seq < 1:
        raise ValueError("order sequence starts at 1")
    return f"mf1.{commit8}.{seq}"
