"""Deterministic tests for Steady Momentum Desk. No network, no clock."""

import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bot.bind import check as bind_check
from bot.live import Desk, State, parse_chart, parse_positions, phase_for
from bot.register import make_avatar_png
from bot.strategy import (
    NONCE_RE,
    TAG_RE,
    Config,
    Position,
    Snapshot,
    bind_nonce,
    decide_orders,
    mppm,
    order_tag,
    regime,
    target_weights,
)

CFG = Config()


def snap(symbol, last, open_=100.0, prev=100.0, vwap=None, trend=0.0, rng=0.012):
    return Snapshot(symbol=symbol, last=last, day_open=open_, prev_close=prev,
                    vwap=vwap if vwap is not None else last,
                    trend_30m=trend, daily_range_frac=rng)


def rising_tape():
    return {
        "SPY": snap("SPY", 101.0, trend=0.004),
        "AAPL": snap("AAPL", 103.0, trend=0.008),
        "NVDA": snap("NVDA", 104.0, trend=0.010, rng=0.025),
        "MSFT": snap("MSFT", 100.4, trend=0.001),
        "XOM": snap("XOM", 98.0, trend=-0.006),
    }


class TestBindAndTags(unittest.TestCase):
    def test_nonce_shape_and_determinism(self):
        n1 = bind_nonce("acct-123", "agt_abc")
        self.assertRegex(n1, NONCE_RE)
        self.assertEqual(n1, bind_nonce("acct-123", "agt_abc"))
        self.assertNotEqual(n1, bind_nonce("acct-123", "agt_xyz"))
        self.assertNotEqual(n1, bind_nonce("acct-999", "agt_abc"))

    def test_order_tag(self):
        self.assertRegex(order_tag("0123abcd", 7), TAG_RE)
        with self.assertRaises(ValueError):
            order_tag("XYZ", 1)
        with self.assertRaises(ValueError):
            order_tag("0123abcd", 0)

    def test_placeholder_predicted_json_is_rejected(self):
        problems = bind_check(ROOT / "PREDICTED.json")
        self.assertTrue(any("placeholder" in p for p in problems), problems)

    def test_wellformed_predicted_json_passes(self):
        nonce = bind_nonce("acct", "agt_x")
        doc = {"handle": "steady-desk",
               "order": {"client_order_id": nonce},
               "receipt": {"client_order_id": nonce, "agent_id": "agt_x",
                           "signature": "abc123"}}
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "PREDICTED.json"
            path.write_text(json.dumps(doc))
            self.assertEqual(bind_check(path), [])


class TestMppm(unittest.TestCase):
    def test_flat_is_zero(self):
        self.assertAlmostEqual(mppm([0.0] * 5), 0.0, places=12)

    def test_steady_beats_lottery_at_same_mean(self):
        steady = mppm([0.01, 0.01, 0.01, 0.01, 0.01])
        lottery = mppm([0.05, 0.0, 0.0, 0.0, 0.0])
        self.assertGreater(steady, lottery)
        self.assertGreater(steady, 0)

    def test_down_day_costs_more_than_up_day_earns(self):
        up = mppm([0.02, 0, 0, 0, 0])
        down = mppm([-0.02, 0, 0, 0, 0])
        self.assertGreater(abs(down), abs(up))

    def test_ruin_floor(self):
        self.assertEqual(mppm([-1.0, 0.1]), -100.0)

    def test_two_flat_days_then_steady_gains(self):
        # Late joiner: Dec 23-24 flat, then +0.8% on each remaining day.
        score = mppm([0.0, 0.0, 0.008, 0.008, 0.008])
        self.assertGreater(score, 0)
        expected = (252 / -9) * math.log((2 + 3 * 1.008 ** -9) / 5)
        self.assertAlmostEqual(score, expected, places=9)


class TestStrategy(unittest.TestCase):
    def test_regime(self):
        self.assertEqual(regime(snap("SPY", 101.0)), "risk_on")
        self.assertEqual(regime(snap("SPY", 99.4, vwap=99.8)), "risk_off")
        self.assertEqual(regime(snap("SPY", 100.1)), "neutral")
        self.assertEqual(regime(None), "neutral")

    def test_weights_respect_caps_and_skip_losers(self):
        weights = target_weights(rising_tape(), CFG)
        self.assertNotIn("XOM", weights)          # below open, no momentum
        self.assertLessEqual(sum(weights.values()), CFG.gross_risk_on + 1e-9)
        for w in weights.values():
            self.assertLessEqual(w, CFG.max_symbol_frac + 1e-9)
            self.assertGreaterEqual(w, CFG.min_ticket_frac)
        self.assertIn("NVDA", weights)
        self.assertIn("AAPL", weights)

    def test_risk_off_means_no_targets(self):
        tape = rising_tape()
        tape["SPY"] = snap("SPY", 99.3, vwap=99.9, trend=-0.005)
        self.assertEqual(target_weights(tape, CFG), {})

    def test_entry_orders_are_buys_within_caps(self):
        intents = decide_orders(equity=100_000, day_start_equity=100_000,
                                snaps=rising_tape(), positions={},
                                phase="entry", cfg=CFG)
        buys = [i for i in intents if i.side == "buy"]
        self.assertGreaterEqual(len(buys), 2)
        for intent in buys:
            self.assertLessEqual(intent.notional, 0.20 * 100_000 + 0.01)
        self.assertLessEqual(sum(i.notional for i in buys), 0.92 * 100_000)

    def test_stop_loss_and_flatten_sell_exact_qty(self):
        positions = {"AAPL": Position("AAPL", qty=12.5, avg_price=100.0,
                                      peak_price=100.5)}
        tape = rising_tape()
        tape["AAPL"] = snap("AAPL", 98.8)  # -1.2% from entry: stop
        intents = decide_orders(equity=99_500, day_start_equity=100_000,
                                snaps=tape, positions=positions,
                                phase="manage", cfg=CFG)
        self.assertEqual([(i.symbol, i.side, i.qty, i.reason) for i in intents],
                         [("AAPL", "sell", 12.5, "stop_loss")])
        flat = decide_orders(equity=99_500, day_start_equity=100_000,
                             snaps=tape, positions=positions,
                             phase="flatten", cfg=CFG)
        self.assertEqual(flat[0].reason, "end_of_day_flatten")
        self.assertEqual(flat[0].qty, 12.5)

    def test_daily_loss_cap_flattens_and_blocks_entry(self):
        positions = {"SPY": Position("SPY", qty=100.0, avg_price=100.0)}
        intents = decide_orders(equity=99_200, day_start_equity=100_000,
                                snaps=rising_tape(), positions=positions,
                                phase="entry", cfg=CFG)
        self.assertEqual([i.reason for i in intents], ["daily_loss_cap"])
        self.assertTrue(all(i.side == "sell" for i in intents))

    def test_no_same_poll_reentry_after_stop(self):
        positions = {"NVDA": Position("NVDA", qty=10.0, avg_price=110.0)}
        intents = decide_orders(equity=100_000, day_start_equity=100_000,
                                snaps=rising_tape(), positions=positions,
                                phase="entry", cfg=CFG)
        nvda = [i for i in intents if i.symbol == "NVDA"]
        self.assertEqual([(i.side, i.reason) for i in nvda],
                         [("sell", "stop_loss")])


    def test_water_filling_reaches_gross_under_caps(self):
        # Three qualifying names cap out at 3 x 20% = 60% gross; the desk
        # never breaches a cap to force the remaining 32% in.
        weights = target_weights(rising_tape(), CFG)
        self.assertAlmostEqual(sum(weights.values()), 0.60, places=6)
        # With six qualifying names the full gross target is reached.
        tape = rising_tape()
        tape.update({
            "AMZN": snap("AMZN", 102.5, trend=0.007),
            "META": snap("META", 102.0, trend=0.006),
            "AVGO": snap("AVGO", 103.5, trend=0.009, rng=0.02),
        })
        weights = target_weights(tape, CFG)
        self.assertAlmostEqual(sum(weights.values()), CFG.gross_risk_on, places=6)
        self.assertTrue(all(w <= CFG.max_symbol_frac + 1e-9
                            for w in weights.values()))

    def test_profit_lock_trims_then_flattens(self):
        positions = {"AAPL": Position("AAPL", qty=200.0, avg_price=100.0),
                     "NVDA": Position("NVDA", qty=200.0, avg_price=100.0)}
        tape = rising_tape()  # AAPL 103, NVDA 104 -> exposure 41,400
        trim = decide_orders(equity=101_300, day_start_equity=100_000,
                             snaps=tape, positions=positions,
                             phase="manage", cfg=CFG)
        # exposure 41.4k is already near lock_gross of equity: no trim, and
        # no new entries while locked.
        self.assertEqual(trim, [])
        big = {"AAPL": Position("AAPL", qty=400.0, avg_price=100.0),
               "NVDA": Position("NVDA", qty=400.0, avg_price=100.0)}
        trim = decide_orders(equity=101_300, day_start_equity=100_000,
                             snaps=tape, positions=big, phase="entry", cfg=CFG)
        self.assertTrue(all(i.reason == "profit_lock_trim" for i in trim))
        sold = sum(i.qty * tape[i.symbol].last for i in trim)
        self.assertAlmostEqual(82_800 - sold, 0.40 * 101_300, delta=1.0)
        flat = decide_orders(equity=102_100, day_start_equity=100_000,
                             snaps=tape, positions=big, phase="entry", cfg=CFG)
        self.assertTrue(all(i.reason == "profit_lock_flatten" for i in flat))


class TestFeedParsing(unittest.TestCase):
    def test_parse_chart(self):
        # 2026-12-28 09:30 ET = 14:30 UTC; eight 5-minute bars rising.
        base = int(datetime(2026, 12, 28, 14, 30,
                            tzinfo=__import__("datetime").timezone.utc).timestamp())
        closes = [100.0 + i * 0.1 for i in range(8)]
        doc = {"chart": {"result": [{
            "timestamp": [base + 300 * i for i in range(8)],
            "meta": {"chartPreviousClose": 99.5},
            "indicators": {"quote": [{
                "open": closes, "high": [c + 0.05 for c in closes],
                "low": [c - 0.05 for c in closes], "close": closes,
                "volume": [1000] * 8}]}}]}}
        result = parse_chart("SPY", doc, date(2026, 12, 28))
        self.assertIsNotNone(result)
        self.assertAlmostEqual(result.last, 100.7)
        self.assertAlmostEqual(result.day_open, 100.0)
        self.assertAlmostEqual(result.prev_close, 99.5)
        self.assertGreater(result.trend_30m, 0)
        self.assertIsNone(parse_chart("SPY", {"chart": {"result": []}},
                                      date(2026, 12, 28)))


class TestPhaseAndState(unittest.TestCase):
    def test_phase_for_race_days(self):
        from zoneinfo import ZoneInfo
        et = ZoneInfo("America/New_York")
        self.assertEqual(phase_for(datetime(2026, 12, 28, 10, 0, tzinfo=et)), "entry")
        self.assertEqual(phase_for(datetime(2026, 12, 28, 9, 35, tzinfo=et)), "manage")
        self.assertEqual(phase_for(datetime(2026, 12, 30, 15, 55, tzinfo=et)), "flatten")
        self.assertEqual(phase_for(datetime(2026, 12, 25, 10, 0, tzinfo=et)), "closed")
        self.assertEqual(phase_for(datetime(2026, 12, 31, 10, 0, tzinfo=et)), "closed")

    def test_state_seq_survives_restart(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "state.json"
            state = State(path)
            self.assertEqual(state.next_tag("0123abcd"), "mf1.0123abcd.1")
            self.assertEqual(state.next_tag("0123abcd"), "mf1.0123abcd.2")
            state.save()
            again = State(path)
            self.assertEqual(again.next_tag("0123abcd"), "mf1.0123abcd.3")

    def test_parse_positions_skips_zero(self):
        items = [{"symbol": "AAPL", "qty": "12.5", "avg_price": "200"},
                 {"symbol": "SPY", "qty": "0"}]
        parsed = parse_positions(items, {"AAPL": 210.0})
        self.assertEqual(list(parsed), ["AAPL"])
        self.assertEqual(parsed["AAPL"].peak_price, 210.0)


class FakeClient:
    def __init__(self):
        self.orders = []
        self.equity = 100_000.0
        self.holdings = []

    def account(self):
        return {"equity": str(self.equity), "cash": str(self.equity)}

    def positions(self):
        return self.holdings

    def instruments(self):
        return [{"symbol": s} for s in ("SPY", "AAPL", "NVDA", "MSFT")]

    def place_order(self, payload):
        self.orders.append(payload)
        return {"order": {"status": "filled", "filled_qty": "1",
                          "id": f"ord_{len(self.orders)}"},
                "receipt": {"order_id": f"ord_{len(self.orders)}"}}

    def order(self, order_id):
        return {"order": {"status": "filled", "filled_qty": "1"}}


class FakeFeed:
    def snapshots(self, symbols, today):
        tape = rising_tape()
        return {s: tape[s] for s in symbols if s in tape}


class TestDeskIntegration(unittest.TestCase):
    def test_entry_cycle_tags_every_order_stock_only(self):
        from zoneinfo import ZoneInfo
        with tempfile.TemporaryDirectory() as td:
            desk = Desk(FakeClient(), FakeFeed(), State(Path(td) / "s.json"),
                        "0123abcd", ["SPY", "AAPL", "NVDA", "MSFT"])
            sent = desk.step(datetime(2026, 12, 28, 10, 0,
                                      tzinfo=ZoneInfo("America/New_York")))
            self.assertGreaterEqual(len(sent), 2)
            for i, payload in enumerate(sent, start=1):
                self.assertEqual(payload["client_order_id"], f"mf1.0123abcd.{i}")
                self.assertEqual(payload["asset_class"], "stock")
                self.assertEqual(payload["time_in_force"], "day")
            self.assertEqual(desk.state.fills, len(sent))

    def test_fill_guarantee_only_last_day_afternoon(self):
        from zoneinfo import ZoneInfo
        et = ZoneInfo("America/New_York")
        with tempfile.TemporaryDirectory() as td:
            client = FakeClient()
            desk = Desk(client, FakeFeed(), State(Path(td) / "s.json"),
                        "0123abcd", ["SPY"])
            desk.state.fills = 4
            # Dec 29 afternoon: no probe (strategy orders may still fire,
            # but none may carry a fill_guarantee reason).
            sent = desk.step(datetime(2026, 12, 29, 14, 30, tzinfo=et))
            self.assertFalse(any("fill_guarantee" in str(p) for p in sent))
            # Dec 30 afternoon with an empty book and fills still short:
            # the probe opens a small tagged SPY buy.
            desk2 = Desk(FakeClient(), FakeFeed(), State(Path(td) / "s2.json"),
                         "0123abcd", ["SPY"])
            desk2.state.fills = 4
            desk2.state.halted_day = "2026-12-30"  # entries halted, book empty
            sent = desk2.step(datetime(2026, 12, 30, 14, 30, tzinfo=et))
            probes = [p for p in sent if p.get("notional") == "2000.00"]
            self.assertEqual(len(probes), 1)
            self.assertRegex(probes[0]["client_order_id"], TAG_RE)

    def test_closed_day_sends_nothing(self):
        from zoneinfo import ZoneInfo
        with tempfile.TemporaryDirectory() as td:
            desk = Desk(FakeClient(), FakeFeed(), State(Path(td) / "s.json"),
                        "0123abcd", ["SPY"])
            sent = desk.step(datetime(2026, 12, 25, 10, 0,
                                      tzinfo=ZoneInfo("America/New_York")))
            self.assertEqual(sent, [])


class TestAvatarAndSandbox(unittest.TestCase):
    def test_avatar_is_valid_png_under_cap(self):
        png = make_avatar_png()
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertLess(len(png), 512 * 1024)
        self.assertEqual(png, make_avatar_png())  # deterministic

    def test_sandbox_copy_byte_identical_twice(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, MAKEFUN_BOT_DIR=str(ROOT),
                       MAKEFUN_OUTPUT_DIR=td)
            for _ in range(2):
                run = subprocess.run([sys.executable, "-P", "-s",
                                      str(ROOT / "main.py")],
                                     env=env, capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual((Path(td) / "PREDICTED.json").read_bytes(),
                             (ROOT / "PREDICTED.json").read_bytes())


if __name__ == "__main__":
    unittest.main()
