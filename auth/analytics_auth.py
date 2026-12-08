"""Separate channel-bound READ ONLY Analytics OAuth. No upload-token fallback."""
import json
import os
from pathlib import Path
import secrets
import tempfile
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

import config
from auth.youtube_auth import expected_channel_id, require_channel

SCOPES = {"https://www.googleapis.com/auth/yt-analytics.readonly", "https://www.googleapis.com/auth/youtube.readonly"}
TOKEN_URL = "https://oauth2.googleapis.com/token"


class AnalyticsError(ValueError):
    """Safe message; never expose tokens or HTTP response bodies."""


def token_path(channel):
    require_channel(channel)
    return Path(config.ANALYTICS_TOKENS_DIR) / (channel + ".json")


def read_token(channel):
    try:
        data = json.loads(token_path(channel).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except FileNotFoundError:
        raise AnalyticsError("Separate Analytics authorization missing for this channel") from None
    except (OSError, ValueError):
        raise AnalyticsError("Analytics authorization unreadable") from None


def save_token(channel, token):
    path = token_path(channel)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = None
    try:
        descriptor, name = tempfile.mkstemp(prefix=".analytics-", dir=path.parent)
        if path.exists():
            os.chmod(name, path.stat().st_mode & 0o777)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(token, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def request_json(url, token=None, form=None):
    request = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode() if form else None)
    if token:
        request.add_header("Authorization", "Bearer " + token["access_token"])
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.loads(response.read())
        if not isinstance(data, dict) or "error" in data:
            raise ValueError()
        return data
    except Exception:
        raise AnalyticsError("Read-only YouTube request unavailable; no platform changes made") from None


def verify(channel, token):
    expected = expected_channel_id(channel)
    if not isinstance(token.get("access_token"), str) or not token["access_token"] or not isinstance(token.get("scope"), str) or set(token["scope"].split()) != SCOPES:
        raise AnalyticsError("Analytics requires its own exact read-only scopes; reconnect separately")
    data = request_json("https://youtube.googleapis.com/youtube/v3/channels?part=id&mine=true", token)
    if data.get("nextPageToken") or data.get("items") != [{"id":expected}]:
        # Google may return extra properties in each resource, which are harmless.
        items = data.get("items")
        if data.get("nextPageToken") or not isinstance(items,list) or len(items)!=1 or not isinstance(items[0],dict) or items[0].get("id") != expected:
            raise AnalyticsError("Analytics identity differs from the selected channel")
    return expected


def credentials(channel):
    expected_channel_id(channel)
    token = read_token(channel)
    refreshed = False
    if token.get("refresh_token"):
        if not config.ANALYTICS_CLIENT_ID or not config.ANALYTICS_CLIENT_SECRET:
            raise AnalyticsError("Separate Analytics client credentials required")
        new = request_json(TOKEN_URL, form={"client_id":config.ANALYTICS_CLIENT_ID,
            "client_secret":config.ANALYTICS_CLIENT_SECRET,"refresh_token":token["refresh_token"],"grant_type":"refresh_token"})
        token = {**token, **new}
        refreshed = True
    verify(channel, token)
    if refreshed:
        save_token(channel, token)
    return token


def obtain_code(url, state):
    result = {}
    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if params.get("state", [""])[0] == state:
                result["code"] = params.get("code", [None])[0]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Return to the Analytics authorization CLI.")
    with HTTPServer(("127.0.0.1", config.ANALYTICS_REDIRECT_PORT), Callback) as server:
        server.timeout = 120
        webbrowser.open(url)
        server.handle_request()
    if not result.get("code"):
        raise AnalyticsError("Analytics callback missing or invalid state; nothing saved")
    return result["code"]


def authorize(channel):
    expected_channel_id(channel)
    if not config.ANALYTICS_CLIENT_ID or not config.ANALYTICS_CLIENT_SECRET:
        raise AnalyticsError("Configure the separate Analytics OAuth client first")
    state = secrets.token_urlsafe(32)
    redirect = f"http://localhost:{config.ANALYTICS_REDIRECT_PORT}/callback"
    params = {"client_id":config.ANALYTICS_CLIENT_ID,"redirect_uri":redirect,"response_type":"code",
              "scope":" ".join(sorted(SCOPES)),"state":state,"access_type":"offline","prompt":"consent",
              "include_granted_scopes":"false"}
    code = obtain_code("https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params), state)
    token = request_json(TOKEN_URL, form={"client_id":config.ANALYTICS_CLIENT_ID,"client_secret":config.ANALYTICS_CLIENT_SECRET,
        "redirect_uri":redirect,"code":code,"grant_type":"authorization_code"})
    verify(channel, token)
    save_token(channel, token)


def status(channel):
    expected_channel_id(channel)
    try:
        token = read_token(channel)
        return {"channel":channel,"saved":True,"readonly_scopes":isinstance(token.get("scope"),str) and set(token["scope"].split()) == SCOPES,
                "identity":"checked on every report"}
    except AnalyticsError:
        return {"channel":channel,"saved":False}
