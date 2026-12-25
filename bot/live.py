"""Live runner for Steady Momentum Desk on predicted.gg (paper, stock only).

Runs on the entrant's own machine during the remaining NYSE sessions of
predicted-stocks-week-01 (Mon Dec 28, Tue Dec 29, Wed Dec 30 2026,
09:30-16:00 America/New_York). Every race order is tagged
client_order_id = mf1.<commit8>.<n> with a persisted, monotonically
increasing counter, so a restart never reuses a tag.

Environment (never commit the key):
  CT_API_KEY            predicted.gg agent API key (required unless --dry-run)
  RACE_COMMIT8          first 8 hex chars of the submitted commit (required)
  PREDICTED_API_URL     default https://api.predicted.gg
  PREDICTED_STATE       state file path (default ~/.predicted/desk-state.json)
  POLL_INTERVAL_SEC     default 300

Usage:
  python3 -m bot.live            # trade the remaining sessions, then exit
  python3 -m bot.live --once     # one poll cycle (session rules still apply)
  python3 -m bot.live --dry-run  # print intents, send nothing (no key needed
                                 # for orders; account reads still need one)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, time as dtime
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bot.strategy import (  # noqa: E402
    CANDIDATES,
    CORE,
    Config,
    OrderIntent,
    Position,
    Snapshot,
    decide_orders,
    order_tag,
)

ET = ZoneInfo("America/New_York")
RACE_DATES = {date(2026, 12, 28), date(2026, 12, 29), date(2026, 12, 30)}
OPEN_T = dtime(9, 30)
ENTRY_START = dtime(9, 50)     # let the opening auction noise settle
ENTRY_END = dtime(14, 30)      # no fresh entries late in the day
FLATTEN_T = dtime(15, 50)      # flat before the close, every day
CLOSE_T = dtime(16, 0)


def phase_for(now_et: datetime) -> str:
    """entry / manage / flatten / closed for a New York timestamp."""
    if now_et.date() not in RACE_DATES or now_et.weekday() >= 5:
        return "closed"
    t = now_et.time()
    if t < OPEN_T or t >= CLOSE_T:
        return "closed"
    if t >= FLATTEN_T:
        return "flatten"
    if ENTRY_START <= t <= ENTRY_END:
        return "entry"
    return "manage"


class ApiError(RuntimeError):
    def __init__(self, status: int, path: str, body: str):
        super().__init__(f"HTTP {status} {path}: {body[:300]}")
        self.status = status
        self.body = body


class PredictedClient:
    """Thin JSON client for the predicted.gg agent API."""

    def __init__(self, base_url: str, api_key: str, opener: Callable = urlopen):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self._opener = opener

    def call(self, method: str, path: str, payload: dict | None = None) -> Any:
        data = None if payload is None else json.dumps(payload).encode()
        req = Request(
            f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
        )
        try:
            with self._opener(req, timeout=30) as resp:
                raw = resp.read().decode()
                return json.loads(raw) if raw else {}
        except HTTPError as exc:
            raise ApiError(exc.code, path, exc.read().decode(errors="replace")) from exc

    def account(self) -> dict:
        return self.call("GET", "/v1/account")

    def positions(self) -> list[dict]:
        doc = self.call("GET", "/v1/positions")
        if isinstance(doc, dict):
            return doc.get("items") or doc.get("positions") or []
        return doc if isinstance(doc, list) else []

    def instruments(self) -> list[dict]:
        doc = self.call("GET", "/v1/instruments?asset_class=stock")
        if isinstance(doc, dict):
            return doc.get("items") or doc.get("instruments") or []
        return doc if isinstance(doc, list) else []

    def place_order(self, payload: dict) -> dict:
        return self.call("POST", "/v1/orders", payload)

    def order(self, order_id: str) -> dict:
        return self.call("GET", f"/v1/orders/{order_id}")


def supported_universe(client: PredictedClient) -> list[str]:
    """Intersect candidates with the venue's stock instruments; core fallback."""
    try:
        symbols = {
            str(item.get("symbol", "")).upper()
            for item in client.instruments()
            if isinstance(item, dict)
        }
    except Exception as exc:  # venue list is a nicety, never a blocker
        print(f"[desk] instruments lookup failed ({exc}); using kit core {CORE}", file=sys.stderr)
        return list(CORE)
    universe = [s for s in CANDIDATES if s in symbols]
    return universe if len(universe) >= 3 else list(CORE)


class YahooFeed:
    """Intraday snapshots from Yahoo's public chart endpoint (no key).

    predicted.gg serves no market data, so the desk brings its own quotes.
    One request per symbol per poll, 5-minute bars over 5 days: enough for
    today's open/VWAP/30m trend and a typical daily range.
    """

    URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=5m&range=5d"

    def __init__(self, opener: Callable = urlopen):
        self._opener = opener

    def snapshot(self, symbol: str, today: date) -> Snapshot | None:
        req = Request(
            self.URL.format(sym=quote(symbol, safe="")),
            headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"},
        )
        try:
            with self._opener(req, timeout=20) as resp:
                doc = json.loads(resp.read().decode())
        except (HTTPError, URLError, ValueError) as exc:
            print(f"[desk] feed error {symbol}: {exc}", file=sys.stderr)
            return None
        return parse_chart(symbol, doc, today)

    def snapshots(self, symbols: list[str], today: date) -> dict[str, Snapshot]:
        out: dict[str, Snapshot] = {}
        for symbol in symbols:
            snap = self.snapshot(symbol, today)
            if snap is not None:
                out[symbol] = snap
        return out


def parse_chart(symbol: str, doc: dict, today: date) -> Snapshot | None:
    """Turn a Yahoo chart payload into a Snapshot (pure; unit-tested)."""
    try:
        result = doc["chart"]["result"][0]
        stamps = result["timestamp"]
        quote_block = result["indicators"]["quote"][0]
        opens, highs, lows = quote_block["open"], quote_block["high"], quote_block["low"]
        closes, volumes = quote_block["close"], quote_block.get("volume") or []
        prev_close = float(result["meta"]["chartPreviousClose"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None

    bars = []
    for i, ts in enumerate(stamps):
        if closes[i] is None or opens[i] is None:
            continue
        when = datetime.fromtimestamp(ts, tz=ET)
        bars.append((when, float(opens[i]), float(highs[i] or closes[i]),
                     float(lows[i] or closes[i]), float(closes[i]),
                     float(volumes[i] or 0) if i < len(volumes) else 0.0))
    if not bars:
        return None

    todays = [b for b in bars if b[0].date() == today]
    if not todays:
        return None
    day_open = todays[0][1]
    last = todays[-1][4]
    # Session VWAP from typical price; fall back to the mean close.
    pv = sum(((b[2] + b[3] + b[4]) / 3.0) * b[5] for b in todays)
    vol = sum(b[5] for b in todays)
    vwap = pv / vol if vol > 0 else sum(b[4] for b in todays) / len(todays)
    ref = todays[-7][4] if len(todays) >= 7 else todays[0][1]
    trend_30m = last / ref - 1.0 if ref > 0 else 0.0

    # Typical daily range from the completed days in the window.
    by_day: dict[date, list] = {}
    for b in bars:
        by_day.setdefault(b[0].date(), []).append(b)
    ranges = []
    for day, day_bars in by_day.items():
        if day == today:
            continue
        hi = max(b[2] for b in day_bars)
        lo = min(b[3] for b in day_bars)
        close = day_bars[-1][4]
        if close > 0:
            ranges.append((hi - lo) / close)
    daily_range = sum(ranges) / len(ranges) if ranges else 0.015

    return Snapshot(
        symbol=symbol, last=last, day_open=day_open, prev_close=prev_close,
        vwap=vwap, trend_30m=trend_30m, daily_range_frac=daily_range,
    )


class State:
    """Persisted desk state: tag counter, day anchor, peaks, fill count.

    Lives outside the repository (default ~/.predicted/desk-state.json) so
    no runtime data or credential ever lands in git.
    """

    def __init__(self, path: Path):
        self.path = path
        self.seq = 0
        self.day: str = ""
        self.day_start_equity: float = 0.0
        self.peaks: dict[str, float] = {}
        self.fills: int = 0
        self.halted_day: str = ""
        self.pending: list[str] = []          # order ids awaiting a fill
        self.entry_prices: dict[str, float] = {}
        self.probe_open: bool = False
        if path.exists():
            try:
                doc = json.loads(path.read_text())
                self.seq = int(doc.get("seq", 0))
                self.day = str(doc.get("day", ""))
                self.day_start_equity = float(doc.get("day_start_equity", 0.0))
                self.peaks = {k: float(v) for k, v in doc.get("peaks", {}).items()}
                self.fills = int(doc.get("fills", 0))
                self.halted_day = str(doc.get("halted_day", ""))
                self.pending = [str(x) for x in doc.get("pending", [])]
                self.entry_prices = {k: float(v) for k, v in
                                     doc.get("entry_prices", {}).items()}
                self.probe_open = bool(doc.get("probe_open", False))
            except (ValueError, TypeError):
                print(f"[desk] ignoring unreadable state {path}", file=sys.stderr)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "seq": self.seq, "day": self.day,
            "day_start_equity": self.day_start_equity, "peaks": self.peaks,
            "fills": self.fills, "halted_day": self.halted_day,
            "pending": self.pending, "entry_prices": self.entry_prices,
            "probe_open": self.probe_open,
        }, indent=2) + "\n")
        tmp.replace(self.path)

    def next_tag(self, commit8: str) -> str:
        self.seq += 1
        return order_tag(commit8, self.seq)


def parse_positions(items: list[dict], peaks: dict[str, float],
                    entry_prices: dict[str, float] | None = None) -> dict[str, Position]:
    out: dict[str, Position] = {}
    for item in items:
        try:
            symbol = str(item["symbol"]).upper()
            qty = float(item.get("qty") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if qty == 0:
            continue
        avg = float(item.get("avg_price") or item.get("average_price")
                    or item.get("avg_entry_price")
                    or (entry_prices or {}).get(symbol) or 0)
        out[symbol] = Position(symbol=symbol, qty=qty, avg_price=avg,
                               peak_price=peaks.get(symbol, 0.0))
    return out


class Desk:
    def __init__(self, client: PredictedClient, feed: YahooFeed, state: State,
                 commit8: str, universe: list[str], dry_run: bool = False,
                 cfg: Config = Config()):
        self.client = client
        self.feed = feed
        self.state = state
        self.commit8 = commit8
        self.universe = universe
        self.dry_run = dry_run
        self.cfg = cfg
        self.blacklist: set[str] = set()  # symbols the venue refused this run

    def step(self, now_et: datetime) -> list[dict]:
        """One poll cycle. Returns the order payloads sent (or intended)."""
        phase = phase_for(now_et)
        if phase == "closed":
            return []
        account = self.client.account()
        equity = float(account.get("equity") or 0)
        if equity <= 0:
            raise RuntimeError(f"account equity unavailable: {account!r:.200}")

        today = now_et.date().isoformat()
        if self.state.day != today:
            self.state.day = today
            self.state.day_start_equity = equity
            self.state.peaks = {}
            self.state.save()
            print(f"[desk] {today} day-start equity ${equity:,.2f}")

        self._poll_pending()
        positions = parse_positions(self.client.positions(), self.state.peaks,
                                    self.state.entry_prices)
        symbols = [s for s in self.universe if s not in self.blacklist]
        for symbol in positions:  # always price what we hold
            if symbol not in symbols:
                symbols.append(symbol)
        snaps = self.feed.snapshots(symbols, now_et.date())

        for symbol, pos in positions.items():
            snap = snaps.get(symbol)
            if snap and snap.last > pos.peak_price:
                pos.peak_price = snap.last
                self.state.peaks[symbol] = snap.last

        if self.state.halted_day == today and phase == "entry":
            phase = "manage"
        intents = decide_orders(
            equity=equity, day_start_equity=self.state.day_start_equity,
            snaps=snaps, positions=positions, phase=phase, cfg=self.cfg,
        )
        sent = [self._send(intent, now_et, snaps) for intent in intents]
        sent = [s for s in sent if s is not None]
        if any(i.reason in ("daily_loss_cap", "profit_lock_flatten")
               for i in intents):
            self.state.halted_day = today
        probe = self._fill_guarantee(now_et, positions, snaps)
        if probe is not None:
            sent.append(probe)
        self.state.save()
        return sent

    def _poll_pending(self) -> None:
        """Count fills that landed after the order response came back."""
        still: list[str] = []
        for order_id in self.state.pending:
            try:
                doc = self.client.order(order_id)
            except Exception:
                still.append(order_id)
                continue
            order = doc.get("order") if isinstance(doc, dict) else {}
            order = order if isinstance(order, dict) else doc
            filled = float(order.get("filled_qty") or 0)
            status = str(order.get("status", ""))
            if filled > 0 or status in ("filled", "partially_filled"):
                self.state.fills += 1
            elif status not in ("cancelled", "rejected", "expired"):
                still.append(order_id)
        self.state.pending = still

    def _fill_guarantee(self, now_et: datetime, positions: dict,
                        snaps: dict) -> dict | None:
        """Last-day insurance for the window_fills >= 10 hard gate.

        Only on Dec 30 after 14:00 ET, only while counted fills are under
        12, and only with an otherwise empty book: small $2,000 SPY round
        trips, one leg per poll, every leg tagged like any race order.
        The expected cost is a few dollars of paper spread; failing the
        gate would zero the whole entry.
        """
        if (now_et.date() != date(2026, 12, 30) or now_et.time() < dtime(14, 0)
                or now_et.time() >= dtime(15, 30) or self.state.fills >= 12
                or self.dry_run):
            return None
        spy_pos = positions.get("SPY")
        if self.state.probe_open and spy_pos and spy_pos.qty > 0:
            self.state.probe_open = False
            return self._send(OrderIntent("SPY", "sell", qty=spy_pos.qty,
                                          reason="fill_guarantee_close"),
                              now_et, snaps)
        if not positions and not self.state.probe_open:
            self.state.probe_open = True
            return self._send(OrderIntent("SPY", "buy", notional=2000.0,
                                          reason="fill_guarantee_open"),
                              now_et, snaps)
        return None

    def _send(self, intent: OrderIntent, now_et: datetime,
              snaps: dict | None = None) -> dict | None:
        tag = self.state.next_tag(self.commit8)
        payload: dict[str, Any] = {
            "client_order_id": tag,
            "symbol": intent.symbol,
            "asset_class": "stock",
            "side": intent.side,
            "type": "market",
            "time_in_force": "day",
        }
        if intent.side == "buy":
            payload["notional"] = f"{intent.notional:.2f}"
        else:
            # Exact venue quantity for full closes (venue rule); trims keep
            # six decimals and never exceed the holding.
            partial = intent.reason in ("trim_to_target", "profit_lock_trim")
            payload["qty"] = f"{intent.qty:.6f}" if partial else repr(intent.qty)
        stamp = now_et.isoformat(timespec="seconds")
        if self.dry_run:
            print(f"[desk] {stamp} DRY {intent.side} {intent.symbol} "
                  f"{payload.get('notional') or payload.get('qty')} "
                  f"tag={tag} reason={intent.reason}")
            return payload
        try:
            accepted = self.client.place_order(payload)
        except ApiError as exc:
            print(f"[desk] {stamp} order refused {intent.symbol} tag={tag}: {exc}",
                  file=sys.stderr)
            if exc.status in (400, 404, 422):
                # Unknown/unsupported symbol or closed session: do not retry
                # this symbol again this run. Refused orders never count
                # toward orders_accepted, so the tagged share is unaffected.
                self.blacklist.add(intent.symbol)
            return None
        order = accepted.get("order") if isinstance(accepted, dict) else {}
        filled = float(order.get("filled_qty") or 0)
        status = str(order.get("status", "accepted"))
        if filled > 0 or status in ("filled", "partially_filled"):
            self.state.fills += 1
        elif order.get("id"):
            self.state.pending.append(str(order["id"]))
        if intent.side == "buy" and snaps and intent.symbol in snaps:
            self.state.entry_prices[intent.symbol] = snaps[intent.symbol].last
        print(f"[desk] {stamp} {intent.side} {intent.symbol} "
              f"{payload.get('notional') or payload.get('qty')} tag={tag} "
              f"reason={intent.reason} status={status} filled={filled}")
        return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Steady Momentum Desk live runner")
    parser.add_argument("--once", action="store_true", help="one poll cycle, then exit")
    parser.add_argument("--dry-run", action="store_true", help="print intents, send nothing")
    args = parser.parse_args(argv)

    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if len(commit8) != 8:
        print("RACE_COMMIT8 must be the first 8 hex chars of the submitted commit",
              file=sys.stderr)
        return 2
    api_key = os.environ.get("CT_API_KEY", "").strip()
    if not api_key and not args.dry_run:
        print("CT_API_KEY is required (see PLAN.md); never commit it", file=sys.stderr)
        return 2
    base_url = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
    state_path = Path(os.environ.get(
        "PREDICTED_STATE", str(Path.home() / ".predicted" / "desk-state.json")))
    poll = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "300")))

    client = PredictedClient(base_url, api_key)
    universe = supported_universe(client) if api_key else list(CORE)
    desk = Desk(client, YahooFeed(), State(state_path), commit8, universe,
                dry_run=args.dry_run)
    print(f"[desk] universe={','.join(universe)} commit8={commit8} "
          f"dry_run={args.dry_run} fills_so_far={desk.state.fills}")

    while True:
        now = datetime.now(ET)
        if now.date() > max(RACE_DATES):
            print("[desk] race window over; exiting")
            return 0
        try:
            desk.step(now)
        except Exception as exc:  # a bad poll must never kill the desk
            print(f"[desk] cycle error: {exc}", file=sys.stderr)
        if args.once:
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    raise SystemExit(main())
