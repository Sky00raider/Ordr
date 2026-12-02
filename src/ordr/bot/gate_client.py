"""The bot's calls to the gate's /internal API (TRD section 6).

Both headers are set here, by code. The model never sees or sets them.
"""

from typing import Any, Protocol

import httpx

from ordr.bot.timing import timed

ACT_TIMEOUT = 60.0  # a press can run the final checks and `checkout`
QUICK_TIMEOUT = 10.0


class GateUnavailable(Exception):
    """The gate did not answer properly. The message holds no URL, number or text."""


class GateApi(Protocol):
    async def act(
        self, number: str, message_id: str, action: str, ref: str, option: int | None = None
    ) -> dict[str, Any]: ...

    async def outbox(self) -> list[dict[str, Any]]: ...

    async def ack(self, ids: list[int]) -> None: ...

    async def log(self, number: str) -> str: ...

    async def member(self, number: str) -> dict[str, Any] | None: ...

    async def ask(self, number: str, kind: str) -> dict[str, Any]: ...

    async def command(
        self, number: str, *, text: str | None = None, contact: str | None = None
    ) -> dict[str, Any]: ...

    async def event(self, number: str, event: str, why: str) -> None: ...

    async def reorder(self, number: str, *, prepare: bool) -> dict[str, Any]: ...

    async def where(self, number: str) -> dict[str, Any]: ...

    async def problem_note(
        self, number: str, *, text: str | None = None, photo: str | None = None
    ) -> dict[str, Any]: ...

    async def create_choice(
        self, number: str, question: str, options: list[dict[str, str]]
    ) -> dict[str, Any]: ...

    async def nudge(self, number: str | None = None) -> dict[str, Any]: ...

    async def save_daily(self, number: str, items: list[dict[str, Any]]) -> dict[str, Any]: ...


class HttpGate:
    def __init__(self, base_url: str, token: str, client: httpx.AsyncClient | None = None) -> None:
        self._token = token.strip()
        self._client = client or httpx.AsyncClient(base_url=base_url.rstrip("/"))

    async def _request(
        self,
        method: str,
        path: str,
        *,
        number: str | None = None,
        json: Any = None,
        timeout: float = QUICK_TIMEOUT,
        allow: tuple[int, ...] = (200,),
    ) -> httpx.Response:
        headers = {"x-ordr-internal": self._token}
        if number is not None:
            headers["x-ordr-number"] = number
        try:
            with timed("gate." + path.strip("/").replace("/", "_")):
                response = await self._client.request(
                    method, f"/internal{path}", headers=headers, json=json, timeout=timeout
                )
        except httpx.HTTPError as exc:
            raise GateUnavailable(f"gate call failed: {type(exc).__name__}") from None
        if response.status_code not in allow:
            raise GateUnavailable(f"gate answered {response.status_code}")
        return response

    async def act(
        self, number: str, message_id: str, action: str, ref: str, option: int | None = None
    ) -> dict[str, Any]:
        """One press. `ref` is a mandate_id or prompt_id; `option` is sent for a Pick only."""
        body: dict[str, Any] = {"message_id": message_id, "action": action, "ref": ref}
        if option is not None:
            body["option"] = option
        response = await self._request(
            "POST", "/action", number=number, json=body, timeout=ACT_TIMEOUT
        )
        return _json(response)

    async def outbox(self) -> list[dict[str, Any]]:
        rows = _json(await self._request("GET", "/outbox"))
        if not isinstance(rows, list):
            raise GateUnavailable("outbox was not a list")
        return rows

    async def ack(self, ids: list[int]) -> None:
        await self._request("POST", "/outbox/ack", json={"ids": ids})

    async def log(self, number: str) -> str:
        return (await self._request("GET", "/log", number=number)).text

    async def member(self, number: str) -> dict[str, Any] | None:
        """Who this number is right now: member_id, role, lang, voice, label. None if unknown."""
        response = await self._request("GET", "/member", number=number, allow=(200, 404))
        if response.status_code == 404:
            return None
        found = _json(response)
        if not isinstance(found, dict) or found.get("role") not in ("parent", "kid"):
            raise GateUnavailable("member answer was not usable")
        return found

    async def ask(self, number: str, kind: str) -> dict[str, Any]:
        """Ask the gate to show this member the language ("lang"), voice ("voice") or item
        memory ("forget") buttons."""
        return _json(await self._request("POST", "/ask", number=number, json={"kind": kind}))

    async def command(
        self, number: str, *, text: str | None = None, contact: str | None = None
    ) -> dict[str, Any]:
        """The approver's text or shared contact. The gate answers through its outbox."""
        body = {"text": text} if contact is None else {"contact": contact}
        return _json(await self._request("POST", "/command", number=number, json=body))

    async def event(self, number: str, event: str, why: str) -> None:
        """One audit row, such as `question_blocked`. Only the kind of problem, never text."""
        await self._request("POST", "/event", number=number, json={"event": event, "why": why})

    async def reorder(self, number: str, *, prepare: bool) -> dict[str, Any]:
        """ "Same as last time" from an asker. `prepare`: the whole message was the phrase, so
        the gate orders at once if every item is back. It searches the store, so the long
        timeout."""
        response = await self._request(
            "POST", "/reorder", number=number, json={"prepare": prepare}, timeout=ACT_TIMEOUT
        )
        found = _json(response)
        if not isinstance(found, dict):
            raise GateUnavailable("reorder answer was not usable")
        return found

    async def where(self, number: str) -> dict[str, Any]:
        """ "Where is my order" from an asker. The gate reads the store and answers through
        its outbox. Read only. It asks the store, so the long timeout."""
        response = await self._request("POST", "/where", number=number, timeout=ACT_TIMEOUT)
        found = _json(response)
        if not isinstance(found, dict):
            raise GateUnavailable("where answer was not usable")
        return found

    async def problem_note(
        self, number: str, *, text: str | None = None, photo: str | None = None
    ) -> dict[str, Any]:
        """The asker's voice note (as text) or photo token while a problem report waits
        (PRD v1.5 s. 9D). `sent`: the gate sent the report. `none`: no report waits."""
        body = {"text": text} if photo is None else {"photo": photo}
        found = _json(await self._request("POST", "/problem_note", number=number, json=body))
        if not isinstance(found, dict):
            raise GateUnavailable("problem note answer was not usable")
        return found

    async def create_choice(
        self, number: str, question: str, options: list[dict[str, str]]
    ) -> dict[str, Any]:
        """Ask the gate to create and queue a choice prompt from search result item IDs."""
        return _json(
            await self._request(
                "POST",
                "/choice",
                number=number,
                json={"question": question, "options": options},
            )
        )

    async def save_daily(self, number: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        """Ask the gate to offer these searched items as the asker's daily list (Save tap)."""
        return _json(
            await self._request("POST", "/daily_list", number=number, json={"items": items})
        )

    async def nudge(self, number: str | None = None) -> dict[str, Any]:
        """Trigger the daily nudge now (console or demo)."""
        body: dict[str, Any] = {"number": number} if number is not None else {}
        return _json(await self._request("POST", "/nudge", json=body))

    async def has_prepared(self, number: str) -> bool:
        """True if this active asker has an unexpired PREPARED order waiting for Confirm."""
        response = await self._request("GET", "/prepared", number=number, allow=(200, 404))
        if response.status_code == 404:
            return False
        found = _json(response)
        return isinstance(found, dict) and found.get("open") is True

    async def close(self) -> None:
        await self._client.aclose()


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        raise GateUnavailable("gate answer was not JSON") from None
