# Moonshot-CEX Uplift Masterplan
**Codename:** `MOONSHOT-VIBE-FUSION` 
**Source of Inspiration:** [HKUDS/Vibe-Trading](https://github.com/HKUDS/Vibe-Trading) 
**Owner:** Trading Systems Team 
**Status:** Ready for engineering execution 
**Prerequisite plan:** `docs/moonshot-cex-strategy-overhaul-masterplan-4ea98a.md`

---

## 0. Executive Summary

Moonshot-CEX is currently a **fast, deterministic, single-pipeline live execution engine**. It is good at the last mile (risk gates, sizing, exits, exchange quirks) but weak at the top of the funnel (alpha generation, regime intuition, narrative awareness, learning from past sessions).

Vibe-Trading is a **research, synthesis, and self-improving agent framework** with three patterns we want to absorb:

1. **A ReAct loop with 5-layer context compression** so an agent can run for hours without context explosion.
2. **A Skill system** (`SKILL.md` files + a registry) so domain expertise is modular, hot-pluggable, and AI-editable.
3. **A DAG-based multi-agent Swarm engine** with YAML presets so a "trading committee" can debate before any trade is approved.

This document is the **engineering blueprint** to fuse these capabilities into Moonshot-CEX without breaking the live-trading guarantees of the existing system. It is meant to be followed line-by-line by a developer or by an AI dev agent.

### Why this matters
- **Today:** Moonshot has one Bayesian engine, one threshold, one "yes/no" decision per signal. When it is wrong, it is wrong loudly, and the system has no language to explain why.
- **After uplift:** Every meaningful trade decision is run through a **multi-perspective swarm debate** (funding analyst, liquidation analyst, flow analyst, risk manager) producing a structured, auditable thesis with explicit risk gates, before the existing `BayesianEngine` and `RiskManager` apply final mathematical guards.

### Non-goals
- Replacing the live execution path (`backend/server.py`, `position_manager.py`, `execution_core.py`).
- Replacing the new portfolio overhaul scaffold (`src/portfolio/`, `src/engines/`, `src/research/`).
- Building a Vibe-Trading clone. We are stealing patterns, not the codebase.

---

## 1. Comparative Analysis (One Page)

| Capability | Moonshot-CEX (today) | Vibe-Trading | Uplift target |
|---|---|---|---|
| **Decision core** | `BayesianDecisionEngine` (deterministic math) | ReAct LLM loop with tools | Keep Bayesian as final gate. Add LLM swarm as upstream advisor. |
| **Memory** | Mongo + in-process only | File-based persistent memory + FTS5 cross-session search | Add `~/.moonshot/memory/` + `sessions.db` (SQLite FTS5). |
| **Domain knowledge** | Hardcoded Python in agents | 74 modular `SKILL.md` files in 8 categories | Build `src/skills/` mirroring the structure. |
| **Multi-agent** | None (sequential agents in one process) | DAG Swarm engine + 29 YAML team presets | Build `src/swarm/` engine + 6 trading-relevant presets. |
| **Context handling** | Bot restart wipes most context | 5-layer compression survives 10k+ token sessions | Port `loop.py` 5-layer pattern to a new `src/agent/loop.py`. |
| **Backtesting** | New `src/research/backtest.py` (overhaul) | 7 engines + composite + Monte Carlo + walk-forward + 4 optimizers | Borrow Monte Carlo, walk-forward, and bootstrap CI utilities. |
| **Self-evolution** | `QuantMutator` (one number) | Skill writer tool + auto-promotion of patterns | Extend `ChironCoach` with skill-creation rights (gated). |
| **Frontend signal flow** | Static dashboard panels | Live SSE swarm-status streaming | Add `/api/swarm/runs/{id}/stream` SSE endpoint. |

---

## 2. Architectural Decisions (ADRs)

### ADR-1: LLM Swarm is *advisory*, never executive.
- The Bayesian engine and `PortfolioRiskManager` remain the only modules that can authorize a trade.
- Swarm output is converted to a structured `SwarmAdvice` object that **adjusts confidence scores**, never overrides hard risk gates.
- Rationale: protects all the bug fixes, leverage fallbacks, exit guards, and dust filters previously battle-tested.

### ADR-2: All swarm/skill/loop infra ships under `src/agent/`, `src/skills/`, `src/swarm/`.
- Zero changes to `backend/server.py` until Phase 4.
- Phase 1–3 land as parallel modules tested via dedicated `tests/test_agent_*.py` files.

### ADR-3: LLM provider is pluggable; default = OpenRouter or local Ollama for paper, OpenAI/Anthropic for live.
- `src/agent/providers.py` with `ChatLLM` protocol.
- Cost ceiling per swarm run is enforced at `swarm.py` orchestrator level.

### ADR-4: Skills are markdown files, never Python objects.
- `SKILL.md` with YAML frontmatter (`name`, `inputs`, `outputs`, `triggers`, `tools`).
- Loaded as system-prompt fragments at runtime — *exactly the Vibe-Trading pattern*.
- Rationale: editable by humans and AI agents alike; no rebuild needed when a skill changes.

### ADR-5: Swarm presets are YAML in `src/swarm/presets/`, never Python.
- One file per preset.
- `agents:`, `tasks:`, `depends_on:` graph mirrors Vibe-Trading.
- Rationale: zero-code authoring of new committees.

### ADR-6: Persistence formats.
- Cross-session memory: JSONL append + tag index (no extra deps).
- Session search: SQLite FTS5 (built into Python's `sqlite3`, no new package).
- Run traces: JSONL under `data/agent_runs/{run_id}/trace.jsonl`.

### ADR-7: Hard token budget per run = 40k input + 8k output.
- Triggers Layer 3 auto-compaction; Layer 4 emergency compact tool kicks in at 90 % of budget.
- Cost cap per swarm run: configurable, default `$0.50` paper / `$2.00` live.

---

## 3. Target Repository Layout

```
Moonshot-CEX/
├── backend/
│   └── server.py                          # unchanged in P1–P3; +SSE endpoints in P4
├── src/
│   ├── agent/                             # NEW — ReAct core
│   │   ├── __init__.py
│   │   ├── loop.py                        # 5-layer compression ReAct loop
│   │   ├── context.py                     # system prompt builder + memory recall
│   │   ├── memory.py                      # workspace state per run
│   │   ├── persistent_memory.py           # cross-session JSONL memory
│   │   ├── providers.py                   # ChatLLM Protocol + OpenAI / Anthropic / Ollama / OpenRouter
│   │   ├── skills.py                      # SKILL.md loader + registry
│   │   ├── tools.py                       # ToolRegistry + Tool base class
│   │   └── trace.py                       # JSONL trace writer
│   ├── skills/                            # NEW — domain knowledge as MD files
│   │   ├── crypto/
│   │   │   ├── perp-funding-basis/SKILL.md
│   │   │   ├── liquidation-heatmap/SKILL.md
│   │   │   ├── stablecoin-flow/SKILL.md
│   │   │   ├── onchain-analysis/SKILL.md
│   │   │   ├── smc/SKILL.md               # Smart Money Concepts
│   │   │   └── defi-yield/SKILL.md
│   │   ├── strategy/
│   │   │   ├── strategy-generate/SKILL.md
│   │   │   ├── multi-factor/SKILL.md
│   │   │   └── ml-strategy/SKILL.md
│   │   ├── risk/
│   │   │   ├── tail-risk/SKILL.md
│   │   │   ├── correlation-stress/SKILL.md
│   │   │   └── regime-stress/SKILL.md
│   │   └── tool/
│   │       ├── backtest-diagnose/SKILL.md
│   │       └── report-generate/SKILL.md
│   ├── swarm/                             # NEW — DAG multi-agent engine
│   │   ├── __init__.py
│   │   ├── engine.py                      # DAG executor (topological sort + parallel layers)
│   │   ├── preset_loader.py               # YAML loader + schema validation
│   │   ├── advice.py                      # SwarmAdvice dataclass + serializer
│   │   └── presets/
│   │       ├── pretrade_committee.yaml
│   │       ├── crypto_funding_desk.yaml
│   │       ├── stat_arb_validator.yaml
│   │       ├── regime_oracle_v2.yaml
│   │       ├── postmortem_review.yaml
│   │       └── nightly_research_run.yaml
│   ├── tools/                             # NEW — generic agent tools (separate from existing src/)
│   │   ├── bash_tool.py
│   │   ├── read_file_tool.py
│   │   ├── write_file_tool.py
│   │   ├── load_skill_tool.py
│   │   ├── remember_tool.py               # save/recall/forget
│   │   ├── session_search_tool.py         # FTS5
│   │   ├── compact_tool.py                # Layer 4 emergency compaction
│   │   ├── swarm_tool.py                  # launch a child swarm preset
│   │   ├── web_search_tool.py             # optional, gated
│   │   └── moonshot_data_tool.py          # bridges to existing src/exchange_ccxt etc.
│   ├── session/                           # NEW — multi-turn chat history with FTS5
│   │   ├── store.py
│   │   └── search.py
│   ├── chiron.py                          # MODIFIED — adds skill writer hooks
│   └── ...                                # existing modules unchanged
├── tests/
│   ├── test_agent_loop.py                 # NEW
│   ├── test_skills_loader.py              # NEW
│   ├── test_swarm_engine.py               # NEW
│   ├── test_swarm_pretrade.py             # NEW
│   ├── test_persistent_memory.py          # NEW
│   └── test_session_fts5.py               # NEW
├── data/
│   ├── agent_runs/                        # NEW — trace files per swarm run
│   ├── memory/                            # NEW — cross-session memory
│   └── sessions.db                        # NEW — SQLite FTS5
└── docs/
    ├── masterplan_uplift.md               # this file
    └── adr/                               # NEW — architecture decision records
        ├── 001-swarm-advisory-only.md
        ├── 002-skills-as-markdown.md
        └── ...
```

---

## 4. Phase-by-Phase Implementation Plan

> Every phase ends with a **green test gate** and a **code review**. Do not merge a phase that does not pass its gate.

### Phase 0 — Foundation & Guardrails (1 day)
**Goal:** Lock down infra contracts before writing application code.

Steps:
1. Create `src/agent/__init__.py`, `src/skills/__init__.py`, `src/swarm/__init__.py`, `src/tools/__init__.py`, `src/session/__init__.py`.
2. Add `pyproject.toml` (or extend `requirements.txt`) entries:
   - `pyyaml>=6` (YAML preset loader).
   - `httpx>=0.27` (LLM HTTP client; already a likely transitive dep).
   - **Do not add a new LLM SDK** — implement provider as an `httpx` wrapper. (Aligns with project rule: ask before adding deps.)
3. Add config flags to `src/config.py` (and `.env.example`):
   - `AGENT_PROVIDER=openrouter` (one of: `openrouter|openai|anthropic|ollama|stub`)
   - `AGENT_MODEL=openai/gpt-4o-mini`
   - `AGENT_TOKEN_BUDGET=40000`
   - `AGENT_MAX_RUN_USD=0.50`
   - `SWARM_ENABLED=false`
   - `SWARM_PRESET_PATH=src/swarm/presets`
   - `MEMORY_DIR=data/memory`
   - `SESSIONS_DB_PATH=data/sessions.db`
4. Add `data/agent_runs/.gitkeep`, `data/memory/.gitkeep`.
5. **Acceptance:** `pytest -q` still green; new directories importable but empty.

### Phase 1 — ReAct Loop & 5-Layer Compression (2 days)
**Goal:** Drop-in agent runtime modeled after `agent/src/agent/loop.py` from Vibe-Trading.

Files to create:
- `src/agent/providers.py` — `ChatLLM` Protocol with `chat(messages, tools, **kw) -> Response`. Implement:
  - `OpenRouterChatLLM`, `OpenAIChatLLM`, `AnthropicChatLLM`, `OllamaChatLLM`, `StubChatLLM` (deterministic, used in tests).
- `src/agent/tools.py` — `Tool` base class with `name`, `description`, `parameters` (JSON schema), `run(**kwargs)`; `ToolRegistry.register/get/list`.
- `src/agent/memory.py` — `WorkspaceMemory` (per-run scratchpad).
- `src/agent/persistent_memory.py` — JSONL store with tags + recall by tag/text.
- `src/agent/trace.py` — append-only JSONL writer at `data/agent_runs/{run_id}/trace.jsonl`.
- `src/agent/context.py` — builds system prompt: persona + persistent memory recall + skills hint.
- `src/agent/loop.py` — implements:
  - `_microcompact` (Layer 1, mutate tool messages older than 3).
  - `_context_collapse` (Layer 2, head/tail string trim no-LLM).
  - `_auto_compact` (Layer 3, LLM structured-summary at 70 % budget).
  - `compact_tool` integration (Layer 4, model-triggered).
  - `_iterative_update` (Layer 5, summary-of-summary).
  - `_fix_tool_pairs` (orphan repair after compression).
  - `run(prompt, tools, **kw)` returning `RunResult`.
- Tests:
  - `tests/test_agent_loop.py`:
    - `StubChatLLM` echoes a deterministic plan; loop completes in ≤ 5 iterations.
    - 100 fake tool messages → microcompact reduces context to within budget.
    - Token estimate stays below `TOKEN_THRESHOLD` after collapse.
    - Orphan tool_call inserts stub result.

Acceptance gate:
- `pytest tests/test_agent_loop.py -q` => green.
- A 200-message conversation can be compressed and continued without losing the original goal stored in `WorkspaceMemory`.

### Phase 2 — Skills System & Tool Bridge (2 days)
**Goal:** Make domain knowledge editable and AI-pluggable.

Files to create:
- `src/agent/skills.py`:
  - `SkillLoader` reads `src/skills/**/SKILL.md`, parses YAML frontmatter, exposes `list()`, `get(name)`, `system_prompt_for(names: list[str])`.
  - Hot-reload on file change (mtime check).
- Initial skills (markdown only, no Python):
  1. `src/skills/crypto/perp-funding-basis/SKILL.md`
  2. `src/skills/crypto/liquidation-heatmap/SKILL.md`
  3. `src/skills/crypto/stablecoin-flow/SKILL.md`
  4. `src/skills/crypto/onchain-analysis/SKILL.md`
  5. `src/skills/crypto/smc/SKILL.md`
  6. `src/skills/risk/correlation-stress/SKILL.md`
  7. `src/skills/risk/regime-stress/SKILL.md`
  8. `src/skills/strategy/multi-factor/SKILL.md`
  9. `src/skills/tool/backtest-diagnose/SKILL.md`
- Each skill follows this template:
  ```markdown
  ---
  name: perp-funding-basis
  category: crypto
  triggers: ["funding rate", "basis", "carry"]
  inputs: ["symbol", "exchange", "horizon"]
  outputs: ["funding_regime", "annualized_apr", "carry_recommendation"]
  required_tools: [bash, read_file, moonshot_data]
  ---

  # Perpetual Funding & Basis Analysis

  ## When to use
  - Any time the user asks about funding rates, carry, basis, or premium.

  ## Method
  1. Pull current 8h funding from `moonshot_data --funding {symbol}`.
  ...
  ```
- Generic agent tools in `src/tools/`:
  - `bash_tool.py` (sandboxed, allow-list of executables).
  - `read_file_tool.py`, `write_file_tool.py` (within repo only; `data/` is writable).
  - `load_skill_tool.py` (returns a skill markdown body inline).
  - `remember_tool.py` (save/recall/forget on `persistent_memory`).
  - `session_search_tool.py` (FTS5 over `data/sessions.db`).
  - `moonshot_data_tool.py` — bridge to existing modules:
    - `--funding {symbol}` → `ExchangeConnector` (using existing `src/exchange_ccxt.py`).
    - `--equity` → `RiskManager`.
    - `--positions` → `PositionManager`.
- Tests:
  - `tests/test_skills_loader.py` — loads all skills, validates frontmatter schema.
  - `tests/test_tool_bridge.py` — `moonshot_data --positions` returns existing tracked positions in dry-run mode.
- Acceptance:
  - `pytest tests/test_skills_loader.py tests/test_tool_bridge.py -q` => green.
  - Listing all skills via CLI returns ≥ 9 items.

### Phase 3 — DAG Swarm Engine + 6 Trading Presets (3 days)
**Goal:** Multi-agent debate that emits a `SwarmAdvice` object consumable by the Bayesian engine.

Files to create:
- `src/swarm/preset_loader.py` — YAML schema:
  ```yaml
  name: pretrade_committee
  title: "Pre-Trade Committee"
  description: "Bull/bear debate + risk officer for any candidate signal"
  agents:
    - id: bull_thesis
      role: "Long-side analyst"
      system_prompt: |
        ...
      tools: [load_skill, moonshot_data, web_search]
      skills: [perp-funding-basis, smc]
      max_iterations: 30
      timeout_seconds: 240
    - id: bear_thesis
      ...
    - id: risk_officer
      ...
  tasks:
    - id: t-bull
      agent_id: bull_thesis
      prompt_template: "Argue the LONG case for {symbol} entering at {price}. Setup: {setup_type}."
      depends_on: []
    - id: t-bear
      agent_id: bear_thesis
      depends_on: []
    - id: t-decision
      agent_id: risk_officer
      depends_on: [t-bull, t-bear]
      input_from:
        bull_view: t-bull
        bear_view: t-bear
  outputs:
    advice_schema_version: 1
  ```
- `src/swarm/engine.py`:
  - Topological sort.
  - Parallel execution of independent layers (use `asyncio.gather`).
  - Per-task retries with `max_retries`.
  - Per-task timeout enforcement.
  - Cost meter (`AGENT_MAX_RUN_USD` enforced).
  - Emits `data/agent_runs/{run_id}/trace.jsonl` and a final `summary.json`.
- `src/swarm/advice.py`:
  ```python
  @dataclass(frozen=True)
  class SwarmAdvice:
      preset: str
      run_id: str
      verdict: Literal["proceed", "proceed_reduced", "veto", "wait"]
      confidence_adjust: float          # in [-0.5, +0.5]; added to BayesianEngine score
      conviction: Literal["high", "medium", "low"]
      thesis_long: str
      thesis_short: str
      risk_gates_triggered: list[str]
      monitor_keys: list[dict]          # [{metric, threshold, action}]
      cost_usd: float
      latency_ms: int
  ```
- Initial presets in `src/swarm/presets/`:
  1. `pretrade_committee.yaml` — bull / bear / risk officer for any candidate.
  2. `crypto_funding_desk.yaml` — funding + liquidation + flow + risk (mirrors Vibe-Trading's `crypto_trading_desk` but tuned to Moonshot's symbol universe).
  3. `stat_arb_validator.yaml` — 2 agents (cointegration auditor + regime check) for `StatArbEngine` intents.
  4. `regime_oracle_v2.yaml` — 3 agents (BTC trend, ETH trend, breadth) producing a regime label that feeds `RegimeOracleV2`.
  5. `postmortem_review.yaml` — runs nightly on closed trades; produces structured "what went wrong / what worked" memos saved into persistent memory.
  6. `nightly_research_run.yaml` — daily 03:00 UTC scan: funding outliers, liquidation clusters, on-chain divergences. Output stored as a markdown brief in `data/agent_runs/`.
- Tests:
  - `tests/test_swarm_engine.py` — DAG with 4 tasks runs in correct order, parallel layer kicks in.
  - `tests/test_swarm_pretrade.py` — `StubChatLLM` returns canned bull/bear/risk responses; final `SwarmAdvice.verdict` is one of the 4 enum values.
  - Cost meter test: synthetic 0.10 USD per call; running 5 agents at $0.10 each must abort before the 6th if cap is $0.40.
- Acceptance:
  - `pytest tests/test_swarm_*.py -q` => green.
  - Manual: `python -m src.swarm.cli run pretrade_committee --symbol BTC/USDT --price 60000 --setup_type ema_trend` produces a `SwarmAdvice` JSON and a trace.jsonl.

### Phase 4 — Wiring into Live Trading Path (2 days, **gated, paper only**)
**Goal:** Plug swarm advice into the existing decision pipeline with feature flags.

Code edits:
- `src/bayesian_engine.py`:
  - Add optional `swarm_advice: SwarmAdvice | None = None` parameter on `decide()`.
  - If present:
    - `posterior_score += swarm_advice.confidence_adjust * cfg.swarm_weight` (default 0.30).
    - If `verdict == "veto"`, force `decision = "no"` regardless of math.
    - If `verdict == "proceed_reduced"`, halve `recommended_size_usd` downstream.
- `backend/server.py`:
  - In the cycle loop, **after** Bayesian preliminary score is computed and **before** final risk gating, call the swarm:
    ```python
    if cfg.swarm_enabled and signal_score >= cfg.swarm_min_score:
        advice = await swarm_runner.run(
            preset="pretrade_committee",
            inputs={"symbol": sym, "price": px, "setup_type": setup, "score": signal_score},
            run_budget_usd=cfg.swarm_max_run_usd,
        )
        bayes_decision = bayes.decide(... , swarm_advice=advice)
    ```
  - Add SSE endpoint `GET /api/swarm/runs/{run_id}/stream` that tails `trace.jsonl`.
  - Add REST `GET /api/swarm/recent?limit=10` listing recent runs with verdicts.
  - Add `POST /api/swarm/postmortem/{trade_id}` (admin-gated) to manually trigger a postmortem.
- `src/risk_manager.py`:
  - Read `swarm_advice.risk_gates_triggered`. If any matches a hardcoded blocker list (e.g., `correlation_spike`, `liquidation_within_2pct`), reduce sizing 50 %.
- `src/chiron.py`:
  - On every closed trade, append to a queue.
  - Nightly `postmortem_review` consumes the queue and writes a memory entry tagged `postmortem`.
  - **Optional, gated by `CHIRON_SKILL_WRITER=true`:** allow CHIRON to create or modify `SKILL.md` files when 3+ postmortems agree on a pattern. PR is opened automatically; never auto-merged.

Acceptance gate:
- All existing trade tests pass unchanged.
- New integration test `tests/test_pretrade_swarm_integration.py`:
  - With `SWARM_ENABLED=false`: cycle behaves identically to today.
  - With `SWARM_ENABLED=true` + StubChatLLM: bull/bear/risk produce a deterministic `SwarmAdvice`; Bayesian decision incorporates it; `risk_manager` reduces size when gate triggers.
- Run paper bot for **48 hours** with `SWARM_ENABLED=true`. Acceptance metrics:
  - No new exit failures attributable to swarm latency.
  - Median swarm run latency < 8 s.
  - Cost per cycle < `$AGENT_MAX_RUN_USD`.
  - At least 3 vetoes recorded with intelligible thesis text.

### Phase 5 — Cross-Session Memory & FTS5 (1 day)
**Goal:** The bot remembers yesterday.

Files:
- `src/session/store.py` — append every assistant turn into `data/sessions.db` (SQLite FTS5).
- `src/session/search.py` — `search(query, k)` for tools and the LLM context builder.
- `src/agent/context.py`:
  - On every run, query persistent memory tagged with the current symbol or setup; inject up to 1 KB of recall into the system prompt.
- Tests:
  - `tests/test_session_fts5.py` — write 100 fake messages, query, expect top match.
  - `tests/test_persistent_memory.py` — save/recall/forget round-trips.

Acceptance:
- After running the postmortem swarm on a sample of 5 closed trades, `remember_tool --recall "stop loss" --tag postmortem` returns at least 1 hit.

### Phase 6 — Frontend Integration (1 day)
**Goal:** Surface swarm intelligence in the dashboard.

Frontend (`frontend/`):
- New page `app/intelligence/page.tsx`:
  - Live swarm runs list with verdict badge (proceed / veto / wait / reduced).
  - Click → opens detail panel streaming SSE from `/api/swarm/runs/{id}/stream`.
  - Memory recall search box (calls `GET /api/memory/search?q=...`).
- New component `components/swarm-advice-card.tsx` — used in trade detail view; shows `thesis_long`, `thesis_short`, risk gates, monitor keys.
- Add a top-bar indicator: "Swarm active – X runs today, Y vetoes".

Backend additions:
- `GET /api/memory/search?q=...&limit=10`
- `GET /api/swarm/runs?limit=20`
- `GET /api/swarm/runs/{id}` — full trace summary.
- `GET /api/swarm/runs/{id}/stream` — SSE.

Acceptance:
- Hit `/intelligence` in the dashboard; trigger a manual swarm run via `POST /api/swarm/runs/manual`; watch the SSE stream populate live.

### Phase 7 — Backtest Validation Borrowings (1 day)
**Goal:** Borrow Vibe-Trading's statistical validation patterns into our research harness.

Add to `src/research/backtest.py` (or sibling files):
- `monte_carlo.py` — block-bootstrap PnL series; compute 5/50/95 percentile equity curves.
- `walk_forward.py` — split into N folds; fit on `train`, evaluate on `test`; aggregate.
- `bootstrap_ci.py` — confidence interval on Sharpe / win rate / R:R.
- `optimizers/` — directory with `mvo.py`, `equal_vol.py`, `risk_parity.py`. (Used by `PortfolioAllocator` weight calibration.)

Acceptance:
- `tests/test_research_validation.py`:
  - Monte Carlo on a known PnL series returns expected percentile bands within tolerance.
  - Walk-forward on stationary data shows narrow Sharpe variance.

### Phase 8 — Live Rollout (Tiered)
1. **Day 0–7 paper:** `SWARM_ENABLED=true`, `SWARM_WEIGHT=0.0`. Logs only, zero effect on trades.
2. **Day 8–14 paper:** `SWARM_WEIGHT=0.15`, `SWARM_VETO_HONORED=true`.
3. **Day 15–21 demo (testnet) live capital $50:** verify no execution regressions.
4. **Day 22+ real micro:** $100 → $250 → $500 ladder, gated by `LiveRolloutGate` from the existing overhaul plan.

---

## 5. Detailed Module Contracts

### 5.1 `src/agent/loop.py`

```python
class AgentLoop:
    def __init__(
        self,
        chat: ChatLLM,
        registry: ToolRegistry,
        context: ContextBuilder,
        trace: TraceWriter,
        token_budget: int = 40_000,
        max_iterations: int = 60,
        max_run_usd: float = 0.50,
    ): ...

    def run(
        self,
        prompt: str,
        tool_names: list[str],
        memory_tags: list[str] | None = None,
    ) -> RunResult: ...
```

`RunResult` includes: `final_text`, `iterations`, `tool_calls`, `cost_usd`, `latency_ms`, `compactions: list[CompactionEvent]`.

### 5.2 `src/swarm/engine.py`

```python
class SwarmEngine:
    def __init__(self, registry: ToolRegistry, agent_factory: AgentFactory): ...

    async def run(
        self,
        preset: SwarmPreset,
        inputs: dict[str, Any],
        budget_usd: float,
    ) -> SwarmAdvice: ...
```

Internals:
- Topological layers from `tasks[*].depends_on`.
- Each layer runs concurrently (asyncio).
- Per-task `timeout_seconds`, `max_retries`, `max_iterations` honored.
- After all tasks: extract `verdict`, `confidence_adjust`, etc. from the *last* task's structured JSON output (every preset must have a final `risk_officer` agent that emits a JSON block).

### 5.3 Skill markdown contract

Frontmatter required keys: `name`, `category`, `triggers`, `inputs`, `outputs`, `required_tools`.
Body sections: `## When to use`, `## Method`, `## Output schema`, `## Failure modes`, `## Examples`.

### 5.4 Provider abstraction

`ChatLLM` is a `Protocol` with a single async method:

```python
class ChatLLM(Protocol):
    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
    ) -> ChatResponse: ...
```

`ChatResponse` includes `text`, `tool_calls`, `usage_input_tokens`, `usage_output_tokens`, `cost_usd`.

---

## 6. Risk & Mitigation

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| LLM latency stalls trade cycle | Medium | High | Hard 8 s timeout per task, 30 s for whole swarm, **non-blocking**: if swarm misses deadline, default to today's logic. |
| Cost overrun | Medium | Medium | Per-run USD cap; daily cap; auto-disable on breach; default to cheapest model in paper. |
| Hallucinated thesis triggers bad trade | Medium | High | Swarm is *advisory*; Bayesian + RiskManager remain authoritative; explicit `veto` is the only hard signal. |
| Compression loses critical context | Low | High | Layer 5 iterative summary preserves prior summaries; orphan tool-pair repair; `WorkspaceMemory` survives compactions. |
| Skill markdown drift / typos | Medium | Low | YAML frontmatter validated at load; schema test in CI. |
| Memory bloat | Low | Medium | JSONL with daily rotation; FTS5 vacuum cron. |
| Provider outage | Medium | Medium | Provider fallback chain (`openrouter → openai → anthropic → ollama`); offline `StubChatLLM` for paper. |

---

## 7. Operational Guardrails

- **Kill switch:** `SWARM_ENABLED=false` instantly disables all swarm calls; pipeline reverts to current behavior.
- **Per-cycle latency budget:** 12 s total. If breached for 3 cycles in a row, swarm auto-disables for 30 minutes.
- **Cost ceiling:** daily `AGENT_DAILY_USD_CAP` (default $20 paper / $50 live). On breach, swarm is shelved until UTC midnight.
- **Audit:** every `SwarmAdvice` is logged with full trace path; dashboard shows last 50 runs.
- **Human-in-the-loop for skill writes:** if `CHIRON_SKILL_WRITER` is on, a CHIRON-proposed skill change opens a PR; never auto-commits to `main`.

---

## 8. Test & Quality Plan

- Unit tests per module, target ≥ 85 % branch coverage on new code.
- Integration tests:
  - `test_pretrade_swarm_integration.py` (full pipeline with stub LLM).
  - `test_postmortem_loop.py` (closed trade → memory entry within 60 s).
- Backtest gate: rerun the existing strategy backtests; they must produce identical results when `SWARM_ENABLED=false`.
- Paper-trading gate: 48 h with swarm enabled; KPIs: 0 exit failures, ≤ 8 s p50 swarm latency, ≥ 3 vetoes, ≥ 1 postmortem memory written.

---

## 9. Rollout Checklist (for the executing agent / dev)

- [ ] Phase 0: directories, config, deps — green test.
- [ ] Phase 1: ReAct loop + StubChatLLM tests pass.
- [ ] Phase 2: 9 skills loaded; tool bridge round-trip works.
- [ ] Phase 3: 6 swarm presets pass DAG tests.
- [ ] Phase 4: paper bot runs 48 h with `SWARM_WEIGHT=0`.
- [ ] Phase 4: paper bot runs 48 h with `SWARM_WEIGHT=0.15`.
- [ ] Phase 5: postmortem memories visible in `/api/memory/search`.
- [ ] Phase 6: dashboard `/intelligence` page live.
- [ ] Phase 7: Monte Carlo + walk-forward + bootstrap CI tests pass.
- [ ] Phase 8: tiered live rollout per `LiveRolloutGate` decisions.

---

## 10. Out-of-Scope (explicitly deferred)

- Replacing the existing `BayesianDecisionEngine`. We *augment* it, not replace it.
- Building our own LLM inference stack. We use existing providers via `httpx`.
- Replacing the new portfolio overhaul (`src/engines/`, `src/portfolio/`). The swarm helps it; it doesn't supersede it.
- Adding ML model training. We borrow LLM inference + structured prompts only.
- Multi-language UI. English only for v1.

---

## 11. References

- HKUDS/Vibe-Trading — `agent/src/agent/loop.py` (5-layer compression).
- HKUDS/Vibe-Trading — `agent/src/swarm/presets/crypto_trading_desk.yaml` (DAG preset format).
- Existing internal: `docs/moonshot-cex-strategy-overhaul-masterplan-4ea98a.md` (portfolio overhaul plan).
- Existing internal: `src/chiron.py` (auto-promotion layer that will be extended).
- Existing internal: `src/portfolio/promotion_gates.py` (paper / live gates we reuse).

---

## 12. Glossary

- **ReAct loop:** the pattern of reason-then-act-then-observe used by tool-using LLMs.
- **5-layer compression:** the staged context-trimming strategy ported from Vibe-Trading.
- **Swarm:** a DAG of LLM agents executing in parallel layers, each with its own tools and skills.
- **SwarmAdvice:** the structured advisory output the swarm hands to the existing risk math.
- **SKILL.md:** a markdown file that encodes when/how to use a domain capability; loadable at runtime.
- **Postmortem swarm:** a nightly preset that reviews closed trades and writes lessons into persistent memory.

---
*End of masterplan_uplift.md*
