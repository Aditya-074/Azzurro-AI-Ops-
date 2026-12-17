"""Configuration loader for the CBIT Hotel Operations Agent."""

from dataclasses import dataclass
import os
from pathlib import Path


def _load_dotenv(env_path: Path) -> None:
    """Load simple KEY=VALUE pairs from a .env file into os.environ if unset."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class Settings:
    api_base: str
    api_key: str
    port: int
    poll_interval_sec: float
    max_rps: float
    gemini_api_key: str
    auto_mode: bool

    @classmethod
    def load(cls) -> "Settings":
        _load_dotenv(Path(__file__).resolve().parent / ".env")
        return cls(
            api_base=os.environ.get(
                "HOTEL_API_BASE", "https://ai-interview.azzurrohotels.com/api/hotel/v1"
            ).rstrip("/"),
            api_key=os.environ.get("HOTEL_API_KEY", "").strip(),
            port=int(os.environ.get("DASHBOARD_PORT", "8000")),
            poll_interval_sec=float(os.environ.get("POLL_INTERVAL_SEC", "1.5")),
            max_rps=float(os.environ.get("MAX_RPS", "4.0")),
            gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
            auto_mode=os.environ.get("AUTO_MODE", "true").lower() in ("1", "true", "yes"),
        )
