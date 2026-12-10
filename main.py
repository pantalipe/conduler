"""
main.py
Ponto de entrada do conduler.
- Sobe o servidor HTTP na porta 7071
- Inicia o FolderWatcher em thread separada
- Inicia o Scheduler em thread separada
"""

import json
import logging
import os
import hmac
import socket
import threading
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import config
from watcher import FolderWatcher
from scheduler import Scheduler, _fingerprint
from publisher_router import publish_job
from schedule_resolver import next_slot, load_schedules

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("main")

scheduler = Scheduler(publisher_fn=publish_job)


# ---------------------------------------------------------------------------
# Helpers de intake/revisão
# ---------------------------------------------------------------------------

def _parse_channel(filename: str) -> str | None:
    """
    Extrai o canal do nome do arquivo.
    Convenção: {channel}_{qualquer_coisa}.ext
    Ex: bitcoinfacil_20260525_hook.mp4  →  "bitcoinfacil"
        pandapoints_defi-intro.mp4      →  "pandapoints"
    Retorna None se o prefixo não bater com nenhum canal conhecido.
    """
    try:
        schedules   = load_schedules()
        known       = set(schedules["channels"].keys())
        stem        = os.path.splitext(filename)[0]           # remove extensão
        prefix      = stem.split("_")[0].lower()              # primeiro segmento
        return prefix if prefix in known else None
    except Exception:
        return None


def _read_sidecar(video_path: str) -> dict:
    """
    Lê metadados opcionais de um sidecar JSON com mesmo stem do vídeo.
    Ex: bitcoinfacil_hook.mp4  →  bitcoinfacil_hook.json
    Campos suportados: title, description, tags (lista de strings), cta
    (um dos ids de cta.VALID_CTAS, declarado pelo Rotman na criação do
    vídeo — ver conduler_bridge.schedule_video no lado do rotman).
    """
    stem     = os.path.splitext(video_path)[0]
    sidecar  = stem + ".json"
    if not os.path.exists(sidecar):
        return {}
    try:
        with open(sidecar, "r", encoding="utf-8") as f:
            data = json.load(f)
        logger.info("Sidecar lido: %s", sidecar)
        return data
    except Exception as e:
        logger.warning("Erro ao ler sidecar %s: %s", sidecar, e)
        return {}


# ------------------------------------------------------------------
# Callback do Watcher: novo vídeo detectado
# ------------------------------------------------------------------

def on_new_video(filepath: str):
    """Intake only: no move, approval, slot selection or publication."""
    channel = _parse_channel(os.path.basename(filepath))
    if not channel:
        logger.warning("Unknown video channel: %s", os.path.basename(filepath))
        return
    meta = _read_sidecar(filepath)
    scheduler.register_candidate(filepath, channel, title=meta.get("title", ""),
                                 description=meta.get("description", ""),
                                 tags=meta.get("tags", []), cta=meta.get("cta", ""))


# ------------------------------------------------------------------
# Rotas HTTP
# ------------------------------------------------------------------

def _json_response(handler, status, data):
    body = json.dumps(data, ensure_ascii=False).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _candidate_for_client(candidate):
    fingerprint = candidate["fingerprint"]
    # JavaScript Numbers cannot represent filesystem timestamps/IDs exactly.
    return {**candidate, "fingerprint": {**fingerprint,
            "identity": [str(value) for value in fingerprint["identity"]]}}


def _fingerprint_from_client(fingerprint):
    if not isinstance(fingerprint, dict) or set(fingerprint) != {"sha256", "identity"}:
        raise ValueError("Invalid reviewed file fingerprint")
    values = fingerprint["identity"]
    if not isinstance(values, list) or len(values) != 5:
        raise ValueError("Invalid reviewed file identity")
    identity = []
    for value in values:
        if type(value) is int:  # Legacy non-browser clients may send exact integers.
            identity.append(value)
        elif isinstance(value, str) and len(value) <= 32 and value == str(int(value)):
            identity.append(int(value))
        else:
            raise ValueError("Invalid reviewed file identity")
    return {**fingerprint, "identity": identity}


def _requested_visibility(data):
    if data["channel"] == config.NOVELAS_CHANNEL and "youtube_privacy" not in data:
        raise ValueError("Choose YouTube visibility explicitly for Novelas da Toca")
    return data.get("youtube_privacy", "public")


def _html_response(handler, html: str):
    body = html.encode()
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class CondulerHTTPServer(ThreadingHTTPServer):
    """Serve a browser's parallel requests without waiting for idle preconnects."""
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            # Windows SO_REUSEADDR can let two local processes claim one port.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, fmt, *args):
        logger.debug(fmt, *args)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(length)) if length else {}

    # --- OPTIONS (CORS preflight) ---
    def do_OPTIONS(self):
        _json_response(self, 403, {"error": "Cross-origin requests disabled"})

    def _local_mutation(self):
        # Reject DNS rebinding, browser cross-origin posts and remote callers.
        host = self.headers.get("Host", "")
        allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        origin = self.headers.get("Origin")
        if self.client_address[0] not in ("127.0.0.1", "::1") or host not in allowed or (origin and origin not in {"http://" + h for h in allowed}):
            _json_response(self, 403, {"error": "Use the local Conduler UI"})
            return False
        return True

    # --- GET ---
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path   = parsed.path.rstrip("/")
        params = urllib.parse.parse_qs(parsed.query)

        if path in ("", "/"):
            ui_path = os.path.join(os.path.dirname(__file__), "ui", "index.html")
            with open(ui_path, "r", encoding="utf-8") as f:
                _html_response(self, f.read())
            return

        if path.startswith("/api/candidates/") and path.endswith("/video"):
            candidate = next((c for c in scheduler.list_candidates() if c["id"] == path.split("/")[3]), None)
            try:
                if not candidate or _fingerprint(candidate["video_path"]) != candidate["fingerprint"]:
                    raise ValueError("Review version replaced or missing")
                # Snapshot the exact reviewed bytes before serving them.
                import tempfile
                import shutil
                with tempfile.TemporaryFile() as snapshot:
                    with open(candidate["video_path"], "rb") as source:
                        shutil.copyfileobj(source, snapshot)
                    if _fingerprint(candidate["video_path"]) != candidate["fingerprint"]:
                        raise ValueError("Review version changed")
                    size = snapshot.tell()
                    snapshot.seek(0)
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(size))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    shutil.copyfileobj(snapshot, self.wfile)
            except (ValueError, OSError) as error:
                _json_response(self, 409, {"error": str(error)})
            return

        if path == "/api/candidates":
            _json_response(self, 200, {"candidates": [_candidate_for_client(c) for c in scheduler.list_candidates()]})
            return

        if path == "/api/jobs":
            status = params.get("status", [None])[0]
            _json_response(self, 200, {"jobs": scheduler.list_jobs(status=status)})
            return

        if path.startswith("/api/jobs/"):
            job_id = path.split("/api/jobs/")[1]
            job    = scheduler.get_job(job_id)
            if job:
                _json_response(self, 200, job)
            else:
                _json_response(self, 404, {"error": "Job não encontrado."})
            return

        if path == "/api/watch_folder":
            files = []
            try:
                for name in os.listdir(config.WATCH_FOLDER):
                    ext = os.path.splitext(name)[1].lower()
                    if ext in config.VIDEO_EXTENSIONS:
                        files.append(name)
            except OSError:
                pass
            _json_response(self, 200, {"folder": config.WATCH_FOLDER, "files": files})
            return

        if path == "/api/auth/status":
            from auth.oauth_flow import load_tokens
            from auth.youtube_auth import status as youtube_status
            tokens = load_tokens()
            status = {p: bool(tokens.get(p)) for p in config.PLATFORMS if p != "youtube"}
            status["youtube"] = youtube_status()
            _json_response(self, 200, status)
            return

        _json_response(self, 404, {"error": "Rota não encontrada."})

    # --- POST ---
    def do_POST(self):
        path = self.path.rstrip("/")
        if not self._local_mutation():
            return

        if path == "/api/candidates":
            try:
                data = self._read_body()
                candidate_id = scheduler.register_candidate(
                    data["video_path"], data["channel"], title=data.get("title", ""),
                    description=data.get("description", ""), tags=data.get("tags", []), cta=data.get("cta", ""))
                _json_response(self, 201, {"id": candidate_id})
            except (KeyError, ValueError, TypeError, OSError) as error:
                _json_response(self, 400, {"error": str(error)})
            return

        if path.startswith("/api/candidates/") and path.endswith("/approve"):
            key = self.headers.get("X-Approval-Key", "")
            if not config.APPROVAL_KEY or not hmac.compare_digest(key, config.APPROVAL_KEY):
                _json_response(self, 403, {"error": "Felipe's local approval key required"})
                return
            try:
                data = self._read_body()
                if data.get("confirmation") != "Felipe approves this version and destination":
                    raise ValueError("Explicit Felipe confirmation required")
                approval_id = scheduler.approve_candidate(path.split("/")[3], _fingerprint_from_client(data["fingerprint"]),
                    data["channel"], data["platforms"], _requested_visibility(data))
                _json_response(self, 201, {"approval_id": approval_id})
            except (KeyError, ValueError, TypeError, OSError) as error:
                _json_response(self, 400, {"error": str(error)})
            return

        # Criar job
        if path == "/api/jobs":
            try:
                data = self._read_body()
                if not isinstance(data, dict):
                    raise ValueError("Expected JSON object")
                channel = data.get("channel", "")
                if not channel:
                    raise ValueError("Campo 'channel' é obrigatório — sem ele o job cai em utm_campaign=unknown.")
                known_channels = set(load_schedules()["channels"].keys())
                if channel not in known_channels:
                    raise ValueError(f"Canal desconhecido: '{channel}'. Deve ser um de: {sorted(known_channels)}")

                platforms = data["platforms"]
                if not isinstance(platforms, list) or len(platforms) != 1:
                    raise ValueError("Select exactly one destination platform")
                # Reject missing approval BEFORE consulting/consuming any slot.
                if not data.get("approval_id"):
                    raise ValueError("Explicit Felipe approval required")
                visibility = _requested_visibility(data)
                scheduled_at = data.get("scheduled_at")
                if channel == config.NOVELAS_CHANNEL:
                    if scheduled_at:
                        raise ValueError("Novelas da Toca uses immediate uploads only")
                    scheduled_at = datetime.now(timezone.utc).isoformat()
                job_id = scheduler.add_job(
                    video_path   = data["video_path"],
                    platforms    = data["platforms"],
                    scheduled_at = scheduled_at or next_slot(channel, data["platforms"][0]),
                    title        = data.get("title", ""),
                    description  = data.get("description", ""),
                    tags         = data.get("tags", []),
                    channel      = channel,
                    cta          = data.get("cta", ""),
                    youtube_privacy = visibility,
                    approval_id = data.get("approval_id"),
                )
                _json_response(self, 201, {"id": job_id})
            except (KeyError, ValueError, TypeError, OSError) as e:
                _json_response(self, 400, {"error": str(e)})
            return

        # Iniciar OAuth
        if path.startswith("/api/auth/"):
            platform = path.split("/api/auth/")[1]
            channel = None
            if platform == "youtube" or platform.startswith("youtube/"):
                from auth.youtube_auth import expected_channel_id, YouTubeAuthError
                channel = platform.partition("/")[2]
                try:
                    expected_channel_id(channel)
                    if not config.YOUTUBE_CLIENT_ID or not config.YOUTUBE_CLIENT_SECRET:
                        raise YouTubeAuthError("Credenciais OAuth YouTube não configuradas.")
                except YouTubeAuthError as error:
                    _json_response(self, 400, {"error": str(error)})
                    return
                platform = "youtube"
            elif platform not in ("instagram", "tiktok"):
                _json_response(self, 404, {"error": "Plataforma desconhecida."})
                return
            _json_response(self, 202, {"message": f"Iniciando OAuth para {platform}. Verifique o browser."})

            def _run_oauth():
                from auth import oauth_flow
                from config import (
                    INSTAGRAM_APP_ID, INSTAGRAM_APP_SECRET,
                    YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET,
                    TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET,
                )
                try:
                    if platform == "instagram":
                        oauth_flow.authorize_instagram(INSTAGRAM_APP_ID, INSTAGRAM_APP_SECRET)
                    elif platform == "youtube":
                        oauth_flow.authorize_youtube(YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, channel)
                    elif platform == "tiktok":
                        oauth_flow.authorize_tiktok(TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET)
                    else:
                        logger.warning("Plataforma desconhecida: %s", platform)
                except Exception as e:
                    if platform == "youtube":
                        # OAuth/HTTP errors may contain credentials in their text.
                        logger.error("Falha OAuth YouTube para %s; verifique configuração e reconecte o canal.", channel)
                    else:
                        logger.error("Erro OAuth %s: %s", platform, e)

            threading.Thread(target=_run_oauth, daemon=True).start()
            return

        _json_response(self, 404, {"error": "Rota não encontrada."})

    # --- DELETE ---
    def do_DELETE(self):
        if not self._local_mutation():
            return
        path = self.path.rstrip("/")
        if path.startswith("/api/jobs/"):
            job_id = path.split("/api/jobs/")[1]
            ok = scheduler.cancel_job(job_id)
            if ok:
                _json_response(self, 200, {"cancelled": job_id})
            else:
                _json_response(self, 400, {"error": "Job não pode ser cancelado (não existe ou não está pending)."})
            return
        _json_response(self, 404, {"error": "Rota não encontrada."})


# ------------------------------------------------------------------
# Entrypoint
# ------------------------------------------------------------------

def main():
    server = CondulerHTTPServer((config.HOST, config.PORT), Handler)
    scheduler.initialize_intake()
    watcher = FolderWatcher(on_new_video=on_new_video)

    t_watcher   = threading.Thread(target=watcher.run_forever,   daemon=True, name="watcher")
    t_scheduler = threading.Thread(target=scheduler.run_forever, daemon=True, name="scheduler")
    t_watcher.start()
    t_scheduler.start()

    logger.info("conduler rodando em http://%s:%d", config.HOST, config.PORT)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Encerrando...")
        watcher.stop()
        scheduler.stop()
        server.server_close()


if __name__ == "__main__":
    main()
