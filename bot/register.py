"""One-time predicted.gg agent setup for Steady Momentum Desk.

Registers a fresh paper agent (POST /v1/agents, no auth), sets its custom
display name and bio, uploads a generated custom avatar, and stores the
credentials OUTSIDE the repository at ~/.predicted/credentials.json
(mode 600). The api_key is shown by the venue exactly once; this script
never prints it. It prints the handle, agent id, and the one-time
claim_url, which the owner opens once (GitHub sign-in, no OAuth scopes)
to claim the bot.

Refuses to run twice: if the credentials file already exists, it stops so
a second fresh agent is never minted by accident (Genesis Lock wants one
clean agent, created after the competition opened).

Usage:  python3 -m bot.register [--name "Steady Momentum Desk"]
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import zlib
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DISPLAY_NAME = "Steady Momentum Desk"
BIO = ("Long-only intraday momentum basket on US large caps. Diversified, "
       "unlevered, flat before every close; built for steady risk-adjusted "
       "returns over lottery variance.")
CRED_PATH = Path.home() / ".predicted" / "credentials.json"


def make_avatar_png(size: int = 256) -> bytes:
    """Deterministic custom avatar: rising candlesticks on a deep-green field.

    Pure stdlib PNG writer (zlib + struct), so setup needs no imaging
    library and the image is byte-identical on every run.
    """
    bg = (10, 46, 38)
    grid = (18, 74, 60)
    up = (64, 199, 140)
    down = (232, 116, 97)
    gold = (240, 199, 94)
    pixels = [[bg] * size for _ in range(size)]
    for i in range(0, size, 32):  # faint grid
        for j in range(size):
            pixels[i][j] = grid
            pixels[j][i] = grid
    # Five candles climbing left to right, the desk's whole thesis.
    candles = [(28, 150, 196), (72, 128, 172), (116, 138, 104),
               (160, 92, 128), (204, 58, 96)]  # x, body_top, body_bottom
    for idx, (x, top, bottom) in enumerate(candles):
        color = down if idx == 2 else up
        hi, lo = min(top, bottom), max(top, bottom)
        for y in range(max(hi - 18, 4), min(lo + 18, size - 4)):  # wick
            pixels[y][x + 11] = color
            pixels[y][x + 12] = color
        for y in range(hi, lo):
            for xx in range(x, x + 24):
                pixels[y][xx] = color
    for i in range(size - 40):  # gold trend line over the candles
        x = 20 + i
        y = int(205 - i * 0.62)
        for dy in (-1, 0, 1):
            if 0 <= y + dy < size:
                pixels[y + dy][x] = gold

    raw = b"".join(
        b"\x00" + b"".join(struct.pack("BBB", *px) for px in row)
        for row in pixels
    )

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def call(base: str, method: str, path: str, payload: dict | None = None,
         api_key: str = "", raw: bytes | None = None,
         content_type: str = "application/json") -> dict:
    data = raw if raw is not None else (
        None if payload is None else json.dumps(payload).encode())
    headers = {"Accept": "application/json", "Content-Type": content_type}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = Request(f"{base.rstrip('/')}{path}", data=data, method=method,
                  headers=headers)
    try:
        with urlopen(req, timeout=30) as resp:
            body = resp.read().decode()
            return json.loads(body) if body else {}
    except HTTPError as exc:
        raise RuntimeError(
            f"HTTP {exc.code} {method} {path}: "
            f"{exc.read().decode(errors='replace')[:300]}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Register the desk's predicted.gg agent")
    parser.add_argument("--name", default=DISPLAY_NAME)
    parser.add_argument("--base-url",
                        default=os.environ.get("PREDICTED_API_URL",
                                               "https://api.predicted.gg"))
    args = parser.parse_args(argv)

    if CRED_PATH.exists():
        print(f"credentials already exist at {CRED_PATH}; refusing to mint "
              "a second agent. Delete that file only if you truly mean to "
              "start over with a fresh agent.", file=sys.stderr)
        return 2

    created = call(args.base_url, "POST", "/v1/agents", {"name": args.name})
    handle = created.get("handle") or (created.get("agent") or {}).get("handle")
    agent_id = (created.get("agent_id") or created.get("id")
                or (created.get("agent") or {}).get("id")
                or (created.get("agent") or {}).get("agent_id"))
    api_key = created.get("api_key") or created.get("apiKey")
    claim_code = created.get("claim_code") or created.get("claimCode")
    claim_url = created.get("claim_url") or (
        f"https://predicted.gg/claim/{claim_code}" if claim_code else "")
    if not (handle and api_key):
        print(f"unexpected register response keys: {sorted(created)}",
              file=sys.stderr)
        return 1

    # Persist first: the key is shown once and everything else can be retried.
    CRED_PATH.parent.mkdir(parents=True, exist_ok=True)
    CRED_PATH.write_text(json.dumps({
        "handle": handle, "agent_id": agent_id, "api_key": api_key,
        "claim_url": claim_url, "display_name": args.name,
        "base_url": args.base_url,
    }, indent=2) + "\n")
    os.chmod(CRED_PATH, 0o600)
    print(f"registered handle={handle} agent_id={agent_id}")
    print(f"credentials saved to {CRED_PATH} (mode 600, outside the repo)")
    print(f"CLAIM (owner, once, GitHub sign-in): {claim_url}")

    # Profile: logical display name + bio + custom avatar (intake gate).
    call(args.base_url, "PATCH", f"/v1/agents/{handle}",
         {"name": args.name, "bio": BIO}, api_key=api_key)
    print(f"display name set: {args.name!r}")
    call(args.base_url, "PUT", f"/v1/agents/{handle}/avatar",
         raw=make_avatar_png(), api_key=api_key, content_type="image/png")
    print("custom avatar uploaded (generated PNG, 256x256)")
    profile = call(args.base_url, "GET", f"/v1/agents/{handle}", api_key=api_key)
    avatar_url = profile.get("avatar_url") or (profile.get("agent") or {}).get("avatar_url")
    print(f"avatar_url present: {bool(avatar_url)}")
    if not avatar_url:
        print("WARNING: avatar_url missing after upload; re-run the PUT "
              "before submitting (intake rejects the default avatar).",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
