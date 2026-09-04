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
| `apps.events` | Analyst decisions, accepted material events, longitudinal state | `CandidateDecision`, `ProjectEvent`, `ProjectSnapshot` |

Canonical project records are mutable current state. `SourceFetch`, `CandidateEvent`, `CandidateDecision`,
`ProjectEvent`, and `ProjectSnapshot` are evidence records: the bootstrap accepts an identical replay but fails if an
existing stable ID has different content. The Django admin also disables deletion and makes existing event evidence
read-only.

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
`snapshots/`.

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
baseline manifest, audits archived monitoring evidence, checks for unapplied migrations, and reconciles the relational
row counts with repository records.

## Database Configuration

With no environment variables, Django uses `var/db.sqlite3`. Set `DATABASE_URL` to select PostgreSQL:

```text
postgresql://radar_user:radar_password@localhost:5434/critical_minerals_radar
```

The URL parser supports percent-encoded credentials and an optional `sslmode` query parameter. Production startup
also requires an explicit `DJANGO_SECRET_KEY` and explicit `ALLOWED_HOSTS`.

The supplied Docker Compose stack uses PostgreSQL 16, waits for its health check, runs the same idempotent bootstrap,
and serves Django through Gunicorn. `.env.example` contains the complete local configuration surface.

## HTTP Operations

- `GET /` renders the operational landing page with corpus totals, high-priority projects, and evidence-ledger status.
- `GET /healthz/` reports process liveness without touching the database.
- `GET /readyz/` executes `SELECT 1` and returns HTTP 503 when the database is unavailable.
- `/admin/` exposes the initial internal operational interface.

The service currently has no public product API or authentication workflow beyond Django admin. Those are intentional
next-layer concerns after the first source-to-event analyst review path is exercised end to end.
