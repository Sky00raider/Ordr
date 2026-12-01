"""Choosing the speech provider from settings, with fallback, and the eval's --stt-provider.

Builds clients only. No network.
"""

import logging

import pytest

from ordr.bot.runtime import make_stt, make_tts, secrets_of
from ordr.bot.settings import BotSettings, StartupError, check_settings
from ordr.bot.speech import ElevenLabsStt, SarvamStt
from ordr.bot.tts import ElevenLabsTts, SarvamTts
from ordr.matching import eval as eval_module

EL_KEY = "elevenlabs-provider-secret"
SARVAM_KEY = "sarvam-provider-secret"
SPEECH_ENV = (
    "STT_PROVIDER",
    "TTS_PROVIDER",
    "ELEVENLABS_API_KEY",
    "ELEVENLABS_VOICE_EN",
    "ELEVENLABS_VOICE_KN",
    "ELEVENLABS_TTS_MODEL",
    "STT_API_KEY",
    "TTS_API_KEY",
)


def settings(**overrides) -> BotSettings:
    values = {
        "stt_provider": "elevenlabs",
        "tts_provider": "elevenlabs",
        "elevenlabs_api_key": "",
        "elevenlabs_voice_en": "",
        "elevenlabs_voice_kn": "",
        "stt_api_key": "",
        "tts_api_key": "",
    } | overrides
    return BotSettings(_env_file=None, **values)


async def _close(*clients) -> None:
    for client in clients:
        if client is not None:
            await client.close()


async def test_default_is_elevenlabs_both_ways():
    s = settings(elevenlabs_api_key=EL_KEY, elevenlabs_voice_kn="v-kn", stt_api_key=SARVAM_KEY)
    stt, tts = make_stt(s), make_tts(s)
    try:
        assert isinstance(stt, ElevenLabsStt)
        assert isinstance(tts, ElevenLabsTts)
    finally:
        await _close(stt, tts)


async def test_elevenlabs_tts_model_setting_reaches_the_speaker():
    default = make_tts(settings(elevenlabs_api_key=EL_KEY, elevenlabs_voice_en="v-en"))
    chosen = make_tts(
        settings(
            elevenlabs_api_key=EL_KEY,
            elevenlabs_voice_en="v-en",
            elevenlabs_tts_model="eleven_v4_turbo",
        )
    )
    try:
        assert isinstance(default, ElevenLabsTts) and default.model == "eleven_v3"
        assert isinstance(chosen, ElevenLabsTts) and chosen.model == "eleven_v4_turbo"
    finally:
        await _close(default, chosen)


async def test_sarvam_chosen_and_keyed_is_used():
    s = settings(
        stt_provider="sarvam",
        tts_provider="Sarvam ",
        elevenlabs_api_key=EL_KEY,
        elevenlabs_voice_en="v-en",
        stt_api_key=SARVAM_KEY,
    )
    stt, tts = make_stt(s), make_tts(s)
    try:
        assert isinstance(stt, SarvamStt)
        assert isinstance(tts, SarvamTts)
    finally:
        await _close(stt, tts)


async def test_chosen_without_key_falls_back_with_one_log_line(caplog):
    caplog.set_level(logging.INFO)
    s = settings(stt_api_key=SARVAM_KEY)  # ElevenLabs chosen, no ElevenLabs key
    stt, tts = make_stt(s), make_tts(s)
    try:
        assert isinstance(stt, SarvamStt)
        assert isinstance(tts, SarvamTts)
    finally:
        await _close(stt, tts)
    lines = [r.getMessage() for r in caplog.records if r.name == "ordr.bot.runtime"]
    assert lines == [
        "STT_PROVIDER=elevenlabs has no key; using sarvam",
        "TTS_PROVIDER=elevenlabs has no key; using sarvam",
    ]
    assert SARVAM_KEY not in caplog.text and EL_KEY not in caplog.text


async def test_sarvam_chosen_without_key_falls_back_to_elevenlabs(caplog):
    s = settings(
        stt_provider="sarvam",
        tts_provider="sarvam",
        elevenlabs_api_key=EL_KEY,
        elevenlabs_voice_en="v-en",
    )
    stt, tts = make_stt(s), make_tts(s)
    try:
        assert isinstance(stt, ElevenLabsStt)
        assert isinstance(tts, ElevenLabsTts)
    finally:
        await _close(stt, tts)
    assert "STT_PROVIDER=sarvam has no key; using elevenlabs" in caplog.text
    assert EL_KEY not in caplog.text


async def test_elevenlabs_tts_without_a_voice_counts_as_no_key(caplog):
    s = settings(elevenlabs_api_key=EL_KEY, tts_api_key=SARVAM_KEY)
    stt, tts = make_stt(s), make_tts(s)
    try:
        assert isinstance(stt, ElevenLabsStt)  # Scribe needs no voice
        assert isinstance(tts, SarvamTts)
    finally:
        await _close(stt, tts)
    assert "TTS_PROVIDER=elevenlabs has no key; using sarvam" in caplog.text


def test_no_key_anywhere_means_voice_off(caplog):
    s = settings(elevenlabs_voice_en="v-en", elevenlabs_voice_kn="v-kn")
    assert make_stt(s) is None
    assert make_tts(s) is None
    assert "has no key" not in caplog.text


def test_no_fallback_when_asked():
    s = settings(stt_api_key=SARVAM_KEY)
    assert make_stt(s, "elevenlabs", fallback=False) is None


def test_bad_provider_is_refused_without_values():
    with pytest.raises(StartupError, match="STT_PROVIDER must be elevenlabs or sarvam"):
        make_stt(settings(stt_provider="whisper"))
    with pytest.raises(StartupError, match="TTS_PROVIDER must be elevenlabs or sarvam"):
        make_tts(settings(tts_provider="google"))
    base = {"channel": "console", "internal_token": "t", "gemini_api_key": "a"}
    with pytest.raises(StartupError, match="TTS_PROVIDER") as info:
        check_settings(settings(tts_provider="google", **base))
    assert "google" not in str(info.value)
    check_settings(settings(**base))


def test_elevenlabs_key_is_a_secret_and_voice_ids_are_not():
    s = settings(elevenlabs_api_key=EL_KEY, elevenlabs_voice_en="v-en")
    assert EL_KEY in secrets_of(s)
    assert "v-en" not in secrets_of(s)


def _eval_env(monkeypatch, tmp_path, **env: str) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    for name in (*SPEECH_ENV, "LLM_PROVIDER", "LLM_MODEL", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-key")
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def test_eval_stt_provider_without_its_key_stops(monkeypatch, tmp_path, capsys):
    _eval_env(monkeypatch, tmp_path, STT_API_KEY=SARVAM_KEY)
    code = eval_module.main([str(tmp_path / "expected.json"), "--stt-provider", "elevenlabs"])
    err = capsys.readouterr().err
    assert code == 2
    assert "no speech-to-text key in .env for elevenlabs" in err
    assert SARVAM_KEY not in err


def test_eval_use_stt_with_no_key_stops(monkeypatch, tmp_path, capsys):
    _eval_env(monkeypatch, tmp_path)
    code = eval_module.main([str(tmp_path / "expected.json"), "--use-stt"])
    assert code == 2
    assert "no speech-to-text key in .env for any provider" in capsys.readouterr().err


def test_eval_rejects_unknown_stt_provider(monkeypatch, tmp_path):
    _eval_env(monkeypatch, tmp_path)
    with pytest.raises(SystemExit):
        eval_module.main([str(tmp_path / "expected.json"), "--stt-provider", "whisper"])


def test_eval_names_the_chosen_provider(monkeypatch, tmp_path, capsys):
    _eval_env(monkeypatch, tmp_path, ELEVENLABS_API_KEY=EL_KEY, STT_API_KEY=SARVAM_KEY)
    # Stop right after the provider line: the dataset file does not exist.
    with pytest.raises(FileNotFoundError):
        eval_module.main([str(tmp_path / "expected.json"), "--stt-provider", "sarvam"])
    err = capsys.readouterr().err
    assert "speech-to-text: sarvam (saaras:v4)" in err
    assert SARVAM_KEY not in err and EL_KEY not in err


def test_eval_uses_the_bots_provider_and_names_its_missing_key(monkeypatch, tmp_path, capsys):
    _eval_env(monkeypatch, tmp_path, GEMINI_API_KEY="", ANTHROPIC_API_KEY="anthropic-test-key")
    assert eval_module.main([str(tmp_path / "expected.json")]) == 2
    assert "GEMINI_API_KEY is empty in .env" in capsys.readouterr().err
    _eval_env(monkeypatch, tmp_path, LLM_PROVIDER="claude")
    assert eval_module.main([str(tmp_path / "expected.json")]) == 2
    err = capsys.readouterr().err
    assert "ANTHROPIC_API_KEY is empty in .env" in err and "gemini-test-key" not in err


def test_eval_refuses_a_model_of_the_other_provider(monkeypatch, tmp_path, capsys):
    _eval_env(monkeypatch, tmp_path, LLM_MODEL="claude-opus-5-5")
    assert eval_module.main([str(tmp_path / "expected.json")]) == 2
    assert "LLM_MODEL must be a gemini model" in capsys.readouterr().err
