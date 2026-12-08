"""Demand-only Shorts report. No scheduler import, publication, OAuth or metadata writes."""
import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
import math
from statistics import median
import urllib.parse
from zoneinfo import ZoneInfo

from auth import analytics_auth as auth

PACIFIC = ZoneInfo("America/Los_Angeles")
BRT = ZoneInfo("America/Sao_Paulo")
WINDOW = "first_7_pacific_calendar_dates_including_publication_date"
SOURCES = ["https://developers.google.com/youtube/analytics/channel_reports",
           "https://developers.google.com/youtube/analytics/metrics",
           "https://developers.google.com/youtube/analytics/dimensions"]


def pilot_plan(start_date, channel):
    auth.require_channel(channel)
    start = date.fromisoformat(start_date)
    phases = []
    for offset, name, weekdays in ((0,"three_per_week",[2,4,6]), (21,"daily",list(range(7)))):
        begin = start + timedelta(days=offset)
        slots = [datetime.combine(begin+timedelta(days=i), datetime.min.time(), BRT).replace(hour=18).isoformat()
                 for i in range(21) if (begin+timedelta(days=i)).weekday() in weekdays]
        phases.append({"phase":name,"start":str(begin),"end":str(begin+timedelta(days=20)),"proposal_only":True,
                       "timezone":"America/Sao_Paulo","slots":slots,"reserve_required":6 if offset==0 else 14})
    return {"channel":channel,"active_schedule_changed":False,"phases":phases}


def reserve_readiness(ledger, channel):
    """Count unique unconsumed YouTube approvals whose exact finished files still exist."""
    from scheduler import Scheduler
    # Inspection bypasses Scheduler construction: it must not load/reset/save real state.
    gate = ledger.get("review_gate", {}) if isinstance(ledger,dict) else None
    if not isinstance(gate, dict) or gate.get("schema") != 1 or not isinstance(gate.get("baseline"),dict) or not isinstance(gate.get("approvals"),dict) or any(not isinstance(a,dict) for a in gate["approvals"].values()) or not isinstance(ledger.get("jobs",[]),list) or any(not isinstance(j,dict) or "id" not in j for j in ledger.get("jobs",[])):
        return {"ready":False,"instruction":"Invalid/missing review ledger; do not start pilot."}
    eligible = set()
    jobs = {j["id"]:j for j in ledger.get("jobs", [])}
    checker = object.__new__(Scheduler)
    checker._baseline = gate.get("baseline")
    checker._approvals = gate.get("approvals", {})
    checker._storage_error = False
    for approval in checker._approvals.values():
        if approval.get("channel") != channel or approval.get("platforms") != ["youtube"] or approval.get("youtube_privacy") != "public":
            continue
        # A scheduled/claimed/cancelled/done/failed reservation is already consumed.
        if approval.get("job_id") or any(j.get("approval_id") == approval.get("id") for j in jobs.values()):
            continue
        try:
            checker._validate_approval({**approval,"approval_id":approval["id"]})
            eligible.add(approval["fingerprint"]["sha256"])
        except (KeyError, ValueError, TypeError, AttributeError, OSError):
            continue
    return {"eligible_finished_approved_videos":len(eligible),
            "three_per_week":{"required":6,"ready":len(eligible)>=6},
            "daily":{"required":14,"ready":len(eligible)>=14},
            "instruction":"Do not start a phase unless its two-week approved reserve is ready. This report does not enable dispatch."}


class LiveClient:
    def __init__(self, channel):
        self.channel = channel
        self.token = auth.credentials(channel)
        self.channel_id = auth.expected_channel_id(channel)

    def metadata(self, video_id):
        data = auth.request_json("https://youtube.googleapis.com/youtube/v3/videos?" + urllib.parse.urlencode({"part":"snippet","id":video_id}), self.token)
        items = data.get("items", [])
        if len(items)!=1 or items[0].get("id")!=video_id or items[0].get("snippet",{}).get("channelId") != self.channel_id:
            raise ValueError("Video does not belong to the selected channel")
        return items[0]["snippet"]

    def query(self, video_id, start, end, kind):
        metrics = "engagedViews,averageViewPercentage" if kind in ("daily","summary") else "engagedViews,views"
        dimensions = {"daily":"day,creatorContentType", "summary":"creatorContentType",
                      "traffic":"insightTrafficSourceType,creatorContentType", "terms":"insightTrafficSourceDetail,creatorContentType"}[kind]
        params = {"ids":"channel==MINE","startDate":start,"endDate":end,"filters":"video=="+video_id,
                  "metrics":metrics,"dimensions":dimensions}
        if kind == "terms":
            params.update(filters=params["filters"]+";insightTrafficSourceType==YT_SEARCH",sort="-views",maxResults=25)
        return auth.request_json("https://youtubeanalytics.googleapis.com/v2/reports?" + urllib.parse.urlencode(params), self.token)


class FixtureClient:
    def __init__(self, channel, data):
        if data["channel"] != channel:
            raise ValueError("Fixture channel mismatch")
        self.data = data
    def metadata(self, video_id):
        return self.data["videos"][video_id]["metadata"]
    def query(self, video_id, start, end, kind):
        item = self.data["videos"][video_id]
        # A fixture carries its date window, preventing accidental reuse at a different age.
        if item["start"] != start or item["end"] != end:
            raise ValueError("Fixture window mismatch")
        return item[kind]


def rows(response):
    headers = [h["name"] for h in response.get("columnHeaders", [])]
    values = response.get("rows", [])
    if not isinstance(values,list) or any(len(row)!=len(headers) for row in values):
        raise ValueError("Malformed Analytics table")
    return [dict(zip(headers,row)) for row in values]


def number(value):
    if isinstance(value, bool) or not isinstance(value,(float,int)) or not math.isfinite(value) or value < 0:
        return None
    return value


def build_report(channel, pilot, client, now=None, ledger=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("Report time needs a timezone")
    plan = pilot_plan(pilot["start_date"], channel)
    if pilot["channel"] != channel:
        raise ValueError("Pilot manifest belongs to another channel")
    videos=[]
    seen=set()
    for entry in pilot.get("videos", []):
        video_id=entry["video_id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}",video_id) or video_id in seen:
            raise ValueError("Invalid or duplicate video ID")
        seen.add(video_id)
        item={"video_id":video_id,"window":WINDOW,"engagedViews":None,"averageViewPercentage":None,
              "traffic":None,"search_terms":None,"editorial_suggestions":[],"stayed_to_watch":"Unavailable here; verify YouTube Studio. No proxy is calculated."}
        try:
            metadata=client.metadata(video_id)
            if metadata["channelId"] != auth.expected_channel_id(channel):
                raise ValueError("Cross-channel video rejected")
            published=datetime.fromisoformat(metadata["publishedAt"].replace("Z","+00:00"))
            if published.tzinfo is None:
                raise ValueError("Publication timezone missing")
            local_day=published.astimezone(BRT).date()
            phase=next((p["phase"] for p in plan["phases"] if date.fromisoformat(p["start"])<=local_day<=date.fromisoformat(p["end"])),"outside_pilot")
            start=published.astimezone(PACIFIC).date()
            end=start+timedelta(days=6)
            expected_phase=next((p for p in plan["phases"] if p["phase"]==phase),None)
            local_minute=published.astimezone(BRT).replace(second=0,microsecond=0).isoformat()
            item["matches_proposed_slot"] = bool(expected_phase and local_minute in expected_phase["slots"])
            item.update(phase=phase,published_at=published.isoformat(),start=str(start),end=str(end),title=metadata.get("title",""))
            if now.astimezone(PACIFIC).date() <= end:
                item["status"]="immature"
                videos.append(item)
                continue
            tables={}
            errors=[]
            for kind in ("daily","summary","traffic","terms"):
                try:
                    tables[kind]=[row for row in rows(client.query(video_id,str(start),str(end),kind)) if row.get("creatorContentType")=="SHORTS"]
                except (ValueError,KeyError,TypeError,OSError):
                    tables[kind]=[]
                    errors.append(kind+" unavailable")
            dates={r.get("day") for r in tables["daily"] if number(r.get("engagedViews")) is not None and number(r.get("averageViewPercentage")) is not None}
            expected_dates={str(start+timedelta(days=i)) for i in range(7)}
            complete=dates==expected_dates
            item.update(status="comparable" if complete and len(tables["summary"])==1 else "incomplete_or_unavailable",
                        daily_dates=sorted(dates),warnings=errors)
            if tables["summary"]:
                item["engagedViews"]=number(tables["summary"][0].get("engagedViews"))
                item["averageViewPercentage"]=number(tables["summary"][0].get("averageViewPercentage"))
                if item["engagedViews"] is None or item["averageViewPercentage"] is None:
                    item["status"]="incomplete_or_unavailable"
            if item["status"] == "comparable" and not item["matches_proposed_slot"]:
                item["status"] = "complete_off_plan"
            # Missing source rows remain unknown, never synthesized as zero.
            item["traffic"]={source:next(({"engagedViews":number(r.get("engagedViews")),"views":number(r.get("views"))} for r in tables["traffic"] if r.get("insightTrafficSourceType")==source),None) for source in ("YT_SEARCH","SHORTS")}
            item["search_terms"]=[{"term":r["insightTrafficSourceDetail"],"views":number(r.get("views")),"engagedViews":number(r.get("engagedViews"))} for r in tables["terms"] if isinstance(r.get("insightTrafficSourceDetail"),str)] or None
            item["editorial_suggestions"]=[{"suggestion":"Review a future topic answering this actual search term", "term":term["term"],"requires_human_review":True,"applied":False} for term in item["search_terms"] or []]
        except (KeyError,ValueError,TypeError,AttributeError,OSError):
            item["status"]="metadata_unavailable_or_wrong_channel"
        videos.append(item)
    phases=[]
    for phase in plan["phases"]:
        group=[v for v in videos if v.get("phase")==phase["phase"]]
        comparable=[v for v in group if v["status"]=="comparable"]
        traffic_group=[v for v in comparable if v["traffic"] and all(v["traffic"].get(s) and v["traffic"][s]["engagedViews"] is not None and v["traffic"][s]["views"] is not None for s in ("YT_SEARCH","SHORTS"))]
        traffic={s:{metric:sum(v["traffic"][s][metric] for v in traffic_group) if traffic_group else None for metric in ("views","engagedViews")} for s in ("YT_SEARCH","SHORTS")}
        phases.append({"phase":phase["phase"],"traffic_complete_video_count":len(traffic_group),"traffic":traffic,"comparable_video_count":len(comparable),
            "separate_incomplete_video_ids":[v["video_id"] for v in group if v not in comparable],
            "engagedViews_sum":sum(v["engagedViews"] for v in comparable) if comparable else None,
            "engagedViews_median_per_video":median(v["engagedViews"] for v in comparable) if comparable else None,
            "averageViewPercentage_median_per_video":median(v["averageViewPercentage"] for v in comparable) if comparable else None,
            "note":"Same seven-date windows only; medians are per-video, not pooled retention or a causal cadence comparison."})
    return {"channel":channel,"generated_at":now.isoformat(),"readonly":True,"sources":SOURCES,"plan":plan,
            "window_note":"Seven Pacific API calendar dates, not exact 168 hours or Brasilia calendar days. Missing daily rows may be suppressed/late and stay incomplete, never zero.",
            "reserve":reserve_readiness(ledger,channel) if ledger is not None else {"ready":False,"instruction":"Reserve ledger not inspected; do not start pilot."},
            "videos":videos,"phases":phases}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel",required=True,choices=("bitcoinfacil","pandapoints"))
    parser.add_argument("--pilot",required=True)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture")
    source.add_argument("--live",action="store_true")
    parser.add_argument("--reserve-ledger")
    parser.add_argument("--as-of",help="Fixture-only ISO time, for repeatable offline reports")
    args=parser.parse_args(argv)
    try:
        if args.live and args.as_of:
            raise ValueError("Historical as-of is fixture-only")
        pilot=json.loads(Path(args.pilot).read_text(encoding="utf-8"))
        if pilot.get("channel") != args.channel:
            raise ValueError("Pilot channel mismatch")
        client=FixtureClient(args.channel,json.loads(Path(args.fixture).read_text(encoding="utf-8"))) if args.fixture else LiveClient(args.channel)
        ledger=json.loads(Path(args.reserve_ledger).read_text(encoding="utf-8")) if args.reserve_ledger else None
        report=build_report(args.channel,pilot,client,datetime.fromisoformat(args.as_of) if args.as_of else None,ledger)
        print(json.dumps(report,ensure_ascii=False,indent=2))
        return 0
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        print(json.dumps({"error":"Report unavailable; verify channel, readonly authorization and input schema. No platform changes made."}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
