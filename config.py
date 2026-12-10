import os
from pathlib import Path


def _load_dotenv(path=None):
    """Load this project's local settings, preserving explicit OS overrides."""
    source = Path(path) if path is not None else Path(__file__).with_name(".env")
    if not source.is_file():
        return
    with source.open(encoding="utf-8-sig") as stream:
        for line in stream:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = (item.strip() for item in line.split("=", 1))
            if not key or not key.isascii() or not key.isidentifier():
                continue
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            os.environ.setdefault(key, value)


_load_dotenv()

# --- Servidor ---
HOST = "127.0.0.1"
PORT = 7071

# --- Pasta monitorada (saída do Rotman) ---
WATCH_FOLDER = os.environ.get(
    "WATCH_FOLDER",
    os.path.join(os.path.dirname(__file__), "watch_input")
)
POLL_INTERVAL = 10  # segundos entre cada varredura

# No automatic file moves: watched videos remain available for individual review.

# --- Extensões de vídeo aceitas ---
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv"}

# --- Persistência ---
BASE_DIR = os.path.dirname(__file__)
JOBS_FILE   = os.path.join(BASE_DIR, "jobs.json")
TOKENS_FILE = os.path.join(BASE_DIR, "auth", "tokens.json")
# Separate from the legacy platform store; no automatic token migration.
YOUTUBE_TOKENS_DIR = os.path.join(BASE_DIR, "auth", "youtube")

# --- OAuth redirect (usado no fluxo de autorização local) ---
OAUTH_REDIRECT_PORT = 7072
OAUTH_REDIRECT_URI  = f"http://localhost:{OAUTH_REDIRECT_PORT}/callback"

# --- Plataformas disponíveis ---
PLATFORMS = ["instagram", "youtube", "tiktok"]

# --- Link da dapp usado nas descrições publicadas (com UTM, ver utm.py) ---
DAPP_BASE_URL = os.environ.get("DAPP_BASE_URL", "https://pandapointscoin.com")

# --- Telegram community groups ---
# Public groups linked from the "join_community" CTA (see cta.py) via the
# /hub page on the dapp — hub.tsx picks between them by the `from=` channel
# forwarded in the URL. Also registered in gitmanager/global_config.json
# (`panda config sync`) as the shared source of truth across repos.
TELEGRAM_COMMUNITY_URL_PT = os.environ.get(
    "TELEGRAM_COMMUNITY_URL_PT", "https://t.me/+ZS3guglqYLJiOGEx"
)
TELEGRAM_COMMUNITY_URL_EN = os.environ.get(
    "TELEGRAM_COMMUNITY_URL_EN", "https://t.me/+deIOtxE00LdhNWZh"
)

# --- Credenciais OAuth (preencher após criar apps nas plataformas) ---
# Instagram / Facebook
INSTAGRAM_APP_ID     = os.environ.get("INSTAGRAM_APP_ID", "")
INSTAGRAM_APP_SECRET = os.environ.get("INSTAGRAM_APP_SECRET", "")

# YouTube / Google
YOUTUBE_CLIENT_ID     = os.environ.get("YOUTUBE_CLIENT_ID", "")
YOUTUBE_CLIENT_SECRET = os.environ.get("YOUTUBE_CLIENT_SECRET", "")
NOVELAS_CHANNEL = "novelasdatoca"

YOUTUBE_CHANNEL_IDS = {
    NOVELAS_CHANNEL: "UChgBMHCmcNKxFUpa5hPI2Hw",
    "pandapoints": os.environ.get("YOUTUBE_PANDAPOINTS_CHANNEL_ID", ""),
    # Stable ID supplied by the operator after the Bitcoin Facil pilot.
    "bitcoinfacil": os.environ.get("YOUTUBE_BITCOINFACIL_CHANNEL_ID", "UCL6vWlG0XfQeAoUEznBRbbw"),
}

# TikTok
TIKTOK_CLIENT_KEY    = os.environ.get("TIKTOK_CLIENT_KEY", "")
TIKTOK_CLIENT_SECRET = os.environ.get("TIKTOK_CLIENT_SECRET", "")

# Local secret known to Felipe; approvals are disabled when unset. Never expose via HTTP.
APPROVAL_KEY = os.environ.get("CONDULER_APPROVAL_KEY", "")

# Separate readonly Analytics identity, never reused by upload.
ANALYTICS_TOKENS_DIR = os.path.join(BASE_DIR, "auth", "analytics")
ANALYTICS_CLIENT_ID = os.environ.get("YOUTUBE_ANALYTICS_CLIENT_ID", "")
ANALYTICS_CLIENT_SECRET = os.environ.get("YOUTUBE_ANALYTICS_CLIENT_SECRET", "")
ANALYTICS_REDIRECT_PORT = 7073
