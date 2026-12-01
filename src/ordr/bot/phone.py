"""A terminal phone for CHANNEL=console. Dev only. One per person, in its own terminal.

    python -m ordr.bot.phone --number 91XXXXXXXXXX

Use a number from `python -m ordr.setup`. It talks only to the bot on 127.0.0.1:8006, signing
each request with the key in `console.key` (made by the bot at each start, read again on every
request, so a bot restart needs no phone restart).

Typing:
    1, 2, 3            tap that button on the latest button message
    /say <text>        send the text as it is, even a bare number
    /voice <file>      send a local audio file as a voice note (.ogg, .opus, .mp3, .wav, .m4a)
    /contact <number>  share a contact card
    /nudge [all]       trigger the daily nudge now (also: nudge now)
    /quit              leave
    anything else      send as text
"""

import argparse
import base64
import json
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from ordr.bot.console import HOST, MAX_WAIT, PORT, SIGNATURE_HEADER, sign
from ordr.bot.speech import MAX_AUDIO_BYTES

BASE = f"http://{HOST}:{PORT}"
AUDIO_TYPES = {
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
}


class Phone:
    def __init__(self, number: str, key_path: Path, client: httpx.Client | None = None) -> None:
        self.number = number
        self.key_path = key_path
        self.client = client or httpx.Client(base_url=BASE, trust_env=False)
        self.buttons: list[dict[str, str]] = []
        self._lock = threading.Lock()

    # ----- the wire ---------------------------------------------------------------------

    def _post(self, path: str, data: dict[str, Any], timeout: float) -> httpx.Response:
        try:
            key = self.key_path.read_text(encoding="ascii").strip()
        except OSError:
            raise SystemExit(f"No {self.key_path}. Start the bot with CHANNEL=console") from None
        body = json.dumps(data).encode("utf-8")
        return self.client.post(
            path,
            content=body,
            headers={"content-type": "application/json", SIGNATURE_HEADER: sign(key, body)},
            timeout=timeout,
        )

    def send(self, kind: str, **fields: Any) -> str:
        data = {"number": self.number, "id": uuid.uuid4().hex, "kind": kind, **fields}
        try:
            response = self._post("/console/send", data, 30.0)
        except httpx.HTTPError as exc:
            return f"(not sent: {type(exc).__name__}. Is the bot running?)"
        if response.status_code != 200:
            return f"(not sent: bot answered {response.status_code})"
        return ""

    def poll(self) -> list[dict[str, Any]]:
        response = self._post(
            "/console/poll", {"number": self.number, "wait": MAX_WAIT}, MAX_WAIT + 10
        )
        if response.status_code != 200:
            raise httpx.HTTPStatusError("poll", request=response.request, response=response)
        messages = response.json().get("messages")
        return messages if isinstance(messages, list) else []

    # ----- what the person sees and types -----------------------------------------------

    def show(self, message: dict[str, Any]) -> str:
        kind = message.get("kind")
        if kind == "voice":
            size = int(message.get("bytes") or 0)
            return f"[voice note, {max(1, round(size / 1024))} KB, {message.get('audio_type')}]"
        lines = [str(message.get("text", ""))]
        if kind == "buttons":
            buttons = [b for b in message.get("buttons") or [] if isinstance(b, dict)]
            with self._lock:
                self.buttons = buttons
            lines.append("   ".join(f"[{i}] {b.get('label')}" for i, b in enumerate(buttons, 1)))
        return "\n".join(lines)

    def handle_line(self, line: str) -> str:
        """One typed line to one send. Returns a note for the terminal, "" if none."""
        line = line.strip()
        if not line:
            return ""
        if line.isascii() and line.isdigit():
            with self._lock:
                buttons = list(self.buttons)
            index = int(line)
            if not buttons:
                return "(no buttons to tap. To send the number as text: /say " + line + ")"
            if not 1 <= index <= len(buttons):
                return f"(tap 1 to {len(buttons)})"
            return self.send("button", button=buttons[index - 1].get("id", ""))
        command, _, rest = line.partition(" ")
        rest = rest.strip()
        if command == "/say":
            return self.send("text", text=rest) if rest else "(/say <text>)"
        if command == "/voice":
            return self._voice(rest)
        if command == "/contact":
            return self.send("contact", contact=rest) if rest else "(/contact <number>)"
        if command == "/nudge" or line.lower() == "nudge now":
            target = None if rest.lower() == "all" else self.number
            return self._nudge(target)
        return self.send("text", text=line)

    def _nudge(self, number: str | None) -> str:
        payload: dict[str, Any] = {"number": number} if number is not None else {}
        try:
            response = self._post("/console/nudge", payload, 15.0)
        except httpx.HTTPError as exc:
            return f"(nudge failed: {type(exc).__name__}. Is the bot running?)"
        if response.status_code != 200:
            return f"(nudge failed: bot answered {response.status_code})"
        data = response.json()
        if data.get("ok"):
            return f"(nudge sent: {data.get('count', 1)})"
        return f"(no nudge sent: {data.get('code', 'unknown')})"

    def _voice(self, name: str) -> str:
        path = Path(name)
        audio_type = AUDIO_TYPES.get(path.suffix.lower())
        if audio_type is None:
            return "(/voice <file> with .ogg, .opus, .mp3, .wav or .m4a)"
        try:
            audio = path.read_bytes()
        except OSError:
            return "(cannot read that file)"
        if not audio or len(audio) > MAX_AUDIO_BYTES:
            return "(file is empty or over 5 MB)"
        return self.send(
            "voice", audio=base64.b64encode(audio).decode("ascii"), audio_type=audio_type
        )


def _receive(phone: Phone) -> None:
    failures = 0
    while True:
        try:
            messages = phone.poll()
            failures = 0
        except (httpx.HTTPError, ValueError):
            failures += 1
            if failures == 1:
                print("\n(bot not reachable, retrying)", flush=True)
            time.sleep(min(2.0 * failures, 10.0))
            continue
        for message in messages:
            if isinstance(message, dict):
                print(f"\n--- Ordr ---\n{phone.show(message)}\n> ", end="", flush=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ordr.bot.phone")
    parser.add_argument("--number", required=True, help="a number from python -m ordr.setup")
    parser.add_argument("--key", type=Path, default=Path("console.key"))
    args = parser.parse_args(argv)
    number = args.number.strip().lstrip("+")
    if not (number.isascii() and number.isdigit() and len(number) <= 20):
        print("The number must be digits only, with the country code.", file=sys.stderr)
        raise SystemExit(1)
    phone = Phone(number, args.key)
    threading.Thread(target=_receive, args=(phone,), daemon=True).start()
    print(f"Phone {number}. Type a message, a number to tap a button, /quit to leave.")
    try:
        while True:
            line = input("> ")
            if line.strip() == "/quit":
                break
            note = phone.handle_line(line)
            if note:
                print(note)
    except (EOFError, KeyboardInterrupt):
        pass
    print("Bye.")


if __name__ == "__main__":
    main()
