# Moonshot-CEX: Lean Hybrid Intelligence Dynamics

This document explains the interplay between Moonshot-CEX's deterministic trading engines (Math/Data) and its non-deterministic, multi-agent intelligence layer (LLMs/Swarm). 

## 1. The Core Architecture: "Math First, LLM Second"

Moonshot-CEX does not let AI agents trade blindly. It uses a **Bayesian Decision Engine** as the absolute authority, which is augmented by a **Swarm Engine** acting as an advisory committee.

### The Pipeline
1. **Watcher & Regime Engine (Data):** Scans 500+ pairs. Identifies the macro and micro market regime (Bull, Bear, Sideways, Choppy).
2. **Bayesian Engine (Math):** Finds a technical setup (e.g., a momentum breakout). Calculates a baseline mathematical probability (Prior + TA likelihood + Volatility likelihood = **Posterior**).
3. **Swarm Engine (LLM):** If the setup passes initial math filters, the Bayesian Engine calls the Swarm Engine. It passes the exact context to a multi-agent committee (e.g., the `pretrade_committee`).
4. **Action (Synthesis):** The Swarm returns a structured `SwarmAdvice` (verdict, conviction, +/-% adjustment). The Bayesian Engine adjusts its posterior probability. If the Swarm issues a `"veto"`, the trade is killed immediately. Otherwise, if the adjusted posterior passes the threshold, execution begins.

---

## 2. Dynamic Regime "Gear Shifting"

The bot constantly measures market health and dynamically shifts gears to protect capital. This happens on two levels: **Systemic (Math)** and **Cognitive (LLM)**.

### Systemic Gear Shifting (`REGIME_SCALE`)
The `RegimeEngine` classifies the market. Based on this, the `RiskManager` and `PositionManager` instantly scale their parameters:
*   **Bull Regime:** Extends Stop-Loss distance (x1.4), widens trailing stops (x1.3), and increases time-to-exit limits (x1.5) to let winners run.
*   **Sideways Regime:** Baseline parameters (x1.0).
*   **Bear Regime:** Tightens Stop-Loss (x0.7), tightens trailing stops (x0.8), and cuts trades loose much faster (x0.6) to prevent bleeding.
*   **Choppy Regime:** Extremely tight leashes. Many setups are mathematically suppressed before they even reach the agents.

### Cognitive Gear Shifting
Agents are given the current regime as part of their prompt context. 
If an agent sees a "Breakout" setup during a "Choppy" regime, its underlying `SKILL.md` (e.g., SMC or Multi-factor) instructs it to be highly skeptical of fakeouts. The agent will likely reduce conviction or issue a veto.

---

## 3. The Swarm Engine & Multi-Agent DAGs

The Swarm Engine operates via **YAML Presets** that define a Directed Acyclic Graph (DAG) of agents. 

**Example: The Pre-Trade Committee**
When evaluating a trade, the system doesn't ask just one LLM. It spins up three:
1.  **Layer 1 (Parallel):**
    *   **Bull Analyst:** Tasked exclusively with finding reasons the trade will succeed (upside potential, liquidity grabs).
    *   **Bear Analyst:** Tasked exclusively with tearing the setup apart (hidden resistances, funding rate traps).
2.  **Layer 2 (Sequential):**
    *   **Risk Officer:** Takes the outputs of both the Bull and the Bear, applies strict risk skills, and synthesizes the final `SwarmAdvice`.

Because they run in parallel via `asyncio`, latency is kept low (usually under 2 seconds for smaller models).

---

## 4. Skills & Persistent Memory

To prevent the LLMs from giving generic advice, Moonshot uses **Skills** and **Memory**.

*   **Skills (`src/skills`):** Domain-specific markdown files (e.g., `perp-funding-basis`, `liquidation-heatmap`, `correlation-stress`). When an agent is loaded, the `SkillLoader` injects these explicit trading rules into its system prompt. The agent "learns" how to read funding rates like a quant.
*   **Persistent Memory (`src/agent/persistent_memory.py`):** Uses an FTS5 SQLite database. If the bot got chopped up by a fakeout on `SUI` yesterday, the Nightly Review agent saves a memory entry. Today, when trading `SUI`, the Pre-trade committee searches memory, sees the recent fakeout history, and acts more defensively.

---

## 5. Real-World Scenarios

### Scenario A: The Bull Market Breakout (Full Alignment)
*   **Context:** BTC is pushing all-time highs. RegimeEngine reads `Bull`.
*   **Math:** Bayesian Engine spots a momentum setup on SOL. High TA score. Posterior = 0.68.
*   **Swarm:** The Bull Analyst loves it. The Bear Analyst warns about slight overextension. The Risk Officer notes that in a `Bull` regime, momentum usually carries. 
*   **Result:** Swarm verdict: `proceed`. Confidence adjust: `+0.15`.
*   **Action:** Bayesian posterior jumps to 0.83. Trade executes. Stop-losses are dynamically widened by the `Bull` gear-shift to let the trade breathe.

### Scenario B: The Choppy Fakeout (Swarm Veto)
*   **Context:** Weekend trading. Low volume. RegimeEngine reads `Choppy`.
*   **Math:** Bayesian Engine spots a breakout on WIF. Math looks decent locally. Posterior = 0.62.
*   **Swarm:** Bull Analyst sees the breakout. Bear Analyst, using the `liquidation-heatmap` skill, notes that funding is excessively positive and there's a massive liquidity cluster right below the current price. 
*   **Result:** Risk Officer steps in. Sees the `Choppy` regime + bad funding + Bear thesis. Verdict: `veto`.
*   **Action:** Bayesian Engine receives the veto. Posterior is forced to `0.0`. Trade is skipped, saving the bot from a guaranteed stop-out.

### Scenario C: The Nightly Quant (Chiron & Walk-Forward)
*   **Context:** 2:00 AM UTC. No active trades.
*   **Action:** The `nightly_research_run` swarm preset activates.
*   **Process:** A squad of agents (Funding Scanner, Liquidation Scanner, Research Compiler) scans the entire market history for the day. They use the `backtest-diagnose` skill and trigger the `run_walk_forward` and `run_monte_carlo` Python functions.
*   **Result:** They notice that the `momentum` setup has a 30% degradation out-of-sample over the last 3 days. The swarm outputs a proposal to Chiron to raise the minimum TA threshold. Chiron persists this as a new override in `chiron_promotions.json`.

### Scenario D: The Orphan Sweep & Risk Cap
*   **Context:** Flash crash causes exchange API rate limits.
*   **Action:** An order is stuck. The `PositionManager` fails to close it via normal means. 
*   **Systemic Safety:** The hardcoded `_MIN_POSITION_USD` and absolute $2500 maximum caps prevent the bot from retrying with massive size. The `has_failed_exits` flag triggers, pausing new entries.
*   **Memory:** The `postmortem_review` agent looks at the trace logs, identifies the API failure, logs a memory about "Binance API latency during high vol", and the bot safely resets via the orphan sweep loop.
