"""Source registry, evidence archive, and idempotent change detection."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import html
import json
import os
import re
import stat
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

REGISTRY_SCHEMA_VERSION = "critical-minerals-radar.source-registry.v1"
FETCH_SCHEMA_VERSION = "critical-minerals-radar.source-fetch.v1"
CANDIDATE_SCHEMA_VERSION = "critical-minerals-radar.candidate-event.v1"

REGISTRY_FIELDS = (
    "source_id",
    "project_id",
    "source_type",
    "owner",
    "url",
    "refresh_cadence",
    "parser_strategy",
    "reliability",
    "active",
)

SOURCE_TYPES = {
    "federal_dashboard",
    "agency_page",
    "company_project_page",
    "company_newsroom",
    "filing_feed",
    "technical_report",
    "permit_page",
    "local_news",
}
REFRESH_CADENCES = {"daily", "weekly", "monthly", "event_driven"}
PARSER_STRATEGIES = {"html", "rss", "pdf", "sec", "sedar", "manual_review", "doj_metadata"}
SOURCE_ID_PATTERN = re.compile(r"^src-[a-f0-9]{16}$")
PROJECT_ID_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DEFAULT_USER_AGENT = "CriticalMineralsRadar/0.2 (+https://github.com/brentdec/critical_minerals_radar)"
MAX_SOURCE_BYTES = 10 * 1024 * 1024
HERMOSA_SOURCE_ID = "src-2cd703b1f0c8037b"
HERMOSA_REDIRECT_CHAIN = (
    "https://south32hermosa.com/en_US/",
    "https://south32hermosa.com/en_US",
    "https://www.south32hermosa.com/en_US",
    "https://www.south32hermosa.com/en_us",
)
HERMOSA_MARKERS = ("hermosa", "south32", "zinc", "manganese")
STIBNITE_DOJ_URL = (
    "https://www.justice.gov/api/v1/press_releases.json?"
    "parameters%5Btitle%5D=%22Idaho%20Gold%20Mine%22&fields=date,title,url,uuid"
    "&sort=created&direction=DESC&pagesize=20&page=0"
)
STIBNITE_DOJ_SOURCE_ID = "src-c8704b2564ee7379"
STIBNITE_DOJ_MAX_BYTES = 1024 * 1024


class MonitoringError(RuntimeError):
    """Raised when registry, fetch, archive, or candidate integrity fails."""


@dataclass(frozen=True)
class SourceDefinition:
    source_id: str
    project_id: str
    source_type: str
    owner: str
    url: str
    refresh_cadence: str
    parser_strategy: str
    reliability: int
    active: bool


@dataclass(frozen=True)
class FetchedDocument:
    body: bytes
    fetched_at: dt.datetime
    http_status: int
    final_url: str
    content_type: str
    etag: str
    last_modified: str
    redirect_count: int | None = None


@dataclass(frozen=True)
class ObservationOutcome:
    fetch_id: str
    change_kind: str
    candidate_id: str | None
    fetch_created: bool
    candidate_created: bool
    reconciled_candidates: int = 0


class _HermosaRedirectGuard(HTTPRedirectHandler):
    """Permit only the observed canonical HTTPS redirects, before following each hop."""

    def __init__(self) -> None:
        super().__init__()
        self.hops = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if (
            self.hops >= len(HERMOSA_REDIRECT_CHAIN) - 1
            or code != 301
            or req.full_url != HERMOSA_REDIRECT_CHAIN[self.hops]
            or newurl != HERMOSA_REDIRECT_CHAIN[self.hops + 1]
        ):
            raise MonitoringError("Hermosa canonical redirect held.")
        self.hops += 1
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _DOJNoRedirect(HTTPRedirectHandler):
    """Refuse every redirect before a second source HTTP request."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise MonitoringError("Stibnite DOJ redirect held.")


def _stibnite_doj_identity(source: SourceDefinition) -> bool:
    if (
        source.source_id != STIBNITE_DOJ_SOURCE_ID and source.url != STIBNITE_DOJ_URL
        and source.parser_strategy != "doj_metadata"
    ):
        return False
    if (
        source.source_id != STIBNITE_DOJ_SOURCE_ID
        or source.url != STIBNITE_DOJ_URL
        or source.project_id != "stibnite"
        or source.parser_strategy != "doj_metadata"
        or source.source_type != "agency_page"
        or source.owner != "U.S. Department of Justice"
        or source.refresh_cadence != "weekly"
    ):
        raise MonitoringError("Stibnite DOJ source definition held.")
    return True


def _doj_unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key.")
        result[key] = value
    return result


def _doj_reject_constant(value):
    raise ValueError("Nonfinite JSON constant.")


def _stibnite_doj_semantic(
    body: bytes, content_type: str, *, fetched_at: dt.datetime | None = None,
) -> str:
    """Normalize only this title-filtered publication index, not project events."""
    if content_type.partition(";")[0].strip().casefold() != "application/json":
        raise MonitoringError("Stibnite DOJ content type held.")
    if not body or len(body) > STIBNITE_DOJ_MAX_BYTES:
        raise MonitoringError("Stibnite DOJ body size held.")
    try:
        payload = json.loads(
            body.decode("utf-8"), object_pairs_hook=_doj_unique_object, parse_constant=_doj_reject_constant,
        )
        if not isinstance(payload, dict) or set(payload) != {"metadata", "results"}:
            raise ValueError("Invalid result envelope.")
        metadata = payload["metadata"]
        rows = payload["results"]
        if not isinstance(metadata, dict) or not {"responseInfo", "resultset"} <= set(metadata) or (
            set(metadata) - {"responseInfo", "resultset", "executionTime"}
        ):
            raise ValueError("Invalid metadata.")
        if "executionTime" in metadata and (
            type(metadata["executionTime"]) not in {int, float} or not 0 <= metadata["executionTime"] <= 300
        ):
            raise ValueError("Invalid execution time.")
        info, page = metadata["responseInfo"], metadata["resultset"]
        if (
            not isinstance(info, dict) or set(info) != {"status"} or type(info["status"]) is not int
            or info["status"] != 200 or not isinstance(page, dict)
            or set(page) != {"count", "pagesize", "page"}
            or not isinstance(rows, list) or len(rows) > 20
            or type(page["page"]) is not int or page["page"] != 0
            or type(page["pagesize"]) not in {str, int} or str(page["pagesize"]) != "20"
            or type(page["count"]) not in {str, int} or str(page["count"]) != str(len(rows))
        ):
            raise ValueError("Status or pagination held.")
        seen = set()
        seen_urls = set()
        normalized = []
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"date", "title", "url", "uuid"}:
                raise ValueError("Invalid row shape.")
            date, title, url, ident = (row[key] for key in ("date", "title", "url", "uuid"))
            if not all(isinstance(value, str) for value in (date, title, url, ident)):
                raise ValueError("Invalid row field type.")
            if not re.fullmatch(r"[0-9]{10}", date):
                raise ValueError("Invalid publication timestamp.")
            published = dt.datetime.fromtimestamp(int(date), dt.UTC)
            if published < dt.datetime(1994, 1, 1, tzinfo=dt.UTC) or (
                fetched_at is not None and published > _aware_utc(fetched_at)
            ):
                raise ValueError("Publication date outside acquisition window.")
            if len(ident) != 36 or str(uuid.UUID(ident)) != ident or not uuid.UUID(ident).int or ident in seen:
                raise ValueError("Invalid or duplicate publication UUID.")
            seen.add(ident)
            title = html.unescape(title)
            if not 1 <= len(title) <= 500 or title != title.strip() or any(
                ord(char) < 32 or char in "<>" for char in title
            ) or "idaho gold mine" not in title.casefold():
                raise ValueError("Title filter or content held.")
            parsed = urlsplit(url)
            if (
                len(url) > 2048 or parsed.scheme != "https"
                or parsed.netloc not in {"www.justice.gov", "justice.gov"} or parsed.query or parsed.fragment
                or not re.fullmatch(r"/opa/pr/[a-z0-9]+(?:-[a-z0-9]+)*", parsed.path)
                or url != f"https://{parsed.netloc}{parsed.path}"
            ):
                raise ValueError("Original DOJ release URL held.")
            if url in seen_urls:
                raise ValueError("Duplicate original release URL.")
            seen_urls.add(url)
            normalized.append({"date": date, "title": title, "url": url, "uuid": ident})
        normalized.sort(key=lambda row: (row["date"], row["uuid"]), reverse=True)
        return json.dumps(
            {"scope": "DOJ OPA title filter Idaho Gold Mine; page 0 only; metadata, not events",
             "results": normalized},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        )
    except (ValueError, TypeError, KeyError, OverflowError, OSError, RecursionError) as exc:
        raise MonitoringError("Stibnite DOJ metadata identity or shape held.") from exc


class _VisibleTextParser(HTMLParser):
    """Extract stable visible text while ignoring executable and decorative markup."""

    _ignored_tags = {"script", "style", "noscript", "svg", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignored_depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag.casefold() in self._ignored_tags:
            self._ignored_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() in self._ignored_tags and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth:
            cleaned = " ".join(data.split())
            if cleaned:
                self.parts.append(cleaned)


def load_registry(
    registry_path: Path | str,
    *,
    canonical_sources_path: Path | str | None = None,
    canonical_projects_path: Path | str | None = None,
) -> list[SourceDefinition]:
    """Load and validate the monitored-source registry and canonical references."""

    registry = Path(registry_path)
    with registry.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != REGISTRY_FIELDS:
            raise MonitoringError("Source registry columns do not match the v1 contract.")
        raw_rows = list(reader)
    if not raw_rows:
        raise MonitoringError("Source registry has no rows.")

    canonical_sources: dict[str, str] | None = None
    if canonical_sources_path is not None:
        with Path(canonical_sources_path).open(newline="", encoding="utf-8") as handle:
            canonical_sources = {row["source_id"]: row["url"] for row in csv.DictReader(handle)}
    canonical_projects: set[str] | None = None
    if canonical_projects_path is not None:
        with Path(canonical_projects_path).open(newline="", encoding="utf-8") as handle:
            canonical_projects = {row["project_id"] for row in csv.DictReader(handle)}

    seen_sources: set[str] = set()
    definitions: list[SourceDefinition] = []
    for line_number, row in enumerate(raw_rows, start=2):
        cleaned = {key: " ".join((row.get(key) or "").strip().split()) for key in REGISTRY_FIELDS}
        empty = [key for key, value in cleaned.items() if not value]
        if empty:
            raise MonitoringError(f"Registry line {line_number} has empty fields: {empty}.")
        source_id = cleaned["source_id"]
        project_id = cleaned["project_id"]
        if not SOURCE_ID_PATTERN.fullmatch(source_id):
            raise MonitoringError(f"Registry line {line_number} has invalid source_id {source_id!r}.")
        if source_id in seen_sources:
            raise MonitoringError(f"Registry line {line_number} duplicates source_id {source_id!r}.")
        seen_sources.add(source_id)
        if not PROJECT_ID_PATTERN.fullmatch(project_id):
            raise MonitoringError(f"Registry line {line_number} has invalid project_id {project_id!r}.")
        if cleaned["source_type"] not in SOURCE_TYPES:
            raise MonitoringError(f"Registry line {line_number} has unsupported source_type.")
        if cleaned["refresh_cadence"] not in REFRESH_CADENCES:
            raise MonitoringError(f"Registry line {line_number} has unsupported refresh_cadence.")
        if cleaned["parser_strategy"] not in PARSER_STRATEGIES:
            raise MonitoringError(f"Registry line {line_number} has unsupported parser_strategy.")
        try:
            reliability = int(cleaned["reliability"])
        except ValueError as exc:
            raise MonitoringError(f"Registry line {line_number} reliability must be an integer.") from exc
        if reliability not in {1, 2, 3, 4, 5}:
            raise MonitoringError(f"Registry line {line_number} reliability must be between 1 and 5.")
        active_value = cleaned["active"].casefold()
        if active_value not in {"true", "false"}:
            raise MonitoringError(f"Registry line {line_number} active must be true or false.")
        if canonical_sources is not None:
            canonical_url = canonical_sources.get(source_id)
            if canonical_url is not None and canonical_url != cleaned["url"]:
                raise MonitoringError(f"Registry source {source_id!r} does not match the canonical source URL.")
            derived_source_id = f"src-{_sha256(cleaned['url'].encode('utf-8'))[:16]}"
            if canonical_url is None and source_id != derived_source_id:
                raise MonitoringError(f"Registry source {source_id!r} is not a valid URL-derived identity.")
        if canonical_projects is not None and project_id not in canonical_projects:
            raise MonitoringError(f"Registry project {project_id!r} is not canonical.")
        definitions.append(
            SourceDefinition(
                source_id=source_id,
                project_id=project_id,
                source_type=cleaned["source_type"],
                owner=cleaned["owner"],
                url=cleaned["url"],
                refresh_cadence=cleaned["refresh_cadence"],
                parser_strategy=cleaned["parser_strategy"],
                reliability=reliability,
                active=active_value == "true",
            )
        )
    return sorted(definitions, key=lambda item: item.source_id)


def fetch_document(
    source: SourceDefinition,
    *,
    fetched_at: dt.datetime | None = None,
    timeout: float = 30.0,
    user_agent: str = DEFAULT_USER_AGENT,
) -> FetchedDocument:
    """Fetch one document and retain the exact response bytes and core headers."""

    guard = None
    doj_guard = _stibnite_doj_identity(source)
    open_response = urlopen
    if doj_guard:
        if type(timeout) not in {float, int} or not 0 < timeout <= 30:
            raise MonitoringError("Stibnite DOJ timeout held.")
        open_response = build_opener(_DOJNoRedirect()).open
    if source.source_id == HERMOSA_SOURCE_ID:
        if (
            source.project_id != "hermosa"
            or source.parser_strategy != "html"
            or source.url != HERMOSA_REDIRECT_CHAIN[0]
        ):
            raise MonitoringError("Hermosa canonical source definition held.")
        guard = _HermosaRedirectGuard()
        open_response = build_opener(guard).open

    request = Request(
        source.url,
        headers={
            "User-Agent": user_agent,
            "Accept": "application/json" if doj_guard else (
                "text/html,application/xhtml+xml,application/pdf,application/json;q=0.9,*/*;q=0.8"
            ),
        },
    )
    try:
        with open_response(request, timeout=timeout) as response:
            if guard is not None and (
                guard.hops != len(HERMOSA_REDIRECT_CHAIN) - 1
                or int(response.status) != 200
                or str(response.url) != HERMOSA_REDIRECT_CHAIN[-1]
            ):
                raise MonitoringError("Hermosa canonical response held.")
            if doj_guard and (
                int(response.status) != 200 or str(response.url) != STIBNITE_DOJ_URL
                or response.headers.get("Content-Type", "").partition(";")[0].strip().casefold()
                != "application/json"
            ):
                raise MonitoringError("Stibnite DOJ response held.")
            body = response.read((STIBNITE_DOJ_MAX_BYTES if doj_guard else MAX_SOURCE_BYTES) + 1)
            if doj_guard:
                fetched_at = _aware_utc(fetched_at)
                _stibnite_doj_semantic(body, response.headers.get("Content-Type", ""), fetched_at=fetched_at)
            if len(body) > MAX_SOURCE_BYTES:
                raise MonitoringError(f"Source {source.source_id} exceeds the {MAX_SOURCE_BYTES}-byte limit.")
            headers = response.headers
            if guard is not None:
                content_type = headers.get("Content-Type", "")
                if content_type.partition(";")[0].strip().casefold() != "text/html":
                    raise MonitoringError("Hermosa canonical content type held.")
                visible = semantic_content(body, content_type).casefold()
                if not all(re.search(r"\b" + marker + r"\b", visible) for marker in HERMOSA_MARKERS):
                    raise MonitoringError("Hermosa canonical content identity held.")
            return FetchedDocument(
                body=body,
                fetched_at=_aware_utc(fetched_at),
                http_status=int(response.status),
                final_url=str(response.url),
                content_type=headers.get("Content-Type", "application/octet-stream"),
                etag=headers.get("ETag", ""),
                last_modified=headers.get("Last-Modified", ""),
                redirect_count=0 if doj_guard else None,
            )
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        if doj_guard:
            raise MonitoringError("Stibnite DOJ fetch failed.") from exc
        raise MonitoringError(f"Fetch failed for {source.source_id}: {exc}") from exc


@contextmanager
def _source_writer_lease(state: Path, source: SourceDefinition):
    """One nonblocking POSIX file lease; deployment must verify shared-storage locking."""
    if not SOURCE_ID_PATTERN.fullmatch(source.source_id):
        raise MonitoringError("Source writer identity held.")
    try:
        import fcntl  # POSIX-only writer; unsupported platforms must fail closed.
    except ImportError as exc:
        raise MonitoringError("Source writer lease unavailable.") from exc
    directory = state / "writer_leases"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        if directory.is_symlink():
            raise MonitoringError("Source writer lease directory held.")
        fd = os.open(directory / source.source_id, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError as exc:
        raise MonitoringError("Source writer lease access held.") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise MonitoringError("Source writer lease type held.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise MonitoringError("Source writer already active.") from exc
        yield
    finally:
        os.close(fd)


def _candidate_for_receipts(source, prior, current):
    evidence_keys = ("fetch_id", "archive_path", "content_sha256", "semantic_sha256")
    previous_semantic = prior["semantic_sha256"]
    semantic_sha256 = current["semantic_sha256"]
    candidate_id = "candidate-" + _record_hash(source.source_id, previous_semantic, semantic_sha256)[:24]
    return {
        "schema_version": CANDIDATE_SCHEMA_VERSION,
        "candidate_id": candidate_id,
        "project_id": source.project_id,
        "source_id": source.source_id,
        "detected_at": current["fetched_at"],
        "status": "pending_analyst_review",
        "change_summary": (
            "DOJ title-filtered publication index changed; verify original releases before classification."
            if _stibnite_doj_identity(source) else "Visible source content changed; analyst classification is required."
        ),
        "source": {
            "url": source.url,
            "owner": source.owner,
            "source_type": source.source_type,
            "reliability": source.reliability,
        },
        "evidence": {
            **{f"previous_{key}": prior[key] for key in evidence_keys},
            **{f"current_{key}": current[key] for key in evidence_keys},
        },
    }


MAX_SOURCE_RECEIPTS = 4096
MAX_RECEIPT_BYTES = 64 * 1024


def _read_bounded_receipt_bytes(path):
    """Read only no-follow regular receipt leaves, under a fixed cap."""
    absolute = Path(path).absolute()
    if ".." in absolute.parts or not all(hasattr(os, flag) for flag in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK")):
        raise MonitoringError("Source receipt safe access unavailable.")
    directory_fd = None
    leaf_fd = None
    try:
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        directory_fd = os.open(absolute.anchor, directory_flags)
        for part in absolute.parts[1:-1]:
            child = os.open(part, directory_flags, dir_fd=directory_fd)
            os.close(directory_fd)
            directory_fd = child
        leaf_fd = os.open(
            absolute.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd,
        )
        metadata = os.fstat(leaf_fd)
        if not stat.S_ISREG(metadata.st_mode) or not 1 <= metadata.st_size <= MAX_RECEIPT_BYTES:
            raise MonitoringError("Source receipt type or size held.")
        with os.fdopen(leaf_fd, "rb", buffering=0, closefd=False) as handle:
            raw = handle.read(MAX_RECEIPT_BYTES + 1)
        if len(raw) != metadata.st_size or len(raw) > MAX_RECEIPT_BYTES:
            raise MonitoringError("Source receipt size changed during read.")
        return raw
    except (OSError, NotImplementedError) as exc:
        raise MonitoringError("Source receipt safe access held.") from exc
    finally:
        if leaf_fd is not None:
            os.close(leaf_fd)
        if directory_fd is not None:
            os.close(directory_fd)


def _decode_receipt_record(raw):
    try:
        payload = json.loads(raw, object_pairs_hook=_doj_unique_object, parse_constant=_doj_reject_constant)
    except ValueError as exc:
        raise MonitoringError("Source receipt unreadable.") from exc
    if not isinstance(payload, dict):
        raise MonitoringError("Source receipt format held.")
    return payload


def _read_receipt_record(path):
    return _decode_receipt_record(_read_bounded_receipt_bytes(path))


def _source_receipt_chain(state, source):
    directory = state / "fetches" / source.source_id
    if directory.is_symlink():
        raise MonitoringError("Source receipt directory held.")
    rows = []
    for path in directory.glob("fetch-*.json"):
        if len(rows) >= MAX_SOURCE_RECEIPTS:
            raise MonitoringError("Source receipt reconciliation bound exceeded.")
        if not re.fullmatch(r"fetch-[0-9a-f]{24}\.json", path.name):
            raise MonitoringError("Source receipt filename held.")
        row = _read_receipt_record(path)
        try:
            if _stibnite_doj_identity(source):
                _doj_archived_identity(row, path, state, {source.source_id: source})
            timestamp = _timestamp(dt.datetime.fromisoformat(row["fetched_at"]))
            exact = row["content_sha256"]
            semantic = row["semantic_sha256"]
            if not isinstance(row["content_type"], str):
                raise MonitoringError("Source receipt media type held.")
            extension = "json" if _stibnite_doj_identity(source) else _archive_extension(row["content_type"])
            expected = "fetch-" + _record_hash(source.source_id, timestamp, exact)[:24]
            if (
                row["schema_version"] != FETCH_SCHEMA_VERSION or row["status"] != "success"
                or row["source_id"] != source.source_id or row["project_id"] != source.project_id
                or row["requested_url"] != source.url or row["fetched_at"] != timestamp
                or not re.fullmatch(r"[0-9a-f]{64}", exact) or not re.fullmatch(r"[0-9a-f]{64}", semantic)
                or row["fetch_id"] != expected or path.name != expected + ".json"
                or row["archive_path"] != f"{source.source_id}/{exact}.{extension}"
                or type(row["http_status"]) is not int or not 200 <= row["http_status"] < 300
                or type(row["content_length"]) is not int or not 0 <= row["content_length"] <= MAX_SOURCE_BYTES
            ):
                raise MonitoringError("Source receipt identity held.")
        except (KeyError, TypeError, ValueError) as exc:
            raise MonitoringError("Source receipt shape held.") from exc
        rows.append(row)
    rows.sort(key=lambda row: row["fetched_at"])
    prior = None
    for row in rows:
        expected_kind = "baseline" if prior is None else (
            "unchanged" if prior["semantic_sha256"] == row["semantic_sha256"] else "changed"
        )
        if (
            prior is not None and prior["fetched_at"] >= row["fetched_at"]
            or row.get("previous_fetch_id") != (prior["fetch_id"] if prior else "")
            or row.get("previous_semantic_sha256") != (prior["semantic_sha256"] if prior else "")
            or row.get("change_kind") != expected_kind
            or row.get("exact_content_changed") is not bool(prior and prior["content_sha256"] != row["content_sha256"])
        ):
            raise MonitoringError("Source receipt chain held.")
        prior = row
    return rows


def _verify_reconciliation_body(archive, source, row):
    if _stibnite_doj_identity(source):
        body = _read_doj_archive(archive, row["content_sha256"], expected_length=row["content_length"])
        if (
            type(row.get("redirect_count")) is not int or row["redirect_count"] != 0
            or row.get("final_url") != source.url
        ):
            raise MonitoringError("DOJ receipt identity held.")
    else:
        path = archive / row["archive_path"]
        if (
            path.parent.is_symlink() or path.is_symlink() or not path.is_file()
            or path.stat().st_size != row["content_length"]
        ):
            raise MonitoringError("Source archive size or type held.")
        body = path.read_bytes()
        if len(body) != row["content_length"] or _sha256(body) != row["content_sha256"]:
            raise MonitoringError("Source archive checksum held.")
    semantic = semantic_content(
        body, row["content_type"], source_id=source.source_id,
        fetched_at=dt.datetime.fromisoformat(row["fetched_at"]),
    )
    if _sha256(semantic.encode("utf-8")) != row["semantic_sha256"]:
        raise MonitoringError("Source semantic archive checksum held.")


def _reconcile_source_candidates(state, archive, source, *, repair):
    """Deterministically recover missing candidates; audit mode never writes."""
    rows = _source_receipt_chain(state, source)
    expected = {}
    repaired = 0
    for prior, current in zip(rows, rows[1:], strict=False):
        if current["change_kind"] != "changed":
            continue
        candidate = _candidate_for_receipts(source, prior, current)
        candidate_id = candidate["candidate_id"]
        if candidate_id in expected:
            continue  # Preserve the first exact candidate for each semantic transition.
        expected[candidate_id] = candidate
        path = state / "candidates" / f"{candidate_id}.json"
        if path.exists() or path.is_symlink():
            if _read_bounded_receipt_bytes(path) != _json_bytes(candidate):
                raise MonitoringError("Source candidate identity held.")
            continue
        if not repair:
            raise MonitoringError("Source candidate missing for committed receipt.")
        decision_path = state / "decisions" / f"{candidate_id}.json"
        if decision_path.exists() or decision_path.is_symlink():
            raise MonitoringError("Missing source candidate has an existing decision; operator review required.")
        _verify_reconciliation_body(archive, source, prior)
        _verify_reconciliation_body(archive, source, current)
        repaired += int(_write_immutable_json(path, candidate))
    return rows, expected, repaired


def candidate_projection_snapshot(definitions, *, state_root):
    """Read-only receipt/candidate pairing fingerprint for a sealed bootstrap snapshot.

    This is independent of source coverage: an intentionally new monitor may not
    yet have receipts. Existing archived body integrity and external custody
    remain separate checks performed by the controlling workflow.
    """
    state = Path(state_root)
    fetches = state / "fetches"
    candidates = state / "candidates"
    if fetches.is_symlink() or candidates.is_symlink():
        raise MonitoringError("Projection snapshot directory held.")
    expected_receipts = {}
    expected_candidates = {}
    contents = []
    for source in sorted(definitions, key=lambda item: item.source_id):
        rows, expected, _ = _reconcile_source_candidates(state, Path(), source, repair=False)
        for row in rows:
            expected_receipts[f"{source.source_id}/{row['fetch_id']}.json"] = row
        for candidate_id, candidate in expected.items():
            expected_candidates[f"{candidate_id}.json"] = candidate
        contents.append({"definition": asdict(source), "receipts": rows, "candidates": expected})
    actual_receipts = set()
    exact_files = []
    total_bytes = 0
    for path in fetches.glob("*/fetch-*.json"):
        relative = path.relative_to(fetches).as_posix()
        if relative not in expected_receipts or relative in actual_receipts:
            raise MonitoringError("Projection contains an unbound receipt.")
        actual_receipts.add(relative)
        raw = _read_bounded_receipt_bytes(path)
        if _json_bytes(_decode_receipt_record(raw)) != _json_bytes(expected_receipts[relative]):
            raise MonitoringError("Projection receipt changed during inventory.")
        total_bytes += len(raw)
        if total_bytes > 64 * 1024 * 1024:
            raise MonitoringError("Projection byte bound exceeded.")
        exact_files.append((path.relative_to(state).as_posix(), _sha256(raw)))
    actual_candidates = set()
    for path in candidates.glob("candidate-*.json"):
        if path.name not in expected_candidates or path.name in actual_candidates:
            raise MonitoringError("Projection contains an unbound candidate.")
        actual_candidates.add(path.name)
        raw = _read_bounded_receipt_bytes(path)
        if raw != _json_bytes(expected_candidates[path.name]):
            raise MonitoringError("Projection candidate changed during inventory.")
        total_bytes += len(raw)
        if total_bytes > 64 * 1024 * 1024:
            raise MonitoringError("Projection byte bound exceeded.")
        exact_files.append((path.relative_to(state).as_posix(), _sha256(raw)))
    if actual_receipts != set(expected_receipts) or actual_candidates != set(expected_candidates):
        raise MonitoringError("Projection receipt and candidate snapshot held.")
    return _sha256(_json_bytes({"records": contents, "exact_files": sorted(exact_files)}))


def _observation_hashes(source, document):
    if type(document.http_status) is not int or not 200 <= document.http_status < 300 or (
        len(document.body) > MAX_SOURCE_BYTES
    ):
        raise MonitoringError("Source observation status or length held.")
    exact_sha256 = _sha256(document.body)
    doj_guard = _stibnite_doj_identity(source)
    if doj_guard and (
        type(document.http_status) is not int or document.http_status != 200
        or document.final_url != STIBNITE_DOJ_URL
        or type(document.redirect_count) is not int or document.redirect_count != 0
    ):
        raise MonitoringError("Stibnite DOJ observation identity held.")
    semantic_text = semantic_content(
        document.body, document.content_type, source_id=source.source_id, fetched_at=document.fetched_at,
    )
    semantic_sha256 = _sha256(semantic_text.encode("utf-8"))
    return exact_sha256, semantic_sha256, semantic_text, doj_guard


def record_observation(
    source: SourceDefinition,
    document: FetchedDocument,
    *,
    state_root: Path | str,
    archive_root: Path | str,
) -> ObservationOutcome:
    """Serialize recovery and acquisition persistence for one source."""
    _observation_hashes(source, document)
    state, archive = Path(state_root), Path(archive_root)
    with _source_writer_lease(state, source):
        rows, expected, repaired = _reconcile_source_candidates(state, archive, source, repair=True)
        return _record_observation(source, document, state, archive, rows, expected, repaired)


def _record_observation(source, document, state, archive, rows, expected, repaired):
    """Persist one reconciled observation, with the receipt preceding its candidate."""
    exact_sha256, semantic_sha256, semantic_text, doj_guard = _observation_hashes(source, document)
    fetched_at = _timestamp(document.fetched_at)
    fetch_id = f"fetch-{_record_hash(source.source_id, fetched_at, exact_sha256)[:24]}"
    extension = "json" if doj_guard else _archive_extension(document.content_type)
    archive_relative = Path(source.source_id) / f"{exact_sha256}.{extension}"
    archive_path = archive / archive_relative
    existing = next((index for index, row in enumerate(rows) if row["fetch_id"] == fetch_id), None)
    if existing is None:
        if len(rows) >= MAX_SOURCE_RECEIPTS:
            raise MonitoringError("Source receipt reconciliation bound exceeded.")
        if rows and fetched_at <= rows[-1]["fetched_at"]:
            raise MonitoringError("Source conflicting or out-of-order observation held.")
        prior = rows[-1] if rows else None
    else:
        prior = rows[existing - 1] if existing else None
    if prior is not None:
        _verify_reconciliation_body(archive, source, prior)
    if doj_guard:
        _write_doj_archive(archive, exact_sha256, document.body)
    else:
        _write_immutable_bytes(archive_path, document.body)

    previous_semantic = str(prior.get("semantic_sha256", "")) if prior else ""
    if prior is None:
        change_kind = "baseline"
    elif previous_semantic == semantic_sha256:
        change_kind = "unchanged"
    else:
        change_kind = "changed"

    fetch_record: dict[str, Any] = {
        "schema_version": FETCH_SCHEMA_VERSION,
        "fetch_id": fetch_id,
        "source_id": source.source_id,
        "project_id": source.project_id,
        "fetched_at": fetched_at,
        "status": "success",
        "http_status": document.http_status,
        "requested_url": source.url,
        "final_url": document.final_url,
        "content_type": document.content_type,
        "content_length": len(document.body),
        "content_sha256": exact_sha256,
        "semantic_sha256": semantic_sha256,
        "semantic_character_count": len(semantic_text),
        "etag": document.etag,
        "last_modified": document.last_modified,
        "archive_path": archive_relative.as_posix(),
        "previous_fetch_id": prior.get("fetch_id", "") if prior else "",
        "previous_semantic_sha256": previous_semantic,
        "exact_content_changed": bool(prior and prior.get("content_sha256") != exact_sha256),
        "change_kind": change_kind,
    }
    if doj_guard:
        fetch_record["redirect_count"] = 0
    fetch_path = state / "fetches" / source.source_id / f"{fetch_id}.json"
    fetch_created = _write_immutable_json(fetch_path, fetch_record)

    candidate_id: str | None = None
    candidate_created = False
    if change_kind == "changed" and prior is not None:
        candidate = _candidate_for_receipts(source, prior, fetch_record)
        candidate_id = candidate["candidate_id"]
        if candidate_id not in expected:
            candidate_path = state / "candidates" / f"{candidate_id}.json"
            candidate_created = _write_immutable_json(candidate_path, candidate)

    return ObservationOutcome(
        fetch_id=fetch_id,
        change_kind=change_kind,
        candidate_id=candidate_id,
        fetch_created=fetch_created,
        candidate_created=candidate_created,
        reconciled_candidates=repaired,
    )


def monitor_registry(
    definitions: list[SourceDefinition],
    *,
    state_root: Path | str,
    archive_root: Path | str,
    source_ids: set[str] | None = None,
    timeout: float = 30.0,
    fetched_at: dt.datetime | None = None,
    fetcher: Callable[..., FetchedDocument] = fetch_document,
) -> dict[str, Any]:
    """Fetch active registry sources while isolating per-source failures."""

    run_time = _aware_utc(fetched_at)
    selected = [
        source
        for source in definitions
        if source.active and (source_ids is None or source.source_id in source_ids)
    ]
    unknown = sorted((source_ids or set()) - {source.source_id for source in definitions})
    if unknown:
        raise MonitoringError(f"Unknown requested source IDs: {unknown}.")
    observations: list[dict[str, Any]] = []
    for source in selected:
        repaired = 0
        try:
            state, archive = Path(state_root), Path(archive_root)
            with _source_writer_lease(state, source):
                rows, expected, repaired = _reconcile_source_candidates(state, archive, source, repair=True)
                document = fetcher(source, fetched_at=run_time, timeout=timeout)
                outcome = _record_observation(source, document, state, archive, rows, expected, repaired)
            observations.append({"source_id": source.source_id, **asdict(outcome), "error": ""})
        except MonitoringError as exc:
            error_message = str(exc)
            error_id = f"error-{_record_hash(source.source_id, _timestamp(run_time), error_message)[:24]}"
            error_record = {
                "schema_version": FETCH_SCHEMA_VERSION,
                "fetch_id": error_id,
                "source_id": source.source_id,
                "project_id": source.project_id,
                "fetched_at": _timestamp(run_time),
                "status": "error",
                "requested_url": source.url,
                "error": error_message,
            }
            error_created = _write_immutable_json(
                Path(state_root) / "fetch_errors" / source.source_id / f"{error_id}.json",
                error_record,
            )
            observations.append(
                {
                    "source_id": source.source_id,
                    "fetch_id": error_id,
                    "change_kind": "error",
                    "candidate_id": None,
                    "fetch_created": error_created,
                    "candidate_created": False,
                    "reconciled_candidates": repaired,
                    "error": error_message,
                }
            )
    return {
        "schema_version": REGISTRY_SCHEMA_VERSION,
        "run_at": _timestamp(run_time),
        "sources_selected": len(selected),
        "successful": sum(not row["error"] for row in observations),
        "errors": sum(bool(row["error"]) for row in observations),
        "baseline": sum(row["change_kind"] == "baseline" for row in observations),
        "unchanged": sum(row["change_kind"] == "unchanged" for row in observations),
        "changed": sum(row["change_kind"] == "changed" for row in observations),
        "candidates_created": sum(bool(row["candidate_created"]) for row in observations),
        "reconciled_candidates": sum(row["reconciled_candidates"] for row in observations),
        "observations": observations,
    }


def load_candidate(state_root: Path | str, candidate_id: str) -> dict[str, Any]:
    path = Path(state_root) / "candidates" / f"{candidate_id}.json"
    if not path.is_file():
        raise MonitoringError(f"Candidate {candidate_id!r} does not exist.")
    candidate = json.loads(path.read_text(encoding="utf-8"))
    if candidate.get("schema_version") != CANDIDATE_SCHEMA_VERSION:
        raise MonitoringError(f"Candidate {candidate_id!r} has an unsupported schema.")
    return candidate


def verify_evidence(candidate: dict[str, Any], archive_root: Path | str) -> None:
    """Verify both content-addressed evidence files bound to one candidate."""

    archive = Path(archive_root)
    evidence = candidate.get("evidence") or {}
    for label in ("previous", "current"):
        relative = str(evidence.get(f"{label}_archive_path", ""))
        expected = str(evidence.get(f"{label}_content_sha256", ""))
        source = candidate.get("source")
        is_doj_candidate = (
            candidate.get("source_id") == STIBNITE_DOJ_SOURCE_ID
            or relative.startswith(f"{STIBNITE_DOJ_SOURCE_ID}/")
            or (isinstance(source, dict) and source.get("url") == STIBNITE_DOJ_URL)
        )
        if is_doj_candidate:
            filename = _doj_archive_filename(expected)
            if (
                candidate.get("source_id") != STIBNITE_DOJ_SOURCE_ID
                or relative != f"{STIBNITE_DOJ_SOURCE_ID}/{filename}"
            ):
                raise MonitoringError("DOJ candidate archive identity held.")
            _read_doj_archive(archive, expected)
            continue
        path = archive / relative
        if not relative or not path.is_file():
            raise MonitoringError(f"Candidate evidence file is missing: {relative!r}.")
        if _sha256(path.read_bytes()) != expected:
            raise MonitoringError(f"Candidate evidence checksum failed: {relative}.")


@contextmanager
def _doj_archive_directory(archive: Path, *, create: bool = False):
    """Open each real archive directory using no-follow descriptor-relative access."""
    directory = (archive / STIBNITE_DOJ_SOURCE_ID).absolute()
    if ".." in directory.parts or not all(
        hasattr(os, name) for name in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK")
    ) or os.open not in os.supports_dir_fd or os.mkdir not in os.supports_dir_fd:
        raise MonitoringError("DOJ safe archive access unavailable.")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = None
    try:
        fd = os.open(directory.anchor, flags)
        for part in directory.parts[1:]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    except (OSError, NotImplementedError) as exc:
        raise MonitoringError("DOJ safe archive access held.") from exc
    finally:
        if fd is not None:
            os.close(fd)


def _doj_archive_filename(content_sha: str) -> str:
    if not isinstance(content_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", content_sha):
        raise MonitoringError("DOJ archive digest held.")
    return f"{content_sha}.json"


def _read_doj_leaf(directory_fd: int, filename: str, expected_length: int | None = None) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(filename, flags, dir_fd=directory_fd)
    try:
        metadata = os.fstat(fd)
        if (
            not stat.S_ISREG(metadata.st_mode) or not 1 <= metadata.st_size <= STIBNITE_DOJ_MAX_BYTES
            or (expected_length is not None and metadata.st_size != expected_length)
        ):
            raise MonitoringError("DOJ archive file type or size held.")
        with os.fdopen(fd, "rb", buffering=0, closefd=False) as handle:
            body = handle.read(metadata.st_size + 1)
        if len(body) != metadata.st_size:
            raise MonitoringError("DOJ archive size changed during read.")
        return body
    finally:
        os.close(fd)


def _read_doj_archive(archive: Path, content_sha: str, *, expected_length: int | None = None) -> bytes:
    filename = _doj_archive_filename(content_sha)
    with _doj_archive_directory(archive) as directory_fd:
        body = _read_doj_leaf(directory_fd, filename, expected_length)
    if _sha256(body) != content_sha:
        raise MonitoringError("DOJ archive checksum held.")
    return body


def _write_doj_archive(archive: Path, content_sha: str, body: bytes) -> None:
    filename = _doj_archive_filename(content_sha)
    if not 1 <= len(body) <= STIBNITE_DOJ_MAX_BYTES or _sha256(body) != content_sha:
        raise MonitoringError("DOJ proposed archive held.")
    with _doj_archive_directory(archive, create=True) as directory_fd:
        _publish_immutable_leaf(directory_fd, filename, body, _read_doj_leaf)



def _doj_archived_identity(
    payload: dict[str, Any], receipt_path: Path, state: Path, registered: dict[str, SourceDefinition],
) -> dt.datetime:
    """Check the exact DOJ receipt identity before permitting an archive read."""
    source_id = payload.get("source_id")
    content_sha = payload.get("content_sha256")
    content_type = payload.get("content_type")
    fetched_at = payload.get("fetched_at")
    length = payload.get("content_length")
    if (
        source_id != STIBNITE_DOJ_SOURCE_ID
        or source_id not in registered or not _stibnite_doj_identity(registered[source_id])
        or payload.get("project_id") != "stibnite"
        or type(payload.get("http_status")) is not int or payload["http_status"] != 200
        or payload.get("requested_url") != STIBNITE_DOJ_URL
        or payload.get("final_url") != STIBNITE_DOJ_URL
        or type(payload.get("redirect_count")) is not int or payload["redirect_count"] != 0
        or not isinstance(content_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", content_sha)
        or not isinstance(content_type, str)
        or content_type.partition(";")[0].strip().casefold() != "application/json"
        or type(length) is not int or not 1 <= length <= STIBNITE_DOJ_MAX_BYTES
        or not isinstance(fetched_at, str)
    ):
        raise MonitoringError("DOJ archived identity held.")
    observed_at = dt.datetime.fromisoformat(fetched_at)
    if observed_at.tzinfo is None or _timestamp(observed_at) != fetched_at:
        raise MonitoringError("DOJ archived timestamp held.")
    expected_id = f"fetch-{_record_hash(source_id, fetched_at, content_sha)[:24]}"
    expected_archive = f"{source_id}/{content_sha}.json"
    if (
        payload.get("fetch_id") != expected_id
        or receipt_path != state / "fetches" / source_id / f"{expected_id}.json"
        or payload.get("archive_path") != expected_archive
    ):
        raise MonitoringError("DOJ archived receipt binding held.")
    return observed_at


def audit_monitoring_state(
    definitions: list[SourceDefinition],
    *,
    state_root: Path | str,
    archive_root: Path | str,
) -> dict[str, Any]:
    """Audit registry coverage, immutable fetch keys, candidates, and archives."""

    state = Path(state_root)
    archive = Path(archive_root)
    registered = {source.source_id: source for source in definitions if source.active}
    fetch_records: list[dict[str, Any]] = []
    audit_errors: list[str] = []
    seen_fetch_ids: set[str] = set()
    for path in sorted((state / "fetches").glob("*/fetch-*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        fetch_id = str(payload.get("fetch_id", ""))
        source_id = str(payload.get("source_id", ""))
        if payload.get("schema_version") != FETCH_SCHEMA_VERSION or payload.get("status") != "success":
            audit_errors.append(f"invalid_fetch_record:{path.relative_to(state)}")
            continue
        if fetch_id in seen_fetch_ids:
            audit_errors.append(f"duplicate_fetch_id:{fetch_id}")
        seen_fetch_ids.add(fetch_id)
        if source_id not in registered:
            audit_errors.append(f"unregistered_fetch_source:{source_id}")
        observed_at = None
        is_doj_receipt = (
            source_id == STIBNITE_DOJ_SOURCE_ID or path.parent.name == STIBNITE_DOJ_SOURCE_ID
            or payload.get("requested_url") == STIBNITE_DOJ_URL
            or payload.get("final_url") == STIBNITE_DOJ_URL
        )
        if is_doj_receipt:
            try:
                observed_at = _doj_archived_identity(payload, path, state, registered)
            except (MonitoringError, ValueError, OverflowError):
                audit_errors.append(f"semantic_invalid:{fetch_id}")
                fetch_records.append(payload)
                continue
        if is_doj_receipt:
            try:
                body = _read_doj_archive(
                    archive, payload["content_sha256"], expected_length=payload["content_length"],
                )
                semantic = semantic_content(
                    body, payload["content_type"], source_id=source_id, fetched_at=observed_at,
                )
                if _sha256(semantic.encode("utf-8")) != payload.get("semantic_sha256"):
                    audit_errors.append(f"semantic_checksum:{fetch_id}")
            except (MonitoringError, ValueError):
                audit_errors.append(f"semantic_invalid:{fetch_id}")
        else:
            archive_path = archive / str(payload.get("archive_path", ""))
            if not archive_path.is_file():
                audit_errors.append(f"missing_archive:{fetch_id}")
            else:
                body = archive_path.read_bytes()
                if _sha256(body) != payload.get("content_sha256"):
                    audit_errors.append(f"archive_checksum:{fetch_id}")
                try:
                    semantic = semantic_content(
                        body, str(payload.get("content_type", "")), source_id=source_id, fetched_at=observed_at,
                    )
                    if _sha256(semantic.encode("utf-8")) != payload.get("semantic_sha256"):
                        audit_errors.append(f"semantic_checksum:{fetch_id}")
                except (MonitoringError, ValueError):
                    audit_errors.append(f"semantic_invalid:{fetch_id}")
        fetch_records.append(payload)

    candidate_records: list[dict[str, Any]] = []
    seen_candidate_ids: set[str] = set()
    for path in sorted((state / "candidates").glob("candidate-*.json")):
        candidate = json.loads(path.read_text(encoding="utf-8"))
        candidate_id = str(candidate.get("candidate_id", ""))
        if candidate.get("schema_version") != CANDIDATE_SCHEMA_VERSION:
            audit_errors.append(f"invalid_candidate_schema:{candidate_id}")
        if candidate_id in seen_candidate_ids:
            audit_errors.append(f"duplicate_candidate_id:{candidate_id}")
        seen_candidate_ids.add(candidate_id)
        source = registered.get(str(candidate.get("source_id", "")))
        if source is None or source.project_id != candidate.get("project_id"):
            audit_errors.append(f"candidate_reference:{candidate_id}")
        try:
            verify_evidence(candidate, archive)
        except MonitoringError:
            audit_errors.append(f"candidate_evidence:{candidate_id}")
        candidate_records.append(candidate)

    for source in registered.values():
        try:
            _, expected, _ = _reconcile_source_candidates(state, archive, source, repair=False)
            for candidate in candidate_records:
                if candidate.get("source_id") == source.source_id and candidate.get("candidate_id") not in expected:
                    audit_errors.append(f"unexpected_candidate:{source.source_id}")
        except (MonitoringError, OSError, ValueError):
            audit_errors.append(f"source_candidate_reconciliation:{source.source_id}")
    observed_sources = {str(row["source_id"]) for row in fetch_records}
    return {
        "schema_version": REGISTRY_SCHEMA_VERSION,
        "status": "ready" if not audit_errors and observed_sources == set(registered) else "not_ready",
        "active_sources": len(registered),
        "observed_sources": len(observed_sources & set(registered)),
        "source_coverage_rate": (
            len(observed_sources & set(registered)) / len(registered) if registered else 0.0
        ),
        "fetch_records": len(fetch_records),
        "fetch_error_records": len(list((state / "fetch_errors").glob("*/error-*.json"))),
        "archive_files": sum(path.is_file() and not path.name.startswith(".stage-") for path in archive.glob("*/*")),
        "candidate_records": len(candidate_records),
        "audit_errors": audit_errors,
    }


def _latest_successful_fetch(
    state_root: Path,
    source_id: str,
    *,
    before: tuple[str, str],
) -> dict[str, Any] | None:
    fetch_dir = state_root / "fetches" / source_id
    candidates: list[dict[str, Any]] = []
    if not fetch_dir.is_dir():
        return None
    for path in fetch_dir.glob("fetch-*.json"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("status") != "success":
            continue
        key = (str(payload.get("fetched_at", "")), str(payload.get("fetch_id", "")))
        if key[0] < before[0] or (key[0] == before[0] and key[1] != before[1]):
            candidates.append(payload)
    return max(candidates, key=lambda row: (row["fetched_at"], row["fetch_id"])) if candidates else None


def semantic_content(
    body: bytes, content_type: str, *, source_id: str | None = None, fetched_at: dt.datetime | None = None,
) -> str:
    """Extract stable visible text using the same rules as change detection."""

    if source_id == STIBNITE_DOJ_SOURCE_ID:
        return _stibnite_doj_semantic(body, content_type, fetched_at=fetched_at)

    if "html" not in content_type.casefold():
        return body.decode("utf-8", errors="replace").strip()
    parser = _VisibleTextParser()
    parser.feed(body.decode("utf-8", errors="replace"))
    parser.close()
    return "\n".join(parser.parts)


def _archive_extension(content_type: str) -> str:
    lowered = content_type.casefold()
    if "html" in lowered:
        return "html"
    if "json" in lowered:
        return "json"
    if "pdf" in lowered:
        return "pdf"
    if lowered.startswith("text/"):
        return "txt"
    return "bin"


def _read_immutable_leaf(directory_fd, filename, expected_length):
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != expected_length:
            raise MonitoringError("Immutable leaf type or length held.")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return handle.read(expected_length + 1)
    finally:
        os.close(fd)


def _publish_immutable_leaf(directory_fd, filename, payload, read_existing):
    """Publish complete synced bytes atomically, never replace existing evidence."""
    staged = ".stage-" + uuid.uuid4().hex
    fd = os.open(
        staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd,
    )
    try:
        with os.fdopen(fd, "wb", closefd=False) as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(fd)
        try:
            os.link(staged, filename, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
        except FileExistsError:
            if read_existing(directory_fd, filename, len(payload)) != payload:
                raise MonitoringError("Immutable file differs from proposed content.")
            os.fsync(directory_fd)
            return False
        os.fsync(directory_fd)
        return True
    finally:
        os.close(fd)
        os.unlink(staged, dir_fd=directory_fd)


def _write_immutable_bytes(path: Path, payload: bytes) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            return _publish_immutable_leaf(directory_fd, path.name, payload, _read_immutable_leaf)
        finally:
            os.close(directory_fd)
    except OSError as exc:
        raise MonitoringError("Immutable file publication held.") from exc


def _write_immutable_json(path: Path, payload: dict[str, Any]) -> bool:
    return _write_immutable_bytes(path, _json_bytes(payload))


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _record_hash(*parts: str) -> str:
    return _sha256("\x1f".join(parts).encode("utf-8"))


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _aware_utc(value: dt.datetime | None) -> dt.datetime:
    resolved = value or dt.datetime.now(dt.UTC)
    if resolved.tzinfo is None:
        raise MonitoringError("Timestamps must be timezone-aware.")
    return resolved.astimezone(dt.UTC).replace(microsecond=0)


def _timestamp(value: dt.datetime) -> str:
    return _aware_utc(value).isoformat().replace("+00:00", "Z")
