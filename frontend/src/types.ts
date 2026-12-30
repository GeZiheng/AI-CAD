export interface ParamMeta {
  default: number;
  value: number;
  min: number | null;
  max: number | null;
  unit: string;
  desc: string;
}

export interface TimelineStep {
  name: string;
  lineno: number;
  end_lineno: number;
  params_used: string[];
  doc: string;
}

export interface MadeByInfo {
  step: string;
  created_by: string;
  last_modified_by: string;
  modified_by: string[];
  lineno: number | null;
  end_lineno: number | null;
  last_lineno: number | null;
  params_used: string[];
  doc: string;
}

export interface InnerLoopInfo {
  edge_ids: string[];
  adjacent_face_ids: string[];
  center_mm: [number, number, number];
  is_circular: boolean;
  diameter_mm: number | null;
}

export interface TopologyFace {
  id: string;
  ordinal: number;
  part_index: number;
  part_label: string;
  local_ordinal: number;
  surface_type: string;
  area_mm2: number;
  center_mm: [number, number, number];
  bbox_mm: { min: [number, number, number]; max: [number, number, number] };
  geometry: Record<string, unknown>;
  inner_loops: InnerLoopInfo[];
  made_by: MadeByInfo | null;
  mesh_range: {
    mesh_index: number;
    primitive_index: number;
    first_index: number;
    index_count: number;
  } | null;
}

export interface TopologyEdge {
  id: string;
  ordinal: number;
  part_index: number;
  part_label: string;
  local_ordinal: number;
  curve_type: string;
  edge_class: string;
  length_mm: number;
  start_mm: [number, number, number];
  midpoint_mm: [number, number, number];
  end_mm: [number, number, number];
  geometry: Record<string, unknown>;
  adjacent_face_ids: string[];
  made_by: MadeByInfo | null;
  polyline_range: {
    mesh_index: number;
    primitive_index: number;
    first_vertex: number;
    vertex_count: number;
  } | null;
}

export interface TopologyStepSummary {
  name: string;
  lineno: number | null;
  end_lineno: number | null;
  params_used: string[];
  doc: string;
  executed: boolean;
  created_face_ids: string[];
  touched_face_ids: string[];
  edge_ids: string[];
}

export interface TopologyPart {
  part_index: number;
  label: string;
  color_rgba: [number, number, number, number] | null;
  material: { name: string; density_kg_m3?: number | null; family?: string | null } | null;
  face_count: number;
  edge_count: number;
}

export interface TopologyMap {
  schema_version: string;
  unit: string;
  summary: {
    part_count: number;
    face_count: number;
    edge_count: number;
    mapped_face_count: number;
    mapped_edge_count: number;
    mapped_face_ratio: number;
    tracked_steps: string[];
  };
  parts: TopologyPart[];
  steps: TopologyStepSummary[];
  params: Record<string, ParamMeta>;
  faces: TopologyFace[];
  edges: TopologyEdge[];
}

export interface VersionSummary {
  version_id: string;
  version_index: number;
  parent_version_id: string | null;
  name: string;
  operation: string;
  status: string;
  created_at: string;
}

export interface SessionSummary {
  session_id: string;
  title: string;
  version_count: number;
  latest_version: {
    version_id: string;
    status: string;
  } | null;
  updated_at: string;
}

export interface ModelDetail {
  id: string;
  session_id: string;
  version_index: number;
  parent_version_id: string | null;
  name: string;
  operation: string;
  status: string;
  params_meta: Record<string, ParamMeta>;
  resolved_params: Record<string, number>;
  timeline_steps: TimelineStep[];
  inspect_report: {
    is_valid?: boolean;
    watertight?: boolean;
    solid_count?: number;
    volume_mm3?: number;
    surface_area_mm2?: number;
    bbox?: {
      min: [number, number, number];
      max: [number, number, number];
      size: [number, number, number];
    };
  };
  artifacts: Record<string, string>;
  session_versions: VersionSummary[];
}

export interface AnimationClipInfo {
  name: string;
  duration: number;
}

export type PickedElement =
  | { kind: "face"; id: string }
  | { kind: "edge"; id: string };

export type CameraPreset = "iso" | "front" | "top" | "right" | "fit";
export type SectionAxis = "x" | "y" | "z" | null;
export type PickMode = "auto" | "face" | "edge";
