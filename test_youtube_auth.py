"""Offline entrypoint-to-publisher checks. All credentials and queues are synthetic."""

import contextlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, main as run_tests
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import config
from auth import oauth_flow, youtube_auth as auth
from publishers import youtube
from publisher_router import publish_job
from scheduler import Scheduler

# main creates a Scheduler at import time: isolate even that initial load.
with TemporaryDirectory() as import_dir, patch.object(config, "JOBS_FILE", str(Path(import_dir) / "jobs.json")):
    import main


PANDA_ID = "UC" + "P" * 22  # synthetic test identity, never a production default
BITCOIN_ID = "UCL6vWlG0XfQeAoUEznBRbbw"


def response(data=None, location=None):
    mocked = MagicMock()
    mocked.__enter__.return_value.read.return_value = json.dumps(data).encode()
    mocked.__enter__.return_value.getheader.return_value = location
    return mocked


class ChannelAuthorizationTests(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(config, "YOUTUBE_TOKENS_DIR", str(self.directory / "youtube")))
        self.enterContext(patch.object(config, "JOBS_FILE", str(self.directory / "jobs.json")))
        self.enterContext(patch.object(oauth_flow, "TOKENS_FILE", str(self.directory / "legacy.json")))
        self.enterContext(patch.object(config, "YOUTUBE_CHANNEL_IDS", {
            "pandapoints": PANDA_ID, "bitcoinfacil": BITCOIN_ID, "novelasdatoca": config.YOUTUBE_CHANNEL_IDS["novelasdatoca"],
        }))
        self.enterContext(patch.object(config, "YOUTUBE_CLIENT_ID", "fake-client"))
        self.enterContext(patch.object(config, "YOUTUBE_CLIENT_SECRET", "fake-secret"))
        self.network = self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("Unmocked network")))
        self.enterContext(patch.object(config, "WATCH_FOLDER", str(self.directory)))
        self.video = self.directory / "fake.mp4"
        self.scheduler = Scheduler(publish_job)
        self.scheduler.initialize_intake()
        self.video.write_bytes(b"offline-video")
        self.payload = {
            "channel": "pandapoints", "video_path": str(self.video), "platforms": ["youtube"],
            "scheduled_at": "2099-01-01T00:00:00+00:00", "youtube_privacy": "private",
        }
        self.legacy = self.directory / "legacy.json"
        self.legacy.write_text('{"youtube":{"access_token":"legacy-fake"}}')
        self.legacy_bytes = self.legacy.read_bytes()
        auth.set_token("pandapoints", {"access_token": "panda-fake"})
        auth.set_token("bitcoinfacil", {"access_token": "bitcoin-fake"})

    def tearDown(self):
        self.assertEqual(self.legacy.read_bytes(), self.legacy_bytes)

    def request(self, path, method="POST", payload=None):
        handler = SimpleNamespace(path=path, _read_body=lambda: payload or self.payload, _local_mutation=lambda:True)
        with patch.object(main, "scheduler", self.scheduler), patch.object(main, "_json_response") as send:
            getattr(main.Handler, "do_" + method)(handler)
        return send.call_args.args[1:]

    def stored_job(self, channel="pandapoints"):
        video = self.directory / (channel + "_render.mp4")
        if not video.exists():
            video.write_bytes(b"offline-video")
        cid = self.scheduler.register_candidate(str(video), channel)
        candidate = next(c for c in self.scheduler.list_candidates() if c["id"] == cid)
        approval = self.scheduler.approve_candidate(cid, candidate["fingerprint"], channel, ["youtube"], "private")
        status, body = self.request("/api/jobs", payload={**self.payload, "channel": channel, "video_path": str(video), "approval_id":approval})
        self.assertEqual(status, 201, body)
        persisted = Scheduler(publish_job).get_job(body["id"])
        # Router unit checks require the durable dispatch claim; no worker starts.
        self.scheduler._jobs[body["id"]]["status"] = "running"
        self.scheduler._save()
        return {**persisted, "status":"running", "source_video_path":persisted["video_path"]}

    def upload_urls(self):
        return [call.args[0].full_url for call in self.network.call_args_list
                if "upload" in call.args[0].full_url]

    def test_api_persist_router_two_channels_private_and_no_crossover(self):
        for channel, expected, bearer in (
            ("pandapoints", PANDA_ID, "panda-fake"),
            ("bitcoinfacil", BITCOIN_ID, "bitcoin-fake"),
        ):
            with self.subTest(channel=channel):
                self.network.reset_mock()
                self.network.side_effect = [response({"items": [{"id": expected}]}),
                    response(location="https://example.invalid/upload"), response({"id": "fake-video"})]
                result = publish_job(self.stored_job(channel))["youtube"]
                self.assertTrue(result["ok"], result)
                requests = [call.args[0] for call in self.network.call_args_list]
                self.assertEqual(len(requests), 3)
                self.assertEqual(parse_qs(urlparse(requests[0].full_url).query), {"part": ["id"], "mine": ["true"]})
                self.assertEqual(urlparse(requests[0].full_url).path, "/youtube/v3/channels")
                self.assertEqual([request.get_header("Authorization") for request in requests], ["Bearer " + bearer] * 3)
                self.assertEqual(json.loads(requests[1].data)["status"]["privacyStatus"], "private")
                self.assertEqual(requests[2].data, b"offline-video")

    def test_novelas_is_channel_bound_and_requires_explicit_immediate_visibility(self):
        channel = "novelasdatoca"
        self.assertEqual(auth.expected_channel_id(channel), "UChgBMHCmcNKxFUpa5hPI2Hw")
        self.assertIsNone(auth.get_token(channel))
        video = self.directory / "novelasdatoca_episode.mp4"
        video.write_bytes(b"animated-episode")
        self.assertEqual(main._parse_channel(video.name), channel)
        self.assertEqual(self.scheduler.list_jobs(), [])
        cid = self.scheduler.register_candidate(str(video), channel)
        candidate = next(c for c in self.scheduler.list_candidates() if c["id"] == cid)
        for platforms, visibility in ((["youtube"], None), (["tiktok"], "private")):
            with self.assertRaises(ValueError):
                self.scheduler.approve_candidate(cid, candidate["fingerprint"], channel, platforms, visibility)
        approval = self.scheduler.approve_candidate(cid, candidate["fingerprint"], channel, ["youtube"], "private")
        payload = {**self.payload, "channel": channel, "video_path": str(video), "approval_id": approval}
        self.assertEqual(self.request("/api/jobs", payload=payload)[0], 400)
        self.assertEqual(self.request("/api/jobs", payload={**payload, "scheduled_at": None, "youtube_privacy": "public"})[0], 400)
        no_visibility = {k: v for k, v in payload.items() if k != "youtube_privacy"}
        self.assertEqual(self.request("/api/jobs", payload={**no_visibility, "scheduled_at": None})[0], 400)
        with self.assertRaises(ValueError):
            main._requested_visibility({"channel": channel})
        public_approval = self.scheduler.approve_candidate(cid, candidate["fingerprint"], channel, ["youtube"], "public")
        self.assertNotEqual(public_approval, approval)
        with patch.object(main, "next_slot", side_effect=AssertionError("Auto-scheduling forbidden")):
            status, body = self.request("/api/jobs", payload={**payload, "scheduled_at": None,
                "approval_id": public_approval, "youtube_privacy": "public"})
        self.assertEqual(status, 201, body)
        self.assertEqual(self.scheduler.get_job(body["id"])["youtube_privacy"], "public")
        self.assertEqual(auth.get_token("pandapoints")["access_token"], "panda-fake")
        self.assertEqual(auth.get_token("bitcoinfacil")["access_token"], "bitcoin-fake")
        self.network.assert_not_called()

    def test_missing_channel_token_has_no_legacy_or_other_channel_fallback(self):
        auth.clear_token("pandapoints")
        result = publish_job(self.stored_job())["youtube"]
        self.assertFalse(result["ok"])
        self.network.assert_not_called()
        self.assertEqual(auth.get_token("bitcoinfacil")["access_token"], "bitcoin-fake")

    def test_missing_unknown_unconfigured_or_duplicate_id_blocks_before_network(self):
        for channel in (None, "", "unknown", "../bitcoinfacil", ["pandapoints"]):
            self.assertFalse(youtube.publish({**self.payload, "channel": channel})["ok"])
        for value in ("", "PandaPoints", BITCOIN_ID):
            with patch.dict(config.YOUTUBE_CHANNEL_IDS, {"pandapoints": value}):
                self.assertFalse(youtube.publish(self.payload)["ok"])
        self.network.assert_not_called()

    def test_bad_token_formats_and_insufficient_scope_block(self):
        for token in ({}, {"access_token": ""}, {"access_token": 123},
                      {"access_token": "fake", "scope": auth.SCOPES[0]}):
            with self.subTest(token=token):
                auth.set_token("pandapoints", token)
                self.assertFalse(youtube.publish(self.payload)["ok"])
        (self.directory / "youtube" / "pandapoints.json").write_text("not-json")
        self.assertFalse(youtube.publish(self.payload)["ok"])
        self.network.assert_not_called()

    def test_identity_failures_never_start_upload(self):
        bad_responses = [{}, {"items": []}, {"items": [{"id": BITCOIN_ID}]},
            {"items": [{"id": PANDA_ID}, {"id": PANDA_ID}]},
            {"items": [{"id": PANDA_ID}], "nextPageToken": "next"},
            {"items": [{"title": "PandaPoints"}]}, {"items": "bad"},
            {"error": {"code": 403}, "items": [{"id": PANDA_ID}]}, None, []]
        for payload in bad_responses:
            with self.subTest(payload=payload):
                self.network.reset_mock()
                self.network.side_effect = [response(payload)]
                self.assertFalse(youtube.publish(self.stored_job())["ok"])
                self.assertEqual(self.network.call_count, 1)
                self.assertEqual(self.upload_urls(), [])
        self.network.reset_mock()
        self.network.side_effect = RuntimeError("credential-like-error-do-not-log")
        with self.assertLogs("publishers.youtube", level="WARNING") as logs:
            result = youtube.publish(self.payload)
        self.assertFalse(result["ok"])
        self.assertNotIn("credential-like-error", str(logs.output) + str(result))
        self.assertEqual(self.upload_urls(), [])

    def test_refresh_uses_and_saves_only_selected_channel_after_verification(self):
        auth.set_token("pandapoints", {"access_token": "old-fake", "refresh_token": "panda-refresh"})
        bitcoin_before = (self.directory / "youtube" / "bitcoinfacil.json").read_bytes()
        self.network.side_effect = [response({"access_token": "renewed-fake"}),
            response({"items": [{"id": PANDA_ID}]}), response(location="https://example.invalid/upload"), response({"id": "fake"})]
        self.assertTrue(youtube.publish(self.payload)["ok"])
        refresh_request = self.network.call_args_list[0].args[0]
        self.assertEqual(parse_qs(refresh_request.data.decode())["refresh_token"], ["panda-refresh"])
        self.assertEqual(self.network.call_args_list[1].args[0].get_header("Authorization"), "Bearer renewed-fake")
        self.assertEqual(auth.get_token("pandapoints")["access_token"], "renewed-fake")
        self.assertEqual((self.directory / "youtube" / "bitcoinfacil.json").read_bytes(), bitcoin_before)

    def test_refresh_errors_and_post_refresh_wrong_identity_never_upload_or_save(self):
        token = {"access_token": "old-fake", "refresh_token": "panda-refresh"}
        for replies in ([RuntimeError("sensitive-error")], [response({"error": "invalid_grant"})],
                        [response({"access_token": "new-fake"}), response({"items": [{"id": BITCOIN_ID}]})]):
            auth.set_token("pandapoints", token)
            self.network.reset_mock()
            self.network.side_effect = replies
            self.assertFalse(youtube.publish(self.stored_job())["ok"])
            self.assertEqual(self.upload_urls(), [])
            self.assertEqual(auth.get_token("pandapoints"), token)

    def test_status_is_local_and_separate_and_legacy_route_refused(self):
        code, result = self.request("/api/auth/status", "GET")
        self.assertEqual(code, 200)
        self.assertEqual(set(result["youtube"]), {"pandapoints", "bitcoinfacil", "novelasdatoca"})
        self.assertEqual(result["youtube"]["pandapoints"]["state"], "saved_verification_required")
        self.assertNotIn("panda-fake", json.dumps(result))
        with patch("main.threading.Thread") as thread:
            for path in ("/api/auth/youtube", "/api/auth/youtube/wrong"):
                self.assertEqual(self.request(path)[0], 400)
            with patch.dict(config.YOUTUBE_CHANNEL_IDS, {"pandapoints": ""}):
                self.assertEqual(self.request("/api/auth/youtube/pandapoints")[0], 400)
                self.assertFalse(self.request("/api/auth/status", "GET")[1]["youtube"]["pandapoints"]["configured"])
            thread.assert_not_called()
        self.network.assert_not_called()

    def test_ui_auth_endpoint_dispatches_explicit_channel(self):
        def synchronous_thread(*args, **kwargs):
            return SimpleNamespace(start=kwargs["target"])
        with patch("main.threading.Thread", side_effect=synchronous_thread), patch.object(oauth_flow, "authorize_youtube") as authorize:
            for channel in auth.CHANNELS:
                self.assertEqual(self.request("/api/auth/youtube/" + channel)[0], 202)
                authorize.assert_called_with("fake-client", "fake-secret", channel)
        self.network.assert_not_called()

    def test_oauth_requests_minimal_combined_scopes_and_only_saves_verified_slot(self):
        bitcoin_before = (self.directory / "youtube" / "bitcoinfacil.json").read_bytes()
        for correct in (False, True):
            def callback():
                oauth_flow._callback_result["state"] = parse_qs(urlparse(browser.call_args.args[0]).query)["state"][0]
                return "fake-code", None
            with patch.object(oauth_flow.webbrowser, "open") as browser, patch.object(oauth_flow, "_wait_for_callback", side_effect=callback), \
                 patch.object(oauth_flow, "_post_json", return_value={"access_token": "new-connection", "scope": " ".join(auth.SCOPES)}):
                self.network.side_effect = [response({"items": [{"id": PANDA_ID if correct else BITCOIN_ID}]})]
                if correct:
                    oauth_flow.authorize_youtube("fake-client", "fake-secret", "pandapoints")
                else:
                    with self.assertRaises(auth.YouTubeAuthError):
                        oauth_flow.authorize_youtube("fake-client", "fake-secret", "pandapoints")
                    self.assertEqual(auth.get_token("pandapoints")["access_token"], "panda-fake")
                query = parse_qs(urlparse(browser.call_args.args[0]).query)
                self.assertEqual(set(query["scope"][0].split()), set(auth.SCOPES))
        self.assertEqual(auth.get_token("pandapoints")["access_token"], "new-connection")
        self.assertEqual((self.directory / "youtube" / "bitcoinfacil.json").read_bytes(), bitcoin_before)

    def test_oauth_invalid_state_or_pending_configuration_never_exchanges_or_saves(self):
        with patch.object(oauth_flow.webbrowser, "open") as browser, \
             patch.object(oauth_flow, "_wait_for_callback", return_value=("code", None)), \
             patch.object(oauth_flow, "_post_json") as exchange:
            oauth_flow._callback_result["state"] = "wrong"
            with self.assertRaises(auth.YouTubeAuthError):
                oauth_flow.authorize_youtube("fake", "secret", "pandapoints")
            exchange.assert_not_called()
            with patch.dict(config.YOUTUBE_CHANNEL_IDS, {"pandapoints": ""}):
                browser.reset_mock()
                with self.assertRaises(auth.YouTubeAuthError):
                    oauth_flow.authorize_youtube("fake", "secret", "pandapoints")
                browser.assert_not_called()
        self.assertEqual(auth.get_token("pandapoints")["access_token"], "panda-fake")
        self.network.assert_not_called()

    def test_existing_file_mode_is_preserved_and_clear_is_scoped(self):
        path = self.directory / "youtube" / "pandapoints.json"
        before = path.stat().st_mode
        auth.set_token("pandapoints", {"access_token": "replacement-fake"})
        self.assertEqual(path.stat().st_mode, before)
        auth.clear_token("pandapoints")
        self.assertIsNone(auth.get_token("pandapoints"))
        self.assertIsNotNone(auth.get_token("bitcoinfacil"))

    def test_cli_requires_explicit_channel_and_never_prints_credentials(self):
        # Do not read the operator's .env while importing this CLI module.
        with patch("os.path.exists", return_value=False):
            import auth_cli
        with patch.object(auth_cli, "YOUTUBE_CLIENT_ID", "client"), \
             patch.object(auth_cli, "YOUTUBE_CLIENT_SECRET", "secret"), \
             patch.object(auth_cli, "authorize_youtube", return_value={"access_token": "do-not-print", "refresh_token": "hidden"}) as authorize, \
             contextlib.redirect_stdout(io.StringIO()) as stdout:
            for channel in auth.CHANNELS:
                with patch("sys.argv", ["auth_cli.py", "youtube", channel]):
                    auth_cli.main()
                authorize.assert_called_with("client", "secret", channel)
            with patch("sys.argv", ["auth_cli.py", "youtube"]), self.assertRaises(SystemExit):
                auth_cli.main()
            with patch("sys.argv", ["auth_cli.py", "clear", "youtube"]), self.assertRaises(SystemExit):
                auth_cli.main()
            with patch("sys.argv", ["auth_cli.py", "clear", "youtube/pandapoints"]), self.assertRaises(SystemExit):
                auth_cli.main()
        self.assertNotIn("do-not-print", stdout.getvalue())
        self.assertNotIn("hidden", stdout.getvalue())
        self.assertIsNotNone(auth.get_token("pandapoints"))
        self.network.assert_not_called()


if __name__ == "__main__":
    run_tests(verbosity=2)
