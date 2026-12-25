"""Bind-by-receipt: write the real PREDICTED.json for this entry.

Computes the deterministic nonce mf1:<40-char base32> from the competition
slug, the make.fun account id, and the predicted.gg agent id, places one
far-below-touch resting BTC-USD limit buy carrying that nonce (24/7, never
fills, so out_of_class_fills stays 0), and writes {handle, order, receipt}
to PREDICTED.json at the repository root.

Reads the agent key from ~/.predicted/credentials.json (written by
bot/register.py) unless CT_API_KEY is set. Needs MAKEFUN_ACCOUNT_ID.

Usage:
  MAKEFUN_ACCOUNT_ID=<id> python3 -m bot.bind
  python3 -m bot.bind --check     # validate the committed PREDICTED.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bot.live import PredictedClient  # noqa: E402
from bot.register import CRED_PATH  # noqa: E402
from bot.strategy import NONCE_RE, SLUG, bind_nonce  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "PREDICTED.json"


def check(path: Path = OUT) -> list[str]:
    """Problems with a PREDICTED.json, empty list when it is bind-ready."""
    problems: list[str] = []
    try:
        raw = path.read_bytes()
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        return [f"unreadable: {exc}"]
    if len(raw) > 16_384:
        problems.append(f"file is {len(raw)} bytes, over the 16384 cap")
    if not doc.get("handle") or "<" in str(doc.get("handle")):
        problems.append("handle missing or placeholder")
    order = doc.get("order") or {}
    receipt = doc.get("receipt") or {}
    nonce = str(order.get("client_order_id", ""))
    if not NONCE_RE.match(nonce):
        problems.append(f"client_order_id is not a bind nonce: {nonce!r}")
    if receipt.get("client_order_id") != nonce:
        problems.append("receipt client_order_id does not match the order")
    signature = str(receipt.get("signature", ""))
    if not signature or "PLACEHOLDER" in signature or "<" in signature:
        problems.append("receipt signature missing or placeholder — not bound yet")
    if not receipt.get("agent_id"):
        problems.append("receipt agent_id missing")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bind the agent by receipt")
    parser.add_argument("--check", action="store_true",
                        help="only validate the existing PREDICTED.json")
    args = parser.parse_args(argv)
    if args.check:
        problems = check()
        if problems:
            print("PREDICTED.json NOT ready:")
            for problem in problems:
                print(f"  - {problem}")
            return 1
        print("PREDICTED.json OK: handle, nonce, signed receipt present")
        return 0

    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip()
    if not account_id:
        print("MAKEFUN_ACCOUNT_ID is required for the bind nonce", file=sys.stderr)
        return 2
    creds = {}
    if CRED_PATH.exists():
        creds = json.loads(CRED_PATH.read_text())
    api_key = os.environ.get("CT_API_KEY", "").strip() or creds.get("api_key", "")
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "").strip() or creds.get("handle", "")
    agent_id = os.environ.get("PREDICTED_AGENT_ID", "").strip() or creds.get("agent_id", "")
    base_url = os.environ.get("PREDICTED_API_URL") or creds.get("base_url") \
        or "https://api.predicted.gg"
    if not (api_key and handle and agent_id):
        print("missing agent credentials; run python3 -m bot.register first "
              "(or set CT_API_KEY, PREDICTED_AGENT_HANDLE, PREDICTED_AGENT_ID)",
              file=sys.stderr)
        return 2
    if not check() == [] and OUT.exists() and "PLACEHOLDER" not in OUT.read_text():
        print("PREDICTED.json already looks bound; refusing to place a "
              "second bind order.", file=sys.stderr)
        return 2

    nonce = bind_nonce(account_id, agent_id, SLUG)
    client = PredictedClient(base_url, api_key)
    accepted = client.place_order({
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    })
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print(f"unexpected order response keys: {sorted(accepted)}", file=sys.stderr)
        return 1
    OUT.write_text(json.dumps(
        {"handle": handle, "order": order, "receipt": receipt}, indent=2) + "\n")
    problems = check()
    if problems:
        print("wrote PREDICTED.json but validation complains:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print(f"bound @{handle} nonce={nonce} -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
