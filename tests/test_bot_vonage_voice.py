"""Voice notes on the Vonage sandbox: served for Vonage to fetch, and fetched from Vonage.

Mocked HTTP only. The live shapes are from Vonage's OpenAPI spec and not yet tested on a phone.
"""

import httpx
import pytest
from bot_fakes import PARENT
from fastapi.testclient import TestClient
from test_bot_vonage import (
    API_KEY,
    API_SECRET,
    FROM,
    NOW,
    SIG_SECRET,
    Calls,
    RecordingPipeline,
    full,
    inbound,
    make,
)

from ordr.bot.app import create_app
from ordr.bot.channel import AudioTooLarge, ChannelError
from ordr.bot.meta import Meta
from ordr.bot.settings import BotSettings, StartupError, check_settings
from ordr.bot.tts import MAX_VOICE_BYTES
from ordr.bot.vonage import MAX_MEDIA_ITEMS, MEDIA_PATH, MEDIA_TTL, Vonage

PUBLIC = "https://bot.example.test"
OGG = b"OggS" + b"\x00" * 60


def voice_vonage(transport=None) -> tuple[Vonage, Calls, dict]:
    calls = Calls()
    clock = {"t": 1000.0}

    async def sleep(seconds: float) -> None:
        clock["t"] += seconds

    vonage = Vonage(
        api_key=API_KEY,
        api_secret=API_SECRET,
        signature_secret=SIG_SECRET,
        sender=FROM,
        public_url=PUBLIC + "/",
        client=httpx.AsyncClient(transport=httpx.MockTransport(transport or calls)),
        wall_clock=lambda: NOW,
        monotonic=lambda: clock["t"],
        sleep=sleep,
    )
    return vonage, calls, clock


# ----- voice out -------------------------------------------------------------------------------


async def test_a_voice_note_goes_out_as_a_link_to_our_own_served_file():
    vonage, calls, _ = voice_vonage()
    await vonage.send_voice(PARENT, OGG, "audio/ogg; codecs=opus")
    sent = calls.sent()
    assert sent["message_type"] == "audio" and sent["to"] == PARENT and sent["from"] == FROM
    url = sent["audio"]["url"]
    assert url.startswith(PUBLIC + MEDIA_PATH) and url.endswith(".opus")
    name = url[len(PUBLIC + MEDIA_PATH) :]
    assert len(name) >= 40  # a long random token, not a counter
    assert vonage.media(name) == (OGG, "audio/ogg")
    assert calls.requests[0].headers["authorization"].startswith("Basic ")


async def test_voice_that_is_not_ogg_opus_or_too_big_is_refused_without_a_request():
    vonage, calls, _ = voice_vonage()
    for audio, mime in (
        (b"ID3-mp3", "audio/mpeg"),
        (b"not-ogg", "audio/ogg"),
        (b"", "audio/ogg"),
        (b"OggS" + b"\x00" * (MAX_VOICE_BYTES + 1), "audio/ogg"),
    ):
        with pytest.raises(ChannelError) as caught:
            await vonage.send_voice(PARENT, audio, mime)
        assert caught.value.permanent is True
    assert calls.requests == []


def test_served_notes_expire_and_only_well_formed_names_are_looked_up():
    vonage, _, clock = voice_vonage()
    token = vonage.put_media(OGG)
    assert vonage.media(token + ".opus") is not None
    for bad in (token, token + ".mp3", "../" + token + ".opus", ".opus", "x" * 80 + ".opus"):
        assert vonage.media(bad) is None
    clock["t"] += MEDIA_TTL + 1
    assert vonage.media(token + ".opus") is None


def test_the_store_keeps_at_most_max_items_and_drops_the_oldest():
    vonage, _, _ = voice_vonage()
    tokens = [vonage.put_media(OGG) for _ in range(MAX_MEDIA_ITEMS + 3)]
    assert vonage.media(tokens[0] + ".opus") is None
    assert vonage.media(tokens[-1] + ".opus") is not None
    assert sum(vonage.media(t + ".opus") is not None for t in tokens) == MAX_MEDIA_ITEMS


def test_the_media_route_serves_a_kept_note_and_404s_everything_else():
    vonage, _, _ = voice_vonage()
    client = TestClient(create_app(BotSettings(), channel=vonage, pipeline=RecordingPipeline()))
    token = vonage.put_media(OGG)
    got = client.get(f"{MEDIA_PATH}{token}.opus")
    assert got.status_code == 200 and got.content == OGG
    assert got.headers["content-type"] == "audio/ogg"
    assert got.headers["cache-control"] == "no-store"
    assert client.get(f"{MEDIA_PATH}nope.opus").status_code == 404
    assert client.get(f"{MEDIA_PATH}{token}.mp3").status_code == 404


def test_the_media_route_does_not_exist_unless_channel_is_vonage():
    meta = Meta(token="t", app_secret="s", phone_id="1", verify_token="v")
    client = TestClient(create_app(BotSettings(), channel=meta, pipeline=RecordingPipeline()))
    assert client.get(f"{MEDIA_PATH}abc.opus").status_code == 404


# ----- voice in --------------------------------------------------------------------------------


async def test_audio_without_a_usable_url_is_a_marker_with_no_url():
    vonage = make()[0]
    for audio in (None, {}, {"url": 5}, {"url": "http://example.test/a.ogg"}, {"url": "ftp://x"}):
        (got,) = await vonage.parse(inbound("audio", audio=audio))
        assert got.audio == b"" and got.audio_id is None


async def test_the_audio_type_comes_from_the_name_or_the_url():
    vonage = make()[0]
    cases = [
        ({"url": "https://api.nexmo.com/v3/media/abc", "name": "note.mp3"}, "audio/mpeg"),
        ({"url": "https://api.nexmo.com/v3/media/abc.m4a"}, "audio/mp4"),
        ({"url": "https://api.nexmo.com/v3/media/abc"}, "audio/ogg"),
    ]
    for audio, mime in cases:
        (got,) = await vonage.parse(inbound("audio", audio=audio))
        assert got.audio_type == mime


class Media:
    """A mocked media server: one queued response per request."""

    def __init__(self, *responses: httpx.Response) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responses.pop(0)


def fetcher(media: Media) -> Vonage:
    return voice_vonage(media)[0]


async def test_a_note_on_a_vonage_host_is_fetched_with_basic_auth():
    media = Media(httpx.Response(200, content=OGG, headers={"content-type": "audio/ogg"}))
    audio, mime = await fetcher(media).download_audio("https://api-eu.nexmo.com/v3/media/a1")
    assert (audio, mime) == (OGG, "audio/ogg")
    assert media.requests[0].headers["authorization"].startswith("Basic ")


async def test_a_note_on_another_host_is_fetched_without_our_key():
    media = Media(httpx.Response(200, content=OGG, headers={"content-type": "audio/ogg"}))
    await fetcher(media).download_audio("https://cdn.example.test/a1.ogg")
    assert "authorization" not in media.requests[0].headers
    lookalike = Media(httpx.Response(200, content=OGG))
    await fetcher(lookalike).download_audio("https://nexmo.com.evil.test/a1")
    assert "authorization" not in lookalike.requests[0].headers


async def test_one_redirect_is_followed_without_auth_and_a_second_is_refused():
    media = Media(
        httpx.Response(302, headers={"location": "https://files.example.test/x.ogg"}),
        httpx.Response(200, content=OGG),
    )
    audio, mime = await fetcher(media).download_audio("https://api.nexmo.com/v3/media/a")
    assert audio == OGG and mime == "audio/ogg"
    assert "authorization" in media.requests[0].headers
    assert "authorization" not in media.requests[1].headers
    assert str(media.requests[1].url) == "https://files.example.test/x.ogg"

    twice = Media(
        httpx.Response(302, headers={"location": "https://a.example.test/1"}),
        httpx.Response(302, headers={"location": "https://b.example.test/2"}),
    )
    with pytest.raises(ChannelError):
        await fetcher(twice).download_audio("https://api.nexmo.com/v3/media/a")

    plain = Media(httpx.Response(302, headers={"location": "http://files.example.test/x.ogg"}))
    with pytest.raises(ChannelError) as caught:
        await fetcher(plain).download_audio("https://api.nexmo.com/v3/media/a")
    assert caught.value.permanent is True and len(plain.requests) == 1


async def test_a_note_over_the_cap_is_too_large_by_header_or_by_bytes():
    declared = Media(httpx.Response(200, content=OGG, headers={"content-length": "999999999"}))
    with pytest.raises(AudioTooLarge):
        await fetcher(declared).download_audio("https://api.nexmo.com/v3/media/a")
    big = Media(httpx.Response(200, content=b"x" * 2048))
    with pytest.raises(AudioTooLarge):
        await fetcher(big).download_audio("https://api.nexmo.com/v3/media/a", max_bytes=1024)


@pytest.mark.parametrize(
    ("status", "permanent"), [(401, True), (404, True), (429, False), (500, False)]
)
async def test_a_failed_download_maps_to_a_channel_error(status, permanent):
    media = Media(httpx.Response(status))
    with pytest.raises(ChannelError) as caught:
        await fetcher(media).download_audio("https://api.nexmo.com/v3/media/a")
    assert caught.value.permanent is permanent
    assert API_SECRET not in str(caught.value) and "/v3/media/a" not in str(caught.value)


async def test_a_bad_media_url_is_refused_without_a_request():
    media = Media()
    for url in ("", "http://api.nexmo.com/a", "https://user:pw@api.nexmo.com/a", "https://", "x"):
        with pytest.raises(ChannelError):
            await fetcher(media).download_audio(url)
    assert media.requests == []


# ----- settings --------------------------------------------------------------------------------


def test_bot_public_url_must_be_a_bare_https_address():
    check_settings(full(bot_public_url=""))
    check_settings(full(bot_public_url="https://abc-def.trycloudflare.com"))
    check_settings(full(bot_public_url="https://abc-def.trycloudflare.com/"))
    for bad in (
        "http://abc.trycloudflare.com",
        "https://abc.trycloudflare.com/path",
        "https://abc.trycloudflare.com?x=1",
        "https://user@abc.trycloudflare.com",
        "https://",
    ):
        with pytest.raises(StartupError):
            check_settings(full(bot_public_url=bad))
