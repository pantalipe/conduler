"""Channel-bound YouTube credentials. Never read the legacy platform token."""

import json
import os
import re
import threading
import urllib.parse
import urllib.request

import config

CHANNELS = ("pandapoints", "bitcoinfacil")
SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
)
CHANNELS_URL = "https://youtube.googleapis.com/youtube/v3/channels"
TOKEN_URL = "https://oauth2.googleapis.com/token"
_store_lock = threading.RLock()


class YouTubeAuthError(ValueError):
    """Safe operator-facing error; never include response bodies or tokens."""


def require_channel(channel):
    if not isinstance(channel, str) or channel not in CHANNELS:
        raise YouTubeAuthError("Canal YouTube ausente ou desconhecido; selecione pandapoints ou bitcoinfacil.")
    return channel


def expected_channel_id(channel):
    require_channel(channel)
    value = config.YOUTUBE_CHANNEL_IDS.get(channel, "")
    if not isinstance(value, str) or not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", value):
        raise YouTubeAuthError(f"ID estável do canal YouTube {channel} não configurado ou inválido.")
    if any(config.YOUTUBE_CHANNEL_IDS.get(other) == value for other in CHANNELS if other != channel):
        raise YouTubeAuthError("Os canais YouTube devem ter IDs estáveis distintos; corrija a configuração.")
    return value


def _token_path(channel):
    require_channel(channel)
    return os.path.join(config.YOUTUBE_TOKENS_DIR, channel + ".json")


def get_token(channel):
    with _store_lock:
        try:
            with open(_token_path(channel), encoding="utf-8") as stream:
                token = json.load(stream)
            if not isinstance(token, dict):
                raise ValueError()
            return token
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise YouTubeAuthError("Autorização YouTube ilegível; reconecte este canal.") from None


def set_token(channel, token):
    """Write only this channel; existing file permissions remain in place."""
    with _store_lock:
        path = _token_path(channel)
        os.makedirs(config.YOUTUBE_TOKENS_DIR, mode=0o700, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(token, stream, indent=2, ensure_ascii=False)


def clear_token(channel):
    with _store_lock:
        try:
            os.remove(_token_path(channel))
        except FileNotFoundError:
            pass


def verify_identity(channel, token):
    """Require a single exact stable ID from channels.list(mine=true)."""
    expected = expected_channel_id(channel)
    if not isinstance(token, dict) or not isinstance(token.get("access_token"), str) or not token["access_token"]:
        raise YouTubeAuthError("Access token YouTube ausente; reconecte este canal.")
    if "scope" in token:
        granted = token["scope"]
        if not isinstance(granted, str) or not set(SCOPES).issubset(granted.split()):
            raise YouTubeAuthError("Escopos YouTube insuficientes; reconecte este canal com upload e leitura.")
    params = urllib.parse.urlencode({"part": "id", "mine": "true"})
    request = urllib.request.Request(f"{CHANNELS_URL}?{params}")
    request.add_header("Authorization", f"Bearer {token['access_token']}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode())
        if not isinstance(result, dict) or "error" in result:
            raise YouTubeAuthError("Resposta de identidade YouTube inválida; upload bloqueado.")
        items = result.get("items")
        if (not isinstance(items, list) or len(items) != 1
                or not isinstance(items[0], dict) or result.get("nextPageToken")
                or items[0].get("id") != expected):
            raise YouTubeAuthError("Identidade YouTube diferente do canal esperado ou não verificável; upload bloqueado.")
    except YouTubeAuthError:
        raise
    except Exception:
        raise YouTubeAuthError("Não foi possível verificar a identidade YouTube; upload bloqueado. Reconecte este canal.") from None
    return expected


def credentials_for_upload(channel):
    expected_channel_id(channel)
    token = get_token(channel)
    if not token:
        raise YouTubeAuthError(f"Autorização YouTube de {channel} ausente; conecte este canal.")
    refreshed = False
    if token.get("refresh_token"):
        body = urllib.parse.urlencode({
            "client_id": config.YOUTUBE_CLIENT_ID,
            "client_secret": config.YOUTUBE_CLIENT_SECRET,
            "refresh_token": token["refresh_token"],
            "grant_type": "refresh_token",
        }).encode()
        request = urllib.request.Request(TOKEN_URL, data=body, method="POST",
                                         headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                new_data = json.loads(response.read().decode())
            if not isinstance(new_data, dict) or not new_data.get("access_token") or "error" in new_data:
                raise ValueError()
            token = {**token, **new_data}
            refreshed = True
        except Exception:
            raise YouTubeAuthError("Renovação YouTube falhou; reconecte este canal. Upload bloqueado.") from None
    verify_identity(channel, token)
    if refreshed:
        try:
            set_token(channel, token)
        except OSError:
            raise YouTubeAuthError("Não foi possível salvar a autorização YouTube; upload bloqueado.") from None
    return token


def status():
    """Local saved state only; a fresh identity check is mandatory per upload."""
    result = {}
    for channel in CHANNELS:
        entry = {"configured": False, "authorized": False, "expected_channel_id": "", "state": "configuration_pending"}
        try:
            entry["expected_channel_id"] = expected_channel_id(channel)
            entry["configured"] = True
            token = get_token(channel)
            entry["authorized"] = bool(token and token.get("access_token"))
            entry["state"] = "saved_verification_required" if entry["authorized"] else "not_connected"
        except YouTubeAuthError:
            if entry["configured"]:
                entry["state"] = "invalid_authorization"
        result[channel] = entry
    return result
