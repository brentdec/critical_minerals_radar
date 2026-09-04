# Authoritative Source Architecture

As-of date: 2026-08-31

## Source Hierarchy

| Tier | Source Class | Use |
|---:|---|---|
| 1 | Federal and provincial/state permitting dashboards | Stage transitions, permit schedules, lead agency status. |
| 1 | DOE, DOD, EXIM, NRCan, provincial ministries | Funding, loans, grants, public-private partnerships, critical-minerals policy. |
| 1 | Securities filings and technical reports | Capital structure, ownership, feasibility details, resource/reserve data. |
| 2 | Company project pages and newsrooms | Operator claims, timelines, offtakes, construction updates. |
| 2 | Exchange announcements and investor presentations | Financing and technical milestones when primary filings are unavailable. |
| 3 | Local and trade press | Early detection, community conflict, operational color; must be confirmed. |
| 4 | Social posts, podcasts, newsletters, aggregators | Discovery only; never final without corroboration. |

## Monitoring Cadence

| Source | Cadence | Why |
|---|---:|---|
| Federal Permitting Dashboard FAST-41 covered projects | Daily | High-signal permitting milestones and timetable changes. |
| FAST-41 transparency projects | Daily | New strategic projects and exploration-stage federal prioritization. |
| DOE/LPO/DOD/EXIM announcements | Daily | Financing events are high materiality. |
| Company newsrooms for tracked projects | Weekly | Core operator updates, offtakes, technical reports. |
| SEC EDGAR / SEDAR+ filings | Weekly | Financing, risk factors, ownership, going-concern disclosures. |
| Local environmental and tribal/community news | Weekly | Leading indicators for litigation and social-license risk. |
| Technical reports | Monthly plus event-driven | Feasibility/reserve changes move maturity and capital scores. |

## Initial Canonical Sources

- USGS critical minerals list: https://www.usgs.gov/news/science-snippet/interior-department-releases-final-2025-list-critical-minerals
- 2025 Federal Register critical minerals list: https://www.federalregister.gov/documents/2025/11/07/2025-19813/final-2025-list-of-critical-minerals
- DOE critical materials program: https://www.energy.gov/cmm/critical-minerals-and-materials-program
- DOE critical materials definition and assessment: https://www.energy.gov/cmm/what-are-critical-minerals-and-materials
- FAST-41 covered projects: https://www.permitting.gov/projects/current-fast-41-portfolio
- FAST-41 transparency projects: https://www.permitting.gov/projects/current-transparency-projects
- Federal Permitting Dashboard legacy pages: https://www.permits.performance.gov/
- DOE Loan Programs critical materials sector page: https://www.energy.gov/edf/articles/sector-spotlight-critical-materials
- DOD industrial base resilience releases: https://www.war.gov/News/Releases/
- EXIM newsroom: https://www.exim.gov/news

## Parser Notes

V1 can be semi-automated:

1. Pull source pages and filings into a dated raw-source archive.
2. Extract candidate events with deterministic keyword rules first.
3. Use analyst review to assign direction, severity, affected scores, and `why_it_matters`.
4. Store the reviewed event and the pre/post project snapshot.

High-value keywords:

- `Record of Decision`, `FONSI`, `final environmental impact statement`, `FAST-41`, `conditional commitment`, `loan`, `grant`, `Defense Production Act`, `EXIM`, `offtake`, `take-or-pay`, `strategic investment`, `joint venture`, `construction`, `mechanical completion`, `commercial production`, `bankruptcy`, `suspended`, `withdrawn`, `delayed`.

## Implemented Pilot Contract

The five-project pilot uses content-addressed exact-byte archives and a separate visible-text hash for change detection.
This prevents dynamic scripts or markup from creating editorial noise while preserving every fetched body for audit.
Semantic changes create immutable candidates only; event classification and scoring remain analyst decisions.

The current registry, live source substitutions, operating commands, and evidence contracts are documented in
[`docs/source_monitoring.md`](./docs/source_monitoring.md).

