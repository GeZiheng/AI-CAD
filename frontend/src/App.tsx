import { useEffect } from "react";
import { CadViewport } from "./components/CadViewport";
import { InspectorPanel } from "./components/InspectorPanel";
import { LeftSidebar } from "./components/LeftSidebar";
import { ViewportToolbar } from "./components/ViewportToolbar";
import { useViewerStore } from "./store/viewerStore";

export default function App() {
  const loadSessions = useViewerStore((s) => s.loadSessions);
  const refreshSessions = useViewerStore((s) => s.refreshSessions);
  const loadModel = useViewerStore((s) => s.loadModel);
  const loading = useViewerStore((s) => s.loading);
  const error = useViewerStore((s) => s.error);
  const toast = useViewerStore((s) => s.toast);

  useEffect(() => {
    void loadSessions();

    const es = new EventSource("/api/events");
    es.addEventListener("model_updated", (ev) => {
      try {
        const data = JSON.parse((ev as MessageEvent).data);
        const state = useViewerStore.getState();
        void refreshSessions();
        if (
          data.session_id &&
          data.version_id &&
          (data.session_id !== state.sessionId || data.version_id !== state.versionId)
        ) {
          void loadModel(data.session_id, data.version_id);
        }
      } catch {
        // Ignore malformed SSE payload
      }
    });
    return () => es.close();
  }, [loadSessions, refreshSessions, loadModel]);

  return (
    <main className="w-screen h-screen relative overflow-hidden bg-[#09090b]">
      <CadViewport />
      <LeftSidebar />
      <InspectorPanel />
      <ViewportToolbar />

      {loading && (
        <div className="fixed top-4 left-1/2 -translate-x-1/2 z-30 px-3.5 py-1.5 rounded-full bg-zinc-900/90 border border-zinc-700/70 text-xs text-zinc-200 shadow-lg">
          加载 3D 模型与 B-Rep 拓扑中...
        </div>
      )}

      {error && (
        <div className="fixed top-4 left-1/2 -translate-x-1/2 z-30 max-w-md px-4 py-2 rounded-xl bg-red-950/90 border border-red-500/50 text-xs text-red-200 shadow-xl">
          {error}
        </div>
      )}

      {toast && (
        <div className="fixed top-4 left-1/2 -translate-x-1/2 z-30 px-4 py-2 rounded-xl bg-blue-600/95 text-xs text-white font-medium shadow-xl">
          {toast}
        </div>
      )}
    </main>
  );
}
