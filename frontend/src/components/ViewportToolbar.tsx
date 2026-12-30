import {
  Box,
  Grid3X3,
  Maximize2,
  Moon,
  Pause,
  Play,
  Repeat,
  RotateCcw,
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

  const animations = useViewerStore((s) => s.animations);
  const activeAnimation = useViewerStore((s) => s.activeAnimation);
  const animActive = useViewerStore((s) => s.animActive);
  const animPlaying = useViewerStore((s) => s.animPlaying);
  const animTime = useViewerStore((s) => s.animTime);
  const animSpeed = useViewerStore((s) => s.animSpeed);
  const animLoop = useViewerStore((s) => s.animLoop);

  const toggleEdges = useViewerStore((s) => s.toggleEdges);
  const toggleGrid = useViewerStore((s) => s.toggleGrid);
  const toggleTheme = useViewerStore((s) => s.toggleTheme);
  const setPickMode = useViewerStore((s) => s.setPickMode);
  const setSectionAxis = useViewerStore((s) => s.setSectionAxis);
  const setSectionRatio = useViewerStore((s) => s.setSectionRatio);
  const requestCamera = useViewerStore((s) => s.requestCamera);

  const setActiveAnimation = useViewerStore((s) => s.setActiveAnimation);
  const toggleAnimPlaying = useViewerStore((s) => s.toggleAnimPlaying);
  const setAnimPlaying = useViewerStore((s) => s.setAnimPlaying);
  const seekAnimation = useViewerStore((s) => s.seekAnimation);
  const resetAnimation = useViewerStore((s) => s.resetAnimation);
  const setAnimSpeed = useViewerStore((s) => s.setAnimSpeed);
  const toggleAnimLoop = useViewerStore((s) => s.toggleAnimLoop);

  const activeClip = animations.find((c) => c.name === activeAnimation) ?? animations[0] ?? null;
  const clipDuration = activeClip?.duration ?? 0;

  const cycleSpeed = () => {
    const speeds = [0.5, 1, 2];
    const idx = speeds.indexOf(animSpeed);
    setAnimSpeed(speeds[(idx + 1) % speeds.length]);
  };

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
      {activeClip && !animActive && (
        <div
          className={`px-2.5 py-1.5 rounded-full border backdrop-blur-xl shadow-lg flex items-center gap-2 text-xs ${pillBg}`}
        >
          <button
            type="button"
            onClick={toggleAnimPlaying}
            title="播放机构运动动画"
            className="px-2.5 py-1 rounded-full bg-emerald-500/20 text-emerald-400 hover:bg-emerald-500/30 transition flex items-center gap-1.5 font-medium"
          >
            <Play className="w-3.5 h-3.5 fill-current" />
            <span>播放动画</span>
          </button>
          <span className="font-mono text-[11px] text-zinc-400 pr-1">
            {activeClip.name} · {clipDuration.toFixed(1)}s
          </span>
        </div>
      )}

      {activeClip && animActive && (
        <div
          className={`px-3 py-1.5 rounded-full border backdrop-blur-xl shadow-lg flex items-center gap-2 text-xs ${pillBg}`}
        >
          <button
            type="button"
            onClick={toggleAnimPlaying}
            title={animPlaying ? "暂停动画" : "继续播放"}
            className="p-1.5 rounded-full bg-emerald-500/20 text-emerald-400 hover:bg-emerald-500/30 transition"
          >
            {animPlaying ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
          </button>
          <button
            type="button"
            onClick={resetAnimation}
            title="复位回初始静态设计姿态"
            className="p-1 rounded-full text-zinc-400 hover:text-zinc-100 transition"
          >
            <RotateCcw className="w-3.5 h-3.5" />
          </button>

          {animations.length > 1 ? (
            <select
              value={activeClip.name}
              onChange={(e) => setActiveAnimation(e.target.value)}
              className="bg-transparent border border-zinc-700/60 rounded-lg px-1.5 py-0.5 text-[11px] font-mono outline-none"
            >
              {animations.map((c) => (
                <option key={c.name} value={c.name} className="bg-zinc-900 text-zinc-100">
                  {c.name}
                </option>
              ))}
            </select>
          ) : (
            <span className="font-mono text-[11px] text-emerald-400 px-1">{activeClip.name}</span>
          )}

          <input
            type="range"
            min={0}
            max={Math.max(clipDuration, 0.01)}
            step={0.01}
            value={Math.min(animTime, clipDuration)}
            onChange={(e) => {
              setAnimPlaying(false);
              seekAnimation(Number(e.target.value));
            }}
            className="w-40 h-1.5 accent-emerald-400"
          />

          <span className="font-mono text-[11px] tabular-nums text-zinc-400 min-w-[78px] text-right">
            {animTime.toFixed(2)}s / {clipDuration.toFixed(2)}s
          </span>

          <button
            type="button"
            onClick={cycleSpeed}
            title="切换倍速"
            className={`px-1.5 py-0.5 rounded-lg font-mono text-[11px] transition ${
              theme === "dark"
                ? "bg-zinc-800/70 hover:bg-zinc-700/80 text-zinc-200"
                : "bg-zinc-200/80 hover:bg-zinc-300 text-zinc-800"
            }`}
          >
            {animSpeed}x
          </button>

          <button
            type="button"
            onClick={toggleAnimLoop}
            title={animLoop ? "循环播放：开" : "循环播放：关"}
            className={`p-1 rounded-full transition ${
              animLoop ? "text-emerald-400 bg-emerald-500/15" : "text-zinc-500 hover:text-zinc-200"
            }`}
          >
            <Repeat className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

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
