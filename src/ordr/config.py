"""Settings from .env and limits from policy.json."""

from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def https_origin(url: str) -> str:
    """ "https://host[:port]" of an https link with no spaces, else "". The payment page lives at
    <origin>/pay/<paasId> on the store app (PRD v1.5 s. 9B), so it needs STORE_APP_URL's origin."""
    url = url.strip()
    if not url.lower().startswith("https://") or any(c.isspace() for c in url):
        return ""
    parts = urlsplit(url)
    if not parts.hostname or parts.username or parts.password:
        return ""
    return f"https://{parts.netloc}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    server_key: str = ""
    internal_token: str = ""
    db_path: Path = Path("ordr.db")
    policy_path: Path = Path("policy.json")
    store_mcp_url: str = "http://127.0.0.1:8001/mcp"
    # The store's web app (PRD v1.5 section 9). Port 0 turns it off.
    # Only this port may be tunnelled, never 8001 or 8002.
    store_app_name: str = "Demo Mart"
    store_app_port: int = 8004
    # Demo store delivery stages (PRD v1.5 s. 9C): seconds per stage, PLACED to DELIVERED.
    delivery_stage_seconds: float = Field(default=20.0, gt=0)
    # People, numbers and languages are not here: they are members, made by `python -m ordr.setup`.
    safe_phrase: str = ""  # one approver per household for now, so one phrase
    # The demo store app's cart page, for "Open in store" (N8). Empty: no Open in store button.
    store_app_url: str = ""
    # Payment page (PRD v1.5 s. 9B): Razorpay test keys for the demo store. Both empty: a
    # simulated UPI page. Only rzp_test_ keys start. The secret is never printed.
    razorpay_key_id: str = ""
    razorpay_key_secret: SecretStr = SecretStr("")
    # Phase 2 public agent endpoint (PRD v1.5 s. 11). Always bound to 127.0.0.1; tunnel this
    # port, never 8002. 0 turns it off. AGENT_PUBLIC_URL is its address as an agent reaches it
    # (the tunnel, ending in /mcp), shown with a new key. Empty: the key message says to ask.
    agent_port: int = 8005
    agent_public_url: str = ""
    # Ordr's web pages (PRD v1.5 s. 9A). Neither is a channel: every press stays in the chat.
    # Home page: explains Ordr and links into the chat. Bound to 127.0.0.1; this port may be
    # tunnelled. Judge screen: read-only demo view, 127.0.0.1 only, never tunnelled.
    home_port: int = 8008
    judge_port: int = 8007
    # Observability (python -m ordr.web.metrics). Each process records its requests in this
    # file; empty turns recording off. The dashboard is read-only and bound to 127.0.0.1.
    metrics_db_path: str = "metrics.db"
    metrics_port: int = 8009
    # The chat link for the home page and its QR code: https://t.me/... or https://wa.me/...
    # Empty: no link and no QR code.
    bot_link: str = ""
    channel: str = "meta"
    webhook_secret: str = ""
    llm_api_key: str = ""
    stt_api_key: str = ""
    tts_api_key: str = ""


class Policy(BaseModel):
    """Unknown or missing keys fail loudly. A typo must not remove a limit."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    auto_approve: bool
    per_order_cap_paise: int = Field(gt=0)
    monthly_cap_paise: int = Field(gt=0)
    surge_ceiling_paise: int = Field(ge=0)
    duplicate_window_minutes: int = Field(ge=0)
    mandate_ttl_minutes: int = Field(gt=0)
    search_result_ttl_minutes: int = Field(gt=0)
    backup_approver_after_minutes: int | None
    # One reminder to the approver if they have not acted on the card (PRD v1.5 s. 8).
    approver_reminder_minutes: int = Field(gt=0)
    allowed_payment: list[str]
    # "Did everything arrive?" goes to the asker this long after the store says DELIVERED
    # (PRD v1.5 s. 9D). 10 in policy.json; shorter for a demo. 0 asks at the next sweep.
    arrival_check_minutes: int = Field(default=10, ge=0)
    # Opt-in Emergency Cash on Delivery when all approvers time out. 0 = disabled (default).
    emergency_cod_cap_paise: int = Field(default=0, ge=0)
    emergency_cod_after_minutes: int = Field(default=15, ge=1)
    emergency_cod_daily_limit: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def _reminder_before_expiry(self) -> "Policy":
        """A reminder at or after the expiry would never be sent: refuse it at start."""
        if self.approver_reminder_minutes >= self.mandate_ttl_minutes:
            raise ValueError("approver_reminder_minutes must be less than mandate_ttl_minutes")
        return self


def load_policy(path: Path = Path("policy.json")) -> Policy:
    return Policy.model_validate_json(path.read_text(encoding="utf-8"))
