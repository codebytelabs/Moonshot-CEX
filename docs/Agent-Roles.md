# Agent Roles and Authority Hierarchy

| Agent | Role/Scope | Frequency | Cost Budget | Default On/Off | Kill-Switch Env Var | Authority Tier |
|---|---|---|---|---|---|---|
| BigBrother | Regime + mode + risk supervision | every 10 cycles | $0 (no LLM macro) | ON | `BIGBROTHER_ENABLED` | supervisor (non-executive) |
| Chiron | Post-hoc param coach | every 6h | $0.02/run | ON (suggest-only after A5 defaults) | `CHIRON_ENABLED` | advisory |
| ContextAgent | Setup enrichment | per cycle, batched | $0.001/setup | ON | `CONTEXT_AGENT_ENABLED` | advisory |
| pretrade_committee (swarm) | Pre-trade veto/reduce | per qualifying signal | $0.01/call | ON | `SWARM_ENABLED` | advisory + veto |
| crypto_funding_desk | Funding analysis | on-demand | $0.02/call | ON (API-triggered only) | `SWARM_ENABLED` | advisory |
| stat_arb_validator | Spread health check | per stat-arb intent | $0.02/call | ON (API-triggered only) | `SWARM_ENABLED` | advisory |
| postmortem_review | Nightly trade review | daily 03:00 | $0.05/run | OFF | `SWARM_POSTMORTEM_ENABLED` | advisory |
| nightly_research_run | Research digest | daily 04:00 | $0.05/run | OFF | `SWARM_RESEARCH_ENABLED` | advisory |
| regime_oracle_v2 (swarm preset) | DEPRECATED — replaced by deterministic A3 oracle | — | — | OFF | — | — |

## Authority Hierarchy

`ExchangeOrder <- Execution <- RiskManager <- Bayesian <- (Setup + ContextAgent +/- Swarm advisory)`

## Non-Executive Contract

LLM agents never directly place/cancel orders or mutate hard risk limits. They advise, suggest, or veto only; execution and risk enforcement remain deterministic and code-governed.
