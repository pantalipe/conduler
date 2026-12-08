import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, main as run_tests
from unittest.mock import MagicMock, patch
from tempfile import TemporaryDirectory

import config
from publishers import youtube
from publisher_router import publish_job
from scheduler import Scheduler
import main


class YouTubePrivacyTests(TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.video = Path(temp) / "pandapoints_sample.mp4"
        self.enterContext(patch.object(config, "JOBS_FILE", str(Path(temp) / "jobs.json")))
        self.enterContext(patch.object(config, "WATCH_FOLDER", temp))
        self.scheduler = Scheduler(publish_job)
        self.scheduler.initialize_intake()
        self.video.write_bytes(b"fake-video")
        cid = self.scheduler.register_candidate(str(self.video), "pandapoints", title="Offline pilot")
        self.candidate = self.scheduler.list_candidates()[0]
        self.payload = {
            "video_path": str(self.video),
            "platforms": ["youtube"],
            "scheduled_at": "2099-01-01T00:00:00+00:00",
            "title": "Offline pilot",
            "channel": "pandapoints",
        }
        self.enterContext(patch.object(youtube, "credentials_for_upload", return_value={"access_token": "fake"}))
        self.network = self.enterContext(patch.object(youtube.urllib.request, "urlopen"))

    def create(self, **overrides):
        payload = {**self.payload, **overrides}
        try:
            payload["approval_id"] = self.scheduler.approve_candidate(self.candidate["id"], self.candidate["fingerprint"],
                payload["channel"], payload["platforms"], payload.get("youtube_privacy", "public"))
        except ValueError:
            pass
        handler = SimpleNamespace(path="/api/jobs", _read_body=lambda: payload, _local_mutation=lambda:True)
        with patch.object(main, "scheduler", self.scheduler), patch.object(main, "_json_response") as respond:
            main.Handler.do_POST(handler)
        _, status, body = respond.call_args.args
        return status, body

    def simulate_upload(self, job, expected_privacy):
        init, finish = MagicMock(), MagicMock()
        init.__enter__.return_value.getheader.return_value = "https://example.invalid/upload"
        finish.__enter__.return_value.read.return_value = b'{"id":"offline-test"}'
        self.network.side_effect = [init, finish]
        self.scheduler._jobs[job["id"]]["status"] = "running"
        self.scheduler._save()
        result = publish_job({**job, "source_video_path":job["video_path"]})
        self.assertTrue(result["youtube"]["ok"], result)
        self.assertEqual(self.network.call_count, 2)
        request = self.network.call_args_list[0].args[0]
        self.assertEqual(json.loads(request.data)["status"]["privacyStatus"], expected_privacy)
        self.assertEqual(self.network.call_args_list[1].args[0].data, b"fake-video")

    def test_private_from_api_through_persistence_to_mock_upload(self):
        status, body = self.create(youtube_privacy="private")
        self.assertEqual(status, 201, body)
        self.assertEqual(self.create(youtube_privacy="private"), (201, body))
        job = Scheduler(publish_job).get_job(body["id"])
        self.assertEqual(job["youtube_privacy"], "private")
        self.simulate_upload(job, "private")

    def test_legacy_job_without_approval_blocked(self):
        self.assertFalse(publish_job(self.payload)["youtube"]["ok"])
        self.network.assert_not_called()

    def test_api_omission_still_public(self):
        status, body = self.create()
        self.assertEqual(status, 201)
        self.assertEqual(self.scheduler.get_job(body["id"])["youtube_privacy"], "public")

    def test_private_cannot_reuse_public_job(self):
        self.assertEqual(self.create()[0], 201)
        self.assertEqual(self.create(youtube_privacy="private")[0], 400)
        self.assertEqual(len(self.scheduler.list_jobs()), 1)
        self.network.assert_not_called()

    def test_private_conflict_with_existing_cross_platform_job(self):
        self.assertEqual(self.create(platforms=["youtube", "tiktok"])[0], 400)
        self.assertEqual(self.create(youtube_privacy="private")[0], 201)
        self.assertEqual(len(self.scheduler.list_jobs()), 1)
        self.network.assert_not_called()

    def test_reject_invalid_values_and_crossposting_without_upload(self):
        for value in (None, [], {}, "hidden", ""):
            with self.subTest(value=value):
                self.assertEqual(self.create(youtube_privacy=value)[0], 400)
        platforms = ["youtube", "tiktok"]
        self.assertEqual(self.create(youtube_privacy="private", platforms=platforms)[0], 400)
        with patch.dict("publisher_router._PUBLISHERS", {"tiktok": MagicMock()}) as publishers:
            result = publish_job({**self.payload, "youtube_privacy": "private", "platforms": platforms})
            self.assertFalse(result["youtube"]["ok"])
            self.assertFalse(result["tiktok"]["ok"])
            publishers["tiktok"].assert_not_called()
        self.assertEqual(self.scheduler.list_jobs(), [])
        self.network.assert_not_called()


if __name__ == "__main__":
    run_tests(verbosity=2)
