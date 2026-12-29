import { create } from "zustand";
import type {
  CameraPreset,
  ModelDetail,
  PickedElement,
  PickMode,
  SectionAxis,
  SessionSummary,
  TopologyMap,
} from "../types";

interface ViewerState {
  sessions: SessionSummary[];
  sessionId: string | null;
  versionId: string | null;
  model: ModelDetail | null;
  topology: TopologyMap | null;
  glbUrl: string | null;

  draftParams: Record<string, number>;
  disabledSteps: string[];
  focusedParam: string | null;

  hoveredElement: PickedElement | null;
  selectedElement: PickedElement | null;
  hoveredStep: string | null;

  pickMode: PickMode;
  showEdges: boolean;
  showGrid: boolean;
  theme: "dark" | "light";
  sectionAxis: SectionAxis;
  sectionRatio: number;
  cameraRequest: { preset: CameraPreset; seq: number } | null;

  loading: boolean;
  recalculating: boolean;
  error: string | null;
  toast: string | null;

  loadSessions: () => Promise<void>;
  refreshSessions: () => Promise<void>;
  loadModel: (sessionId: string, versionId: string) => Promise<void>;
  setDraftParam: (key: string, value: number) => void;
  resetDraftParams: () => void;
  toggleDisabledStep: (stepName: string) => void;
  recalculate: (overrideParams?: Record<string, number>, overrideDisabled?: string[]) => Promise<void>;

  setHoveredElement: (el: PickedElement | null) => void;
  setSelectedElement: (el: PickedElement | null) => void;
  setHoveredStep: (stepName: string | null) => void;
  setFocusedParam: (key: string | null) => void;

  setPickMode: (mode: PickMode) => void;
  toggleEdges: () => void;
  toggleGrid: () => void;
  toggleTheme: () => void;
  setSectionAxis: (axis: SectionAxis) => void;
  setSectionRatio: (ratio: number) => void;
  requestCamera: (preset: CameraPreset) => void;
  showToast: (msg: string) => void;
}

export const useViewerStore = create<ViewerState>((set, get) => ({
  sessions: [],
  sessionId: null,
  versionId: null,
  model: null,
  topology: null,
  glbUrl: null,

  draftParams: {},
  disabledSteps: [],
  focusedParam: null,

  hoveredElement: null,
  selectedElement: null,
  hoveredStep: null,

  pickMode: "auto",
  showEdges: true,
  showGrid: true,
  theme: "dark",
  sectionAxis: null,
  sectionRatio: 0.5,
  cameraRequest: null,

  loading: false,
  recalculating: false,
  error: null,
  toast: null,

  loadSessions: async () => {
    set({ loading: true, error: null });
    try {
      const resp = await fetch("/api/sessions");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      const sessions: SessionSummary[] = data.sessions || [];
      set({ sessions });

      const urlParams = new URLSearchParams(window.location.search);
      const qSession = urlParams.get("session") || data.initial_session_id;
      const qVersion = urlParams.get("version") || data.initial_version_id;

      if (qSession && qVersion) {
        await get().loadModel(qSession, qVersion);
        return;
      }
      if (qSession) {
        const found = sessions.find((s) => s.session_id === qSession);
        if (found?.latest_version?.version_id) {
          await get().loadModel(qSession, found.latest_version.version_id);
          return;
        }
      }
      const firstValid = sessions.find((s) => s.latest_version?.version_id);
      if (firstValid?.latest_version?.version_id) {
        await get().loadModel(firstValid.session_id, firstValid.latest_version.version_id);
      } else {
        set({ loading: false });
      }
    } catch (err) {
      set({ loading: false, error: String(err) });
    }
  },

  refreshSessions: async () => {
    try {
      const resp = await fetch("/api/sessions");
      if (!resp.ok) return;
      const data = await resp.json();
      set({ sessions: data.sessions || [] });
    } catch {
      // Ignore transient refresh failures
    }
  },

  loadModel: async (sessionId: string, versionId: string) => {
    set({
      loading: true,
      error: null,
      hoveredElement: null,
      selectedElement: null,
      hoveredStep: null,
    });
    try {
      const [modelResp, topoResp] = await Promise.all([
        fetch(`/api/models/${encodeURIComponent(sessionId)}/${encodeURIComponent(versionId)}`),
        fetch(`/api/models/${encodeURIComponent(sessionId)}/${encodeURIComponent(versionId)}/topology`),
      ]);
      if (!modelResp.ok) throw new Error(`Failed to load model: HTTP ${modelResp.status}`);
      const model: ModelDetail = await modelResp.json();
      const topology: TopologyMap | null = topoResp.ok ? await topoResp.json() : null;

      const draftParams: Record<string, number> = {};
      for (const [k, v] of Object.entries(model.resolved_params || {})) {
        draftParams[k] = Number(v);
      }

      const url = new URL(window.location.href);
      url.searchParams.set("session", sessionId);
      url.searchParams.set("version", versionId);
      window.history.replaceState({}, "", url.toString());

      set({
        sessionId,
        versionId,
        model,
        topology,
        draftParams,
        disabledSteps: [],
        glbUrl: `/api/models/${encodeURIComponent(sessionId)}/${encodeURIComponent(versionId)}/glb?t=${Date.now()}`,
        loading: false,
      });
    } catch (err) {
      set({ loading: false, error: String(err) });
    }
  },

  setDraftParam: (key, value) =>
    set((s) => ({ draftParams: { ...s.draftParams, [key]: value } })),

  resetDraftParams: () => {
    const model = get().model;
    if (!model) return;
    const reset: Record<string, number> = {};
    for (const [k, v] of Object.entries(model.resolved_params || {})) {
      reset[k] = Number(v);
    }
    set({ draftParams: reset, disabledSteps: [] });
  },

  toggleDisabledStep: (stepName) =>
    set((s) => {
      const exists = s.disabledSteps.includes(stepName);
      return {
        disabledSteps: exists
          ? s.disabledSteps.filter((x) => x !== stepName)
          : [...s.disabledSteps, stepName],
      };
    }),

  recalculate: async (overrideParams, overrideDisabled) => {
    const { sessionId, versionId, draftParams, disabledSteps } = get();
    if (!sessionId || !versionId) return;
    set({ recalculating: true, error: null });
    try {
      const resp = await fetch(
        `/api/models/${encodeURIComponent(sessionId)}/${encodeURIComponent(versionId)}/recalculate`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            params_override: overrideParams ?? draftParams,
            disabled_steps: overrideDisabled ?? disabledSteps,
          }),
        }
      );
      const data = await resp.json();
      if (!resp.ok || data.status !== "ok") {
        throw new Error(data.error_message || data.error || `Recalculate failed (${data.status})`);
      }
      await get().loadModel(sessionId, data.version_id);
      void get().refreshSessions();
      get().showToast(`已重算至新版本 (${data.duration_ms ?? 0} ms)`);
    } catch (err) {
      set({ error: String(err) });
    } finally {
      set({ recalculating: false });
    }
  },

  setHoveredElement: (el) => set({ hoveredElement: el }),
  setSelectedElement: (el) => set({ selectedElement: el }),
  setHoveredStep: (stepName) => set({ hoveredStep: stepName }),
  setFocusedParam: (key) => set({ focusedParam: key }),

  setPickMode: (mode) => set({ pickMode: mode }),
  toggleEdges: () => set((s) => ({ showEdges: !s.showEdges })),
  toggleGrid: () => set((s) => ({ showGrid: !s.showGrid })),
  toggleTheme: () => set((s) => ({ theme: s.theme === "dark" ? "light" : "dark" })),
  setSectionAxis: (axis) => set({ sectionAxis: axis }),
  setSectionRatio: (ratio) => set({ sectionRatio: ratio }),
  requestCamera: (preset) =>
    set((s) => ({ cameraRequest: { preset, seq: (s.cameraRequest?.seq ?? 0) + 1 } })),

  showToast: (msg) => {
    set({ toast: msg });
    window.setTimeout(() => {
      if (get().toast === msg) set({ toast: null });
    }, 2400);
  },
}));
