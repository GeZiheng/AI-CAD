import {
  CheckSquare,
  Download,
  Layers,
  Play,
  RotateCcw,
  Sliders,
  Square,
} from "lucide-react";
import { useMemo, useState } from "react";
import { useViewerStore } from "../store/viewerStore";

export function LeftSidebar() {
  const [tab, setTab] = useState<"params" | "timeline">("params");

  const sessions = useViewerStore((s) => s.sessions);
  const sessionId = useViewerStore((s) => s.sessionId);
  const versionId = useViewerStore((s) => s.versionId);
  const model = useViewerStore((s) => s.model);
  const topology = useViewerStore((s) => s.topology);
  const draftParams = useViewerStore((s) => s.draftParams);
  const disabledSteps = useViewerStore((s) => s.disabledSteps);
  const selectedElement = useViewerStore((s) => s.selectedElement);
  const focusedParam = useViewerStore((s) => s.focusedParam);
  const recalculating = useViewerStore((s) => s.recalculating);
  const theme = useViewerStore((s) => s.theme);

  const loadModel = useViewerStore((s) => s.loadModel);
  const setDraftParam = useViewerStore((s) => s.setDraftParam);
  const resetDraftParams = useViewerStore((s) => s.resetDraftParams);
  const toggleDisabledStep = useViewerStore((s) => s.toggleDisabledStep);
  const recalculate = useViewerStore((s) => s.recalculate);
  const setHoveredStep = useViewerStore((s) => s.setHoveredStep);

  // Highlight PARAMS keys linked to the currently picked face/edge
  const linkedParams = useMemo(() => {
    const set = new Set<string>();
    if (!selectedElement || !topology) return set;
    const item =
      selectedElement.kind === "face"
        ? topology.faces.find((f) => f.id === selectedElement.id)
        : topology.edges.find((e) => e.id === selectedElement.id);
    for (const k of item?.made_by?.params_used || []) set.add(k);
    return set;
  }, [selectedElement, topology]);

  const isDirty = useMemo(() => {
    if (!model) return false;
    if (disabledSteps.length > 0) return true;
    for (const [k, v] of Object.entries(draftParams)) {
      if (Math.abs(v - Number(model.resolved_params?.[k] ?? v)) > 1e-6) return true;
    }
    return false;
  }, [model, draftParams, disabledSteps]);

  const panelBg =
    theme === "dark"
      ? "bg-zinc-950/85 border-zinc-800/80 text-zinc-100"
      : "bg-white/88 border-zinc-200/90 text-zinc-900";
  const subBg = theme === "dark" ? "bg-zinc-900/70" : "bg-zinc-100/80";
  const mutedText = theme === "dark" ? "text-zinc-400" : "text-zinc-500";

  const paramEntries = Object.entries(model?.params_meta || {});
  const steps = topology?.steps?.length ? topology.steps : model?.timeline_steps || [];

  return (
    <aside
      className={`fixed top-3 left-3 bottom-3 w-76 rounded-2xl border backdrop-blur-xl shadow-2xl flex flex-col z-20 overflow-hidden ${panelBg}`}
    >
      {/* Header & Session / Version switcher */}
      <div className="px-3.5 pt-3 pb-2.5 border-b border-zinc-800/40 space-y-2">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <span className="inline-block w-2 h-2 rounded-full bg-blue-500 shadow-[0_0_8px_#3b82f6]" />
            <span className="text-xs font-semibold tracking-wide uppercase">ai-cad Preview</span>
          </div>
          {sessionId && versionId && (
            <div className="flex items-center gap-1">
              <a
                href={`/api/models/${encodeURIComponent(sessionId)}/${encodeURIComponent(versionId)}/download/step`}
                className={`text-[11px] px-2 py-0.5 rounded-md flex items-center gap-1 hover:bg-blue-500/20 hover:text-blue-400 transition ${mutedText}`}
                title="下载工业标准 STEP"
              >
                <Download className="w-3 h-3" />
                STEP
              </a>
              <a
                href={`/api/models/${encodeURIComponent(sessionId)}/${encodeURIComponent(versionId)}/download/stl`}
                className={`text-[11px] px-1.5 py-0.5 rounded-md hover:bg-blue-500/20 hover:text-blue-400 transition ${mutedText}`}
                title="下载 STL"
              >
                STL
              </a>
            </div>
          )}
        </div>

        {/* Session selector */}
        <div className="grid grid-cols-1 gap-1.5">
          <select
            value={sessionId || ""}
            onChange={(e) => {
              const sid = e.target.value;
              const found = sessions.find((s) => s.session_id === sid);
              if (found?.latest_version?.version_id) {
                void loadModel(sid, found.latest_version.version_id);
              }
            }}
            className={`w-full text-xs px-2.5 py-1.5 rounded-lg border border-zinc-700/50 outline-none focus:border-blue-500 ${subBg}`}
          >
            {sessions.length === 0 && <option value="">暂无已构建模型</option>}
            {sessions.map((s) => (
              <option key={s.session_id} value={s.session_id}>
                {s.title} ({s.version_count}v)
              </option>
            ))}
          </select>

          {model && model.session_versions?.length > 1 && (
            <select
              value={versionId || ""}
              onChange={(e) => {
                if (sessionId) void loadModel(sessionId, e.target.value);
              }}
              className={`w-full text-[11px] px-2.5 py-1 rounded-lg border border-zinc-700/40 outline-none focus:border-blue-500 ${subBg} ${mutedText}`}
            >
              {[...model.session_versions].reverse().map((v) => (
                <option key={v.version_id} value={v.version_id}>
                  v{v.version_index} · {v.operation} · {v.version_id.slice(0, 6)} ({v.status})
                </option>
              ))}
            </select>
          )}
        </div>
      </div>

      {/* Mode Tabs */}
      <div className="px-3 pt-2 pb-1.5 flex gap-1">
        <button
          onClick={() => setTab("params")}
          className={`flex-1 flex items-center justify-center gap-1.5 text-xs py-1.5 rounded-lg font-medium transition ${
            tab === "params"
              ? "bg-blue-500/20 text-blue-400 border border-blue-500/30"
              : `${mutedText} hover:bg-zinc-800/40`
          }`}
        >
          <Sliders className="w-3.5 h-3.5" />
          参数 ({paramEntries.length})
        </button>
        <button
          onClick={() => setTab("timeline")}
          className={`flex-1 flex items-center justify-center gap-1.5 text-xs py-1.5 rounded-lg font-medium transition ${
            tab === "timeline"
              ? "bg-amber-500/20 text-amber-400 border border-amber-500/30"
              : `${mutedText} hover:bg-zinc-800/40`
          }`}
        >
          <Layers className="w-3.5 h-3.5" />
          时间线 ({steps.length})
        </button>
      </div>

      {/* Scrollable Body */}
      <div className="flex-1 overflow-y-auto px-3 py-2 space-y-2.5">
        {tab === "params" ? (
          paramEntries.length === 0 ? (
            <div className={`text-xs text-center py-8 ${mutedText}`}>无可用 PARAMS 参数</div>
          ) : (
            paramEntries.map(([key, meta]) => {
              const val = draftParams[key] ?? meta.value;
              const min = meta.min ?? Math.max(0.1, Number((meta.default * 0.25).toFixed(2)));
              const max = meta.max ?? Number(Math.max(meta.default * 2.5, min + 10).toFixed(2));
              const step = max - min <= 5 ? 0.1 : max - min <= 30 ? 0.5 : 1;
              const isLinked = linkedParams.has(key) || focusedParam === key;

              return (
                <div
                  key={key}
                  className={`p-2.5 rounded-xl border transition ${
                    isLinked
                      ? "border-blue-500/60 bg-blue-500/10"
                      : "border-zinc-800/40 bg-zinc-900/30"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2 mb-1.5">
                    <span
                      className="text-xs font-mono font-medium truncate"
                      title={meta.desc || key}
                    >
                      {key}
                    </span>
                    <div className="flex items-center gap-1">
                      <input
                        type="number"
                        value={val}
                        step={step}
                        onChange={(e) => {
                          const num = Number(e.target.value);
                          if (Number.isFinite(num)) setDraftParam(key, num);
                        }}
                        className={`w-16 text-right text-xs font-mono px-1.5 py-0.5 rounded border border-zinc-700/50 outline-none focus:border-blue-500 ${subBg}`}
                      />
                      <span className={`text-[10px] ${mutedText}`}>{meta.unit || "mm"}</span>
                    </div>
                  </div>
                  <input
                    type="range"
                    min={min}
                    max={max}
                    step={step}
                    value={Math.min(Math.max(val, min), max)}
                    onChange={(e) => setDraftParam(key, Number(e.target.value))}
                    className="w-full h-1.5 rounded-lg cursor-pointer"
                  />
                  <div className={`flex justify-between text-[10px] mt-0.5 ${mutedText}`}>
                    <span>{min}</span>
                    {isLinked && <span className="text-blue-400">已关联当前选中特征</span>}
                    <span>{max}</span>
                  </div>
                </div>
              );
            })
          )
        ) : (
          <div className="space-y-1.5">
            {steps.map((step, idx) => {
              const isDisabled = disabledSteps.includes(step.name);
              const createdCount =
                "created_face_ids" in step ? step.created_face_ids.length : undefined;
              return (
                <div
                  key={step.name}
                  onMouseEnter={() => setHoveredStep(step.name)}
                  onMouseLeave={() => setHoveredStep(null)}
                  className={`p-2 rounded-xl border transition cursor-pointer ${
                    isDisabled
                      ? "opacity-50 border-zinc-800/30 bg-zinc-900/20"
                      : "border-zinc-800/40 bg-zinc-900/40 hover:border-amber-500/50 hover:bg-amber-500/10"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <button
                        type="button"
                        onClick={() => toggleDisabledStep(step.name)}
                        disabled={idx === 0}
                        title={idx === 0 ? "主基体步骤不可禁用" : "切换启用/抑制该步骤"}
                        className="text-zinc-400 hover:text-amber-400 disabled:opacity-30"
                      >
                        {isDisabled ? (
                          <Square className="w-3.5 h-3.5" />
                        ) : (
                          <CheckSquare className="w-3.5 h-3.5 text-amber-400" />
                        )}
                      </button>
                      <span className="text-xs font-mono truncate">{step.name}</span>
                    </div>
                    {createdCount !== undefined && (
                      <span className={`text-[10px] font-mono ${mutedText}`}>
                        {createdCount}F
                      </span>
                    )}
                  </div>
                  {step.params_used?.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap gap-1 pl-5">
                      {step.params_used.map((p) => (
                        <span
                          key={p}
                          className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-zinc-800/70 text-zinc-300"
                        >
                          {p}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Footer: 0-Token Recalculate Controls */}
      <div className="p-3 border-t border-zinc-800/40 flex items-center gap-2">
        <button
          type="button"
          onClick={() => void recalculate()}
          disabled={recalculating || !model}
          className={`flex-1 flex items-center justify-center gap-1.5 text-xs font-medium py-2 rounded-xl transition ${
            isDirty
              ? "bg-blue-600 hover:bg-blue-500 text-white shadow-lg shadow-blue-600/20"
              : "bg-zinc-800 hover:bg-zinc-700 text-zinc-200"
          } disabled:opacity-50`}
        >
          <Play className="w-3.5 h-3.5" />
          {recalculating ? "0-Token 重算中..." : "应用并重算 (0-Token)"}
        </button>
        {isDirty && (
          <button
            type="button"
            onClick={resetDraftParams}
            title="重置修改"
            className="p-2 rounded-xl bg-zinc-800 hover:bg-zinc-700 text-zinc-300 transition"
          >
            <RotateCcw className="w-3.5 h-3.5" />
          </button>
        )}
      </div>
    </aside>
  );
}
