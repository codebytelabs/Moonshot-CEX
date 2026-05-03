"use client";

import { useEffect, useState } from "react";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

interface Skill {
  name: string;
  category: string;
  triggers: string[];
}

interface MemoryEntry {
  id: string;
  ts: number;
  text: string;
  tags: string[];
}

interface SwarmAdvice {
  preset: string;
  run_id: string;
  verdict: string;
  confidence_adjust: number;
  conviction: string;
  thesis_long: string;
  thesis_short: string;
  risk_gates_triggered: string[];
  monitor_keys: object[];
  cost_usd: number;
  latency_ms: number;
}

interface IntelligenceStatus {
  swarm_enabled: boolean;
  swarm_weight: number;
  swarm_engine_ready: boolean;
  presets_loaded: string[];
  skills_loaded: string[];
  last_advice: SwarmAdvice | null;
}

interface TraceRun {
  run_id: string;
  goal?: string;
  final_text?: string;
  cost_usd?: number;
  iterations?: number;
  latency_ms?: number;
}

const VERDICT_COLOR: Record<string, string> = {
  proceed: "text-green-400",
  proceed_reduced: "text-yellow-400",
  veto: "text-red-400",
  wait: "text-orange-400",
};

const CONVICTION_BADGE: Record<string, string> = {
  high: "bg-green-900/50 text-green-300 border border-green-700",
  medium: "bg-yellow-900/50 text-yellow-300 border border-yellow-700",
  low: "bg-gray-700/50 text-gray-300 border border-gray-600",
};

export default function IntelligencePage() {
  const [status, setStatus] = useState<IntelligenceStatus | null>(null);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [memory, setMemory] = useState<MemoryEntry[]>([]);
  const [traces, setTraces] = useState<TraceRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [runningPreset, setRunningPreset] = useState(false);
  const [selectedPreset, setSelectedPreset] = useState("pretrade_committee");
  const [presetInputs, setPresetInputs] = useState('{"symbol":"BTC/USDT","price":"65000","score":"72","setup_type":"momentum","regime":"sideways","direction":"long"}');
  const [runResult, setRunResult] = useState<SwarmAdvice | null>(null);
  const [runError, setRunError] = useState("");
  const [memoryQuery, setMemoryQuery] = useState("");
  const [saveText, setSaveText] = useState("");
  const [saveTags, setSaveTags] = useState("");
  const [activeTab, setActiveTab] = useState<"overview" | "skills" | "memory" | "run" | "traces">("overview");

  useEffect(() => {
    fetchAll();
    const interval = setInterval(fetchStatus, 30000);
    return () => clearInterval(interval);
  }, []);

  async function fetchAll() {
    setLoading(true);
    await Promise.all([fetchStatus(), fetchSkills(), fetchMemory(), fetchTraces()]);
    setLoading(false);
  }

  async function fetchStatus() {
    try {
      const r = await fetch(`${API}/api/intelligence/status`);
      setStatus(await r.json());
    } catch {}
  }

  async function fetchSkills() {
    try {
      const r = await fetch(`${API}/api/intelligence/skills`);
      const d = await r.json();
      setSkills(d.skills || []);
    } catch {}
  }

  async function fetchMemory() {
    try {
      const r = await fetch(`${API}/api/intelligence/memory?query=${encodeURIComponent(memoryQuery)}&limit=20`);
      const d = await r.json();
      setMemory(d.entries || []);
    } catch {}
  }

  async function fetchTraces() {
    try {
      const r = await fetch(`${API}/api/intelligence/traces?limit=10`);
      const d = await r.json();
      setTraces(d.runs || []);
    } catch {}
  }

  async function runPreset() {
    setRunningPreset(true);
    setRunError("");
    setRunResult(null);
    try {
      let inputs: object = {};
      try { inputs = JSON.parse(presetInputs); } catch { inputs = {}; }
      const r = await fetch(`${API}/api/intelligence/run`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ preset: selectedPreset, inputs }),
      });
      if (!r.ok) {
        const err = await r.json();
        setRunError(err.detail || "Run failed");
        return;
      }
      const d = await r.json();
      setRunResult(d.advice);
      await fetchStatus();
      await fetchTraces();
    } catch (e: unknown) {
      setRunError(String(e));
    } finally {
      setRunningPreset(false);
    }
  }

  async function saveMemory() {
    if (!saveText.trim()) return;
    await fetch(`${API}/api/intelligence/memory/save`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: saveText, tags: saveTags.split(",").map(t => t.trim()).filter(Boolean) }),
    });
    setSaveText("");
    setSaveTags("");
    await fetchMemory();
  }

  if (loading) {
    return (
      <div className="min-h-screen bg-gray-950 flex items-center justify-center">
        <div className="text-gray-400 animate-pulse">Loading intelligence layer…</div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-gray-950 text-gray-100 p-6">
      <div className="max-w-6xl mx-auto space-y-6">

        {/* Header */}
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-2xl font-bold text-white">Intelligence Layer</h1>
            <p className="text-gray-400 text-sm mt-1">Swarm engine · Skills · Persistent memory · Agent traces</p>
          </div>
          <div className="flex items-center gap-3">
            <span className={`px-3 py-1 rounded-full text-xs font-medium ${status?.swarm_engine_ready ? "bg-green-900/50 text-green-300 border border-green-700" : "bg-gray-700/50 text-gray-400 border border-gray-600"}`}>
              {status?.swarm_engine_ready ? "Swarm Ready" : "Shadow Mode"}
            </span>
            <span className={`px-3 py-1 rounded-full text-xs ${status?.swarm_enabled ? "bg-blue-900/50 text-blue-300 border border-blue-700" : "bg-gray-700/50 text-gray-400 border border-gray-600"}`}>
              weight: {((status?.swarm_weight ?? 0) * 100).toFixed(0)}%
            </span>
          </div>
        </div>

        {/* Tabs */}
        <div className="flex gap-1 border-b border-gray-800">
          {(["overview", "skills", "memory", "run", "traces"] as const).map(tab => (
            <button
              key={tab}
              onClick={() => setActiveTab(tab)}
              className={`px-4 py-2 text-sm font-medium capitalize transition-colors ${activeTab === tab ? "text-blue-400 border-b-2 border-blue-400" : "text-gray-400 hover:text-gray-200"}`}
            >
              {tab}
            </button>
          ))}
        </div>

        {/* Overview */}
        {activeTab === "overview" && (
          <div className="space-y-4">
            <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
              <StatCard label="Presets" value={status?.presets_loaded.length ?? 0} />
              <StatCard label="Skills" value={status?.skills_loaded.length ?? 0} />
              <StatCard label="Memory Entries" value={memory.length} />
              <StatCard label="Traces" value={traces.length} />
            </div>

            {status?.last_advice && (
              <div className="bg-gray-900 rounded-xl border border-gray-800 p-5 space-y-3">
                <div className="flex items-center justify-between">
                  <h2 className="text-sm font-semibold text-gray-300 uppercase tracking-wider">Last Swarm Advice</h2>
                  <span className="text-xs text-gray-500">preset: {status.last_advice.preset} · run: {status.last_advice.run_id}</span>
                </div>
                <AdviceCard advice={status.last_advice} />
              </div>
            )}

            <div className="bg-gray-900 rounded-xl border border-gray-800 p-5">
              <h2 className="text-sm font-semibold text-gray-300 uppercase tracking-wider mb-3">Loaded Presets</h2>
              <div className="flex flex-wrap gap-2">
                {(status?.presets_loaded ?? []).map(p => (
                  <span key={p} className="px-3 py-1 rounded-lg bg-blue-900/30 text-blue-300 border border-blue-800 text-xs">{p}</span>
                ))}
              </div>
            </div>
          </div>
        )}

        {/* Skills */}
        {activeTab === "skills" && (
          <div className="space-y-3">
            {skills.length === 0 && <p className="text-gray-500 text-sm">No skills loaded.</p>}
            {skills.map(s => (
              <div key={s.name} className="bg-gray-900 rounded-xl border border-gray-800 p-4">
                <div className="flex items-start justify-between gap-4">
                  <div>
                    <span className="font-mono font-semibold text-white text-sm">{s.name}</span>
                    <span className="ml-2 px-2 py-0.5 rounded text-xs bg-gray-700 text-gray-300">{s.category}</span>
                  </div>
                </div>
                <div className="mt-2 flex flex-wrap gap-1">
                  {s.triggers.map(t => (
                    <span key={t} className="px-2 py-0.5 rounded text-xs bg-gray-800 text-gray-400 border border-gray-700">"{t}"</span>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}

        {/* Memory */}
        {activeTab === "memory" && (
          <div className="space-y-4">
            <div className="flex gap-2">
              <input
                value={memoryQuery}
                onChange={e => setMemoryQuery(e.target.value)}
                onKeyDown={e => e.key === "Enter" && fetchMemory()}
                placeholder="Search memory…"
                className="flex-1 bg-gray-900 border border-gray-700 rounded-lg px-3 py-2 text-sm text-white placeholder-gray-500 focus:outline-none focus:border-blue-500"
              />
              <button onClick={fetchMemory} className="px-4 py-2 bg-blue-600 hover:bg-blue-500 rounded-lg text-sm font-medium">Search</button>
            </div>

            <div className="bg-gray-900 rounded-xl border border-gray-800 p-4 space-y-3">
              <h3 className="text-xs font-semibold text-gray-400 uppercase tracking-wider">Save to Memory</h3>
              <textarea
                value={saveText}
                onChange={e => setSaveText(e.target.value)}
                placeholder="Note text…"
                rows={3}
                className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-white placeholder-gray-500 focus:outline-none focus:border-blue-500 resize-none"
              />
              <div className="flex gap-2">
                <input
                  value={saveTags}
                  onChange={e => setSaveTags(e.target.value)}
                  placeholder="Tags (comma-separated)"
                  className="flex-1 bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-white placeholder-gray-500"
                />
                <button onClick={saveMemory} className="px-4 py-2 bg-green-700 hover:bg-green-600 rounded-lg text-sm font-medium">Save</button>
              </div>
            </div>

            <div className="space-y-2">
              {memory.length === 0 && <p className="text-gray-500 text-sm">No memory entries.</p>}
              {memory.map(m => (
                <div key={m.id} className="bg-gray-900 rounded-xl border border-gray-800 p-4">
                  <div className="flex items-center justify-between text-xs text-gray-500 mb-1">
                    <span className="font-mono">{m.id}</span>
                    <span>{new Date(m.ts * 1000).toLocaleString()}</span>
                  </div>
                  <p className="text-sm text-gray-200">{m.text}</p>
                  {m.tags.length > 0 && (
                    <div className="mt-2 flex gap-1">
                      {m.tags.map(t => (
                        <span key={t} className="px-2 py-0.5 rounded text-xs bg-blue-900/30 text-blue-300 border border-blue-800">{t}</span>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Run Preset */}
        {activeTab === "run" && (
          <div className="space-y-4">
            {!status?.swarm_engine_ready && (
              <div className="bg-yellow-900/30 border border-yellow-800 rounded-xl p-4 text-yellow-300 text-sm">
                SwarmEngine is not active. Set <code className="font-mono">SWARM_ENABLED=true</code> in .env and restart.
              </div>
            )}
            <div className="bg-gray-900 rounded-xl border border-gray-800 p-5 space-y-4">
              <h3 className="text-sm font-semibold text-gray-300 uppercase tracking-wider">Run a Swarm Preset</h3>
              <div>
                <label className="text-xs text-gray-400 mb-1 block">Preset</label>
                <select
                  aria-label="Select swarm preset"
                  value={selectedPreset}
                  onChange={e => setSelectedPreset(e.target.value)}
                  className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-white"
                >
                  {(status?.presets_loaded ?? []).map(p => (
                    <option key={p} value={p}>{p}</option>
                  ))}
                </select>
              </div>
              <div>
                <label className="text-xs text-gray-400 mb-1 block">Inputs (JSON)</label>
                <textarea
                  aria-label="Preset inputs JSON"
                  value={presetInputs}
                  onChange={e => setPresetInputs(e.target.value)}
                  rows={4}
                  className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-white font-mono placeholder-gray-500 focus:outline-none focus:border-blue-500 resize-none"
                />
              </div>
              <button
                onClick={runPreset}
                disabled={runningPreset || !status?.swarm_engine_ready}
                className="w-full py-2 bg-blue-600 hover:bg-blue-500 disabled:opacity-40 rounded-lg text-sm font-medium transition-colors"
              >
                {runningPreset ? "Running…" : "Run Preset"}
              </button>
              {runError && <p className="text-red-400 text-sm">{runError}</p>}
            </div>
            {runResult && (
              <div className="bg-gray-900 rounded-xl border border-gray-800 p-5 space-y-3">
                <h3 className="text-sm font-semibold text-gray-300 uppercase tracking-wider">Result</h3>
                <AdviceCard advice={runResult} />
              </div>
            )}
          </div>
        )}

        {/* Traces */}
        {activeTab === "traces" && (
          <div className="space-y-3">
            {traces.length === 0 && <p className="text-gray-500 text-sm">No traces yet. Run a preset to generate traces.</p>}
            {traces.map(t => (
              <div key={t.run_id} className="bg-gray-900 rounded-xl border border-gray-800 p-4 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-mono text-xs text-gray-400">{t.run_id}</span>
                  <div className="flex gap-3 text-xs text-gray-500">
                    {t.cost_usd !== undefined && <span>${t.cost_usd.toFixed(4)}</span>}
                    {t.latency_ms !== undefined && <span>{t.latency_ms}ms</span>}
                    {t.iterations !== undefined && <span>{t.iterations} iters</span>}
                  </div>
                </div>
                {t.goal && <p className="text-xs text-gray-300 truncate"><span className="text-gray-500">Goal:</span> {t.goal}</p>}
                {t.final_text && <p className="text-xs text-gray-400 line-clamp-3">{t.final_text.slice(0, 300)}</p>}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function StatCard({ label, value }: { label: string; value: number }) {
  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800 p-4">
      <div className="text-2xl font-bold text-white">{value}</div>
      <div className="text-xs text-gray-400 mt-1">{label}</div>
    </div>
  );
}

function AdviceCard({ advice }: { advice: SwarmAdvice }) {
  return (
    <div className="space-y-3">
      <div className="flex items-center gap-3 flex-wrap">
        <span className={`text-lg font-bold ${VERDICT_COLOR[advice.verdict] ?? "text-gray-300"}`}>
          {advice.verdict.toUpperCase().replace("_", " ")}
        </span>
        <span className={`px-2 py-0.5 rounded text-xs font-medium ${CONVICTION_BADGE[advice.conviction] ?? ""}`}>
          {advice.conviction}
        </span>
        <span className="text-sm text-gray-400">
          adjust: <span className={advice.confidence_adjust >= 0 ? "text-green-400" : "text-red-400"}>
            {advice.confidence_adjust >= 0 ? "+" : ""}{advice.confidence_adjust.toFixed(2)}
          </span>
        </span>
        <span className="text-xs text-gray-500">${advice.cost_usd.toFixed(4)} · {advice.latency_ms}ms</span>
      </div>
      <div className="grid md:grid-cols-2 gap-3">
        <div className="bg-green-950/30 rounded-lg p-3 border border-green-900/50">
          <div className="text-xs text-green-500 font-medium mb-1">Bull Thesis</div>
          <p className="text-xs text-gray-300">{advice.thesis_long}</p>
        </div>
        <div className="bg-red-950/30 rounded-lg p-3 border border-red-900/50">
          <div className="text-xs text-red-500 font-medium mb-1">Bear Thesis</div>
          <p className="text-xs text-gray-300">{advice.thesis_short}</p>
        </div>
      </div>
      {advice.risk_gates_triggered.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {advice.risk_gates_triggered.map(g => (
            <span key={g} className="px-2 py-0.5 rounded text-xs bg-red-900/30 text-red-300 border border-red-800">{g}</span>
          ))}
        </div>
      )}
    </div>
  );
}
