import {
  Box,
  Grid3X3,
  Maximize2,
  Moon,
  Scissors,
  Sun,
} from "lucide-react";
import { useViewerStore } from "../store/viewerStore";
import type { CameraPreset, PickMode, SectionAxis } from "../types";

export function ViewportToolbar() {
  const showEdges = useViewerStore((s) => s.showEdges);
  const showGrid = useViewerStore((s) => s.showGrid);
  const theme = useViewerStore((s) => s.theme);
  const pickMode = useViewerStore((s) => s.pickMode);
  const sectionAxis = useViewerStore((s) => s.sectionAxis);
  const sectionRatio = useViewerStore((s) => s.sectionRatio);

  const toggleEdges = useViewerStore((s) => s.toggleEdges);
  const toggleGrid = useViewerStore((s) => s.toggleGrid);
  const toggleTheme = useViewerStore((s) => s.toggleTheme);
  const setPickMode = useViewerStore((s) => s.setPickMode);
  const setSectionAxis = useViewerStore((s) => s.setSectionAxis);
  const setSectionRatio = useViewerStore((s) => s.setSectionRatio);
  const requestCamera = useViewerStore((s) => s.requestCamera);

  const pillBg =
    theme === "dark"
      ? "bg-zinc-950/85 border-zinc-800/80 text-zinc-200"
      : "bg-white/90 border-zinc-200 text-zinc-800";

  const presets: { id: CameraPreset; label: string }[] = [
    { id: "iso", label: "Iso" },
    { id: "front", label: "Front" },
    { id: "top", label: "Top" },
    { id: "right", label: "Right" },
  ];

  const pickModes: { id: PickMode; label: string }[] = [
    { id: "auto", label: "自动" },
    { id: "face", label: "选面" },
    { id: "edge", label: "选边" },
  ];

  const cycleSection = () => {
    const order: SectionAxis[] = [null, "x", "y", "z"];
    const next = order[(order.indexOf(sectionAxis) + 1) % order.length];
    setSectionAxis(next);
  };

  return (
    <div className="fixed bottom-4 left-1/2 -translate-x-1/2 z-20 flex flex-col items-center gap-2">
      {sectionAxis && (
        <div
          className={`px-3.5 py-1.5 rounded-full border backdrop-blur-xl shadow-lg flex items-center gap-2.5 text-xs ${pillBg}`}
        >
          <span className="font-mono uppercase text-amber-400">Section {sectionAxis}</span>
          <input
            type="range"
            min={0.05}
            max={0.95}
            step={0.01}
            value={sectionRatio}
            onChange={(e) => setSectionRatio(Number(e.target.value))}
            className="w-36 h-1.5"
          />
          <button
            type="button"
            onClick={() => setSectionAxis(null)}
            className="text-[11px] text-zinc-400 hover:text-zinc-100"
          >
            关闭
          </button>
        </div>
      )}

      <div
        className={`px-2 py-1.5 rounded-2xl border backdrop-blur-xl shadow-2xl flex items-center gap-1 text-xs ${pillBg}`}
      >
        {presets.map((p) => (
          <button
            key={p.id}
            type="button"
            onClick={() => requestCamera(p.id)}
            className="px-2.5 py-1 rounded-xl hover:bg-blue-500/20 hover:text-blue-400 transition font-medium"
          >
            {p.label}
          </button>
        ))}
        <button
          type="button"
          onClick={() => requestCamera("fit")}
          title="适配视图"
          className="p-1.5 rounded-xl hover:bg-blue-500/20 hover:text-blue-400 transition"
        >
          <Maximize2 className="w-3.5 h-3.5" />
        </button>

        <div className="w-px h-4 bg-zinc-700/50 mx-1" />

        {pickModes.map((m) => (
          <button
            key={m.id}
            type="button"
            onClick={() => setPickMode(m.id)}
            className={`px-2 py-1 rounded-xl transition ${
              pickMode === m.id
                ? "bg-blue-500/25 text-blue-400 font-medium"
                : "text-zinc-400 hover:text-zinc-200"
            }`}
          >
            {m.label}
          </button>
        ))}

        <div className="w-px h-4 bg-zinc-700/50 mx-1" />

        <button
          type="button"
          onClick={toggleEdges}
          title="切换 B-Rep 特征边"
          className={`p-1.5 rounded-xl transition ${
            showEdges ? "bg-blue-500/20 text-blue-400" : "text-zinc-400 hover:text-zinc-200"
          }`}
        >
          <Box className="w-3.5 h-3.5" />
        </button>
        <button
          type="button"
          onClick={toggleGrid}
          title="切换参考网格"
          className={`p-1.5 rounded-xl transition ${
            showGrid ? "bg-blue-500/20 text-blue-400" : "text-zinc-400 hover:text-zinc-200"
          }`}
        >
          <Grid3X3 className="w-3.5 h-3.5" />
        </button>
        <button
          type="button"
          onClick={cycleSection}
          title="切换 X/Y/Z 实时剖切"
          className={`p-1.5 rounded-xl transition ${
            sectionAxis ? "bg-amber-500/25 text-amber-400" : "text-zinc-400 hover:text-zinc-200"
          }`}
        >
          <Scissors className="w-3.5 h-3.5" />
        </button>
        <button
          type="button"
          onClick={toggleTheme}
          title="切换暗/亮画布"
          className="p-1.5 rounded-xl text-zinc-400 hover:text-zinc-200 transition"
        >
          {theme === "dark" ? <Sun className="w-3.5 h-3.5" /> : <Moon className="w-3.5 h-3.5" />}
        </button>
      </div>
    </div>
  );
}
