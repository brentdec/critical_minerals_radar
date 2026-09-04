"""Deterministic normalization and immutable snapshot support.

The implementation deliberately uses only the Python standard library. The seed
CSV remains source evidence; canonical tables are reproducible projections of it.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

NORMALIZED_SCHEMA_VERSION = "critical-minerals-radar.normalized.v1"
SNAPSHOT_SCHEMA_VERSION = "critical-minerals-radar.snapshot.v1"
QUALITY_SCHEMA_VERSION = "critical-minerals-radar.quality.v1"

SEED_FIELDS = (
    "project_id",
    "project_name",
    "operator",
    "asset_type",
    "country",
    "region",
    "primary_materials",
    "current_stage",
    "stage_confidence",
    "strategic_importance",
    "project_maturity",
    "momentum",
    "capital_strength",
    "bottleneck_impact",
    "overall_priority",
    "key_recent_signal",
    "signal_date",
    "source_url_primary",
    "source_url_secondary",
    "watch_triggers",
    "issue1_angle",
    "confidence",
    "last_checked_at",
)

TABLE_FIELDS: dict[str, tuple[str, ...]] = {
    "projects.csv": (
        "project_id",
        "project_name",
        "operator",
        "asset_type",
        "country",
        "region",
        "current_stage",
        "stage_confidence",
        "strategic_importance",
        "project_maturity",
        "momentum",
        "capital_strength",
        "bottleneck_impact",
        "overall_priority",
        "last_checked_at",
    ),
    "project_materials.csv": ("project_id", "ordinal", "material"),
    "project_signals.csv": (
        "signal_id",
        "project_id",
        "signal_date",
        "summary",
        "issue_angle",
        "confidence",
    ),
    "sources.csv": ("source_id", "url"),
    "project_source_links.csv": ("project_id", "signal_id", "source_id", "source_role"),
    "project_watch_triggers.csv": ("project_id", "ordinal", "trigger"),
}

SNAPSHOT_FIELDS = (
    "snapshot_id",
    "snapshot_date",
    "project_id",
    "stage",
    "scores_json",
    "known_bottlenecks_json",
    "latest_signal_id",
    "row_hash",
)

ASSET_TYPES = {"mine", "processing", "integrated_mine_processing", "recycling", "infrastructure"}
COUNTRIES = {"US", "Canada", "Mexico"}
STAGES = {"exploration", "feasibility", "permitting", "financing", "construction", "production", "restart", "paused"}
CONFIDENCE_VALUES = {"high", "medium", "low"}
PROJECT_ID_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class NormalizationError(ValueError):
    """Raised when seed data violates the canonical contract."""


class SnapshotIntegrityError(RuntimeError):
    """Raised when an immutable snapshot is missing, changed, or incompatible."""


@dataclass(frozen=True)
class NormalizedUniverse:
    """A deterministic canonical projection of one seed file."""

    source_path: Path
    source_bytes: bytes
    source_sha256: str
    as_of_date: dt.date
    tables: dict[str, list[dict[str, str]]]
    quality_report: dict[str, Any]

    def project_snapshot_rows(self, snapshot_date: dt.date) -> list[dict[str, str]]:
        projects = {row["project_id"]: row for row in self.tables["projects.csv"]}
        signals = {row["project_id"]: row for row in self.tables["project_signals.csv"]}
        materials = _group_rows(self.tables["project_materials.csv"], "project_id")
        source_links = _group_rows(self.tables["project_source_links.csv"], "project_id")
        triggers = _group_rows(self.tables["project_watch_triggers.csv"], "project_id")
        rows: list[dict[str, str]] = []
        for project_id in sorted(projects):
            project = projects[project_id]
            signal = signals[project_id]
            project_materials = [row["material"] for row in materials[project_id]]
            project_triggers = [row["trigger"] for row in triggers[project_id]]
            scores = {
                key: int(project[key])
                for key in (
                    "strategic_importance",
                    "project_maturity",
                    "momentum",
                    "capital_strength",
                    "bottleneck_impact",
                    "overall_priority",
                )
            }
            hash_payload = {
                "project": project,
                "materials": project_materials,
                "latest_signal": signal,
                "source_links": source_links[project_id],
                "watch_triggers": project_triggers,
            }
            rows.append(
                {
                    "snapshot_id": f"{snapshot_date.isoformat()}:{project_id}",
                    "snapshot_date": snapshot_date.isoformat(),
                    "project_id": project_id,
                    "stage": project["current_stage"],
                    "scores_json": _canonical_json(scores),
                    "known_bottlenecks_json": _canonical_json(project_triggers),
                    "latest_signal_id": signal["signal_id"],
                    "row_hash": _canonical_hash(hash_payload),
                }
            )
        return rows


def normalize_seed(source_path: Path | str, *, as_of_date: dt.date | None = None) -> NormalizedUniverse:
    """Parse, validate, and normalize the seed CSV without mutating it."""

    source = Path(source_path)
    source_bytes = source.read_bytes()
    source_sha256 = _sha256(source_bytes)
    reader = csv.DictReader(io.StringIO(source_bytes.decode("utf-8-sig"), newline=""))
    fieldnames = tuple(reader.fieldnames or ())
    if fieldnames != SEED_FIELDS:
        missing = sorted(set(SEED_FIELDS) - set(fieldnames))
        extra = sorted(set(fieldnames) - set(SEED_FIELDS))
        raise NormalizationError(f"Seed columns do not match the v1 contract; missing={missing}, extra={extra}.")

    raw_rows = list(reader)
    if not raw_rows:
        raise NormalizationError("Seed file has no project rows.")

    projects: list[dict[str, str]] = []
    materials: list[dict[str, str]] = []
    signals: list[dict[str, str]] = []
    sources_by_id: dict[str, dict[str, str]] = {}
    source_links: list[dict[str, str]] = []
    triggers: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    seen_project_ids: set[str] = set()
    last_checked_dates: list[dt.date] = []

    for line_number, raw in enumerate(raw_rows, start=2):
        row = {key: _clean_text(raw.get(key, "")) for key in SEED_FIELDS}
        missing_values = [key for key, value in row.items() if not value]
        if missing_values:
            raise NormalizationError(f"Line {line_number} has empty required fields: {missing_values}.")

        project_id = row["project_id"]
        if not PROJECT_ID_PATTERN.fullmatch(project_id):
            raise NormalizationError(f"Line {line_number} has invalid project_id {project_id!r}.")
        if project_id in seen_project_ids:
            raise NormalizationError(f"Line {line_number} duplicates project_id {project_id!r}.")
        seen_project_ids.add(project_id)

        _require_enum(row, "asset_type", ASSET_TYPES, line_number)
        _require_enum(row, "country", COUNTRIES, line_number)
        _require_enum(row, "current_stage", STAGES, line_number)
        _require_enum(row, "stage_confidence", CONFIDENCE_VALUES, line_number)
        _require_enum(row, "confidence", CONFIDENCE_VALUES, line_number)

        score_values = {key: _score(row[key], key, line_number) for key in _score_dimension_names()}
        overall_priority = _integer(row["overall_priority"], "overall_priority", line_number, minimum=1, maximum=100)
        calculated_priority = calculate_priority_score(score_values)
        if overall_priority != calculated_priority:
            raise NormalizationError(
                f"Line {line_number} project {project_id!r} has priority {overall_priority}; "
                f"expected {calculated_priority}."
            )

        signal_date = _iso_date(row["signal_date"], "signal_date", line_number)
        last_checked_at = _iso_date(row["last_checked_at"], "last_checked_at", line_number)
        last_checked_dates.append(last_checked_at)
        effective_as_of = as_of_date or last_checked_at
        if signal_date > effective_as_of:
            raise NormalizationError(f"Line {line_number} has a signal after the as-of date.")
        if last_checked_at > effective_as_of:
            raise NormalizationError(f"Line {line_number} was checked after the as-of date.")

        project = {
            "project_id": project_id,
            "project_name": row["project_name"],
            "operator": row["operator"],
            "asset_type": row["asset_type"],
            "country": row["country"],
            "region": row["region"],
            "current_stage": row["current_stage"],
            "stage_confidence": row["stage_confidence"],
            **{key: str(value) for key, value in score_values.items()},
            "overall_priority": str(overall_priority),
            "last_checked_at": last_checked_at.isoformat(),
        }
        projects.append(project)

        project_materials = _split_values(row["primary_materials"], field="primary_materials", project_id=project_id)
        for ordinal, material in enumerate(project_materials, start=1):
            materials.append({"project_id": project_id, "ordinal": str(ordinal), "material": material.casefold()})

        signal_id = f"{project_id}:{signal_date.isoformat()}:baseline"
        signals.append(
            {
                "signal_id": signal_id,
                "project_id": project_id,
                "signal_date": signal_date.isoformat(),
                "summary": row["key_recent_signal"],
                "issue_angle": row["issue1_angle"],
                "confidence": row["confidence"],
            }
        )

        canonical_urls: dict[str, str] = {}
        for role, seed_field in (("primary", "source_url_primary"), ("secondary", "source_url_secondary")):
            url = _canonical_url(row[seed_field], line_number)
            canonical_urls[role] = url
            source_id = f"src-{_sha256(url.encode('utf-8'))[:16]}"
            sources_by_id[source_id] = {"source_id": source_id, "url": url}
            source_links.append(
                {
                    "project_id": project_id,
                    "signal_id": signal_id,
                    "source_id": source_id,
                    "source_role": role,
                }
            )
        if canonical_urls["primary"] == canonical_urls["secondary"]:
            warnings.append(
                {
                    "severity": "low",
                    "code": "duplicate_source_roles",
                    "project_id": project_id,
                    "message": "Primary and secondary source URLs are identical.",
                }
            )

        project_triggers = _split_values(row["watch_triggers"], field="watch_triggers", project_id=project_id)
        for ordinal, trigger in enumerate(project_triggers, start=1):
            triggers.append({"project_id": project_id, "ordinal": str(ordinal), "trigger": trigger})

        if "?" in row["operator"]:
            warnings.append(
                {
                    "severity": "medium",
                    "code": "operator_identity_unresolved",
                    "project_id": project_id,
                    "message": "Operator contains an uncertainty marker and needs entity-resolution review.",
                }
            )

    resolved_as_of = as_of_date or max(last_checked_dates)
    tables = {
        "projects.csv": sorted(projects, key=lambda row: row["project_id"]),
        "project_materials.csv": sorted(materials, key=lambda row: (row["project_id"], int(row["ordinal"]))),
        "project_signals.csv": sorted(signals, key=lambda row: row["signal_id"]),
        "sources.csv": sorted(sources_by_id.values(), key=lambda row: row["source_id"]),
        "project_source_links.csv": sorted(
            source_links, key=lambda row: (row["project_id"], row["source_role"], row["source_id"])
        ),
        "project_watch_triggers.csv": sorted(
            triggers, key=lambda row: (row["project_id"], int(row["ordinal"]))
        ),
    }
    quality_report: dict[str, Any] = {
        "schema_version": QUALITY_SCHEMA_VERSION,
        "normalized_schema_version": NORMALIZED_SCHEMA_VERSION,
        "as_of_date": resolved_as_of.isoformat(),
        "source_id": "projects_seed",
        "source_sha256": source_sha256,
        "status": "ready_with_warnings" if warnings else "ready",
        "checks": {
            "required_fields_complete": True,
            "project_ids_unique": True,
            "project_ids_valid": True,
            "enum_values_valid": True,
            "dates_valid": True,
            "priority_formula_valid": True,
        },
        "counts": {name.removesuffix(".csv"): len(rows) for name, rows in tables.items()},
        "warnings": sorted(warnings, key=lambda item: (item["severity"], item["project_id"], item["code"])),
    }
    return NormalizedUniverse(
        source_path=source,
        source_bytes=source_bytes,
        source_sha256=source_sha256,
        as_of_date=resolved_as_of,
        tables=tables,
        quality_report=quality_report,
    )


def write_normalized_universe(universe: NormalizedUniverse, output_dir: Path | str) -> None:
    """Write the current canonical projection. These files may be regenerated."""

    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    for name, rows in universe.tables.items():
        _atomic_write(output / name, _csv_bytes(TABLE_FIELDS[name], rows))
    _atomic_write(output / "quality_report.json", _json_bytes(universe.quality_report))


def verify_normalized_universe(universe: NormalizedUniverse, output_dir: Path | str) -> None:
    """Verify that committed canonical tables exactly match the seed projection."""

    output = Path(output_dir)
    expected = _normalized_file_bytes(universe)
    mismatches = [relative for relative, payload in expected.items() if not _matches(output / relative, payload)]
    if mismatches:
        raise NormalizationError(f"Canonical outputs are missing or stale: {mismatches}.")


def create_snapshot(universe: NormalizedUniverse, snapshot_root: Path | str, snapshot_date: dt.date) -> bool:
    """Create one immutable snapshot, or verify an identical existing snapshot.

    Returns True when a snapshot was created and False when an existing identical
    snapshot was verified. Existing snapshot content is never overwritten.
    """

    target = Path(snapshot_root) / snapshot_date.isoformat()
    source_relative = "projects_seed_snapshot.csv"
    expected = _normalized_file_bytes(universe, prefix="normalized/")
    snapshot_rows = universe.project_snapshot_rows(snapshot_date)
    expected["normalized/project_snapshots.csv"] = _csv_bytes(SNAPSHOT_FIELDS, snapshot_rows)
    expected[source_relative] = universe.source_bytes
    readme_path = target / "README.md"
    if readme_path.is_file():
        expected["README.md"] = readme_path.read_bytes()

    manifest_path = target / "manifest.json"
    if manifest_path.exists():
        verify_snapshot(target)
        mismatches = [relative for relative, payload in expected.items() if not _matches(target / relative, payload)]
        if mismatches:
            raise SnapshotIntegrityError(
                f"Snapshot {snapshot_date.isoformat()} already exists with different content: {mismatches}."
            )
        return False

    target.mkdir(parents=True, exist_ok=True)
    allowed_legacy_files = {source_relative, "README.md"}
    existing_files = {
        path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file() and path.name != ".DS_Store"
    }
    unexpected = sorted(existing_files - allowed_legacy_files)
    if unexpected:
        raise SnapshotIntegrityError(f"Snapshot directory contains unmanifested files: {unexpected}.")
    legacy_source = target / source_relative
    if legacy_source.exists() and legacy_source.read_bytes() != universe.source_bytes:
        raise SnapshotIntegrityError("Existing day-one source snapshot differs from the seed source.")

    for relative, payload in expected.items():
        destination = target / relative
        if destination.exists():
            if destination.read_bytes() != payload:
                raise SnapshotIntegrityError(f"Refusing to overwrite existing snapshot file: {relative}.")
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        _exclusive_write(destination, payload)

    file_rows = {name: len(rows) for name, rows in universe.tables.items()}
    file_rows["project_snapshots.csv"] = len(snapshot_rows)
    file_rows[source_relative] = len(universe.tables["projects.csv"])
    files = []
    for relative in sorted(expected):
        name = Path(relative).name
        files.append(
            {
                "path": relative,
                "sha256": _sha256(expected[relative]),
                "rows": file_rows.get(name),
            }
        )
    manifest = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "normalized_schema_version": NORMALIZED_SCHEMA_VERSION,
        "snapshot_date": snapshot_date.isoformat(),
        "created_at": dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "source": {
            "path": source_relative,
            "sha256": universe.source_sha256,
            "rows": len(universe.tables["projects.csv"]),
        },
        "counts": universe.quality_report["counts"],
        "quality": {
            "status": universe.quality_report["status"],
            "checks": universe.quality_report["checks"],
            "warnings": universe.quality_report["warnings"],
        },
        "files": files,
    }
    manifest_bytes = _json_bytes(manifest)
    _exclusive_write(manifest_path, manifest_bytes)
    digest = _sha256(manifest_bytes)
    _exclusive_write(target / "manifest.sha256", f"{digest}  manifest.json\n".encode("ascii"))
    verify_snapshot(target)
    return True


def verify_snapshot(snapshot_dir: Path | str) -> dict[str, Any]:
    """Verify a snapshot's manifest, files, source projection, and row hashes."""

    snapshot = Path(snapshot_dir)
    manifest_path = snapshot / "manifest.json"
    checksum_path = snapshot / "manifest.sha256"
    if not manifest_path.is_file() or not checksum_path.is_file():
        raise SnapshotIntegrityError("Snapshot is missing manifest.json or manifest.sha256.")
    manifest_bytes = manifest_path.read_bytes()
    expected_manifest_digest = checksum_path.read_text(encoding="ascii").split()[0]
    if _sha256(manifest_bytes) != expected_manifest_digest:
        raise SnapshotIntegrityError("Snapshot manifest checksum does not match.")
    manifest = json.loads(manifest_bytes)
    if manifest.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
        raise SnapshotIntegrityError(f"Unsupported snapshot schema: {manifest.get('schema_version')!r}.")
    if manifest.get("normalized_schema_version") != NORMALIZED_SCHEMA_VERSION:
        raise SnapshotIntegrityError("Snapshot normalized schema version is unsupported.")

    for file_record in manifest.get("files", []):
        relative = str(file_record["path"])
        path = snapshot / relative
        if not path.is_file():
            raise SnapshotIntegrityError(f"Snapshot file is missing: {relative}.")
        if _sha256(path.read_bytes()) != file_record["sha256"]:
            raise SnapshotIntegrityError(f"Snapshot file checksum does not match: {relative}.")

    snapshot_date = _manifest_date(manifest.get("snapshot_date"))
    source_relative = str(manifest.get("source", {}).get("path", ""))
    source_path = snapshot / source_relative
    universe = normalize_seed(source_path, as_of_date=snapshot_date)
    expected = _normalized_file_bytes(universe, prefix="normalized/")
    expected["normalized/project_snapshots.csv"] = _csv_bytes(
        SNAPSHOT_FIELDS, universe.project_snapshot_rows(snapshot_date)
    )
    projection_mismatches = [
        relative for relative, payload in expected.items() if not _matches(snapshot / relative, payload)
    ]
    if projection_mismatches:
        raise SnapshotIntegrityError(f"Snapshot canonical projection is inconsistent: {projection_mismatches}.")
    if universe.source_sha256 != manifest.get("source", {}).get("sha256"):
        raise SnapshotIntegrityError("Snapshot source checksum is inconsistent with its manifest.")
    return {
        "status": "verified",
        "snapshot_date": snapshot_date.isoformat(),
        "projects": len(universe.tables["projects.csv"]),
        "files": len(manifest["files"]),
    }


def _normalized_file_bytes(universe: NormalizedUniverse, *, prefix: str = "") -> dict[str, bytes]:
    files = {
        f"{prefix}{name}": _csv_bytes(TABLE_FIELDS[name], rows) for name, rows in universe.tables.items()
    }
    files[f"{prefix}quality_report.json"] = _json_bytes(universe.quality_report)
    return files


def _score_dimension_names() -> tuple[str, ...]:
    return ("strategic_importance", "project_maturity", "momentum", "capital_strength", "bottleneck_impact")


def calculate_priority_score(scores: dict[str, int]) -> int:
    """Calculate the documented v1 project priority score."""

    weighted = (
        scores["strategic_importance"] * 0.25
        + scores["project_maturity"] * 0.20
        + scores["momentum"] * 0.20
        + scores["capital_strength"] * 0.20
        + scores["bottleneck_impact"] * 0.15
    )
    return round(weighted * 20)


def _score(value: str, field: str, line_number: int) -> int:
    return _integer(value, field, line_number, minimum=1, maximum=5)


def _integer(value: str, field: str, line_number: int, *, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise NormalizationError(f"Line {line_number} field {field!r} is not an integer.") from exc
    if not minimum <= parsed <= maximum:
        raise NormalizationError(f"Line {line_number} field {field!r} must be between {minimum} and {maximum}.")
    return parsed


def _iso_date(value: str, field: str, line_number: int) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise NormalizationError(f"Line {line_number} field {field!r} is not an ISO date.") from exc


def _manifest_date(value: Any) -> dt.date:
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError as exc:
        raise SnapshotIntegrityError("Snapshot manifest has an invalid date.") from exc


def _require_enum(row: dict[str, str], field: str, allowed: set[str], line_number: int) -> None:
    if row[field] not in allowed:
        raise NormalizationError(f"Line {line_number} field {field!r} has unsupported value {row[field]!r}.")


def _clean_text(value: str) -> str:
    return " ".join(value.strip().split())


def _split_values(value: str, *, field: str, project_id: str) -> list[str]:
    parts = [_clean_text(part) for part in value.split(";")]
    if any(not part for part in parts):
        raise NormalizationError(f"Project {project_id!r} has an empty {field} item.")
    normalized_keys = [part.casefold() for part in parts]
    if len(set(normalized_keys)) != len(parts):
        raise NormalizationError(f"Project {project_id!r} has duplicate {field} items.")
    return parts


def _canonical_url(value: str, line_number: int) -> str:
    parsed = urlsplit(value)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise NormalizationError(f"Line {line_number} has an invalid HTTPS source URL: {value!r}.")
    host = parsed.hostname.casefold() if parsed.hostname else ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    path = parsed.path or "/"
    return urlunsplit(("https", host, path, parsed.query, ""))


def _group_rows(rows: list[dict[str, str]], key: str) -> dict[str, list[dict[str, str]]]:
    grouped: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        grouped.setdefault(row[key], []).append(row)
    return grouped


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _canonical_hash(value: Any) -> str:
    return _sha256(_canonical_json(value).encode("utf-8"))


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _csv_bytes(fieldnames: tuple[str, ...], rows: list[dict[str, str]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, lineterminator="\n", extrasaction="raise")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _matches(path: Path, payload: bytes) -> bool:
    return path.is_file() and path.read_bytes() == payload


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temporary.write(payload)
        temporary_path = Path(temporary.name)
    os.replace(temporary_path, path)


def _exclusive_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(payload)
