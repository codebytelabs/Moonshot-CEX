"use client";

import { AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer, ReferenceLine } from "recharts";

type Point = { t: number; v: number; cash_usd?: number; invested_usd?: number };

export default function YoloNavChart({
  history,
  peak,
  currentEquity,
}: {
  history: Point[];
  peak?: number;
  currentEquity?: number;
}) {
  const equity = currentEquity ?? (history.length ? history[history.length - 1]?.v : 0);
  const start = history[0]?.v ?? equity;
  const pnl = equity - start;
  const pnlPct = start > 0 ? (pnl / start) * 100 : 0;
  const pk = peak && peak > 0 ? peak : Math.max(...history.map((p) => p.v), equity, 0);
  const dd = pk > 0 ? ((pk - equity) / pk) * 100 : 0;
  const up = pnl >= 0;

  const data = history.map((p) => ({
    ...p,
    label: new Date(p.t * 1000).toLocaleString("en-US", {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }),
  }));

  return (
    <div className="h-full flex flex-col min-h-[200px]">
      <div className="flex items-end justify-between gap-3 px-1 mb-2">
        <div>
          <div className="text-[9px] mono text-slate-500 tracking-widest uppercase">Fund NAV</div>
          <div className="text-xl font-bold mono text-cyan-300">
            ${equity.toLocaleString(undefined, { maximumFractionDigits: 2 })}
          </div>
        </div>
        <div className="flex gap-4 text-right">
          <div>
            <div className="text-[9px] mono text-slate-600">SESSION</div>
            <div className={`text-xs mono font-semibold ${up ? "text-emerald-400" : "text-rose-400"}`}>
              {up ? "+" : ""}
              {pnl.toFixed(2)} ({up ? "+" : ""}
              {pnlPct.toFixed(2)}%)
            </div>
          </div>
          <div>
            <div className="text-[9px] mono text-slate-600">PEAK</div>
            <div className="text-xs mono text-slate-300">${pk.toFixed(2)}</div>
          </div>
          <div>
            <div className="text-[9px] mono text-slate-600">DD</div>
            <div className="text-xs mono text-amber-400">-{dd.toFixed(2)}%</div>
          </div>
        </div>
      </div>

      {data.length < 2 ? (
        <div className="flex-1 flex items-center justify-center text-[11px] mono text-slate-600 border border-dashed border-white/5 rounded">
          Collecting NAV snapshots… run discovery cycles
        </div>
      ) : (
        <div className="flex-1 min-h-[160px]">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={data} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
              <defs>
                <linearGradient id="yoloNav" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={up ? "#34d399" : "#f87171"} stopOpacity={0.35} />
                  <stop offset="100%" stopColor={up ? "#34d399" : "#f87171"} stopOpacity={0} />
                </linearGradient>
              </defs>
              <XAxis
                dataKey="label"
                tick={{ fill: "#64748b", fontSize: 9 }}
                axisLine={false}
                tickLine={false}
                minTickGap={40}
              />
              <YAxis
                domain={["dataMin - 2", "dataMax + 2"]}
                tick={{ fill: "#64748b", fontSize: 9 }}
                axisLine={false}
                tickLine={false}
                width={48}
                tickFormatter={(v) => `$${Number(v).toFixed(0)}`}
              />
              <Tooltip
                contentStyle={{
                  background: "#0A0F0D",
                  border: "1px solid rgba(34,211,238,0.2)",
                  fontSize: 11,
                  fontFamily: "monospace",
                }}
                formatter={(v: number) => [`$${v.toFixed(2)}`, "NAV"]}
              />
              {pk > 0 && <ReferenceLine y={pk} stroke="#64748b" strokeDasharray="3 3" />}
              <Area
                type="monotone"
                dataKey="v"
                stroke={up ? "#34d399" : "#f87171"}
                fill="url(#yoloNav)"
                strokeWidth={1.5}
                isAnimationActive={false}
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}
