"""Trigger the daily nudge now from the terminal (for live demos on real phones).

    python -m ordr.nudge
    python -m ordr.nudge --number 91XXXXXXXXXX

Talks only to the local gate on 127.0.0.1:8002 using INTERNAL_TOKEN from .env.
"""

import argparse
import sys

import httpx

from ordr.config import Settings

GATE_URL = "http://127.0.0.1:8002"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ordr.nudge")
    parser.add_argument("--number", default=None, help="optional asker number (digits only)")
    parser.add_argument("--gate-url", default=GATE_URL, help="local gate URL")
    args = parser.parse_args(argv)
    token = Settings().internal_token.strip()
    if not token:
        print("INTERNAL_TOKEN is empty in .env.", file=sys.stderr)
        raise SystemExit(1)
    body = {"number": args.number.strip().lstrip("+")} if args.number else {}
    try:
        response = httpx.post(
            f"{args.gate_url.rstrip('/')}/internal/nudge",
            headers={"x-ordr-internal": token},
            json=body,
            timeout=15.0,
            trust_env=False,
        )
    except httpx.HTTPError as exc:
        print(f"Could not reach gate: {type(exc).__name__}", file=sys.stderr)
        raise SystemExit(1) from None
    if response.status_code != 200:
        print(f"Gate answered {response.status_code}", file=sys.stderr)
        raise SystemExit(1)
    data = response.json()
    if data.get("ok"):
        print(f"Nudge sent to {data.get('count', 1)} asker(s).")
    else:
        print(f"No nudge sent ({data.get('code', 'unknown')}).")


if __name__ == "__main__":
    main()
