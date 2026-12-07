"""Immutable Report V2 snapshot sidecar storage.

This store owns only Report V2 snapshots, idempotency records, and rendered
artifact bytes. Scan facts, Formal Assessments, Tasks, and Notices are read-only
inputs and are never mutated here.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
from threading import RLock
from urllib.parse import quote
from uuid import UUID

from .models import REPORT_GOVERNANCE_SNAPSHOT_SCHEMA, report_v2_snapshot_adapter
from .report_v2_dependency_evidence import MAX_REPORT_DOCUMENT_BYTES
from .report_v2_integrity import (
    binding_identity,
    bound_fingerprint,
    strict_json,
    validate_document,
    validate_html_appendix,
)


MAX_REPORT_SNAPSHOT_BYTES = 16 * 1024 * 1024
MAX_REPORT_ARTIFACT_BYTES = 32 * 1024 * 1024


class ReportV2StoreError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _bytes(value: object) -> bytes:
    """Canonical P1 JSON bytes."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _report_content_hash(snapshot: dict) -> str:
    """Calculate the immutable Report V2 snapshot semantic hash.

    Frozen Contract:
    - exclude the snapshot's own content_hash;
    - Report V2 additionally excludes artifacts to avoid circular hashing.
    """
    value = dict(snapshot)
    value.pop("content_hash", None)
    value.pop("artifacts", None)
    return _digest(_bytes(value))


class ReportV2Store:
    def __init__(
        self,
        path: str | Path,
        *,
        max_snapshot_bytes: int = MAX_REPORT_SNAPSHOT_BYTES,
        max_artifact_bytes: int = MAX_REPORT_ARTIFACT_BYTES,
        max_database_bytes: int = 256 * 1024 * 1024,
        min_free_bytes: int = 512 * 1024 * 1024,
    ):
        self.path = Path(path).absolute()
        self.max_snapshot_bytes = max_snapshot_bytes
        self.max_artifact_bytes = max_artifact_bytes
        self.max_database_bytes = max_database_bytes
        self.min_free_bytes = min_free_bytes
        self._initialization_lock = RLock()

        if (
            min(
                max_snapshot_bytes,
                max_artifact_bytes,
                max_database_bytes,
            )
            <= 0
            or min_free_bytes < 0
        ):
            raise ValueError("invalid report storage budget")

    def _guard(self, *, create: bool = False) -> bool:
        if self.path.name != "report_v2.db":
            raise ReportV2StoreError("storage_unavailable")

        # Reject the DB path and ancestor symlinks.
        if any(
            path.is_symlink()
            for path in (self.path, *self.path.parents)
        ):
            raise ReportV2StoreError("storage_unavailable")

        parent = self.path.parent

        if create:
            parent.mkdir(
                mode=0o700,
                parents=True,
                exist_ok=True,
            )

        if not parent.exists():
            return False

        parent_info = parent.stat()

        if (
            not stat.S_ISDIR(parent_info.st_mode)
            or stat.S_IMODE(parent_info.st_mode) & 0o077
        ):
            raise ReportV2StoreError("storage_unavailable")

        related_paths = (
            self.path,
            Path(str(self.path) + "-journal"),
            Path(str(self.path) + "-wal"),
            Path(str(self.path) + "-shm"),
        )

        for path in related_paths:
            if path.is_symlink():
                raise ReportV2StoreError("storage_unavailable")

            if path.exists():
                info = path.stat()

                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) & 0o077
                ):
                    raise ReportV2StoreError(
                        "storage_unavailable"
                    )

        return self.path.exists()

    @staticmethod
    def _error(error: Exception) -> ReportV2StoreError:
        capacity = (
            isinstance(error, sqlite3.Error)
            and getattr(
                error,
                "sqlite_errorcode",
                None,
            )
            == sqlite3.SQLITE_FULL
        )

        return ReportV2StoreError(
            "storage_capacity_exceeded"
            if capacity
            else "storage_unavailable"
        )

    def _connect(self, *, readonly: bool = False):
        with self._initialization_lock:
            return self._open(readonly=readonly)

    def _open(self, *, readonly: bool):
        if not self._guard():
            if readonly:
                return None

            raise ReportV2StoreError(
                "storage_unavailable"
            )

        mode = "ro" if readonly else "rw"

        db = sqlite3.connect(
            (
                f"file:"
                f"{quote(str(self.path), safe='/')}"
                f"?mode={mode}"
            ),
            uri=True,
            timeout=1,
        )

        try:
            if readonly:
                db.execute("PRAGMA query_only=ON")
            else:
                db.execute("PRAGMA journal_mode=DELETE")
                db.execute("PRAGMA synchronous=FULL")

                page_size = db.execute(
                    "PRAGMA page_size"
                ).fetchone()[0]

                db.execute(
                    "PRAGMA max_page_count="
                    f"{max(1, self.max_database_bytes // page_size)}"
                )

            return db

        except Exception:
            db.close()
            raise

    def initialize_if_absent(self) -> None:
        """Only a successful write path may create an account's missing sidecar."""
        with self._initialization_lock:
            if not self._guard():
                self.initialize()

    def initialize(self) -> None:
        """Explicitly initialize the Report V2 sidecar."""

        try:
            if not self._guard(create=True):
                required = 65536

                if (
                    self.max_database_bytes < required
                    or shutil.disk_usage(
                        self.path.parent
                    ).free
                    < self.min_free_bytes + required
                ):
                    raise ReportV2StoreError(
                        "storage_capacity_exceeded"
                    )

                try:
                    fd = os.open(
                        self.path,
                        os.O_WRONLY
                        | os.O_CREAT
                        | os.O_EXCL
                        | getattr(
                            os,
                            "O_NOFOLLOW",
                            0,
                        ),
                        0o600,
                    )
                    os.close(fd)

                except FileExistsError:
                    self._guard()

            with closing(self._connect()) as db, db:
                db.executescript(
                    """
                    BEGIN IMMEDIATE;

                    CREATE TABLE IF NOT EXISTS report_snapshots (
                        snapshot_id TEXT PRIMARY KEY,
                        scan_id TEXT NOT NULL,
                        assessment_id TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        payload BLOB NOT NULL,
                        payload_hash TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS report_scope
                    ON report_snapshots(
                        scan_id,
                        assessment_id,
                        created_at,
                        snapshot_id
                    );

                    CREATE TABLE IF NOT EXISTS report_artifacts (
                        snapshot_id TEXT NOT NULL,
                        format TEXT NOT NULL,
                        payload BLOB NOT NULL,
                        payload_hash TEXT NOT NULL,
                        size_bytes INTEGER NOT NULL,
                        PRIMARY KEY(
                            snapshot_id,
                            format
                        )
                    );

                    CREATE TABLE IF NOT EXISTS report_requests (
                        scan_id TEXT NOT NULL,
                        assessment_id TEXT NOT NULL,
                        request_key TEXT NOT NULL,
                        fingerprint TEXT NOT NULL,
                        snapshot_id TEXT NOT NULL,
                        PRIMARY KEY(
                            scan_id,
                            assessment_id,
                            request_key
                        )
                    );

                    COMMIT;
                    """
                )

        except ReportV2StoreError:
            raise

        except (OSError, sqlite3.Error) as error:
            raise self._error(error) from error

    @staticmethod
    def _validate_snapshot(
        snapshot: dict,
        scan_id: str,
        assessment_id: str,
    ) -> None:
        """Validate structural and cross-object snapshot invariants."""

        try:
            report_v2_snapshot_adapter.validate_python(snapshot)

            snapshot_id = snapshot["snapshot_id"]

            if not snapshot_id.startswith("rptv2_"):
                raise ValueError(
                    "invalid snapshot id"
                )

            suffix = snapshot_id[len("rptv2_") :]

            if not suffix:
                raise ValueError(
                    "invalid snapshot id"
                )

            # Contract requires rptv2_ identifiers to use UUIDs.
            UUID(suffix)

            binding = snapshot["binding"]
            scan_ref = binding["scan_ref"]
            assessment_ref = binding[
                "assessment_ref"
            ]

            if scan_ref["scan_id"] != scan_id:
                raise ValueError(
                    "scan binding mismatch"
                )

            if (
                assessment_ref["assessment_id"]
                != assessment_id
            ):
                raise ValueError(
                    "assessment binding mismatch"
                )

            if (
                assessment_ref["scan_id"]
                != scan_id
            ):
                raise ValueError(
                    "assessment scan mismatch"
                )

            if (
                scan_ref["facts_hash"]
                != assessment_ref["facts_hash"]
            ):
                raise ValueError(
                    "facts hash mismatch"
                )

            if assessment_ref["formal"] is not True:
                raise ValueError(
                    "assessment must be formal"
                )

            if (
                snapshot["content_hash"]
                != _report_content_hash(snapshot)
            ):
                raise ValueError(
                    "report content hash mismatch"
                )

            artifact_formats = [
                artifact["format"]
                for artifact in snapshot["artifacts"]
            ]

            # Report V2 V1 requires one HTML and one JSON artifact.
            if sorted(artifact_formats) != [
                "html",
                "json",
            ]:
                raise ValueError(
                    "report requires exactly one "
                    "html and one json artifact"
                )

            task_refs = binding["task_refs"]

            if (
                len(
                    {
                        task["task_id"]
                        for task in task_refs
                    }
                )
                != len(task_refs)
            ):
                raise ValueError(
                    "duplicate task ref"
                )

            notice_refs = binding["notice_refs"]

            if (
                len(
                    {
                        notice["draft_id"]
                        for notice in notice_refs
                    }
                )
                != len(notice_refs)
            ):
                raise ValueError(
                    "duplicate notice ref"
                )

            algorithm_refs = binding[
                "algorithm_refs"
            ]

            if (
                len(
                    {
                        algorithm["kind"]
                        for algorithm
                        in algorithm_refs
                    }
                )
                != len(algorithm_refs)
            ):
                raise ValueError(
                    "duplicate algorithm ref"
                )

        except (
            KeyError,
            TypeError,
            AttributeError,
            ValueError,
        ) as error:
            raise ReportV2StoreError(
                "invalid_argument"
            ) from error

    def _snapshot_payload(
        self,
        snapshot: dict,
        scan_id: str,
        assessment_id: str,
    ) -> bytes:
        self._validate_snapshot(
            snapshot,
            scan_id,
            assessment_id,
        )

        try:
            payload = _bytes(snapshot)

        except (TypeError, ValueError) as error:
            raise ReportV2StoreError(
                "invalid_argument"
            ) from error

        snapshot_limit = self.max_snapshot_bytes
        if snapshot['schema_version'] in ('1.1', '1.2'):
            snapshot_limit = min(snapshot_limit, MAX_REPORT_SNAPSHOT_BYTES)
        if len(payload) > snapshot_limit:
            raise ReportV2StoreError(
                "storage_capacity_exceeded"
            )

        return payload

    def _artifact_payloads(
        self,
        snapshot: dict,
        artifacts: dict[str, bytes],
        *, stored: bool = False,
    ) -> tuple[dict[str, bytes], dict]:
        """Validate the stored bytes and recover their explicit request selectors."""

        if (
            not isinstance(artifacts, dict)
            or set(artifacts) != {"html", "json"}
        ):
            raise ReportV2StoreError(
                "invalid_argument"
            )

        metadata = {
            artifact["format"]: artifact
            for artifact in snapshot["artifacts"]
        }

        if set(metadata) != {"html", "json"}:
            raise ReportV2StoreError(
                "invalid_argument"
            )

        artifact_limit = self.max_artifact_bytes
        versioned = snapshot['schema_version'] in ('1.1', '1.2')
        if versioned:
            artifact_limit = MAX_REPORT_ARTIFACT_BYTES if stored else min(artifact_limit, MAX_REPORT_ARTIFACT_BYTES)
        elif stored:
            artifact_limit = max(artifact_limit, MAX_REPORT_ARTIFACT_BYTES)
        result: dict[str, bytes] = {}

        for format_name in ("html", "json"):
            payload = artifacts[format_name]

            if not isinstance(payload, bytes):
                raise ReportV2StoreError(
                    "invalid_argument"
                )

            # Contract examples may contain zero-byte placeholders,
            # but runtime downloadable product artifacts must be real.
            if not payload:
                raise ReportV2StoreError(
                    "invalid_argument"
                )

            if (len(payload) > artifact_limit
                    or (versioned and format_name == 'json' and len(payload) > MAX_REPORT_DOCUMENT_BYTES)):
                raise ReportV2StoreError(
                    "storage_capacity_exceeded"
                )

            artifact = metadata[format_name]

            if artifact["size_bytes"] != len(payload):
                raise ReportV2StoreError(
                    "invalid_argument"
                )

            if (
                artifact["content_hash"]
                != _digest(payload)
            ):
                raise ReportV2StoreError(
                    "invalid_argument"
                )

            result[format_name] = payload

        try:
            parameters = validate_document(snapshot, result['json'])
            if versioned:
                validate_html_appendix(result['html'], result['json'], exact_bytes=snapshot['schema_version'] == '1.2')
        except (ValueError, KeyError, TypeError, RecursionError) as error:
            raise ReportV2StoreError('invalid_argument') from error
        return result, parameters

    def _capacity(
        self,
        db,
        size: int,
    ) -> None:
        page_size = db.execute(
            "PRAGMA page_size"
        ).fetchone()[0]

        used = (
            db.execute(
                "PRAGMA page_count"
            ).fetchone()[0]
            * page_size
        )

        reserve = 16384

        if (
            used + size + reserve
            > self.max_database_bytes
            or shutil.disk_usage(
                self.path.parent
            ).free
            < self.min_free_bytes
            + size
            + reserve
        ):
            raise ReportV2StoreError(
                "storage_capacity_exceeded"
            )

    def _load(self, db, scan_id, assessment_id, snapshot_id):
        row = db.execute("SELECT snapshot_id,scan_id,assessment_id,created_at,payload,payload_hash FROM report_snapshots WHERE scan_id=? AND assessment_id=? AND snapshot_id=?", (scan_id,assessment_id,snapshot_id)).fetchone()
        if row is None:
            return None
        try:
            rid, sid, aid, created_at, payload, digest = row
            if ((rid, sid, aid) != (snapshot_id, scan_id, assessment_id)
                    or len(payload) > max(MAX_REPORT_SNAPSHOT_BYTES, self.max_snapshot_bytes)
                    or _digest(payload) != digest):
                raise ValueError('snapshot_integrity')
            snapshot = strict_json(payload)
            self._validate_snapshot(snapshot, scan_id, assessment_id)
            if snapshot['schema_version'] in ('1.1','1.2') and len(payload) > MAX_REPORT_SNAPSHOT_BYTES:
                raise ValueError('snapshot_integrity')
            if snapshot['snapshot_id']!=snapshot_id or snapshot['created_at']!=created_at:
                raise ValueError('snapshot_identity')
            rows=db.execute("SELECT format,payload,payload_hash,size_bytes FROM report_artifacts WHERE snapshot_id=?",(snapshot_id,)).fetchall()
            if len(rows)!=2:raise ValueError('artifact_missing')
            artifacts={}
            for fmt, raw, sha, size in rows:
                if fmt in artifacts or type(size) is not int or len(raw)!=size or _digest(raw)!=sha:raise ValueError('artifact_integrity')
                artifacts[fmt]=bytes(raw)
            artifacts, parameters = self._artifact_payloads(snapshot, artifacts, stored=True)
            return snapshot, artifacts, parameters
        except (ValueError,KeyError,TypeError,ReportV2StoreError,RecursionError) as error:
            raise ReportV2StoreError('storage_unavailable') from error

    def _existing_request(self, db, scan_id, assessment_id, key, identity):
        row=db.execute("SELECT fingerprint,snapshot_id FROM report_requests WHERE scan_id=? AND assessment_id=? AND request_key=?",(scan_id,assessment_id,key)).fetchone()
        if row is None:return None
        loaded=self._load(db,scan_id,assessment_id,row[1])
        if loaded is None:raise ReportV2StoreError('storage_unavailable')
        snapshot, _, parameters = loaded
        # Reconstruct from the stored version and source references, never current facts.
        version = snapshot['schema_version']
        fingerprint = (snapshot['provenance']['parameters_hash'] if version == '1.2'
                       else bound_fingerprint(snapshot['binding'], version))
        if row[0] != fingerprint or (version == '1.1' and snapshot['provenance']['parameters_hash'] != fingerprint):
            raise ReportV2StoreError('storage_unavailable')
        if binding_identity(snapshot['binding'], schema_version=version, **parameters) != identity:
            raise ReportV2StoreError('idempotency_conflict')
        return snapshot

    def replay(self, scan_id, assessment_id, key, identity):
        try:
            db=self._connect(readonly=True)
            if db is None:return None
            with closing(db):
                return self._existing_request(db,scan_id,assessment_id,key,identity)
        except (OSError,sqlite3.Error) as error:
            raise self._error(error) from error

    def create(
        self,
        scan_id: str,
        assessment_id: str,
        idempotency_key: str,
        fingerprint: str,
        snapshot: dict,
        artifacts: dict[str, bytes],
        *, request_identity: dict | None = None,
    ) -> dict:
        """Atomically persist one immutable Report V2 snapshot.

        Same scoped idempotency key + same fingerprint:
            return the original stored snapshot.

        Same scoped idempotency key + different fingerprint:
            idempotency_conflict.

        Reusing an existing snapshot_id with a new request:
            conflict.
        """

        if (
            not isinstance(scan_id, str)
            or not scan_id
            or not isinstance(assessment_id, str)
            or not assessment_id
            or not isinstance(
                idempotency_key,
                str,
            )
            or not 1 <= len(idempotency_key) <= 200
            or not idempotency_key.strip()
            or not isinstance(fingerprint, str)
            or not 1 <= len(fingerprint) <= 256
        ):
            raise ReportV2StoreError(
                "invalid_argument"
            )

        try:
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if request_identity is not None:
                    existing=self._existing_request(db,scan_id,assessment_id,idempotency_key,request_identity)
                    if existing is not None:return existing

                else:
                    # The historical low-level Store API accepts a supplied fingerprint for 1.0.
                    if isinstance(snapshot, dict) and snapshot.get('schema_version') in ('1.1', '1.2'):
                        raise ReportV2StoreError('invalid_argument')
                    request = db.execute(
                        """
                        SELECT fingerprint, snapshot_id
                        FROM report_requests
                        WHERE scan_id=? AND assessment_id=? AND request_key=?
                        """,
                        (scan_id, assessment_id, idempotency_key),
                    ).fetchone()
                    if request is not None:
                        stored_fingerprint, stored_snapshot_id = request
                        loaded = self._load(db, scan_id, assessment_id, stored_snapshot_id)
                        if loaded is None:
                            raise ReportV2StoreError('storage_unavailable')
                        if loaded[0]['schema_version'] != '1.0' or stored_fingerprint != fingerprint:
                            raise ReportV2StoreError('idempotency_conflict')
                        return loaded[0]

                snapshot_payload = (
                    self._snapshot_payload(
                        snapshot,
                        scan_id,
                        assessment_id,
                    )
                )

                artifact_payloads, parameters = self._artifact_payloads(snapshot, artifacts)
                version = snapshot['schema_version']
                if version in ('1.1', '1.2'):
                    # For 1.2, artifact validation has already bound the immutable governance
                    # section's digest and its request selectors to parameters_hash.
                    expected_fingerprint = (snapshot['provenance']['parameters_hash'] if version == '1.2'
                                            else bound_fingerprint(snapshot['binding'], version))
                    if (fingerprint != expected_fingerprint
                            or snapshot['provenance']['parameters_hash'] != fingerprint
                            or request_identity != binding_identity(snapshot['binding'], schema_version=version, **parameters)):
                        raise ReportV2StoreError('invalid_argument')

                existing = db.execute(
                    """
                    SELECT 1
                    FROM report_snapshots
                    WHERE snapshot_id=?
                    """,
                    (
                        snapshot["snapshot_id"],
                    ),
                ).fetchone()

                if existing is not None:
                    raise ReportV2StoreError(
                        "conflict"
                    )

                total_size = (
                    len(snapshot_payload)
                    + sum(
                        len(payload)
                        for payload
                        in artifact_payloads.values()
                    )
                    + len(
                        idempotency_key.encode(
                            "utf-8"
                        )
                    )
                    + len(
                        fingerprint.encode(
                            "utf-8"
                        )
                    )
                )

                self._capacity(
                    db,
                    total_size,
                )

                snapshot_payload_hash = (
                    _digest(snapshot_payload)
                )

                db.execute(
                    """
                    INSERT INTO report_snapshots(
                        snapshot_id,
                        scan_id,
                        assessment_id,
                        created_at,
                        payload,
                        payload_hash
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        snapshot["snapshot_id"],
                        scan_id,
                        assessment_id,
                        snapshot["created_at"],
                        snapshot_payload,
                        snapshot_payload_hash,
                    ),
                )

                for format_name in (
                    "html",
                    "json",
                ):
                    payload = artifact_payloads[
                        format_name
                    ]

                    db.execute(
                        """
                        INSERT INTO report_artifacts(
                            snapshot_id,
                            format,
                            payload,
                            payload_hash,
                            size_bytes
                        )
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            snapshot["snapshot_id"],
                            format_name,
                            payload,
                            _digest(payload),
                            len(payload),
                        ),
                    )

                db.execute(
                    """
                    INSERT INTO report_requests(
                        scan_id,
                        assessment_id,
                        request_key,
                        fingerprint,
                        snapshot_id
                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        scan_id,
                        assessment_id,
                        idempotency_key,
                        fingerprint,
                        snapshot["snapshot_id"],
                    ),
                )

                return json.loads(
                    snapshot_payload
                )

        except ReportV2StoreError:
            raise

        except sqlite3.IntegrityError as error:
            # Expected snapshot/key collisions are checked inside BEGIN IMMEDIATE.
            raise ReportV2StoreError("storage_unavailable") from error

        except (OSError, sqlite3.Error) as error:
            raise self._error(error) from error

    def request_fingerprint(
        self,
        scan_id: str,
        assessment_id: str,
        idempotency_key: str,
    ) -> str | None:
        """Read an existing scoped idempotency fingerprint.

        This operation must never initialize or mutate storage.
        """

        try:
            db = self._connect(readonly=True)

            if db is None:
                return None

            with closing(db):
                row = db.execute(
                    """
                    SELECT fingerprint
                    FROM report_requests
                    WHERE scan_id=?
                      AND assessment_id=?
                      AND request_key=?
                    """,
                    (
                        scan_id,
                        assessment_id,
                        idempotency_key,
                    ),
                ).fetchone()

                return row[0] if row else None

        except (OSError, sqlite3.Error) as error:
            raise self._error(error) from error

    def list_snapshots(self, *, scan_id=None, assessment_id=None, limit=25, offset=0) -> dict:
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ReportV2StoreError("invalid_argument")
        clauses, values = [], []
        if scan_id is not None:
            clauses.append("scan_id=?")
            values.append(scan_id)
        if assessment_id is not None:
            clauses.append("assessment_id=?")
            values.append(assessment_id)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        items = []
        try:
            db = self._connect(readonly=True)
            if db is not None:
                with closing(db):
                    db.execute("BEGIN")
                    for rid, sid, aid in db.execute(
                        "SELECT snapshot_id,scan_id,assessment_id FROM report_snapshots" + where, values,
                    ):
                        saved = self._load(db, sid, aid, rid)
                        if saved is None:
                            raise ReportV2StoreError("storage_unavailable")
                        snapshot, artifacts, _ = saved
                        document = strict_json(artifacts["json"])
                        project = next(section["content"]["project"] for section in document["sections"]
                                       if section["authority"] == "scan_facts")
                        governance = next((section["content"] for section in document["sections"]
                                           if section["schema_version"] == REPORT_GOVERNANCE_SNAPSHOT_SCHEMA), None)
                        links = {item["format"]: item["href"] for item in snapshot["artifacts"]}
                        items.append({
                            "snapshot_id": rid, "scan_id": sid, "assessment_id": aid,
                            "schema_version": snapshot["schema_version"], "created_at": snapshot["created_at"],
                            "content_hash": snapshot["content_hash"], "project_name": project.get("name"),
                            "overall_decision": governance["policy_evaluation"]["overall_decision"] if governance else None,
                            "artifact_formats": sorted(links), "download_urls": links,
                        })
        except (OSError, sqlite3.Error, ValueError, KeyError, StopIteration, TypeError) as error:
            raise self._error(error) from error
        items.sort(key=lambda row: (datetime.fromisoformat(row["created_at"]), row["snapshot_id"]), reverse=True)
        total = len(items)
        return {"items": items[offset:offset + limit], "total": total, "limit": limit,
                "offset": offset, "has_more": offset + limit < total}

    def get(self, scan_id: str, assessment_id: str, snapshot_id: str) -> dict | None:
        try:
            db=self._connect(readonly=True)
            if db is None:return None
            with closing(db):
                loaded=self._load(db,scan_id,assessment_id,snapshot_id)
                return loaded[0] if loaded is not None else None
        except (OSError,sqlite3.Error) as error:
            raise self._error(error) from error

    def get_artifact(self, scan_id: str, assessment_id: str, snapshot_id: str, format: str) -> bytes | None:
        if format not in {'html','json'}:raise ReportV2StoreError('invalid_argument')
        try:
            db=self._connect(readonly=True)
            if db is None:return None
            with closing(db):
                loaded=self._load(db,scan_id,assessment_id,snapshot_id)
                return loaded[1][format] if loaded is not None else None
        except (OSError,sqlite3.Error) as error:
            raise self._error(error) from error
