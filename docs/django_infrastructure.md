# Django Infrastructure

As-of date: 2026-08-31

## Purpose

Django is the query and workflow layer for Critical Minerals Radar. It does not replace the repository's preserved
seed, normalized CSVs, source-response archive, monitoring ledger, or immutable snapshots. The first migration path is
deliberately one-way:

`preserved files -> transactional bootstrap -> relational query layer`

This keeps the first snapshot reproducible while creating a foundation for analyst review, issue generation, APIs,
and scheduled collection.

## Domain Boundaries

| App | Responsibility | Principal models |
|---|---|---|
| `apps.common` | Shared timestamps, health/readiness, environment checks | `AuditModel` |
| `apps.projects` | Canonical project universe and baseline analysis | `Project`, `Material`, `ProjectMaterial`, `ProjectSignal`, `ProjectWatchTrigger` |
| `apps.ingestion` | Source registry, monitoring configuration, exact observation ledger, candidate creation | `Source`, `SourceMonitor`, `ProjectSourceLink`, `SourceFetch`, `CandidateEvent`, `ImportRun` |
| `apps.events` | Analyst decisions, accepted material events, longitudinal state | `CandidateDecision`, `ProjectEvent`, `SnapshotBatch`, `ProjectSnapshot` |

Canonical project records are mutable current state. `SourceFetch`, `CandidateEvent`, `CandidateDecision`,
`ProjectEvent`, `SnapshotBatch`, and `ProjectSnapshot` are evidence records. File-backed evidence accepts an identical
replay but fails if an existing stable ID has different content. Analyst-created decisions, events, and snapshot batches
remain database-native and immutable. The Django admin disables deletion and makes existing event evidence read-only.

## Bootstrap Contract

`python manage.py bootstrap_data` imports, in dependency order:

1. 30 normalized projects and their materials, baseline signals, and watch triggers.
2. The 58 baseline sources plus two additional monitored official sources.
3. Sixty project/source-role links and five active source monitors.
4. Thirteen exact source-fetch observations, followed by a second pass that binds previous-fetch history.
5. Any candidate records, analyst decisions, and accepted events present in the append-only file stores.
6. Thirty rows from the preserved 2026-08-31 first snapshot, bound to the SHA-256 of its manifest.

The import runs in one database transaction. `--dry-run` exercises the complete import and rolls back all rows.
Successful and failed retained executions write an `ImportRun` record. No command writes to `data/`, `artifacts/`, or
`snapshots/`. Replaying the bootstrap after analyst acceptance reconstructs current project state from the normalized
baseline plus its immutable event history instead of resetting stage or scores to the original seed.

Useful commands:

```bash
python manage.py bootstrap_dev                 # migrate, import, and run doctor
python manage.py bootstrap_data --format json # replay-safe import
python manage.py bootstrap_data --dry-run      # validate without retaining rows
python manage.py doctor --require-data         # evidence, migrations, and count checks
python manage.py check
python manage.py makemigrations --check --dry-run
python -m pytest -q
python -m ruff check .
```

`doctor` derives expected counts from the current files rather than hard-coding the first corpus. It verifies the
baseline manifest, audits archived monitoring evidence, checks for unapplied migrations, reconciles file-import rows,
and separately validates analyst-created snapshot batch counts. Database-native review records therefore do not create
false baseline-count failures.

## Analyst Review Workflow

`GET /review/` is the authenticated queue for candidates that do not yet have a decision. Access requires the custom
`events.review_candidate` permission; superusers receive it implicitly. A candidate detail page:

1. binds the project and source to the prior/current fetch chain;
2. resolves archive paths beneath `RADAR_ARCHIVE_ROOT` and verifies exact and semantic SHA-256 hashes;
3. displays a line-level diff and provides exact responses only as attachment downloads;
4. accepts a structured event classification and optional stage or 1-5 score changes, or records a rejection rationale.

Accept runs under one database transaction and row-locks the candidate and project. It creates one `ProjectEvent` and
one `CandidateDecision`, recalculates project priority, and creates a `SnapshotBatch` containing one immutable
`ProjectSnapshot` per currently tracked project. Each acceptance has its own batch, including multiple acceptances on
the same date. Any evidence failure or write conflict rolls the entire operation back. Reject verifies the same evidence
before creating the decision and never creates an event or snapshot.

The browser workflow deliberately does not export database decisions back into the append-only repository JSON files.
The existing `accept-event` and `create-event-snapshot` CLI path remains the file-backed publishing contract. A future
export/publication step should be explicit and checksum-preserving rather than an implicit side effect of review.

## Database Configuration

With no environment variables, Django uses `var/db.sqlite3`. Set `DATABASE_URL` to select PostgreSQL:

```text
postgresql://radar_user:radar_password@localhost:5434/critical_minerals_radar
```

The URL parser supports percent-encoded credentials and an optional `sslmode` query parameter. Production startup
also requires an explicit `DJANGO_SECRET_KEY` and explicit `ALLOWED_HOSTS`. `RADAR_ARCHIVE_ROOT` can override the
default exact-response archive at `artifacts/source_archive`, which is useful for isolated test environments.

The supplied Docker Compose stack uses PostgreSQL 16, waits for its health check, runs the same idempotent bootstrap,
and serves Django through Gunicorn. `.env.example` contains the complete local configuration surface.

## HTTP Operations

- `GET /` renders the operational landing page with corpus totals, high-priority projects, and evidence-ledger status.
- `GET /healthz/` reports process liveness without touching the database.
- `GET /readyz/` executes `SELECT 1` and returns HTTP 503 when the database is unavailable.
- `GET /review/` renders the permission-gated analyst queue; candidate routes provide review and evidence operations.
- `/admin/` exposes the initial internal operational interface.

The service currently has no public product API or end-user identity flow beyond Django authentication. Those remain
intentional later-layer concerns.
