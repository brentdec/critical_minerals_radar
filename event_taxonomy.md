# Event And Signal Taxonomy

As-of date: 2026-08-31

## Event Families

| Event Type | Direction Rule | Materiality Examples |
|---|---|---|
| `permitting_fast41_added` | Positive | Project added to FAST-41 covered or transparency dashboard. |
| `permitting_milestone_positive` | Positive | Record of Decision, FONSI, final EIS, state mine permit, federal permit completion. |
| `permitting_delay_or_litigation` | Negative or mixed | EIS delayed, permit remanded, injunction, lawsuit, consultation dispute. |
| `financing_commitment` | Positive | DOE/LPO loan close, EXIM approval, strategic equity, project finance package. |
| `financing_risk` | Negative | Grant withdrawal, bankruptcy, going-concern warning, cost overrun without funding. |
| `offtake_signed` | Positive | Binding offtake, take-or-pay agreement, government stockpile purchase. |
| `strategic_investor` | Positive | Automaker, defense agency, sovereign, industrial customer, or major miner equity stake. |
| `ownership_change` | Mixed | Acquisition, JV change, operator transfer, restructuring. |
| `technical_report` | Positive, negative, or mixed | PEA/PFS/FS, reserve update, resource expansion, process breakthrough. |
| `construction_start` | Positive | Early works, mine portal, plant construction, major equipment procurement. |
| `construction_delay` | Negative | Slipped mechanical completion, contractor dispute, suspended works. |
| `production_start_or_restart` | Positive | First concentrate, commercial production, restart of a shuttered asset. |
| `processing_capacity_added` | Positive | Refining, separation, active anode material, pCAM/CAM, recycling capacity. |
| `infrastructure_access` | Positive or mixed | Road, transmission, rail, port, water, or tailings solution advances. |
| `community_or_indigenous_agreement` | Positive | Impact benefit agreement, workforce pact, formal community support. |
| `community_or_indigenous_opposition` | Negative or mixed | Organized opposition, consultation challenge, cultural-resource dispute. |

## Severity Scale

| Severity | Meaning |
|---:|---|
| 1 | Useful context, unlikely to change probability of production. |
| 2 | Minor de-risking or risk flag; watchlist only. |
| 3 | Meaningful milestone for one bottleneck. |
| 4 | Major de-risking or impairment across permitting, financing, offtake, or construction. |
| 5 | Production-probability reset: construction finance, final permit, major halt, bankruptcy, or first production. |

## Direction Rules

- `positive`: increases probability, speed, scale, or strategic value of commercial production.
- `negative`: reduces probability, speed, scale, or strategic value.
- `mixed`: improves one bottleneck while creating or exposing another.
- `neutral`: context update with no clear production-probability movement.

## V1 Event Acceptance Test

An event belongs in the Radar if it changes at least one of these:

1. Stage: the project moved through the normalized lifecycle.
2. Funding: capital availability materially improved or worsened.
3. Demand certainty: an offtake, customer, or stockpile arrangement changed.
4. Bottleneck: permitting, infrastructure, processing, litigation, community, or execution risk changed.
5. Strategic relevance: the project became more or less important to North American supply-chain security.

## Analyst Decision Contract

A source-content change is only a candidate. Promotion to `project_events` requires an analyst to record the event date,
taxonomy type, direction, severity, summary, strategic implication, confidence, optional stage transition, and any score
changes. Both prior and current archived source bodies must pass checksum verification before acceptance.

Candidate evidence and analyst decisions are immutable, separate records. A rejected candidate remains auditable and
cannot be silently reclassified; a conflicting follow-up requires a new source transition and candidate.

