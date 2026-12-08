"""
publishers/youtube.py
Faz upload de um Short/vídeo no YouTube via Data API v3 (resumable upload).
Documentação: https://developers.google.com/youtube/v3/docs/videos/insert
"""

import json
import os
import urllib.parse
import urllib.request
import logging

from auth.youtube_auth import credentials_for_upload, YouTubeAuthError

logger = logging.getLogger(__name__)

UPLOAD_URL   = "https://www.googleapis.com/upload/youtube/v3/videos"
VALID_PRIVACIES = {"private", "public"}
MAX_CHUNK    = 256 * 1024 * 1024  # 256 MB


def publish(job: dict) -> dict:
    """
    Faz upload do vídeo do job para o YouTube.
    Retorna {"ok": bool, "url": str, "error": str}
    """
    privacy = job.get("youtube_privacy", "public")
    if not isinstance(privacy, str) or privacy not in VALID_PRIVACIES:
        return {"ok": False, "url": "", "error": "Invalid youtube_privacy"}
    if privacy == "private" and job.get("platforms") != ["youtube"]:
        return {"ok": False, "url": "", "error": "Private uploads require YouTube as the only platform"}

    try:
        token_data = credentials_for_upload(job.get("channel"))
    except YouTubeAuthError as error:
        logger.warning("YouTube bloqueado: %s", error)
        return {"ok": False, "url": "", "error": str(error)}
    access_token  = token_data.get("access_token", "")
    video_path    = job["video_path"]
    title         = job.get("title", os.path.basename(video_path))
    description   = job.get("description", "")
    tags          = job.get("tags", [])

    if not os.path.isfile(video_path):
        return {"ok": False, "url": "", "error": f"Arquivo não encontrado: {video_path}"}

    file_size = os.path.getsize(video_path)

    metadata = json.dumps({
        "snippet": {
            "title":       title[:100],
            "description": description,
            "tags":        tags,
            "categoryId":  "22",  # People & Blogs — comum para Shorts de criadores
        },
        "status": {
            "privacyStatus":           privacy,
            "selfDeclaredMadeForKids": False,
        },
    }).encode()

    try:
        # 1. Iniciar upload resumível
        params = urllib.parse.urlencode({
            "uploadType": "resumable",
            "part":       "snippet,status",
        })
        init_req = urllib.request.Request(
            f"{UPLOAD_URL}?{params}",
            data=metadata,
            method="POST",
        )
        init_req.add_header("Authorization",          f"Bearer {access_token}")
        init_req.add_header("Content-Type",           "application/json; charset=UTF-8")
        init_req.add_header("X-Upload-Content-Type",  "video/mp4")
        init_req.add_header("X-Upload-Content-Length", str(file_size))

        with urllib.request.urlopen(init_req, timeout=30) as r:
            upload_uri = r.getheader("Location")

        if not upload_uri:
            return {"ok": False, "url": "", "error": "YouTube não retornou URI de upload."}

        logger.info("YouTube upload URI obtida.")

        # 2. Enviar o arquivo em um único chunk (para vídeos <= 256 MB)
        with open(video_path, "rb") as f:
            video_bytes = f.read()

        upload_req = urllib.request.Request(upload_uri, data=video_bytes, method="PUT")
        upload_req.add_header("Authorization",  f"Bearer {access_token}")
        upload_req.add_header("Content-Type",   "video/mp4")
        upload_req.add_header("Content-Length", str(file_size))

        with urllib.request.urlopen(upload_req, timeout=300) as r:
            result = json.loads(r.read().decode())

        video_id = result.get("id", "")
        url      = f"https://www.youtube.com/watch?v={video_id}"
        logger.info("YouTube publicado: %s", url)
        return {"ok": True, "url": url, "error": ""}

    except Exception:
        logger.error("Falha no upload YouTube.")
        return {"ok": False, "url": "", "error": "Falha no upload YouTube."}
