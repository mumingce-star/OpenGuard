"""One tenant's bounded, append-only policy versions, activation log and waiver decisions."""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
from urllib.parse import quote
from uuid import uuid4

from app.assessment.engine import canonical_bytes
from app.policy.models import (
    MAX_POLICY_FILE_BYTES, MAX_WAIVER_TTL_DAYS,
    PolicyActivateRequest, PolicyAuditEventView, PolicyAuditEvents, PolicyVersionListResponse, PolicyVersionRecord, WaiverCreateRequest,
    WaiverEventRecord, WaiverListResponse, WaiverRecordView,
    canonical_digest, format_utc_iso, make_waiver_bundle, parse_utc_iso,
)
from app.scan_report_safety import redact_workbench_values


class PolicyStoreError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS policy_versions(
  id TEXT PRIMARY KEY, policy_id TEXT NOT NULL, version TEXT NOT NULL,
  payload BLOB NOT NULL, digest TEXT NOT NULL, UNIQUE(policy_id, version)
);
CREATE TABLE IF NOT EXISTS activations(
  seq INTEGER PRIMARY KEY, version_id TEXT REFERENCES policy_versions(id),
  actor TEXT NOT NULL, occurred_at TEXT NOT NULL, digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS waivers(
  id TEXT PRIMARY KEY, payload BLOB NOT NULL, digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS waiver_events(
  waiver_id TEXT NOT NULL REFERENCES waivers(id), seq INTEGER NOT NULL,
  payload BLOB NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(waiver_id, seq)
);
"""
_TABLES = ("policy_versions", "activations", "waivers", "waiver_events")
_STATUS = {"REQUEST": "PENDING", "APPROVE": "APPROVED", "REJECT": "REJECTED", "REVOKE": "REVOKED"}
_NEXT = {"PENDING": {"APPROVE", "REJECT", "REVOKE"}, "APPROVED": {"REVOKE"}}


def _checked_payload(raw, digest):
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or canonical_bytes(value) != raw or canonical_digest(value) != digest:
            raise ValueError
        return value
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise PolicyStoreError("policy_storage_unavailable") from exc


def _policy_path(path) -> Path:
    absolute = Path(path).absolute()
    if sys.platform == "darwin" and len(absolute.parts) > 2 and absolute.parts[1] in {"tmp", "var"}:
        alias = absolute.parts[1]
        try:
            target = os.readlink(f"/{alias}")
        except OSError:
            return absolute
        if target in {f"private/{alias}", f"/private/{alias}"}:
            # Preserve the rest verbatim so ancestor checks also see links before "..".
            return Path("/private").joinpath(*absolute.parts[1:])
    return absolute


class PolicyStore:
    def __init__(self, path, *, clock=None, max_database_bytes=32 * 1024 * 1024,
                 min_free_bytes=16 * 1024 * 1024, max_versions=64, max_waivers=1000):
        self.path = _policy_path(path)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.max_database_bytes = max_database_bytes
        self.min_free_bytes = min_free_bytes
        self.max_versions = max_versions
        self.max_waivers = max_waivers

    def _guard(self, create=False):
        p = self.path
        if p.name != "policy.db" or any(parent.is_symlink() for parent in p.parents):
            raise PolicyStoreError("policy_storage_unavailable")
        if create:
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent = p.parent.lstat()
        if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid()
                or stat.S_IMODE(parent.st_mode) != 0o700):
            raise PolicyStoreError("policy_storage_unavailable")
        for member in [p, *(p.with_name(p.name + extension) for extension in ("-journal", "-wal", "-shm"))]:
            try:
                info = member.lstat()
            except FileNotFoundError:
                continue
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600):
                raise PolicyStoreError("policy_storage_unavailable")

    @contextmanager
    def _transaction(self, *, write=False, create=False):
        db = None
        try:
            self._guard(create=create)
            if write:
                if shutil.disk_usage(self.path.parent).free < self.min_free_bytes + 65536:
                    raise PolicyStoreError("policy_capacity_exceeded")
                if create and not self.path.exists():
                    if self.max_database_bytes < 65536:
                        raise PolicyStoreError("policy_capacity_exceeded")
                    try:
                        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                        os.close(fd)
                    except FileExistsError:
                        self._guard()
            uri = "file:" + quote(str(self.path), safe="/") + ("?mode=rw" if write else "?mode=ro")
            db = sqlite3.connect(uri, uri=True, timeout=5, isolation_level=None)
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                    raise PolicyStoreError("policy_storage_unavailable")
                db.execute("PRAGMA synchronous=FULL")
                page_size = db.execute("PRAGMA page_size").fetchone()[0]
                max_pages = max(1, self.max_database_bytes // page_size)
                if db.execute(f"PRAGMA max_page_count={max_pages}").fetchone()[0] > max_pages:
                    raise PolicyStoreError("policy_capacity_exceeded")
            else:
                db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except (OSError, sqlite3.Error) as exc:
            capacity = getattr(exc, "sqlite_errorcode", 0) == sqlite3.SQLITE_FULL
            raise PolicyStoreError("policy_capacity_exceeded" if capacity else "policy_storage_unavailable") from exc
        finally:
            if db is not None:
                db.close()  # rollback on any exception

    def initialize(self):
        with self._transaction(write=True, create=True) as db:
            for command in _SCHEMA.strip().split(";"):
                if command.strip():
                    db.execute(command)
            for table in _TABLES:
                for verb in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER IF NOT EXISTS immutable_{table}_{verb}
                        BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT, 'append_only'); END""")

    @staticmethod
    def _active(db):
        row = db.execute("SELECT version_id,actor,occurred_at,digest FROM activations ORDER BY seq DESC LIMIT 1").fetchone()
        if not row:
            return None
        if canonical_digest({"version_id": row[0], "actor": row[1], "occurred_at": row[2]}) != row[3]:
            raise PolicyStoreError("policy_storage_unavailable")
        return row[0]

    @staticmethod
    def _activate(db, version_id, actor, now):
        if version_id is not None and not db.execute("SELECT 1 FROM policy_versions WHERE id=?", (version_id,)).fetchone():
            raise PolicyStoreError("policy_version_not_found")
        fields = {"version_id": version_id, "actor": actor, "occurred_at": format_utc_iso(now)}
        db.execute("INSERT INTO activations(version_id,actor,occurred_at,digest) VALUES(?,?,?,?)",
                   (version_id, actor, fields["occurred_at"], canonical_digest(fields)))

    @staticmethod
    def _version(row, active):
        id_, policy_id, version, raw, digest = row
        payload = _checked_payload(raw, digest)
        try:
            record = PolicyVersionRecord.model_validate(payload)
            parse_utc_iso(record.created_at)
        except (ValueError, TypeError) as exc:
            raise PolicyStoreError("policy_storage_unavailable") from exc
        if (record.version_id != id_ or record.policy_id != policy_id or record.version != version
                or (record.policy.policy_id, record.policy.version, record.policy.name) != (policy_id, version, record.name)
                or record.is_active
                or record.policy_sha256 != canonical_digest(record.policy.model_dump(mode="json"))):
            raise PolicyStoreError("policy_storage_unavailable")
        return record.model_copy(update={"is_active": id_ == active})

    def _versions(self, db):
        active = self._active(db)
        rows = db.execute("SELECT id,policy_id,version,payload,digest FROM policy_versions ORDER BY rowid DESC")
        return PolicyVersionListResponse(active_version_id=active, versions=[self._version(row, active) for row in rows])

    def list_versions(self):
        with self._transaction() as db:
            return self._versions(db)

    def _audited_versions_and_activations(self, db):
        versions, activations = {}, []
        for index, row in enumerate(db.execute(
            "SELECT rowid,id,policy_id,version,payload,digest FROM policy_versions ORDER BY rowid"
        ), 1):
            if row[0] != index:
                raise PolicyStoreError("policy_storage_unavailable")
            record = self._version(row[1:], None)
            versions[record.version_id] = (index, record, row[-1])
        try:
            for index, (seq, version, actor, occurred, digest) in enumerate(db.execute(
                "SELECT seq,version_id,actor,occurred_at,digest FROM activations ORDER BY seq"
            ), 1):
                fields = {"version_id": version, "actor": actor, "occurred_at": occurred}
                checked = PolicyActivateRequest.model_validate({"version_id": version, "actor": actor})
                if (seq != index or checked.actor != actor or (version is not None and version not in versions)
                        or canonical_digest(fields) != digest):
                    raise ValueError
                parse_utc_iso(occurred)
                activations.append((seq, version, actor, occurred, digest))
        except (ValueError, TypeError) as exc:
            raise PolicyStoreError("policy_storage_unavailable") from exc
        return versions, activations

    def version_export_inputs(self, version_id):
        with self._transaction() as db:
            versions, activations = self._audited_versions_and_activations(db)
            if version_id is not None and version_id not in versions:
                raise PolicyStoreError("policy_version_not_found")
            active = activations[-1][1] if activations else None
            records = [
                record.model_copy(update={"is_active": id_ == active})
                for id_, (_, record, _) in reversed(versions.items()) if version_id in (None, id_)
            ]
            return records, active, self.clock()

    def audit_events(self, *, kind, limit, offset):
        with self._transaction() as db:
            versions, activations = self._audited_versions_and_activations(db)
            try:
                waivers = self._waiver(db, self.clock())
            except (ValueError, KeyError, TypeError, RecursionError) as exc:
                raise PolicyStoreError("policy_storage_unavailable") from exc

        rows = []

        def add(seq, event_id, category, action, actor, occurred_at, target_id, target_label, digest, metadata):
            if kind not in ("all", category):
                return
            fields = redact_workbench_values({
                "actor": actor, "target_label": target_label, "metadata": metadata,
            })
            view = PolicyAuditEventView(
                event_id=event_id, kind=category, action=action, occurred_at=occurred_at, target_id=target_id,
                summary=action.lower().replace("_", " "), digest_sha256=digest, **fields,
            )
            rows.append((parse_utc_iso(occurred_at), seq, event_id, view))

        for seq, record, digest in versions.values():
            add(seq, record.version_id, "policy_version", "CREATE_VERSION", record.created_by, record.created_at,
                record.version_id, record.name, digest, {"version": record.version})
        active = None
        for seq, version, actor, occurred, digest in activations:
            target = version if version is not None else active
            record = versions[target][1] if target is not None else None
            add(seq, f"activation-{seq}", "policy_activation", "ACTIVATE" if version is not None else "DEACTIVATE",
                actor, occurred, target, record.name if record else None, digest,
                {"version": record.version if record else None})
            active = version
        for waiver in waivers:
            for event in waiver.events:
                add(event.seq, event.event_id, "waiver_event", event.action, event.actor, event.occurred_at,
                    waiver.waiver_id, waiver.scope.name, event.event_sha256,
                    {"scope_name": waiver.scope.name, "expires_at": waiver.expires_at, "comment": event.comment})

        rows.sort(key=lambda row: row[:3], reverse=True)
        total = len(rows)
        return PolicyAuditEvents(
            total=total, limit=limit, offset=offset, has_more=offset + limit < total,
            items=[row[3] for row in rows[offset:offset + limit]],
        )

    def create_policy(self, request):
        with self._transaction(write=True) as db:
            policy = request.policy
            if db.execute("SELECT 1 FROM policy_versions WHERE policy_id=? AND version=?",
                          (policy.policy_id, policy.version)).fetchone():
                raise PolicyStoreError("policy_version_conflict")
            if db.execute("SELECT COUNT(*) FROM policy_versions").fetchone()[0] >= self.max_versions:
                raise PolicyStoreError("policy_capacity_exceeded")
            now = self.clock()
            record = PolicyVersionRecord(version_id=f"pol_{uuid4()}", policy=policy, policy_id=policy.policy_id,
                                         version=policy.version, name=policy.name, created_by=request.created_by,
                                         created_at=format_utc_iso(now), is_active=False,
                                         policy_sha256=canonical_digest(policy.model_dump(mode="json")))
            payload = record.model_dump(mode="json")
            if len(canonical_bytes(policy.model_dump(mode="json"))) > MAX_POLICY_FILE_BYTES:
                raise PolicyStoreError("policy_capacity_exceeded")
            db.execute("INSERT INTO policy_versions VALUES(?,?,?,?,?)", (record.version_id, policy.policy_id,
                       policy.version, canonical_bytes(payload), canonical_digest(payload)))
            if request.activate:
                self._activate(db, record.version_id, request.created_by, now)
            return record.model_copy(update={"is_active": request.activate})

    def activate(self, request):
        with self._transaction(write=True) as db:
            self._activate(db, request.version_id, request.actor, self.clock())
            return self._versions(db)

    @staticmethod
    def _append_event(db, waiver_id, seq, action, actor, comment, now):
        event = {"event_id": f"wev_{uuid4()}", "seq": seq, "action": action, "actor": actor,
                 "comment": comment, "occurred_at": format_utc_iso(now)}
        db.execute("INSERT INTO waiver_events VALUES(?,?,?,?)", (waiver_id, seq, canonical_bytes(event),
                   canonical_digest({"waiver_id": waiver_id, **event})))

    @staticmethod
    def _events(rows):
        by_waiver = defaultdict(list)
        for id_, seq, raw, digest in rows:
            try:
                payload = json.loads(raw)
                if (canonical_bytes(payload) != raw or canonical_digest({"waiver_id": id_, **payload}) != digest or payload["seq"] != seq
                        or seq != len(by_waiver[id_]) + 1):
                    raise ValueError
                event = WaiverEventRecord.model_validate({**payload, "event_sha256": digest})
                parse_utc_iso(event.occurred_at)
                prior = by_waiver[id_]
                if (event.action not in (_NEXT.get(_STATUS[prior[-1].action], ()) if prior else {"REQUEST"})
                        or not re.fullmatch(r"wev_[0-9a-f-]{36}", event.event_id)):
                    raise ValueError
            except (ValueError, KeyError, TypeError, RecursionError) as exc:
                raise PolicyStoreError("policy_storage_unavailable") from exc
            by_waiver[id_].append(event)
        return by_waiver

    def _waiver(self, db, now, *, waiver_id=None):
        clause = " WHERE waiver_id=?" if waiver_id is not None else ""
        args = (waiver_id,) if waiver_id is not None else ()
        events = self._events(db.execute(
            "SELECT waiver_id,seq,payload,digest FROM waiver_events" + clause + " ORDER BY waiver_id,seq", args))
        subjects = db.execute("SELECT id,payload,digest FROM waivers" + (" WHERE id=?" if args else "") +
                              " ORDER BY rowid DESC", args)
        result = []
        for id_, raw, digest in subjects:
            base = _checked_payload(raw, digest)
            history = events.pop(id_, [])
            if (base.get("waiver_id") != id_ or not history or history[0].action != "REQUEST"
                    or history[0].occurred_at != base["created_at"] or history[0].actor != base["requester"]):
                raise PolicyStoreError("policy_storage_unavailable")
            status = _STATUS[history[-1].action]
            if status in ("PENDING", "APPROVED") and now >= parse_utc_iso(base["expires_at"]):
                status = "EXPIRED"
            approver = next((event.actor for event in history if event.action == "APPROVE"), None)
            view = {**base, "approver": approver, "status": status, "updated_at": history[-1].occurred_at,
                    "events": [event.model_dump(mode="json") for event in history]}
            try:
                result.append(WaiverRecordView.model_validate({**view, "record_sha256": canonical_digest(view)}))
            except (ValueError, TypeError) as exc:
                raise PolicyStoreError("policy_storage_unavailable") from exc
        if events:
            raise PolicyStoreError("policy_storage_unavailable")
        if waiver_id is not None and not result:
            raise PolicyStoreError("waiver_not_found")
        return result

    def list_waivers(self):
        with self._transaction() as db:
            rows = self._waiver(db, self.clock())
            return WaiverListResponse(items=rows, total=len(rows))

    def create_waiver(self, request: WaiverCreateRequest):
        with self._transaction(write=True) as db:
            now = self.clock()
            expires = parse_utc_iso(request.expires_at)
            if not now < expires <= now + timedelta(days=MAX_WAIVER_TTL_DAYS):
                raise PolicyStoreError("invalid_waiver_expiry")
            if db.execute("SELECT COUNT(*) FROM waivers").fetchone()[0] >= self.max_waivers:
                raise PolicyStoreError("policy_capacity_exceeded")
            id_ = f"wav_{uuid4()}"
            payload = {**request.model_dump(mode="json"), "waiver_id": id_, "created_at": format_utc_iso(now)}
            db.execute("INSERT INTO waivers VALUES(?,?,?)", (id_, canonical_bytes(payload), canonical_digest(payload)))
            self._append_event(db, id_, 1, "REQUEST", request.requester, request.reason, now)
            return self._waiver(db, now, waiver_id=id_)[0]

    def decide(self, waiver_id, request):
        with self._transaction(write=True) as db:
            now = self.clock()
            current = self._waiver(db, now, waiver_id=waiver_id)[0]
            if current.status == "EXPIRED" and current.events[-1].action == "REQUEST" and request.decision == "APPROVE":
                raise PolicyStoreError("waiver_expired")
            if request.decision not in _NEXT.get(current.status, ()):
                raise PolicyStoreError("invalid_waiver_transition")
            self._append_event(db, waiver_id, len(current.events) + 1, request.decision, request.actor, request.comment, now)
            return self._waiver(db, now, waiver_id=waiver_id)[0]

    def _bundle(self, db, now, *, include_expired):
        entries = []
        for record in self._waiver(db, now):
            if record.status != "APPROVED" and not (include_expired and record.status == "EXPIRED" and record.approver):
                continue
            approved = next(event for event in record.events if event.action == "APPROVE")
            entries.append({"waiver_id": record.waiver_id, "scan_id": record.scan_id, "scope": record.scope.model_dump(mode="json"),
                            "requester": record.requester, "approver": approved.actor, "reason": record.reason,
                            "expires_at": record.expires_at, "approved_at": approved.occurred_at})
        try:
            return make_waiver_bundle(entries, exported_at=format_utc_iso(now))
        except ValueError as exc:
            code = "policy_capacity_exceeded" if str(exc) == "invalid_governance_size" else "policy_storage_unavailable"
            raise PolicyStoreError(code) from exc

    def export_waivers(self):
        with self._transaction() as db:
            return self._bundle(db, self.clock(), include_expired=False)

    def evaluation_inputs(self, version_id=None):
        with self._transaction() as db:
            now = self.clock()
            active = self._active(db)
            id_ = version_id if version_id is not None else active
            policy = None
            if id_ is not None:
                row = db.execute("SELECT id,policy_id,version,payload,digest FROM policy_versions WHERE id=?", (id_,)).fetchone()
                if row is None:
                    raise PolicyStoreError("policy_version_not_found" if version_id else "policy_storage_unavailable")
                policy = self._version(row, active)
            bundle = self._bundle(db, now, include_expired=True)
            return policy, bundle if bundle.waivers else None, now
