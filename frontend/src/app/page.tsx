"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { apiFetch } from "@/lib/api";
import Sidebar from "@/components/Sidebar";
import MobileNav from "@/components/MobileNav";
import YoloNavChart from "@/components/YoloNavChart";
import {
  RefreshCw,
  ExternalLink,
  FlaskConical,
  Wallet,
  Radar,
  PieChart,
  Activity,
  ShieldCheck,
  ShieldAlert,
} from "lucide-react";

type Gem = {
  symbol: string;
  name?: string;
  chain?: string;
  address?: string;
  url?: string;
  dex_id?: string;
  price_usd?: number;
  composite: number;
  potential?: number;
  momentum?: number;
  liquidity?: number;
  room?: number;
  social?: number;
  safety?: number;
  narrative?: number;
  market_cap?: number;
  liquidity_usd?: number;
  volume_24h?: number;
  volume_h6?: number;
  txns_24h?: number;
  buys_24h?: number;
  sells_24h?: number;
  traders_24h?: number;
  alpha?: number;
  age_days?: number;
  price_change_h1?: number;
  price_change_h6?: number;
  price_change_h24?: number;
  boosts?: number;
  meta?: string;
  source?: string;
  has_twitter?: boolean;
  has_telegram?: boolean;
  has_website?: boolean;
  social_count?: number;
  gate_passed?: boolean;
  gate_reasons?: string[];
  tradeable?: boolean;
  venue?: string;
};

type Holding = {
  symbol: string;
  chain?: string;
  address?: string;
  market_usd: number;
  pnl_pct: number;
  qty?: number;
  mark?: number;
  entry_price?: number;
  peak_price?: number;
  trail_armed?: boolean;
  cost_usd?: number;
};

type Dash = {
  desk?: string;
  autonomous?: boolean;
  live_armed?: boolean;
  paper_trades?: boolean;
  paper_mode?: boolean;
  equity_source?: string;
  binance_connected?: boolean;
  equity_usd: number;
  cash_usd: number;
  invested_usd: number;
  peak_equity: number;
  holdings: Holding[];
  gems: Gem[];
  fills: Array<Record<string, unknown>>;
  equity_history?: Array<{ t: number; v: number; cash_usd?: number; ts?: string }>;
  chain_mix?: Record<string, number>;
  n_discovered?: number;
  n_gate_pass?: number;
  chains?: string[];
  wallet?: {
    configured?: boolean;
    address?: string;
    match?: boolean | null;
    note?: string;
  };
  guards?: Record<string, unknown>;
};

const PILLARS = [
  { key: "momentum", label: "Mom" },
  { key: "liquidity", label: "Liq" },
  { key: "room", label: "Room" },
  { key: "social", label: "Soc" },
  { key: "safety", label: "Safe" },
  { key: "narrative", label: "Nar" },
] as const;

function money(n?: number) {
  if (n == null || Number.isNaN(n)) return "—";
  return `$${Number(n).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
}
function compact(n?: number) {
  if (n == null || Number.isNaN(n)) return "—";
  const x = Number(n);
  if (x >= 1e9) return `$${(x / 1e9).toFixed(1)}B`;
  if (x >= 1e6) return `$${(x / 1e6).toFixed(1)}M`;
  if (x >= 1e3) return `$${(x / 1e3).toFixed(0)}K`;
  return `$${x.toFixed(0)}`;
}
function num(n?: number) {
  if (n == null || Number.isNaN(n)) return "—";
  return Number(n).toFixed(1);
}
function pct(n?: number) {
  if (n == null || Number.isNaN(n)) return "—";
  const s = Number(n) >= 0 ? "+" : "";
  return `${s}${Number(n).toFixed(1)}%`;
}
function shortAddr(a?: string) {
  if (!a || a.length < 10) return a || "—";
  return `${a.slice(0, 6)}…${a.slice(-4)}`;
}

export default function Dashboard() {
  const [dash, setDash] = useState<Dash | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [mounted, setMounted] = useState(false);
  const [now, setNow] = useState("");
  const [chainFilter, setChainFilter] = useState<string>("all");

  const load = useCallback(async () => {
    try {
      setErr("");
      const d = await apiFetch("/api/dex/dashboard");
      setDash(d);
    } catch (e) {
      setErr(String(e));
    }
  }, []);

  useEffect(() => {
    setMounted(true);
    load();
    const t = setInterval(load, 15000);
    return () => clearInterval(t);
  }, [load]);

  useEffect(() => {
    const tick = () => setNow(new Date().toLocaleTimeString("en-US", { hour12: false }));
    tick();
    const t = setInterval(tick, 1000);
    return () => clearInterval(t);
  }, []);

  const runCycle = async () => {
    setBusy(true);
    try {
      await apiFetch("/api/dex/cycle", { method: "POST" });
      await load();
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
    }
  };

  const live = Boolean(dash?.live_armed);
  const holdings = dash?.holdings || [];
  const gems = useMemo(() => {
    const all = dash?.gems || [];
    if (chainFilter === "all") return all;
    return all.filter((g) => g.chain === chainFilter);
  }, [dash?.gems, chainFilter]);

  const investedPct =
    dash && dash.equity_usd > 0 ? (Number(dash.invested_usd || 0) / dash.equity_usd) * 100 : 0;
  const peak = Number(dash?.peak_equity || dash?.equity_usd || 0);
  const eq = Number(dash?.equity_usd || 0);
  const dd = peak > 0 ? ((eq - peak) / peak) * 100 : 0;
  const pnlVsPeak = eq - peak;

  const allocation = useMemo(() => {
    const chains =
      (
        dash as {
          balances?: {
            chains?: Record<string, { usd?: number; cash_usd?: number; native_usd?: number; tokens_usd?: number }>;
          };
        }
      )?.balances?.chains || {};
    // CASH = native ETH/stables only (never double-count tokens)
    const cashParts = Object.entries(chains)
      .map(([ch, b]) => {
        const ethUsd = Number(b.cash_usd ?? b.native_usd ?? 0);
        // fallback: if no token split yet, prefer dash.cash_usd for primary
        return { chain: ch, usd: ethUsd };
      })
      .filter((x) => x.usd > 0.005)
      .map((x) => ({
        symbol: `ETH·${x.chain.toUpperCase()}`,
        usd: x.usd,
        color: x.chain === "robinhood" ? "#f59e0b" : "#64748b",
      }));
    // If chain rows lack cash split, use top-level cash once
    if (cashParts.length === 0 && Number(dash?.cash_usd || 0) > 0.005) {
      cashParts.push({
        symbol: "ETH·WALLET",
        usd: Number(dash?.cash_usd || 0),
        color: "#f59e0b",
      });
    }
    const posParts = holdings.map((h) => ({
      symbol: `${h.symbol}${h.chain ? `·${String(h.chain).toUpperCase()}` : ""}`,
      usd: Number(h.market_usd || 0),
      color: "#22d3ee",
    }));
    const parts = [...cashParts, ...posParts].filter((p) => p.usd > 0.005);
    const total = parts.reduce((s, p) => s + p.usd, 0);
    return parts.map((p) => ({
      ...p,
      pct: total > 0 ? (p.usd / total) * 100 : 0,
    }));
  }, [holdings, dash]);

  const chainMix = dash?.chain_mix || {};
  const wallet = dash?.wallet;
  const balanceChains =
    (
      dash as {
        balances?: {
          chains?: Record<
            string,
            {
              usd?: number;
              native?: number;
              usdc?: number;
              usdg?: number;
              cash_usd?: number;
              native_usd?: number;
              tokens_usd?: number;
              error?: string;
            }
          >;
        };
      }
    )?.balances?.chains || {};

  const fundByNetwork = useMemo(() => {
    return Object.entries(balanceChains)
      .map(([ch, b]) => ({
        chain: ch,
        // Full chain NAV (ETH + tokens) — matches wallet app total
        usd: Number(b.usd || 0),
        native: Number(b.native || 0),
        nativeUsd: Number(b.cash_usd ?? b.native_usd ?? 0),
        tokensUsd: Number(b.tokens_usd || 0),
        usdc: Number(b.usdc || 0),
        usdg: Number(b.usdg || 0),
        error: b.error,
      }))
      .sort((a, b) => b.usd - a.usd);
  }, [balanceChains]);

  const primaryFund = fundByNetwork.find((f) => f.usd > 0);

  return (
    <div className="flex h-screen bg-[#050505] overflow-hidden text-slate-200">
      <Sidebar />
      <main className="flex-1 flex flex-col min-w-0 h-screen overflow-hidden">
        <header className="h-12 shrink-0 border-b border-cyan-900/25 bg-[#0A0F0D]/95 backdrop-blur flex items-center px-3 md:px-4 gap-2 md:gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-[10px] md:text-xs font-black tracking-[0.22em] uppercase neon-text-cyan mono">
                MOONSHOTDEX
              </span>
              <span
                className={`px-1.5 py-0.5 rounded text-[8px] font-bold mono tracking-wider border ${
                  live
                    ? "border-rose-500/40 bg-rose-500/10 text-rose-300"
                    : "border-cyan-500/40 bg-cyan-500/10 text-cyan-300"
                }`}
              >
                {live ? "LIVE" : "DISCOVERY"}
              </span>
              <span className="px-1.5 py-0.5 rounded text-[8px] font-bold mono border border-slate-600 text-slate-400">
                {(dash?.equity_source || "onchain").toUpperCase()}
              </span>
              <span
                className={`px-1.5 py-0.5 rounded text-[8px] font-bold mono border ${
                  wallet?.match
                    ? "border-emerald-500/40 text-emerald-300"
                    : "border-amber-500/40 text-amber-300"
                }`}
              >
                {wallet?.match ? `WALLET ${wallet.address}` : wallet?.note || "NO WALLET"}
              </span>
            </div>
            <p className="text-[9px] mono text-slate-600 truncate">
              Desk mirrors DexScreener ⚡ boosts + GT/CG · Tradeable = GoPlus-clean moonshot band only
            </p>
          </div>
          <div className="ml-auto flex items-center gap-2">
            <button
              onClick={runCycle}
              disabled={busy}
              className="flex items-center gap-1.5 px-2.5 py-1.5 text-[10px] mono border border-amber-500/40 text-amber-300 hover:bg-amber-500/10 disabled:opacity-40 rounded"
            >
              <RefreshCw size={11} className={busy ? "animate-spin" : ""} />
              {busy ? "SCANNING…" : "RUN DISCOVERY"}
            </button>
            <span className="text-[10px] mono text-slate-600">{mounted ? now : "--:--:--"}</span>
          </div>
        </header>

        <div className="flex-1 min-h-0 overflow-y-auto touch-scroll mobile-pb">
          <div className="p-2 md:p-3 space-y-3 max-w-[1700px] mx-auto">
            {err && (
              <div className="text-rose-400 text-xs mono border border-rose-500/30 p-3 rounded">{err}</div>
            )}

            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2">
              <Kpi
                label="WALLET EQUITY"
                value={money(dash?.equity_usd)}
                accent="text-cyan-300"
                sub={
                  primaryFund
                    ? `${primaryFund.chain.toUpperCase()} ${money(primaryFund.usd)} (ETH ${money(primaryFund.nativeUsd)}+tok)`
                    : "no funds on-chain"
                }
              />
              <Kpi
                label="ON-CHAIN CASH"
                value={money(dash?.cash_usd)}
                sub="ETH/stables only"
              />
              <Kpi label="INVESTED" value={money(dash?.invested_usd)} accent="text-emerald-300" />
              <Kpi label="TRADEABLE" value={String((dash as { n_tradeable?: number })?.n_tradeable ?? 0)} />
              <Kpi label="DISCOVERED" value={String(dash?.n_discovered ?? gems.length)} accent="text-violet-300" />
              <Kpi label="GATE PASS" value={String(dash?.n_gate_pass ?? 0)} accent="text-emerald-300" />
            </div>

            <div className="grid lg:grid-cols-12 gap-3">
              <section className="lg:col-span-5 panel p-3">
                <div className="flex items-center justify-between mb-2">
                  <div className="text-[10px] mono tracking-widest text-slate-500 uppercase">Wallet NAV (on-chain)</div>
                  <span className="text-[9px] mono text-slate-600">
                    {dash?.equity_source || "onchain"} · binance: off
                  </span>
                </div>
                <div className="text-3xl font-black mono text-cyan-300">{money(eq)}</div>
                <div className="text-[11px] mono text-slate-500 mt-1">
                  vs peak {pnlVsPeak >= 0 ? "+" : ""}
                  {money(pnlVsPeak)} · Peak {money(peak)} · DD {dd.toFixed(2)}%
                </div>
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {fundByNetwork.map((f) => (
                    <span
                      key={f.chain}
                      className={`px-1.5 py-0.5 rounded text-[9px] mono border ${
                        f.usd > 0
                          ? "border-amber-500/40 bg-amber-500/10 text-amber-200"
                          : "border-white/5 text-slate-600"
                      }`}
                      title={`ETH ${money(f.nativeUsd)} · tokens ${money(f.tokensUsd)}`}
                    >
                      {f.chain.toUpperCase()} {money(f.usd)}
                      {f.tokensUsd > 0 ? (
                        <span className="text-slate-500"> · eth {money(f.nativeUsd)}</span>
                      ) : null}
                    </span>
                  ))}
                </div>
                <div className="mt-3 h-28">
                  <YoloNavChart
                    history={(dash?.equity_history || []).map((p) => ({
                      t: p.t,
                      v: p.v,
                      cash_usd: p.cash_usd,
                    }))}
                    peak={peak}
                    currentEquity={eq}
                  />
                </div>
              </section>

              <section className="lg:col-span-3 panel p-3">
                <div className="flex items-center gap-1.5 text-[10px] mono tracking-widest text-slate-500 uppercase mb-2">
                  <PieChart size={12} /> Allocation
                </div>
                <div className="space-y-1.5">
                  {allocation.map((a) => (
                    <div key={a.symbol} className="flex items-center gap-2 text-[10px] mono">
                      <span className="w-20 truncate text-slate-400">{a.symbol}</span>
                      <div className="flex-1 h-1.5 bg-white/5 rounded overflow-hidden">
                        <div
                          className="h-full rounded"
                          style={{ width: `${Math.min(100, a.pct)}%`, background: a.color }}
                        />
                      </div>
                      <span className="w-14 text-right text-slate-300">{money(a.usd)}</span>
                    </div>
                  ))}
                  {allocation.length === 0 && (
                    <div className="text-slate-600 text-[11px] mono">Empty book — run discovery.</div>
                  )}
                </div>
              </section>

              <section className="lg:col-span-4 panel p-3">
                <div className="flex items-center gap-1.5 text-[10px] mono tracking-widest text-slate-500 uppercase mb-2">
                  <Radar size={12} /> Chain mix (desk)
                </div>
                <div className="flex flex-wrap gap-1.5 mb-3">
                  <Chip active={chainFilter === "all"} onClick={() => setChainFilter("all")}>
                    ALL
                  </Chip>
                  {Object.entries(chainMix)
                    .sort((a, b) => b[1] - a[1])
                    .map(([ch, n]) => (
                      <Chip key={ch} active={chainFilter === ch} onClick={() => setChainFilter(ch)}>
                        {ch.toUpperCase()} {n}
                      </Chip>
                    ))}
                </div>
                <div className="flex items-start gap-2 text-[10px] mono text-slate-400">
                  <Wallet size={14} className="text-cyan-400 shrink-0 mt-0.5" />
                  <div>
                    <div>EVM wallet: {wallet?.address || "—"}</div>
                    <div className={wallet?.match ? "text-emerald-400" : "text-amber-400"}>
                      key match: {wallet?.match == null ? "—" : wallet.match ? "YES" : "NO"} · {wallet?.note}
                    </div>
                    <div className="text-slate-500 mt-1 space-y-1">
                      {fundByNetwork.map((f) => {
                        const funded = f.usd > 0;
                        return (
                          <div
                            key={f.chain}
                            className={`flex items-center gap-2 ${funded ? "text-amber-200" : "text-slate-600"}`}
                          >
                            <span
                              className={`w-[72px] shrink-0 text-[9px] font-bold tracking-wide ${
                                funded ? "text-amber-300" : "text-slate-600"
                              }`}
                            >
                              {f.chain.toUpperCase()}
                            </span>
                            <span className={funded ? "text-cyan-300" : ""}>
                              {f.error ? f.error.slice(0, 36) : money(f.usd)}
                            </span>
                            <span className="text-slate-600 truncate">
                              {funded
                                ? `ETH ${money(f.nativeUsd)}${f.native ? ` (${f.native})` : ""}${
                                    f.tokensUsd > 0 ? ` · tok ${money(f.tokensUsd)}` : ""
                                  }`
                                : "empty"}
                            </span>
                          </div>
                        );
                      })}
                    </div>
                    <div className="text-slate-600 mt-1">
                      NAV = ETH + open tokens (matches wallet). Cash KPI = ETH only.
                    </div>
                  </div>
                </div>
              </section>
            </div>

            {/* Holdings */}
            <section className="panel overflow-hidden">
              <div className="px-3 py-2 border-b border-white/5 flex items-center gap-2">
                <Activity size={13} className="text-cyan-400" />
                <h2 className="text-[10px] mono tracking-widest text-cyan-300 uppercase">
                  {dash?.live_armed ? "Live Holdings" : dash?.autonomous ? "Auto Book (paper)" : "Holdings"}
                </h2>
                <span className="text-[9px] mono text-slate-600 ml-auto">{holdings.length} positions</span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-[10px] mono">
                  <thead className="text-slate-500">
                    <tr className="border-b border-white/5">
                      <th className="text-left px-3 py-2">Asset</th>
                      <th className="text-left px-2 py-2">Chain</th>
                      <th className="text-right px-2 py-2">Value</th>
                      <th className="text-right px-2 py-2">PnL</th>
                      <th className="text-right px-2 py-2">Mark</th>
                      <th className="text-left px-2 py-2">Trail</th>
                    </tr>
                  </thead>
                  <tbody>
                    {holdings.map((h) => (
                      <tr key={`${h.chain}-${h.symbol}`} className="border-b border-white/[0.03]">
                        <td className="px-3 py-1.5 font-semibold">{h.symbol}</td>
                        <td className="px-2 py-1.5 text-cyan-400">{(h.chain || "—").toUpperCase()}</td>
                        <td className="px-2 py-1.5 text-right">{money(h.market_usd)}</td>
                        <td
                          className={`px-2 py-1.5 text-right ${
                            Number(h.pnl_pct) >= 0 ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {pct(h.pnl_pct)}
                        </td>
                        <td className="px-2 py-1.5 text-right text-slate-400">{h.mark?.toPrecision?.(4) ?? "—"}</td>
                        <td className="px-2 py-1.5 text-slate-500">{h.trail_armed ? "ARMED" : "—"}</td>
                      </tr>
                    ))}
                    {holdings.length === 0 && (
                      <tr>
                        <td colSpan={6} className="px-3 py-4 text-slate-600">
                          No paper positions yet.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </section>

            {/* Discovery desk */}
            <section className="panel overflow-hidden">
              <div className="px-3 py-2 border-b border-white/5 flex items-center gap-2 flex-wrap">
                <FlaskConical size={13} className="text-violet-400" />
                <h2 className="text-[10px] mono tracking-widest text-violet-300 uppercase">
                  Research Desk — Discovered Tokens
                </h2>
                <span className="text-[9px] mono text-slate-600">
                  Alpha rank: vol → traders → txns → social → rug · ⚡ boost ≠ top · SCAM banned
                </span>
                <span className="ml-auto text-[9px] mono text-slate-600 flex items-center gap-1">
                  <Radar size={11} /> {gems.length} shown
                </span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-[10px] mono">
                  <thead className="text-slate-500">
                    <tr className="border-b border-white/5">
                      <th className="text-left px-3 py-2">#</th>
                      <th className="text-left px-2 py-2">Token</th>
                      <th className="text-left px-2 py-2">Network</th>
                      <th className="text-right px-2 py-2">Book</th>
                      <th className="text-right px-2 py-2">Pot</th>
                      <th className="text-right px-2 py-2">Safe</th>
                      {PILLARS.map((p) => (
                        <th key={p.key} className="text-right px-1.5 py-2 hidden lg:table-cell">
                          {p.label}
                        </th>
                      ))}
                      <th className="text-right px-2 py-2">MCap</th>
                      <th className="text-right px-2 py-2">Liq</th>
                      <th className="text-right px-2 py-2">Vol24h</th>
                      <th className="text-right px-2 py-2 hidden md:table-cell">Txns</th>
                      <th className="text-right px-2 py-2 hidden lg:table-cell">Traders</th>
                      <th className="text-right px-2 py-2 hidden md:table-cell">H6</th>
                      <th className="text-right px-2 py-2 hidden md:table-cell">H24</th>
                      <th className="text-right px-2 py-2 hidden xl:table-cell">Turn%</th>
                      <th className="text-left px-2 py-2">Social</th>
                      <th className="text-left px-2 py-2">Src</th>
                      <th className="text-left px-2 py-2">Trade?</th>
                      <th className="text-left px-2 py-2">Gate</th>
                      <th className="text-left px-2 py-2">Link</th>
                    </tr>
                  </thead>
                  <tbody>
                    {gems.map((g, i) => (
                      <tr
                        key={`${g.chain}-${g.address}-${i}`}
                        className="border-b border-white/[0.03] hover:bg-white/[0.02]"
                      >
                        <td className="px-3 py-1.5 text-slate-600">{i + 1}</td>
                        <td className="px-2 py-1.5">
                          <div className="font-semibold text-slate-100">{g.symbol}</div>
                          <div className="text-[9px] text-slate-600 truncate max-w-[120px]">
                            {g.name}
                            {g.meta ? ` · ${g.meta}` : ""}
                          </div>
                          <div className="text-[9px] text-slate-700">{shortAddr(g.address)}</div>
                        </td>
                        <td className="px-2 py-1.5">
                          <span className="text-cyan-400">{(g.chain || "?").toUpperCase()}</span>
                          {g.dex_id ? <div className="text-[9px] text-slate-600">{g.dex_id}</div> : null}
                        </td>
                        <td className="px-2 py-1.5 text-right text-emerald-300 font-semibold">
                          {num(g.composite)}
                        </td>
                        <td className="px-2 py-1.5 text-right text-violet-300">{num(g.potential)}</td>
                        <td className="px-2 py-1.5 text-right">{num(g.safety)}</td>
                        {PILLARS.map((p) => (
                          <td key={p.key} className="px-1.5 py-1.5 text-right text-slate-400 hidden lg:table-cell">
                            {num(Number((g as Record<string, unknown>)[p.key] as number))}
                          </td>
                        ))}
                        <td className="px-2 py-1.5 text-right text-slate-400">{compact(g.market_cap)}</td>
                        <td className="px-2 py-1.5 text-right text-slate-400">{compact(g.liquidity_usd)}</td>
                        <td className="px-2 py-1.5 text-right text-cyan-300 font-semibold">{compact(g.volume_24h)}</td>
                        <td className="px-2 py-1.5 text-right text-slate-400 hidden md:table-cell">
                          {compact(g.txns_24h)}
                        </td>
                        <td className="px-2 py-1.5 text-right text-slate-400 hidden lg:table-cell">
                          {compact((g as { traders_24h?: number }).traders_24h ?? g.buys_24h)}
                        </td>
                        <td
                          className={`px-2 py-1.5 text-right hidden md:table-cell ${
                            Number(g.price_change_h6) >= 0 ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {pct(g.price_change_h6)}
                        </td>
                        <td
                          className={`px-2 py-1.5 text-right hidden md:table-cell ${
                            Number(g.price_change_h24) >= 0 ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {pct(g.price_change_h24)}
                        </td>
                        <td className="px-2 py-1.5 text-right text-slate-500 hidden xl:table-cell">
                          {num((g as { vol_mcap_pct?: number }).vol_mcap_pct)}%
                          <div className="text-[8px] text-slate-700">{g.age_days != null ? `${g.age_days}d` : ""}</div>
                        </td>
                        <td className="px-2 py-1.5 text-[9px] text-slate-400">
                          {[
                            g.has_twitter ? "X" : null,
                            g.has_telegram ? "TG" : null,
                            g.has_website ? "WEB" : null,
                            g.boosts ? `B${g.boosts}` : null,
                          ]
                            .filter(Boolean)
                            .join(" · ") || "—"}
                        </td>
                        <td className="px-2 py-1.5 text-[9px] text-slate-500">
                          {(g as { source?: string }).source || "—"}
                          {(g as { meta?: string }).meta ? (
                            <div className="truncate max-w-[80px]">{(g as { meta?: string }).meta}</div>
                          ) : null}
                        </td>
                        <td className="px-2 py-1.5">
                          {g.tradeable ? (
                            <span className="text-emerald-400">YES</span>
                          ) : (
                            <span className="text-slate-500" title="Hot watch only — not gate-clean moonshot">
                              WATCH
                            </span>
                          )}
                        </td>
                        <td className="px-2 py-1.5">
                          {g.gate_passed ? (
                            <span className="inline-flex items-center gap-0.5 text-emerald-400">
                              <ShieldCheck size={11} /> OK
                            </span>
                          ) : (
                            <span
                              className="inline-flex items-center gap-0.5 text-amber-400"
                              title={(g.gate_reasons || []).join(", ")}
                            >
                              <ShieldAlert size={11} /> {(g.gate_reasons || ["fail"])[0]}
                            </span>
                          )}
                        </td>
                        <td className="px-2 py-1.5">
                          {g.url ? (
                            <a
                              href={g.url}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 text-cyan-400 hover:underline"
                            >
                              DS <ExternalLink size={10} />
                            </a>
                          ) : (
                            "—"
                          )}
                        </td>
                      </tr>
                    ))}
                    {gems.length === 0 && (
                      <tr>
                        <td colSpan={16} className="px-3 py-6 text-slate-600 text-center">
                          No discoveries yet — hit RUN DISCOVERY.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </section>

            {/* Fills */}
            <section className="panel overflow-hidden">
              <div className="px-3 py-2 border-b border-white/5 text-[10px] mono tracking-widest text-slate-500 uppercase">
                Paper fills
              </div>
              <ul className="divide-y divide-white/[0.03] max-h-48 overflow-y-auto">
                {(dash?.fills || []).slice(0, 20).map((f, i) => (
                  <li key={i} className="px-3 py-1.5 text-[10px] mono text-slate-400">
                    {String(f.side || "").toUpperCase()} {String(f.symbol || "")}
                    {f.chain ? ` · ${String(f.chain)}` : ""} · {money(Number(f.usd || 0))}
                    {f.reason ? ` · ${String(f.reason)}` : ""}
                    {f.paper ? " · paper" : ""}
                  </li>
                ))}
                {(dash?.fills || []).length === 0 && (
                  <li className="px-3 py-3 text-[11px] mono text-slate-600">No fills yet.</li>
                )}
              </ul>
            </section>
          </div>
        </div>
        <MobileNav />
      </main>
    </div>
  );
}

function Kpi({
  label,
  value,
  accent,
  sub,
}: {
  label: string;
  value: string;
  accent?: string;
  sub?: string;
}) {
  return (
    <div className="panel px-3 py-2">
      <div className="text-[8px] mono tracking-widest text-slate-600 uppercase">{label}</div>
      <div className={`text-lg font-bold mono ${accent || "text-slate-200"}`}>{value}</div>
      {sub ? <div className="text-[9px] mono text-amber-300/90 mt-0.5 truncate">{sub}</div> : null}
    </div>
  );
}

function Chip({
  children,
  active,
  onClick,
}: {
  children: React.ReactNode;
  active?: boolean;
  onClick?: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`px-2 py-0.5 rounded text-[9px] mono border ${
        active
          ? "border-cyan-500/50 bg-cyan-500/10 text-cyan-300"
          : "border-white/10 text-slate-500 hover:text-slate-300"
      }`}
    >
      {children}
    </button>
  );
}
