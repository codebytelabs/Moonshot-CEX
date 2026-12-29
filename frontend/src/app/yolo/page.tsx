"use client";

import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import Sidebar from "@/components/Sidebar";
import MobileNav from "@/components/MobileNav";
import { Rocket, RefreshCw, Wallet, Radar, Layers } from "lucide-react";

type Holding = {
  symbol: string;
  name: string;
  tier: string;
  category: string;
  weight_pct: number;
  market_usd: number;
  pnl_pct: number;
  composite: number;
  action: string;
  action_reason: string;
  mark: number;
};

type UniItem = {
  symbol: string;
  composite: number;
  venue?: string;
  chain?: string;
  category?: string;
  market_cap?: number;
  volume_24h?: number;
  spot_executable?: boolean;
  alpha_only?: boolean;
  action?: string;
  action_reason?: string;
  target_weight?: number;
  tier?: string;
};

type Snapshot = {
  equity_usd: number;
  cash_usd: number;
  invested_usd: number;
  paper_mode: boolean;
  live_armed?: boolean;
  holdings: Holding[];
  watchlist: UniItem[];
  universe_top?: UniItem[];
  orders: Array<{
    side: string;
    symbol: string;
    notional_usd: number;
    action: string;
    reason: string;
    venue?: string;
  }>;
  fills: Array<{
    side: string;
    symbol: string;
    usd: number;
    price?: number;
    venue?: string;
    error?: string;
    alert?: boolean;
  }>;
  actions_summary: Record<string, number>;
};

const ACTION_COLOR: Record<string, string> = {
  StrongBuy: "text-emerald-400 bg-emerald-500/10 border-emerald-500/30",
  Buy: "text-cyan-400 bg-cyan-500/10 border-cyan-500/30",
  Hold: "text-slate-300 bg-slate-500/10 border-slate-500/30",
  Sell: "text-amber-400 bg-amber-500/10 border-amber-500/30",
  StrongSell: "text-rose-400 bg-rose-500/10 border-rose-500/30",
};

export default function YoloPage() {
  const [snap, setSnap] = useState<Snapshot | null>(null);
  const [status, setStatus] = useState<Record<string, unknown> | null>(null);
  const [universe, setUniverse] = useState<UniItem[]>([]);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setErr("");
      const st = await apiFetch("/api/yolo/status");
      setStatus(st);
      try {
        const pf = await apiFetch("/api/yolo/portfolio");
        setSnap(pf);
        setUniverse(pf.universe_top || []);
      } catch {
        setSnap(null);
      }
      try {
        const uni = await apiFetch("/api/yolo/universe?limit=40");
        if (uni.items?.length) setUniverse(uni.items);
      } catch {
        /* optional */
      }
    } catch (e) {
      setErr(String(e));
    }
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(load, 15000);
    return () => clearInterval(t);
  }, [load]);

  const runCycle = async () => {
    setBusy(true);
    try {
      await apiFetch("/api/yolo/run", { method: "POST" });
      await load();
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
    }
  };

  const live = Boolean(status?.live_armed);
  const alphaAlerts = (snap?.fills || []).filter((f) => f.alert || f.error?.includes("alpha_only"));

  return (
    <div className="flex h-screen bg-[#070B09] text-slate-200">
      <Sidebar />
      <main className="flex-1 overflow-y-auto pb-16 md:pb-0">
        <header className="sticky top-0 z-10 border-b border-cyan-900/20 bg-[#070B09]/90 backdrop-blur px-4 py-3 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Rocket className="text-amber-400" size={18} />
            <div>
              <h1 className="text-sm font-black tracking-widest mono text-amber-300">YOLO · BINANCE SPOT + ALPHA</h1>
              <p className="text-[10px] text-slate-500 mono">
                discover → gate → StrongBuy/Sell mind → grow the book
              </p>
            </div>
          </div>
          <button
            onClick={runCycle}
            disabled={busy}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs mono border border-amber-500/40 text-amber-300 hover:bg-amber-500/10 disabled:opacity-40 rounded"
          >
            <RefreshCw size={12} className={busy ? "animate-spin" : ""} />
            {busy ? "RUNNING…" : "RUN CYCLE"}
          </button>
        </header>

        <div className="p-4 space-y-4 max-w-6xl mx-auto">
          {err && (
            <div className="text-rose-400 text-xs mono border border-rose-500/30 p-3 rounded">{err}</div>
          )}

          <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
            <Stat label="EQUITY" value={money(snap?.equity_usd ?? status?.equity_usd)} />
            <Stat label="CASH" value={money(snap?.cash_usd ?? status?.cash_usd)} />
            <Stat label="INVESTED" value={money(snap?.invested_usd ?? status?.invested_usd)} />
            <Stat
              label="MODE"
              value={live ? "LIVE" : "PAPER"}
              accent={live ? "text-rose-400" : "text-cyan-400"}
            />
            <Stat
              label="ALPHA IN UNIVERSE"
              value={String(status?.alpha_in_universe ?? "—")}
              accent="text-amber-300"
            />
          </div>

          {snap?.actions_summary && (
            <div className="flex flex-wrap gap-2">
              {Object.entries(snap.actions_summary).map(([k, v]) => (
                <span key={k} className={`text-[10px] mono px-2 py-1 border rounded ${ACTION_COLOR[k] || ""}`}>
                  {k} ×{v}
                </span>
              ))}
            </div>
          )}

          {alphaAlerts.length > 0 && (
            <div className="border border-amber-500/30 bg-amber-500/5 rounded p-3 text-xs text-amber-200">
              <div className="mono text-[10px] tracking-wider mb-1">ALPHA-ONLY ALERTS (buy in Binance Alpha UI)</div>
              {alphaAlerts.map((f, i) => (
                <div key={i} className="mono text-[11px]">
                  {f.side.toUpperCase()} {f.symbol} — {f.error || "manual Alpha desk"}
                </div>
              ))}
            </div>
          )}

          <section className="border border-cyan-900/20 rounded overflow-hidden">
            <div className="px-3 py-2 border-b border-cyan-900/20 flex items-center gap-2">
              <Wallet size={14} className="text-cyan-400" />
              <h2 className="text-xs mono tracking-wider text-cyan-300">HOLDINGS</h2>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="text-slate-500 mono text-[10px]">
                  <tr>
                    <th className="text-left p-2">Asset</th>
                    <th className="text-left p-2">Action</th>
                    <th className="text-right p-2">Score</th>
                    <th className="text-right p-2">Wt</th>
                    <th className="text-right p-2">Value</th>
                    <th className="text-right p-2">PnL%</th>
                    <th className="text-left p-2">Why</th>
                  </tr>
                </thead>
                <tbody>
                  {(snap?.holdings || []).length === 0 && (
                    <tr>
                      <td colSpan={7} className="p-4 text-slate-500">
                        No holdings yet — run a cycle.
                      </td>
                    </tr>
                  )}
                  {(snap?.holdings || []).map((h) => (
                    <tr key={h.symbol} className="border-t border-cyan-900/10 hover:bg-white/[0.02]">
                      <td className="p-2">
                        <div className="font-semibold text-slate-100">{h.symbol}</div>
                        <div className="text-[10px] text-slate-500">
                          {h.tier} · {h.category}
                        </div>
                      </td>
                      <td className="p-2">
                        <span className={`px-1.5 py-0.5 border rounded text-[10px] mono ${ACTION_COLOR[h.action] || ""}`}>
                          {h.action}
                        </span>
                      </td>
                      <td className="p-2 text-right mono">{fmt(h.composite)}</td>
                      <td className="p-2 text-right mono">{pct(h.weight_pct)}</td>
                      <td className="p-2 text-right mono">{money(h.market_usd)}</td>
                      <td className={`p-2 text-right mono ${h.pnl_pct >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                        {fmt(h.pnl_pct)}%
                      </td>
                      <td className="p-2 text-slate-500 text-[10px]">{h.action_reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <div className="grid md:grid-cols-2 gap-4">
            <section className="border border-cyan-900/20 rounded overflow-hidden">
              <div className="px-3 py-2 border-b border-cyan-900/20 text-xs mono text-amber-300 tracking-wider flex items-center gap-2">
                <Radar size={14} /> SPOT + ALPHA UNIVERSE
              </div>
              <ul className="divide-y divide-cyan-900/10 max-h-96 overflow-y-auto">
                {universe.slice(0, 30).map((w) => (
                  <li key={`${w.venue}-${w.symbol}`} className="px-3 py-2 flex justify-between gap-2 text-xs">
                    <div>
                      <span className="font-semibold">{w.symbol}</span>
                      <span className="ml-2 text-[10px] mono text-slate-500">
                        {(w.venue || "spot").toUpperCase()}
                        {w.chain ? ` · ${w.chain}` : ""}
                        {w.alpha_only ? " · ALPHA-ONLY" : ""}
                      </span>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="mono text-slate-400">{fmt(w.composite)}</span>
                      {w.spot_executable === false && (
                        <span className="text-[9px] text-amber-400 mono">UI</span>
                      )}
                    </div>
                  </li>
                ))}
                {universe.length === 0 && (
                  <li className="p-3 text-slate-500 text-xs">Empty — run a cycle to pull Spot + Alpha.</li>
                )}
              </ul>
            </section>

            <section className="border border-cyan-900/20 rounded overflow-hidden">
              <div className="px-3 py-2 border-b border-cyan-900/20 text-xs mono text-cyan-300 tracking-wider flex items-center gap-2">
                <Layers size={14} /> ENTRIES / FILLS
              </div>
              <ul className="divide-y divide-cyan-900/10 max-h-96 overflow-y-auto">
                {(snap?.watchlist || []).slice(0, 12).map((w) => (
                  <li key={`w-${w.symbol}`} className="px-3 py-2 flex justify-between gap-2 text-xs">
                    <div>
                      <span className="font-semibold">{w.symbol}</span>
                      <span className="text-slate-500 ml-2 text-[10px]">
                        {w.tier} · {(w.venue || "spot").toUpperCase()}
                      </span>
                    </div>
                    <span className={`px-1.5 py-0.5 border rounded text-[10px] mono ${ACTION_COLOR[w.action || ""] || ""}`}>
                      {w.action}
                    </span>
                  </li>
                ))}
                {(snap?.fills || []).map((f, i) => (
                  <li key={`f-${i}`} className="px-3 py-2 text-xs flex justify-between mono">
                    <span className={f.side === "buy" ? "text-emerald-400" : "text-rose-400"}>
                      {f.side.toUpperCase()} {f.symbol}
                      {f.venue ? ` · ${f.venue}` : ""}
                      {f.error ? ` · ${f.error}` : ""}
                    </span>
                    <span>${Number(f.usd || 0).toFixed(2)}</span>
                  </li>
                ))}
              </ul>
            </section>
          </div>
        </div>
      </main>
      <MobileNav />
    </div>
  );
}

function Stat({
  label,
  value,
  accent,
}: {
  label: string;
  value: string;
  accent?: string;
}) {
  return (
    <div className="border border-cyan-900/20 rounded p-3 bg-[#0A0F0D]">
      <div className="text-[10px] mono text-slate-500 tracking-wider">{label}</div>
      <div className={`text-lg font-semibold mono mt-1 ${accent || "text-slate-100"}`}>{value}</div>
    </div>
  );
}

function money(v: unknown) {
  const n = Number(v);
  if (!Number.isFinite(n)) return "—";
  return n.toLocaleString(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 0 });
}

function pct(v: number) {
  return `${((v || 0) * 100).toFixed(1)}%`;
}

function fmt(v: unknown) {
  const n = Number(v);
  if (!Number.isFinite(n)) return "—";
  return n.toFixed(1);
}
