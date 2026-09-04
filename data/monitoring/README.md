# Monitoring State

`source_registry.csv` configures the five-project pilot. Successful and failed observations, candidates, and analyst
decisions are stored in immutable child directories as the monitor runs. Exact source bytes live separately under
`artifacts/source_archive/` and are bound to records by SHA-256 checksum.

See [`docs/source_monitoring.md`](../../docs/source_monitoring.md) for the complete contract and operating commands.
