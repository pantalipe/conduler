"""Persistent, fail-closed review and publication queue.

Only intake versions observed after the baseline may be explicitly approved.
The approval binds exact bytes, file identity, metadata and one destination.
"""
import copy
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone

import config
from cta import VALID_CTAS
from publishers.youtube import VALID_PRIVACIES
from schedule_resolver import load_schedules

logger = logging.getLogger(__name__)
STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUS_REVIEW = "review_required"


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _fingerprint(path):
    """Hash stable bytes and identity; replacement/touch invalidates approval."""
    before = os.stat(path)
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    after = os.stat(path)
    def identity(stat):
        return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]
    if identity(before) != identity(after) or not after.st_size:
        raise ValueError("Video changed during review; register the finished version again")
    return {"sha256": digest.hexdigest(), "identity": identity(after)}


def _destination(channel, platforms, privacy):
    channels = load_schedules()["channels"]
    if channel not in channels:
        raise ValueError("Unknown channel")
    if not isinstance(platforms, list) or len(platforms) != 1 or platforms[0] not in channels[channel]["platforms"]:
        raise ValueError("Select exactly one destination platform per approval/job")
    if not isinstance(privacy, str) or privacy not in VALID_PRIVACIES:
        raise ValueError("Invalid youtube_privacy: expected public or private")
    if channel == config.NOVELAS_CHANNEL and privacy != "private":
        raise ValueError("Novelas da Toca pilot requires private YouTube visibility")
    if privacy == "private" and platforms != ["youtube"]:
        raise ValueError("Private uploads require YouTube as the only platform")


def validate_dispatch(job):
    """Final router boundary: only a durable, claimed approval may dispatch."""
    with open(config.JOBS_FILE, encoding="utf-8") as stream:
        data = json.load(stream)
    gate = data["review_gate"]
    approval = gate["approvals"][job["approval_id"]]
    stored = next(j for j in data["jobs"] if j["id"] == job["id"])
    if gate["schema"] != 1 or stored["status"] != STATUS_RUNNING or stored["approval_id"] != approval["id"] or approval["job_id"] != stored["id"] or approval["approved_by"] != "Felipe":
        raise ValueError("Unclaimed or invalid publication approval")
    if approval["fingerprint"]["sha256"] in gate["baseline"]["legacy_sha256"]:
        raise ValueError("Legacy video cannot dispatch")
    _destination(job["channel"], job["platforms"], job["youtube_privacy"])
    for field in ("channel", "platforms", "youtube_privacy", "title", "description", "tags", "cta"):
        if job.get(field) != stored.get(field) or job.get(field) != approval.get(field):
            raise ValueError("Dispatch destination/metadata differs from approval")
    if job.get("source_video_path") != stored["video_path"] or stored["video_path"] != approval["video_path"]:
        raise ValueError("Dispatch source differs from approval")
    if _fingerprint(job["video_path"])["sha256"] != approval["fingerprint"]["sha256"]:
        raise ValueError("Dispatch bytes differ from approval")


class Scheduler:
    def __init__(self, publisher_fn):
        self.publisher_fn = publisher_fn
        self._lock = threading.RLock()
        self._jobs = {}
        self._candidates = {}
        self._approvals = {}
        self._baseline = None
        self._storage_error = False
        self._running = False
        self._load()

    def _load(self):
        try:
            with open(config.JOBS_FILE, encoding="utf-8") as stream:
                data = json.load(stream)
            self._jobs = {j["id"]: j for j in data.get("jobs", [])}
            gate = data.get("review_gate", {})
            if gate and (not isinstance(gate, dict) or gate.get("schema") != 1):
                raise ValueError("Unsupported review ledger")
            if gate.get("schema") == 1:
                baseline = gate.get("baseline")
                if not isinstance(baseline, dict) or not isinstance(baseline.get("legacy_sha256"), list) or not isinstance(baseline.get("created_at"), str):
                    raise ValueError("Invalid baseline")
                if not isinstance(gate.get("candidates"), dict) or not isinstance(gate.get("approvals"), dict):
                    raise ValueError("Invalid review ledger")
                if any(not isinstance(v, dict) for v in [*gate["candidates"].values(), *gate["approvals"].values()]):
                    raise ValueError("Invalid review records")
                self._baseline = gate.get("baseline")
                self._candidates = gate.get("candidates", {})
                self._approvals = gate.get("approvals", {})
            # Never resume an interrupted upload or a legacy pending job.
            for job in self._jobs.values():
                if job.get("status") == STATUS_RUNNING or (job.get("status") == STATUS_PENDING and not job.get("approval_id")):
                    job["status"] = STATUS_REVIEW
                    job["blocked_reason"] = "Legacy or interrupted job requires a new reviewed video"
        except FileNotFoundError:
            pass
        except Exception:
            # A corrupt state must never reset the legacy baseline or dedup ledger.
            self._storage_error = True
            logger.error("Queue unreadable; intake, approval and dispatch are disabled")

    def _save(self):
        self._check_storage()
        filename = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=Path(config.JOBS_FILE).parent,
                                             prefix=".jobs-", suffix=".tmp", delete=False) as stream:
                filename = stream.name
                json.dump({"jobs": list(self._jobs.values()), "review_gate": {
                    "schema": 1, "baseline": self._baseline, "candidates": self._candidates,
                    "approvals": self._approvals}}, stream, indent=2, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(filename, config.JOBS_FILE)
        except Exception:
            self._storage_error = True
            raise
        finally:
            if filename and os.path.exists(filename):
                os.unlink(filename)

    def _check_storage(self):
        if self._storage_error:
            raise ValueError("Review storage unavailable; publication disabled")

    def initialize_intake(self):
        """Run once BEFORE starting watcher/HTTP. Existing bytes are legacy forever.

        No files are moved/deleted. Unreadable files abort cutover safely.
        """
        with self._lock:
            self._check_storage()
            if self._baseline is not None:
                if self._baseline.get("watch_folder") != str(Path(config.WATCH_FOLDER).resolve()):
                    raise ValueError("Watch folder differs from the saved cutover baseline")
                return
            hashes = set()
            for path in Path(config.WATCH_FOLDER).rglob("*"):
                if path.is_file() and path.suffix.lower() in config.VIDEO_EXTENSIONS:
                    hashes.add(_fingerprint(path)["sha256"])
            # Legacy queue paths outside watch_input are also ineligible.
            for job in self._jobs.values():
                path = job.get("video_path", "")
                if path and os.path.isfile(path):
                    hashes.add(_fingerprint(path)["sha256"])
            self._baseline = {"created_at": _now_iso(), "watch_folder": str(Path(config.WATCH_FOLDER).resolve()), "legacy_sha256": sorted(hashes)}
            self._save()

    def _intake_path(self, video_path, channel):
        path = Path(video_path).resolve(strict=True)
        if path.parent != Path(config.WATCH_FOLDER).resolve() or path.suffix.lower() not in config.VIDEO_EXTENSIONS:
            raise ValueError("Video must be a file directly in the watch folder")
        if not path.is_file() or path.name.split("_")[0].lower() != channel:
            raise ValueError("Filename channel prefix must match destination channel")
        return str(path)

    def register_candidate(self, video_path, channel, title="", description="", tags=None, cta=""):
        with self._lock:
            self._check_storage()
            if self._baseline is None:
                raise ValueError("Intake baseline not initialized; review disabled")
            _destination(channel, ["youtube"], "private" if channel == config.NOVELAS_CHANNEL else "public")
            path = self._intake_path(video_path, channel)
            fingerprint = _fingerprint(path)
            for candidate in self._candidates.values():
                if candidate["video_path"] == path and candidate["fingerprint"] == fingerprint:
                    return candidate["id"]
            if cta and cta not in VALID_CTAS:
                raise ValueError("Invalid cta")
            if not isinstance(title, str) or not isinstance(description, str) or not isinstance(tags or [], list) or any(not isinstance(t, str) for t in (tags or [])):
                raise ValueError("Invalid video metadata")
            legacy = fingerprint["sha256"] in self._baseline["legacy_sha256"]
            candidate = {"id": str(uuid.uuid4()), "video_path": path, "channel": channel,
                         "fingerprint": fingerprint, "title": title, "description": description,
                         "tags": tags or [], "cta": cta, "created_at": _now_iso(),
                         "status": "legacy_blocked" if legacy else "awaiting_review"}
            self._candidates[candidate["id"]] = candidate
            self._save()
            return candidate["id"]

    def list_candidates(self):
        with self._lock:
            return copy.deepcopy(list(self._candidates.values()))

    def approve_candidate(self, candidate_id, fingerprint, channel, platforms, youtube_privacy="public"):
        """Only the authenticated, explicit local human route calls this method."""
        with self._lock:
            self._check_storage()
            candidate = self._candidates.get(candidate_id)
            if not candidate or candidate["status"] == "legacy_blocked":
                raise ValueError("Only new videos are eligible for approval")
            _destination(channel, platforms, youtube_privacy)
            if candidate["channel"] != channel or candidate["fingerprint"] != fingerprint:
                raise ValueError("Review version/channel mismatch")
            path = self._intake_path(candidate["video_path"], channel)
            if _fingerprint(path) != fingerprint:
                raise ValueError("Video replaced since review; register and review the new version")
            for approval in self._approvals.values():
                if approval["candidate_id"] == candidate_id and approval["platforms"] == platforms and approval["youtube_privacy"] == youtube_privacy:
                    return approval["id"]
            approval = {**copy.deepcopy(candidate), "id": str(uuid.uuid4()), "candidate_id": candidate_id,
                        "platforms": platforms[:], "youtube_privacy": youtube_privacy,
                        "approved_by": "Felipe", "approved_at": _now_iso(), "job_id": None}
            self._approvals[approval["id"]] = approval
            self._save()
            return approval["id"]

    def _validate_approval(self, job, check_file=True):
        self._check_storage()
        approval = self._approvals.get(job.get("approval_id"))
        if self._baseline is None or not approval or approval.get("approved_by") != "Felipe":
            raise ValueError("Explicit Felipe approval required")
        if approval["fingerprint"]["sha256"] in self._baseline["legacy_sha256"]:
            raise ValueError("Legacy video cannot be published")
        _destination(job.get("channel"), job.get("platforms"), job.get("youtube_privacy", "public"))
        for field in ("video_path", "channel", "platforms", "youtube_privacy", "title", "description", "tags", "cta"):
            if job.get(field) != approval.get(field):
                raise ValueError("Approval does not match version, metadata or destination")
        if check_file and _fingerprint(self._intake_path(job["video_path"], job["channel"])) != approval["fingerprint"]:
            raise ValueError("Approved video replaced; publication blocked")
        return approval

    def add_job(self, video_path, platforms, scheduled_at, title="", description="", tags=None, channel="", cta="", youtube_privacy="public", approval_id=None):
        try:
            when = datetime.fromisoformat(scheduled_at)
            if when.tzinfo is None:
                raise ValueError("Timezone required")
            scheduled_at = when.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError):
            raise ValueError("scheduled_at must be an ISO timestamp with timezone")
        with self._lock:
            job = {"id": str(uuid.uuid4()), "video_path": str(Path(video_path).resolve()), "channel": channel,
                   "platforms": platforms, "scheduled_at": scheduled_at, "title": title, "description": description,
                   "tags": tags or [], "cta": cta, "youtube_privacy": youtube_privacy, "approval_id": approval_id,
                   "status": STATUS_PENDING, "created_at": _now_iso(), "results": {}}
            approval = self._validate_approval(job)
            if approval["job_id"]:
                existing = self._jobs.get(approval["job_id"])
                if not existing:
                    raise ValueError("Approval consumed; missing job requires operator investigation")
                return existing["id"]
            for existing in self._jobs.values():
                old = self._approvals.get(existing.get("approval_id"), {})
                if old.get("fingerprint", {}).get("sha256") == approval["fingerprint"]["sha256"] and existing.get("channel") == channel and set(existing.get("platforms", [])) & set(platforms):
                    raise ValueError("This version already has a job for this destination; duplicate blocked")
            approval["job_id"] = job["id"]
            self._jobs[job["id"]] = job
            self._save()
            return job["id"]

    def cancel_job(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job["status"] != STATUS_PENDING:
                return False
            job["status"] = STATUS_CANCELLED
            self._save()
            return True

    def list_jobs(self, status=None):
        with self._lock:
            jobs = copy.deepcopy(list(self._jobs.values()))
        return sorted((j for j in jobs if not status or j["status"] == status), key=lambda j: j.get("scheduled_at", ""))

    def get_job(self, job_id):
        with self._lock:
            return copy.deepcopy(self._jobs.get(job_id))

    def _due_jobs(self):
        now = _now_iso()
        return [j for j in self.list_jobs(STATUS_PENDING) if j.get("scheduled_at", "") <= now]

    def _process(self, requested_job):
        # Claim once under the same lock; never trust a caller's mutable job dict.
        with self._lock:
            job = self._jobs.get(requested_job.get("id"))
            if not job or job["status"] != STATUS_PENDING:
                return
            try:
                approval = copy.deepcopy(self._validate_approval(job))
                if approval["job_id"] != job["id"]:
                    raise ValueError("Approval was not consumed by this job")
            except (ValueError, OSError) as error:
                job["status"] = STATUS_REVIEW
                job["blocked_reason"] = str(error)
                self._save()
                return
            job["status"] = STATUS_RUNNING
            self._save()  # durable claim BEFORE external side effects
            dispatch = copy.deepcopy(job)
        try:
            # The publisher opens a verified private snapshot, so replacing the
            # watched source after validation cannot change uploaded bytes.
            with tempfile.TemporaryDirectory(prefix="conduler-approved-") as temporary:
                snapshot = str(Path(temporary) / Path(dispatch["video_path"]).name)
                shutil.copyfile(dispatch["video_path"], snapshot)
                if _fingerprint(dispatch["video_path"]) != approval["fingerprint"] or _fingerprint(snapshot)["sha256"] != approval["fingerprint"]["sha256"]:
                    raise ValueError("Approved source changed during dispatch")
                dispatch["source_video_path"] = dispatch["video_path"]
                dispatch["video_path"] = snapshot
                results = self.publisher_fn(dispatch)
            all_ok = set(results) == set(job["platforms"]) and all(r.get("ok") for r in results.values())
        except Exception as error:
            results = {p: {"ok": False, "url": "", "error": str(error)} for p in job["platforms"]}
            all_ok = False
        with self._lock:
            job["results"] = results
            job["status"] = STATUS_DONE if all_ok else STATUS_FAILED
            job["finished_at"] = _now_iso()
            self._save()

    def run_forever(self):
        self._running = True
        while self._running:
            for job in self._due_jobs():
                threading.Thread(target=self._process, args=(job,), daemon=True).start()
            time.sleep(15)

    def stop(self):
        self._running = False
