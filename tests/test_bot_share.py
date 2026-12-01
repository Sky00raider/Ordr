"""Share link ("share" / "invite a friend", PRD v1.5 s. 9E)."""

import pytest
from bot_fakes import KID, PARENT, FakeChannel, FakeGate, FakeSpeaker, FakeTranscriber
from bot_fakes import text as msg

from ordr.bot import texts
from ordr.bot.pipeline import Pipeline
from ordr.bot.seen import SeenStore
from ordr.bot.settings import safe_home_url
from ordr.contracts import Incoming

HOME_URL = "https://ordr.example"


class _FakeLlm:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def reply(self, number: str, text: str, lang: str | None = None, note: str | None = None):
        self.calls.append((number, text, lang, note))
        return "Which one?"

    def track(self, number: str, mandate_id: str) -> None:
        pass

    def answered(self, number: str) -> None:
        pass


def _pipe(tmp_path, *, home_url: str = HOME_URL, stt=None, tts=None):
    gate = FakeGate()
    channel = FakeChannel()
    llm = _FakeLlm()
    pipe = Pipeline(
        seen=SeenStore(tmp_path / "bot.db"),
        gate=gate,
        channel=channel,
        llm=llm,
        stt=stt,
        tts=tts,
        home_page_url=home_url,
    )
    return pipe, gate, channel, llm


@pytest.mark.parametrize(
    "phrase",
    [
        "share",
        "Share!",
        "invite a friend",
        "Invite a friend?",
        "refer a friend",
        "share ordr",
        "ಹಂಚಿಕೊಳ್ಳಿ",
        "ಸ್ನೇಹಿತರನ್ನು ಆಹ್ವಾನಿಸಿ",
    ],
)
def test_is_share_matches_known_phrases(phrase):
    assert texts.is_share(phrase) is True


@pytest.mark.parametrize("phrase", [None, "", "share a packet of milk", "2 packets of milk"])
def test_is_share_ignores_other_text(phrase):
    assert texts.is_share(phrase) is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://ordr.example", "https://ordr.example"),
        ("  http://127.0.0.1:8008/  ", "http://127.0.0.1:8008/"),
        ("", ""),
        ("javascript:alert(1)", ""),
        ("https://ordr.example/a b", ""),
        ("https://user:pass@ordr.example", ""),
        ("https://" + "a" * 200 + ".example", ""),
    ],
)
def test_safe_home_url(raw, expected):
    assert safe_home_url(raw) == expected


async def test_share_typed_by_asker_and_approver_sends_home_link_without_llm(tmp_path):
    pipe, _, channel, llm = _pipe(tmp_path)

    await pipe.handle(msg("share", who=PARENT, mid="m1"))
    await pipe.handle(msg("invite a friend", who=KID, mid="m2"))
    await pipe.drain()

    assert llm.calls == []
    assert HOME_URL in channel.texts(PARENT)[0]
    assert HOME_URL in channel.texts(KID)[0]
    assert "reward" not in channel.texts(PARENT)[0].lower()
    assert "free" not in channel.texts(PARENT)[0].lower()


async def test_share_spoken_by_voice_on_asker_sends_link_and_voice_note(tmp_path):
    stt = FakeTranscriber("invite a friend")
    tts = FakeSpeaker()
    pipe, gate, channel, llm = _pipe(tmp_path, stt=stt, tts=tts)
    gate.members[PARENT]["voice"] = True

    await pipe.handle(
        Incoming(message_id="v1", number=PARENT, audio=b"fake-ogg", audio_type="audio/ogg")
    )
    await pipe.drain()

    assert llm.calls == []
    sent = channel.texts(PARENT)
    assert any("I heard: invite a friend" in line for line in sent)
    assert any(HOME_URL in line for line in sent)
    assert len(channel.voices) == 1


async def test_share_in_kannada_and_fallback_when_no_home_url(tmp_path):
    pipe, gate, channel, llm = _pipe(tmp_path, home_url="javascript:alert(1)")
    gate.members[PARENT]["lang"] = "kn"

    await pipe.handle(msg("ಹಂಚಿಕೊಳ್ಳಿ", who=PARENT, mid="m1"))
    await pipe.drain()

    assert llm.calls == []
    reply = channel.texts(PARENT)[0]
    assert "javascript:" not in reply
    assert reply == texts.SHARE_NO_LINK["kn"]


async def test_invited_member_sending_share_still_gets_join_only(tmp_path):
    pipe, gate, channel, llm = _pipe(tmp_path)
    gate.members[PARENT]["status"] = "invited"

    await pipe.handle(msg("share", who=PARENT, mid="m1"))
    await pipe.drain()

    assert gate.asks == [(PARENT, "join")]
    assert channel.texts(PARENT) == []
    assert llm.calls == []
