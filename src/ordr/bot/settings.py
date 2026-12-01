"""Settings for the bot process only.

The bot never imports `ordr.gate` and never holds the gate's signing key. It has its own settings
class so a new gate-only setting can never leak in by accident. `.env` is shared with the gate,
so unknown names are ignored.
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

CHANNELS = ("meta", "telegram", "vonage", "console")
SPEECH_PROVIDERS = ("elevenlabs", "sarvam")
LLM_PROVIDERS = ("claude", "gemini")
MAX_NUMBER_DIGITS = 20


class StartupError(Exception):
    """The bot must not start. The message names settings, never their values."""


class BotSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    internal_token: str = ""
    gate_url: str = "http://127.0.0.1:8002"
    channel: str = "meta"  # meta, vonage, telegram, or console (dev only)
    # No numbers or languages here: the gate's members table says who is who, on every message.
    bot_db_path: Path = Path("bot.db")
    mcp_log_path: Path = Path("mcp_calls.jsonl")
    # CHANNEL=console: the per-run key the terminal phones sign with. Made fresh at each start
    console_key_path: Path = Path("console.key")

    telegram_bot_token: str = ""

    meta_token: str = ""
    meta_app_secret: str = ""
    meta_phone_id: str = ""
    meta_verify_token: str = ""

    vonage_api_key: str = ""
    vonage_api_secret: str = ""
    vonage_signature_secret: str = ""
    vonage_from: str = ""
    # The tunnel's https address. Vonage fetches voice notes from <it>/vonage/media/...
    # Optional: without it voice notes are skipped and text still goes
    bot_public_url: str = ""
    # The store app's cart page, the same STORE_APP_URL the gate uses. On Telegram, an https one
    # also becomes a Mini App button under "Open in store" messages. A link only, never a press
    store_app_url: str = ""

    # claude (default) or gemini. With gemini, LLM_MODEL names the Gemini model and Gemini is
    # called directly: no Claude call, no backup. ANTHROPIC_API_KEY is then not needed
    llm_provider: str = "claude"
    anthropic_api_key: str = ""
    llm_model: str = "claude-opus-5-5"
    # Backup model, used only when the Claude call fails (LLM_PROVIDER=claude). Empty key: no backup
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"
    # Speech: elevenlabs (default) or sarvam. If the chosen one has no key, the other is used.
    stt_provider: str = "elevenlabs"
    tts_provider: str = "elevenlabs"
    elevenlabs_api_key: str = ""
    elevenlabs_voice_en: str = ""  # voice IDs, not secrets
    elevenlabs_voice_kn: str = ""
    stt_api_key: str = ""  # Sarvam
    tts_api_key: str = ""  # Sarvam. Empty: STT_API_KEY is used


def speech_provider(value: str, name: str) -> str:
    """The provider name, lower case. Refuses anything but elevenlabs or sarvam."""
    clean = value.strip().lower()
    if clean not in SPEECH_PROVIDERS:
        raise StartupError(f"{name} must be elevenlabs or sarvam")
    return clean


def llm_provider(settings: BotSettings) -> str:
    """claude or gemini, lower case. Anything else is treated as claude here and refused by
    `check_settings`, so a typo never starts the bot."""
    clean = settings.llm_provider.strip().lower()
    return clean if clean in LLM_PROVIDERS else "claude"


def _digits_only(value: str) -> bool:
    return value.isascii() and value.isdigit() and len(value) <= MAX_NUMBER_DIGITS


def needed_keys(settings: BotSettings) -> dict[str, str]:
    """The keys the bot needs for its CHANNEL, name to value. Shared with `ordr.start`."""
    needed = {"INTERNAL_TOKEN": settings.internal_token, "LLM_MODEL": settings.llm_model}
    if llm_provider(settings) == "gemini":
        needed["GEMINI_API_KEY"] = settings.gemini_api_key
    else:
        needed["ANTHROPIC_API_KEY"] = settings.anthropic_api_key
        if settings.gemini_api_key.strip():
            needed["GEMINI_MODEL"] = settings.gemini_model
    if settings.channel == "meta":
        needed |= {
            "META_TOKEN": settings.meta_token,
            "META_APP_SECRET": settings.meta_app_secret,
            "META_PHONE_ID": settings.meta_phone_id,
            "META_VERIFY_TOKEN": settings.meta_verify_token,
        }
    elif settings.channel == "vonage":
        needed |= {
            "VONAGE_API_KEY": settings.vonage_api_key,
            "VONAGE_API_SECRET": settings.vonage_api_secret,
            "VONAGE_SIGNATURE_SECRET": settings.vonage_signature_secret,
            "VONAGE_FROM": settings.vonage_from,
        }
    elif settings.channel == "telegram":
        needed["TELEGRAM_BOT_TOKEN"] = settings.telegram_bot_token
    return needed


def check_settings(settings: BotSettings) -> None:
    """Refuse to start if a key the chosen channel needs is empty or a setting is unusable."""
    if settings.channel not in CHANNELS:
        raise StartupError("CHANNEL must be meta, vonage, telegram or console")
    if settings.llm_provider.strip().lower() not in LLM_PROVIDERS:
        raise StartupError("LLM_PROVIDER must be claude or gemini")
    for name, value in (
        ("STT_PROVIDER", settings.stt_provider),
        ("TTS_PROVIDER", settings.tts_provider),
    ):
        speech_provider(value, name)
    empty = [name for name, value in needed_keys(settings).items() if not value.strip()]
    if empty:
        raise StartupError(f"these settings are empty: {', '.join(empty)}")
    if settings.channel == "vonage" and not _digits_only(settings.vonage_from.strip()):
        raise StartupError("VONAGE_FROM must be digits only")
    public = settings.bot_public_url.strip()
    if public and not _public_url_ok(public):
        raise StartupError("BOT_PUBLIC_URL must be an https address with no path, e.g. the tunnel")


def _public_url_ok(value: str) -> bool:
    if not value.isascii() or not value.startswith("https://") or len(value) > 200:
        return False
    rest = value[len("https://") :].rstrip("/")
    return bool(rest) and not any(c in rest for c in "/?#@ ")
