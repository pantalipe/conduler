"""Offline-only report/OAuth entrypoint regressions. No queue, browser or platform use."""
import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import config
from auth import analytics_auth as auth
import analytics_auth_cli
import shorts_report as report

CID="UC"+"B"*22
PID="UC"+"P"*22
VID="a"*11


def table(names, values):
    return {"columnHeaders":[{"name":n} for n in names],"rows":values}


def fixture(channel="bitcoinfacil"):
    start="2026-01-07"
    return {"channel":channel,"videos":{VID:{"start":start,"end":"2026-01-13",
        "metadata":{"channelId":CID if channel=="bitcoinfacil" else PID,"publishedAt":"2026-01-07T21:00:00Z","title":"Synthetic"},
        "daily":table(["day","creatorContentType","engagedViews","averageViewPercentage"],
            [[f"2026-01-{i:02}","SHORTS",0 if i==7 else 10,80] for i in range(7,14)]),
        "summary":table(["creatorContentType","engagedViews","averageViewPercentage"],[["SHORTS",60,80]]),
        "traffic":table(["insightTrafficSourceType","creatorContentType","engagedViews","views"],[["YT_SEARCH","SHORTS",0,0],["SHORTS","SHORTS",60,100]]),
        "terms":table(["insightTrafficSourceDetail","creatorContentType","engagedViews","views"],[["real fixture term","SHORTS",2,3]])}}}


class ShortsReportTests(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(config,"ANALYTICS_TOKENS_DIR",str(self.root/"analytics")))
        self.enterContext(patch.object(config,"YOUTUBE_CHANNEL_IDS",{"bitcoinfacil":CID,"pandapoints":PID}))
        self.network=self.enterContext(patch("urllib.request.urlopen",side_effect=AssertionError("Live network forbidden")))
        self.browser=self.enterContext(patch("auth.analytics_auth.webbrowser.open",side_effect=AssertionError("Browser forbidden")))
        self.pilot={"channel":"bitcoinfacil","start_date":"2026-01-05","videos":[{"video_id":VID}]}
        self.now=datetime(2026,2,25,tzinfo=timezone.utc)

    def build(self, data=None, **kwargs):
        return report.build_report("bitcoinfacil",self.pilot,report.FixtureClient("bitcoinfacil",data or fixture()),self.now,**kwargs)

    def test_mature_short_window_metrics_terms_and_proposal_only(self):
        result=self.build()
        video=result["videos"][0]
        self.assertEqual(video["status"],"comparable")
        self.assertEqual(video["start"],"2026-01-07")
        self.assertEqual(video["end"],"2026-01-13")
        self.assertEqual(video["engagedViews"],60)
        self.assertEqual(video["traffic"]["YT_SEARCH"]["views"],0)
        self.assertEqual(video["editorial_suggestions"][0]["term"],"real fixture term")
        self.assertFalse(video["editorial_suggestions"][0]["applied"])
        self.assertIn("Studio",video["stayed_to_watch"])
        self.assertFalse(result["plan"]["active_schedule_changed"])
        self.assertEqual([len(p["slots"]) for p in result["plan"]["phases"]],[9,21])
        self.assertEqual([p["reserve_required"] for p in result["plan"]["phases"]],[6,14])
        self.assertTrue(all("T18:00:00-03:00" in s for p in result["plan"]["phases"] for s in p["slots"]))
        self.network.assert_not_called()

    def test_missing_not_zero_partial_and_unavailable_are_separate(self):
        data=fixture()
        data["videos"][VID]["daily"]["rows"].pop()
        data["videos"][VID]["traffic"]["rows"]=[]
        data["videos"][VID]["terms"]["rows"]=[]
        result=self.build(data)
        self.assertEqual(result["videos"][0]["status"],"incomplete_or_unavailable")
        self.assertIsNone(result["videos"][0]["traffic"]["YT_SEARCH"])
        self.assertIsNone(result["videos"][0]["search_terms"])
        self.assertEqual(result["videos"][0]["editorial_suggestions"],[])
        self.assertEqual(result["phases"][0]["comparable_video_count"],0)
        self.assertIsNone(result["phases"][0]["engagedViews_sum"])

    def test_immature_wrong_channel_nonshorts_and_duplicate_ids(self):
        self.now=datetime(2026,1,13,23,tzinfo=timezone.utc)
        self.assertEqual(self.build()["videos"][0]["status"],"immature")
        self.now=datetime(2026,2,25,tzinfo=timezone.utc)
        data=fixture()
        data["videos"][VID]["metadata"]["channelId"]=PID
        self.assertEqual(self.build(data)["videos"][0]["status"],"metadata_unavailable_or_wrong_channel")
        data=fixture()
        for name in ("daily","summary","traffic","terms"):
            for row in data["videos"][VID][name]["rows"]:
                row[row.index("SHORTS")]="VIDEO_ON_DEMAND"
        self.assertIsNone(self.build(data)["videos"][0]["engagedViews"])
        self.pilot["videos"].append({"video_id":VID})
        with self.assertRaises(ValueError):
            self.build()
        with self.assertRaises(ValueError):
            report.FixtureClient("pandapoints",fixture())

    def test_cli_fixture_live_failure_and_auth_status_never_start_oauth(self):
        pilot=self.root/"pilot.json"
        data=self.root/"fixture.json"
        pilot.write_text(json.dumps(self.pilot))
        data.write_text(json.dumps(fixture()))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code=report.main(["--channel","bitcoinfacil","--pilot",str(pilot),"--fixture",str(data),"--as-of",self.now.isoformat()])
        self.assertEqual(code,0,output.getvalue())
        self.assertTrue(json.loads(output.getvalue())["readonly"])
        with contextlib.redirect_stdout(io.StringIO()), patch.object(auth,"authorize",side_effect=AssertionError("Implicit OAuth forbidden")):
            self.assertEqual(report.main(["--channel","bitcoinfacil","--pilot",str(pilot),"--live"]),1)
            self.assertEqual(analytics_auth_cli.main(["status","bitcoinfacil"]),0)
        self.network.assert_not_called()
        self.browser.assert_not_called()
        for malformed in (None, [], {"review_gate":[]}, {"review_gate":{"schema":1,"baseline":{},"approvals":{"x":None}}}):
            self.assertFalse(report.reserve_readiness(malformed,"bitcoinfacil")["ready"])
        auth.save_token("bitcoinfacil",{"scope":None})
        self.assertFalse(auth.status("bitcoinfacil")["readonly_scopes"])

    def test_live_queries_use_supported_readonly_combinations(self):
        token={"access_token":"fake","scope":" ".join(auth.SCOPES)}
        with patch.object(auth,"credentials",return_value=token), patch.object(auth,"request_json",return_value={"rows":[]}) as query:
            client=report.LiveClient("bitcoinfacil")
            for kind in ("daily","summary","traffic","terms"):
                client.query(VID,"2026-01-07","2026-01-13",kind)
                params=parse_qs(urlparse(query.call_args.args[0]).query)
                self.assertNotIn("creatorContentType==",params["filters"][0])
                self.assertNotIn("averageViewPercentage",params["metrics"][0] if kind in ("traffic","terms") else "")
                if kind=="terms":
                    self.assertEqual(params["sort"],["-views"])
                    self.assertEqual(params["maxResults"],["25"])
                    self.assertIn("insightTrafficSourceType==YT_SEARCH",params["filters"][0])
            query.return_value={"items":[{"id":VID,"snippet":{"channelId":PID}}]}
            with self.assertRaises(ValueError):
                client.metadata(VID)

    def test_separate_auth_read_refresh_identity_and_no_upload_fallback(self):
        token={"access_token":"fake","refresh_token":"refresh","scope":" ".join(auth.SCOPES)}
        auth.save_token("bitcoinfacil",token)
        other=self.root/"analytics"/"pandapoints.json"
        other.write_text('{"sentinel":true}')
        before=other.read_bytes()
        with patch.object(config,"ANALYTICS_CLIENT_ID","analytics-client"), patch.object(config,"ANALYTICS_CLIENT_SECRET","secret"), patch.object(auth,"request_json",side_effect=[{"access_token":"new"},{"items":[{"id":CID}]}]) as query:
            self.assertEqual(auth.credentials("bitcoinfacil")["access_token"],"new")
            self.assertEqual(query.call_args_list[0].kwargs["form"]["client_id"],"analytics-client")
        self.assertEqual(other.read_bytes(),before)
        with patch.object(auth,"request_json",return_value={"items":[{"id":PID}]}):
            with self.assertRaises(ValueError):
                auth.verify("bitcoinfacil",token)
        with self.assertRaises(ValueError):
            auth.verify("bitcoinfacil",{**token,"scope":token["scope"]+" https://www.googleapis.com/auth/youtube.upload"})
        with self.assertRaises(ValueError):
            auth.read_token("../bitcoinfacil")

    def test_auth_explicit_entrypoint_scopes_state_and_failure_no_save(self):
        token={"access_token":"fake","scope":" ".join(auth.SCOPES)}
        with patch.object(config,"ANALYTICS_CLIENT_ID","analytics-client"), patch.object(config,"ANALYTICS_CLIENT_SECRET","secret"), patch.object(auth,"obtain_code",return_value="fake-code") as callback, patch.object(auth,"request_json",side_effect=[token,{"items":[{"id":CID}]}]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(analytics_auth_cli.main(["authorize","bitcoinfacil"]),0)
            params=parse_qs(urlparse(callback.call_args.args[0]).query)
            self.assertEqual(set(params["scope"][0].split()),auth.SCOPES)
            self.assertEqual(params["state"],[callback.call_args.args[1]])
            self.assertEqual(params["include_granted_scopes"],["false"])
        before=auth.token_path("bitcoinfacil").read_bytes()
        with patch.object(config,"ANALYTICS_CLIENT_ID","analytics-client"), patch.object(config,"ANALYTICS_CLIENT_SECRET","secret"), patch.object(auth,"obtain_code",side_effect=ValueError("state mismatch")), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(analytics_auth_cli.main(["authorize","bitcoinfacil"]),1)
        self.assertEqual(auth.token_path("bitcoinfacil").read_bytes(),before)

    def test_reserve_only_unique_unconsumed_final_approved_versions(self):
        from scheduler import Scheduler
        watch=self.root/"watch"
        watch.mkdir()
        queue=self.root/"jobs.json"
        with patch.object(config,"WATCH_FOLDER",str(watch)), patch.object(config,"JOBS_FILE",str(queue)):
            scheduler=Scheduler(lambda _:self.fail("Publication forbidden"))
            scheduler.initialize_intake()
            for i in range(14):
                video=watch/f"bitcoinfacil_{i}.mp4"
                video.write_bytes(f"finished-{i}".encode())
                cid=scheduler.register_candidate(str(video),"bitcoinfacil")
                candidate=next(c for c in scheduler.list_candidates() if c["id"]==cid)
                scheduler.approve_candidate(cid,candidate["fingerprint"],"bitcoinfacil",["youtube"])
            before=queue.read_bytes()
            ledger=json.loads(before)
            ready=report.reserve_readiness(ledger,"bitcoinfacil")
            self.assertTrue(ready["daily"]["ready"])
            self.assertEqual(report.reserve_readiness(ledger,"pandapoints")["eligible_finished_approved_videos"],0)
            (watch/"bitcoinfacil_0.mp4").write_bytes(b"substituted")
            first=next(iter(ledger["review_gate"]["approvals"].values()))
            first["job_id"]="consumed"
            ledger["jobs"].append({"id":"claimed","approval_id":list(ledger["review_gate"]["approvals"])[1],"status":"cancelled"})
            self.assertEqual(report.reserve_readiness(ledger,"bitcoinfacil")["eligible_finished_approved_videos"],12)
            self.assertEqual(queue.read_bytes(),before)
