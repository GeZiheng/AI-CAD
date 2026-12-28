import { CircleDot, Code2, Copy, Info, X } from "lucide-react";
import { useMemo } from "react";
import { useViewerStore } from "../store/viewerStore";

function fmtNum(v: unknown, digits = 2): string {
  return typeof v === "number" && Number.isFinite(v) ? v.toFixed(digits) : "-";
}

function fmtVec(v: unknown): string {
  if (!Array.isArray(v)) return "-";
  return `(${v.map((x) => fmtNum(x, 2)).join(", ")})`;
}

export function InspectorPanel() {
  const model = useViewerStore((s) => s.model);
  const topology = useViewerStore((s) => s.topology);
  const selectedElement = useViewerStore((s) => s.selectedElement);
  const hoveredElement = useViewerStore((s) => s.hoveredElement);
  const theme = useViewerStore((s) => s.theme);

  const setSelectedElement = useViewerStore((s) => s.setSelectedElement);
  const setFocusedParam = useViewerStore((s) => s.setFocusedParam);
  const setHoveredStep = useViewerStore((s) => s.setHoveredStep);
  const showToast = useViewerStore((s) => s.showToast);

  const active = selectedElement || hoveredElement;

  const detail = useMemo(() => {
    if (!active || !topology) return null;
    if (active.kind === "face") {
      const face = topology.faces.find((f) => f.id === active.id);
      return face ? { kind: "face" as const, data: face } : null;
    }
    const edge = topology.edges.find((e) => e.id === active.id);
    return edge ? { kind: "edge" as const, data: edge } : null;
  }, [active, topology]);

  const panelBg =
    theme === "dark"
      ? "bg-zinc-950/85 border-zinc-800/80 text-zinc-100"
      : "bg-white/88 border-zinc-200/90 text-zinc-900";
  const mutedText = theme === "dark" ? "text-zinc-400" : "text-zinc-500";

  const copyQuickEditRef = async () => {
    if (!detail || !model) return;
    const item = detail.data;
    const mb = item.made_by;
    const lines = [
      `[ai-cad Ref] ${model.name} (${model.session_id}/${model.id})`,
      `Selected: ${detail.kind.toUpperCase()} ${item.id} (part=${item.part_label})`,
    ];
    if (detail.kind === "face") {
      const f = detail.data;
      lines.push(
        `Surface: ${f.surface_type}, area=${f.area_mm2} mm², center=${fmtVec(f.center_mm)} mm`,
        `Geometry: ${JSON.stringify(f.geometry)}`
      );
      if (f.inner_loops.length > 0) {
        lines.push(`InnerLoops(${f.inner_loops.length}): ${JSON.stringify(f.inner_loops)}`);
      }
    } else {
      const e = detail.data;
      lines.push(
        `Curve: ${e.curve_type} (${e.edge_class}), length=${e.length_mm} mm, mid=${fmtVec(e.midpoint_mm)} mm`,
        `Geometry: ${JSON.stringify(e.geometry)}`
      );
    }
    if (mb) {
      lines.push(
        `made_by: step=${mb.step} (line ${mb.lineno ?? "?"}-${mb.end_lineno ?? "?"}), params=[${mb.params_used.join(", ")}]`
      );
    }
    try {
      await navigator.clipboard.writeText(lines.join("\n"));
      showToast(`已复制 ${item.id} 溯源上下文，可直接粘贴给 AI 精准修改`);
    } catch {
      showToast("复制失败，请检查浏览器剪贴板权限");
    }
  };

  const bbox = model?.inspect_report?.bbox;

  return (
    <aside
      className={`fixed top-3 right-3 w-76 max-h-[calc(100vh-24px)] rounded-2xl border backdrop-blur-xl shadow-2xl flex flex-col z-20 overflow-hidden ${panelBg}`}
    >
      {/* Model BBox & Stats Header */}
      <div className="px-3.5 py-2.5 border-b border-zinc-800/40">
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold truncate">{model?.name || "未加载模型"}</span>
          {model?.inspect_report?.is_valid !== undefined && (
            <span
              className={`text-[10px] px-1.5 py-0.5 rounded-full font-medium ${
                model.inspect_report.is_valid
                  ? "bg-emerald-500/15 text-emerald-400"
                  : "bg-red-500/15 text-red-400"
              }`}
            >
              {model.inspect_report.is_valid ? "B-Rep Valid" : "Invalid"}
            </span>
          )}
        </div>
        {bbox && (
          <div className={`mt-1 text-[11px] font-mono ${mutedText}`}>
            {fmtNum(bbox.size[0], 1)} × {fmtNum(bbox.size[1], 1)} × {fmtNum(bbox.size[2], 1)} mm
            {topology && (
              <span className="ml-2">
                · {topology.summary.face_count}F / {topology.summary.edge_count}E
              </span>
            )}
          </div>
        )}
      </div>

      {/* Picked Element Details */}
      <div className="flex-1 overflow-y-auto p-3.5 space-y-3">
        {!detail ? (
          <div className={`text-xs py-6 text-center space-y-1.5 ${mutedText}`}>
            <Info className="w-5 h-5 mx-auto opacity-60" />
            <div>点击 3D 模型中的任意面或边</div>
            <div className="text-[11px] opacity-75">
              查看精确 B-Rep 几何、made_by 代码出处与关联参数
            </div>
          </div>
        ) : (
          <>
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <span className="px-2 py-0.5 rounded-md bg-blue-500/20 text-blue-400 font-mono text-xs font-semibold">
                  {detail.data.id}
                </span>
                <span className="text-xs font-medium capitalize">
                  {detail.kind === "face"
                    ? `${detail.data.surface_type} Face`
                    : `${detail.data.curve_type} Edge`}
                </span>
                {!selectedElement && (
                  <span className={`text-[10px] ${mutedText}`}>(悬停)</span>
                )}
              </div>
              {selectedElement && (
                <button
                  onClick={() => setSelectedElement(null)}
                  className={`p-1 rounded-md hover:bg-zinc-800/50 ${mutedText}`}
                  title="取消选中"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>

            {/* Geometry Facts */}
            <div className="rounded-xl border border-zinc-800/40 bg-zinc-900/35 p-2.5 space-y-1.5 text-xs">
              <div className="flex justify-between">
                <span className={mutedText}>所属零件</span>
                <span className="font-mono">{detail.data.part_label}</span>
              </div>
              {detail.kind === "face" ? (
                <>
                  <div className="flex justify-between">
                    <span className={mutedText}>面积</span>
                    <span className="font-mono">{fmtNum(detail.data.area_mm2, 2)} mm²</span>
                  </div>
                  <div className="flex justify-between">
                    <span className={mutedText}>中心</span>
                    <span className="font-mono">{fmtVec(detail.data.center_mm)}</span>
                  </div>
                  {detail.data.geometry.normal !== undefined && (
                    <div className="flex justify-between">
                      <span className={mutedText}>法向</span>
                      <span className="font-mono">{fmtVec(detail.data.geometry.normal)}</span>
                    </div>
                  )}
                  {detail.data.geometry.diameter_mm !== undefined && (
                    <div className="flex justify-between">
                      <span className={mutedText}>
                        {detail.data.geometry.is_hole ? "孔径 Ø" : "外径 Ø"}
                      </span>
                      <span className="font-mono text-blue-400 font-semibold">
                        Ø{fmtNum(detail.data.geometry.diameter_mm, 3)} mm
                      </span>
                    </div>
                  )}
                  {detail.data.geometry.radius_mm !== undefined &&
                    detail.data.geometry.diameter_mm === undefined && (
                      <div className="flex justify-between">
                        <span className={mutedText}>半径 R</span>
                        <span className="font-mono text-blue-400 font-semibold">
                          R{fmtNum(detail.data.geometry.radius_mm, 3)} mm
                        </span>
                      </div>
                    )}
                </>
              ) : (
                <>
                  <div className="flex justify-between">
                    <span className={mutedText}>边类型</span>
                    <span className="font-mono">{detail.data.edge_class}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className={mutedText}>长度</span>
                    <span className="font-mono">{fmtNum(detail.data.length_mm, 3)} mm</span>
                  </div>
                  {detail.data.geometry.diameter_mm !== undefined && (
                    <div className="flex justify-between">
                      <span className={mutedText}>直径 Ø</span>
                      <span className="font-mono text-blue-400 font-semibold">
                        Ø{fmtNum(detail.data.geometry.diameter_mm, 3)} mm
                      </span>
                    </div>
                  )}
                  <div className="flex justify-between">
                    <span className={mutedText}>中点</span>
                    <span className="font-mono">{fmtVec(detail.data.midpoint_mm)}</span>
                  </div>
                </>
              )}
            </div>

            {/* made_by Source Provenance */}
            {detail.data.made_by && (
              <div
                onMouseEnter={() => setHoveredStep(detail.data.made_by?.step || null)}
                onMouseLeave={() => setHoveredStep(null)}
                className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-2.5 space-y-2 text-xs"
              >
                <div className="flex items-center justify-between">
                  <span className="flex items-center gap-1.5 font-medium text-amber-400">
                    <Code2 className="w-3.5 h-3.5" />
                    made_by 溯源
                  </span>
                  {detail.data.made_by.lineno && (
                    <span className={`text-[10px] font-mono ${mutedText}`}>
                      L{detail.data.made_by.lineno}–{detail.data.made_by.end_lineno}
                    </span>
                  )}
                </div>
                <div className="font-mono text-xs font-semibold">{detail.data.made_by.step}</div>
                {detail.data.made_by.doc && (
                  <div className={`text-[11px] leading-snug ${mutedText}`}>
                    {detail.data.made_by.doc}
                  </div>
                )}
                {detail.data.made_by.params_used.length > 0 && (
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {detail.data.made_by.params_used.map((pkey) => (
                      <button
                        key={pkey}
                        type="button"
                        onClick={() => setFocusedParam(pkey)}
                        className="text-[11px] font-mono px-2 py-0.5 rounded-md bg-blue-500/15 text-blue-300 hover:bg-blue-500/30 transition"
                      >
                        {pkey}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Host Face Inner Loops */}
            {detail.kind === "face" && detail.data.inner_loops.length > 0 && (
              <div className="rounded-xl border border-zinc-800/40 bg-zinc-900/35 p-2.5 space-y-1.5 text-xs">
                <div className="flex items-center gap-1.5 font-medium text-zinc-300">
                  <CircleDot className="w-3.5 h-3.5 text-sky-400" />
                  宿主面内环 ({detail.data.inner_loops.length})
                </div>
                <div className="space-y-1">
                  {detail.data.inner_loops.map((lp, i) => (
                    <button
                      key={i}
                      type="button"
                      onClick={() => {
                        if (lp.adjacent_face_ids[0]) {
                          setSelectedElement({ kind: "face", id: lp.adjacent_face_ids[0] });
                        }
                      }}
                      className="w-full text-left px-2 py-1 rounded-lg bg-zinc-800/40 hover:bg-sky-500/15 flex items-center justify-between text-[11px] transition"
                    >
                      <span className="font-mono">
                        {lp.is_circular && lp.diameter_mm
                          ? `圆孔 Ø${fmtNum(lp.diameter_mm, 2)} mm`
                          : `内环 #${i + 1}`}
                      </span>
                      <span className={`font-mono ${mutedText}`}>
                        {lp.adjacent_face_ids[0] || lp.edge_ids[0]}
                      </span>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {/* One-click Copy Ref for Host AI Agent */}
            <button
              type="button"
              onClick={() => void copyQuickEditRef()}
              className="w-full flex items-center justify-center gap-1.5 py-2 rounded-xl bg-zinc-800 hover:bg-zinc-700 text-zinc-100 text-xs font-medium transition"
            >
              <Copy className="w-3.5 h-3.5" />
              复制 Quick Edit 溯源上下文
            </button>
          </>
        )}
      </div>
    </aside>
  );
}
