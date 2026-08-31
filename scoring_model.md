# Transparent V1 Scoring Model

As-of date: 2026-08-31

Scores are intentionally explainable. They are not presented as production probabilities.

## Dimensions

| Dimension | 1 | 3 | 5 |
|---|---|---|---|
| Strategic Importance | Useful but substitutable | Important to one major supply chain | Critical to defense, batteries, grid, AI, or severe import-dependence bottleneck |
| Project Maturity | Early exploration | PEA/PFS/permitting underway | Fully permitted, financed, under construction, restarting, or producing |
| Momentum | Dormant or slipping | Active workstream with recent milestone | Multiple recent positive milestones across permitting, capital, customers, or construction |
| Capital Strength | No visible capital path | Partial funding or credible sponsor | Major committed financing, government backing, strategic investor, or strong balance sheet |
| Bottleneck Impact | Adds marginal supply | Addresses a regional or single-material gap | Directly addresses a severe North American chokepoint such as graphite anodes, rare earth magnets, lithium chemicals, antimony, tungsten, or battery-grade processing |

## Derived Priority Score

`overall_priority = round((strategic_importance * 0.25 + project_maturity * 0.20 + momentum * 0.20 + capital_strength * 0.20 + bottleneck_impact * 0.15) * 20)`

The weighted score keeps v1 legible while emphasizing strategic importance and actual de-risking.

## Confidence

| Confidence | Definition |
|---|---|
| High | Government page, company filing, technical report, or direct operator source supports the baseline. |
| Medium | Strong source exists, but timeline/stage interpretation requires inference. |
| Low | Included for watchlist value; needs a fresh primary-source review before publication. |

## Analyst Override

Analysts may override the derived score only when they record:

1. The field changed.
2. The evidence source.
3. The reason the formula under- or overstates materiality.

Every override becomes part of the longitudinal record.

