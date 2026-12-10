"""Offline safety regression: only temporary files, fake publisher and loopback HTTP."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import threading
import urllib.error
import urllib.request
from http.server import HTTPServer

import config
import main
from scheduler import Scheduler
from watcher import FolderWatcher


class ApprovalGateTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.watch = self.root / "watch"
        self.watch.mkdir()
        self.jobs = self.root / "jobs.json"
        self.enterContext(patch.object(config, "JOBS_FILE", str(self.jobs)))
        self.enterContext(patch.object(config, "WATCH_FOLDER", str(self.watch)))
        self.enterContext(patch.object(config, "APPROVAL_KEY", "offline-felipe-key"))
        self.published = []
        self.scheduler = Scheduler(self.publish)
        self.legacy = self.watch / "bitcoinfacil_old.mp4"
        self.legacy.write_bytes(b"legacy-video")
        self.scheduler.initialize_intake()
        self.enterContext(patch.object(main, "scheduler", self.scheduler))

    def publish(self, job):
        self.published.append({**job, "bytes": Path(job["video_path"]).read_bytes()})
        return {p: {"ok": True, "url": "fake", "error": ""} for p in job["platforms"]}

    def candidate(self, name="bitcoinfacil_new.mp4", content=b"new-video"):
        video = self.watch / name
        video.write_bytes(content)
        identifier = self.scheduler.register_candidate(str(video), name.split("_")[0])
        return next(c for c in self.scheduler.list_candidates() if c["id"] == identifier)

    def approval(self, candidate, channel=None, platforms=None, privacy="public"):
        return self.scheduler.approve_candidate(candidate["id"], candidate["fingerprint"],
            channel or candidate["channel"], platforms or ["youtube"], privacy)

    def schedule(self, candidate, approval=None, **overrides):
        return self.scheduler.add_job(**{**{key:candidate[key] for key in ("video_path", "channel", "title", "description", "tags", "cta")},
            "platforms":["youtube"], "scheduled_at":"2000-01-01T00:00:00+00:00", "approval_id":approval, **overrides})

    def request(self, method, path, body=None, headers=None):
        if not hasattr(self, "server"):
            self.server = HTTPServer(("127.0.0.1", 0), main.Handler)
            threading.Thread(target=self.server.serve_forever, daemon=True).start()
            self.addCleanup(self.server.server_close)
            self.addCleanup(self.server.shutdown)
        request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}" + path,
            data=json.dumps(body).encode() if body is not None else None, method=method,
            headers={"Content-Type":"application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_new_and_baseline_legacy_cannot_schedule_without_approval(self):
        candidate = self.candidate()
        with self.assertRaises(ValueError):
            self.schedule(candidate)
        legacy_id = self.scheduler.register_candidate(str(self.legacy), "bitcoinfacil")
        legacy = next(c for c in self.scheduler.list_candidates() if c["id"] == legacy_id)
        self.assertEqual(legacy["status"], "legacy_blocked")
        with self.assertRaises(ValueError):
            self.approval(legacy)
        copy = self.candidate("bitcoinfacil_old-copy.mp4", b"legacy-video")
        self.assertEqual(copy["status"], "legacy_blocked")
        self.assertEqual(self.scheduler.list_jobs(), [])
        self.assertEqual(self.legacy.read_bytes(), b"legacy-video")

    def test_valid_version_exact_channel_persists_and_publishes_once(self):
        candidate = self.candidate()
        approval = self.approval(candidate)
        job_id = self.schedule(candidate, approval)
        self.assertEqual(self.schedule(candidate, approval), job_id)
        self.scheduler = Scheduler(self.publish)
        self.scheduler.initialize_intake()
        self.assertEqual(self.schedule(candidate, approval), job_id)
        job = self.scheduler.get_job(job_id)
        self.scheduler._process(job)
        self.scheduler._process(job)
        self.assertEqual(len(self.published), 1)
        self.assertEqual(self.published[0]["bytes"], b"new-video")
        self.assertNotEqual(self.published[0]["video_path"], candidate["video_path"])
        self.assertFalse(Path(self.published[0]["video_path"]).exists())
        self.assertEqual(Path(candidate["video_path"]).read_bytes(), b"new-video")
        self.assertEqual(self.scheduler.get_job(job_id)["status"], "done")

    def test_destination_visibility_metadata_and_approval_cannot_be_reused(self):
        candidate = self.candidate()
        approval = self.approval(candidate)
        for overrides in ({"channel":"pandapoints"}, {"platforms":["tiktok"]},
                          {"youtube_privacy":"private"}, {"title":"unreviewed"},
                          {"platforms":["youtube","tiktok"]}, {"approval_id":"forged"}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.schedule(candidate, approval, **overrides)
        other = self.candidate("pandapoints_new.mp4", b"separate-channel")
        with self.assertRaises(ValueError):
            self.schedule(other, approval)
        with self.assertRaises(ValueError):
            self.approval(candidate, channel="pandapoints")
        self.assertEqual(self.published, [])

    def test_replacement_before_schedule_and_before_dispatch_blocks(self):
        candidate = self.candidate()
        approval = self.approval(candidate)
        Path(candidate["video_path"]).write_bytes(b"replacement")
        with self.assertRaises(ValueError):
            self.schedule(candidate, approval)
        replacement = self.candidate(content=b"third-version")
        new_approval = self.approval(replacement)
        job_id = self.schedule(replacement, new_approval)
        Path(replacement["video_path"]).write_bytes(b"fourth-version")
        self.scheduler = Scheduler(self.publish)
        self.scheduler._process(self.scheduler.get_job(job_id))
        self.assertEqual(self.scheduler.get_job(job_id)["status"], "review_required")
        self.assertEqual(self.published, [])

    def test_replacement_during_publisher_reads_verified_snapshot(self):
        candidate = self.candidate()
        approval = self.approval(candidate)
        job_id = self.schedule(candidate, approval)
        def replace_then_publish(job):
            Path(candidate["video_path"]).write_bytes(b"late-replacement")
            return self.publish(job)
        self.scheduler.publisher_fn = replace_then_publish
        self.scheduler._process(self.scheduler.get_job(job_id))
        self.assertEqual(self.published[0]["bytes"], b"new-video")

    def test_duplicate_content_different_path_and_failed_job_never_auto_retry(self):
        first = self.candidate()
        first_id = self.schedule(first, self.approval(first))
        second = self.candidate("bitcoinfacil_copy.mp4")
        with self.assertRaises(ValueError):
            self.schedule(second, self.approval(second))
        self.scheduler.publisher_fn = lambda job: {}
        self.scheduler._process(self.scheduler.get_job(first_id))
        self.assertEqual(self.scheduler.get_job(first_id)["status"], "failed")
        self.scheduler._process(self.scheduler.get_job(first_id))
        self.assertEqual(self.published, [])

    def test_legacy_queue_and_interrupted_jobs_do_not_resume(self):
        data = {"jobs":[{"id":"legacy", "video_path":str(self.legacy), "platforms":["youtube"],
                        "channel":"bitcoinfacil", "scheduled_at":"2000-01-01T00:00:00+00:00", "status":"pending"}]}
        self.jobs.write_text(json.dumps(data), encoding="utf-8")
        restored = Scheduler(self.publish)
        self.assertEqual(restored.get_job("legacy")["status"], "review_required")
        restored._process({"id":"legacy"})
        self.assertEqual(restored._due_jobs(), [])
        self.assertEqual(self.published, [])

    def test_corrupt_queue_does_not_reset_baseline(self):
        self.jobs.write_text("broken", encoding="utf-8")
        restored = Scheduler(self.publish)
        with self.assertRaises(ValueError):
            restored.initialize_intake()
        self.assertEqual(self.jobs.read_text(), "broken")

    def test_http_creation_and_forged_approval_flags_cannot_bypass(self):
        candidate = self.candidate()
        payload = {**candidate, "platforms":["youtube"], "scheduled_at":"2000-01-01T00:00:00+00:00",
                   "approved":True, "approved_by":"Felipe"}
        self.assertEqual(self.request("POST", "/api/jobs", payload)[0], 400)
        data = {"fingerprint":candidate["fingerprint"], "channel":"bitcoinfacil", "platforms":["youtube"],
                "confirmation":"Felipe approves this version and destination"}
        route = "/api/candidates/" + candidate["id"] + "/approve"
        self.assertEqual(self.request("POST", route, data)[0], 403)
        self.assertEqual(self.request("POST", route, data, {"X-Approval-Key":"wrong"})[0], 403)
        self.assertEqual(self.request("POST", route, {**data,"confirmation":""}, {"X-Approval-Key":"offline-felipe-key"})[0], 400)
        self.assertEqual(self.request("POST", route, data, {"X-Approval-Key":"offline-felipe-key", "Origin":"https://evil.invalid"})[0], 403)
        self.assertEqual(self.request("POST", route, data, {"X-Approval-Key":"offline-felipe-key", "Host":"evil.invalid"})[0], 403)
        status, result = self.request("POST", route, data, {"X-Approval-Key":"offline-felipe-key"})
        self.assertEqual(status, 201, result)
        self.assertEqual(self.request("POST", "/api/jobs", {**payload,"approval_id":result["approval_id"]})[0], 201)
        self.assertEqual(self.request("POST", "/api/jobs/legacy/retry", payload)[0], 404)
        self.assertEqual(self.published, [])

    def test_http_fingerprint_survives_browser_and_still_rejects_tampering(self):
        video = self.watch / "bitcoinfacil_browser.mp4"
        video.write_bytes(b"browser review")
        cid = self.scheduler.register_candidate(str(video), "bitcoinfacil")
        code, body = self.request("GET", "/api/candidates")
        self.assertEqual(code, 200)
        candidate = next(c for c in body["candidates"] if c["id"] == cid)
        fp = candidate["fingerprint"]
        self.assertTrue(all(type(value) is str for value in fp["identity"]))
        self.assertTrue(any(int(value) > 2**53 for value in fp["identity"]))
        route = "/api/candidates/" + cid + "/approve"
        data = {"fingerprint": fp, "channel": "bitcoinfacil", "platforms": ["youtube"],
                "youtube_privacy": "private", "confirmation": "Felipe approves this version and destination"}
        altered = {**fp, "identity": [*fp["identity"][:-1], str(int(fp["identity"][-1]) + 1)]}
        self.assertEqual(self.request("POST", route, {**data, "fingerprint": altered},
                                      {"X-Approval-Key": config.APPROVAL_KEY})[0], 400)
        self.assertEqual(self.request("POST", route, data, {"X-Approval-Key": config.APPROVAL_KEY})[0], 201)
        self.assertEqual(self.scheduler.list_jobs(), [])

    def test_http_intake_and_watcher_sidecar_do_not_approve_move_or_schedule(self):
        video = self.watch / "pandapoints_render.mp4"
        video.write_bytes(b"rendered")
        video.with_suffix(".json").write_text(json.dumps({"approved":True,"approved_by":"Felipe","title":"Rendered"}))
        main.on_new_video(str(video))
        main.on_new_video(str(video))
        self.assertEqual(len(self.scheduler.list_candidates()), 1)
        self.assertEqual(self.scheduler.list_jobs(), [])
        self.assertTrue(video.exists())
        self.assertTrue(video.with_suffix(".json").exists())
        payload = {"video_path":str(video), "channel":"pandapoints", "approved":True}
        self.assertEqual(self.request("POST", "/api/candidates", payload)[0], 201)
        self.assertEqual(self.scheduler.list_jobs(), [])
        outside = self.root / "bitcoinfacil_outside.mp4"
        outside.write_bytes(b"outside")
        self.assertEqual(self.request("POST", "/api/candidates", {"video_path":str(outside),"channel":"bitcoinfacil"})[0], 400)
        self.assertEqual(self.request("POST", "/api/candidates", {"video_path":str(video),"channel":"bitcoinfacil"})[0], 400)

    def test_watcher_replacement_and_restart_keep_candidates_deduplicated(self):
        with patch("watcher.WATCH_FOLDER", str(self.watch)), patch.object(FolderWatcher,"_is_stable",return_value=True):
            watcher = FolderWatcher(main.on_new_video)
            watcher._scan()
            video = self.watch / "bitcoinfacil_watch.mp4"
            video.write_bytes(b"watch-first")
            watcher._scan()
            count = len(self.scheduler.list_candidates())
            watcher._scan()
            FolderWatcher(main.on_new_video)._scan()
            self.assertEqual(len(self.scheduler.list_candidates()), count)
            video.write_bytes(b"watch-second")
            watcher._scan()
            self.assertEqual(len(self.scheduler.list_candidates()), count + 1)
            self.assertEqual(self.scheduler.list_jobs(), [])

    def test_public_dispatch_ignores_forged_job_fields_and_concurrent_calls(self):
        candidate = self.candidate()
        job_id = self.schedule(candidate, self.approval(candidate))
        forged = {**self.scheduler.get_job(job_id), "channel":"pandapoints", "video_path":"ignored"}
        threads = [threading.Thread(target=self.scheduler._process,args=(forged,)) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(self.published), 1)
        self.assertEqual(self.published[0]["channel"], "bitcoinfacil")

    def test_router_rejects_unapproved_unclaimed_wrong_channel_and_changed_snapshot(self):
        from publisher_router import publish_job
        from unittest.mock import Mock
        candidate = self.candidate()
        payload = {**candidate, "platforms":["youtube"], "youtube_privacy":"public"}
        publisher = Mock(return_value={"ok":True})
        with patch.dict("publisher_router._PUBLISHERS", {"youtube":publisher}):
            self.assertFalse(publish_job(payload)["youtube"]["ok"])
            job_id = self.schedule(candidate, self.approval(candidate))
            job = self.scheduler.get_job(job_id)
            self.assertFalse(publish_job({**job,"source_video_path":job["video_path"]})["youtube"]["ok"])
            self.scheduler._jobs[job_id]["status"] = "running"
            self.scheduler._save()
            job = {**job,"source_video_path":job["video_path"]}
            self.assertFalse(publish_job({**job,"channel":"pandapoints"})["youtube"]["ok"])
            Path(job["video_path"]).write_bytes(b"changed")
            self.assertFalse(publish_job(job)["youtube"]["ok"])
            publisher.assert_not_called()

    def test_interrupted_approved_upload_does_not_retry_after_restart(self):
        candidate = self.candidate()
        job_id = self.schedule(candidate, self.approval(candidate))
        self.scheduler._jobs[job_id]["status"] = "running"
        self.scheduler._save()
        restored = Scheduler(self.publish)
        self.assertEqual(restored.get_job(job_id)["status"], "review_required")
        restored._process({"id":job_id})
        self.assertEqual(self.published, [])

    def test_missing_approval_key_and_corrupt_shapes_fail_closed(self):
        candidate = self.candidate()
        route = "/api/candidates/" + candidate["id"] + "/approve"
        with patch.object(config,"APPROVAL_KEY", ""):
            self.assertEqual(self.request("POST", route, {}, {"X-Approval-Key":"offline-felipe-key"})[0], 403)
        for malformed in ({"schema":1,"baseline":None}, {"schema":99}, ["bad"]):
            with self.subTest(malformed=malformed):
                self.jobs.write_text(json.dumps({"jobs":[],"review_gate":malformed}))
                restored = Scheduler(self.publish)
                with self.assertRaises(ValueError):
                    restored.initialize_intake()
        self.assertEqual(self.published, [])

    def test_schedule_default_uses_unchanged_slot_policy_only_after_approval(self):
        candidate = self.candidate()
        payload = {**candidate,"platforms":["youtube"], "youtube_privacy":"public"}
        with patch("main.next_slot",return_value="2099-04-05T12:00:00+00:00") as slot:
            self.assertEqual(self.request("POST","/api/jobs",payload)[0],400)
            slot.assert_not_called()
            approval = self.approval(candidate)
            status, body = self.request("POST","/api/jobs",{**payload,"approval_id":approval})
            self.assertEqual(status,201,body)
            slot.assert_called_once_with("bitcoinfacil","youtube")
            self.assertEqual(self.scheduler.get_job(body["id"])["scheduled_at"],"2099-04-05T12:00:00+00:00")

    def test_persistence_failure_prevents_any_dispatch(self):
        candidate = self.candidate()
        job_id = self.schedule(candidate, self.approval(candidate))
        with patch("scheduler.os.replace", side_effect=OSError("offline disk failure")):
            with self.assertRaises(OSError):
                self.scheduler._process({"id":job_id})
        self.assertEqual(self.published, [])
        with self.assertRaises(ValueError):
            self.approval(candidate)
