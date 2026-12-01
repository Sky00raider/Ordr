"""Photos for problem reports (PRD v1.5 s. 9D), in memory only.

An asker's photo during a problem report is forwarded to the approver as it is. The bot keeps
only the provider's reference to it (Telegram file_id, Meta media id, Vonage URL), here, under a
random token, until the outbox sends the report it belongs to. The gate gets the token, never the
reference. Nothing is written to disk or logged, and a restart forgets it: the report then goes
without the photo.
"""

import secrets
import time
from collections import OrderedDict
from collections.abc import Callable

PHOTO_TTL = 30 * 60.0  # seconds: the report is sent long before this
MAX_PHOTOS = 50


class PhotoShelf:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._items: OrderedDict[str, tuple[str, float]] = OrderedDict()

    def put(self, photo_id: str) -> str:
        """Keep a photo reference. Returns its token: 32 URL-safe characters."""
        self._drop_old()
        while len(self._items) >= MAX_PHOTOS:
            self._items.popitem(last=False)
        token = secrets.token_urlsafe(24)
        self._items[token] = (photo_id, self._clock() + PHOTO_TTL)
        return token

    def take(self, token: object) -> str | None:
        """The reference for this token, once. None if unknown or expired."""
        self._drop_old()
        if not isinstance(token, str):
            return None
        item = self._items.pop(token, None)
        return item[0] if item is not None else None

    def drop(self, token: str) -> None:
        self._items.pop(token, None)

    def __len__(self) -> int:
        self._drop_old()
        return len(self._items)

    def _drop_old(self) -> None:
        now = self._clock()
        for token in [t for t, (_, until) in self._items.items() if until <= now]:
            del self._items[token]
