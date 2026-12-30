import { useEffect, useRef } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { LineMaterial } from "three/examples/jsm/lines/LineMaterial.js";
import { LineSegments2 } from "three/examples/jsm/lines/LineSegments2.js";
import { LineSegmentsGeometry } from "three/examples/jsm/lines/LineSegmentsGeometry.js";
import { useViewerStore } from "../store/viewerStore";
import type { CameraPreset, PickedElement } from "../types";

interface FaceSlice {
  id: string;
  ordinal: number;
  mesh: THREE.Mesh;
  firstIndex: number;
  indexCount: number;
}

interface EdgeSlice {
  id: string;
  ordinal: number;
  line: THREE.LineSegments;
  firstVertex: number;
  vertexCount: number;
  edgeClass: string;
}

interface AiCadExtras {
  kind?: "part_faces" | "part_edges";
  part_index?: number;
  part_label?: string;
  face_ranges?: [number, number, number][];
  edge_ranges?: [number, number, number, string][];
}

function findRangeBinary<T extends [number, number, number, ...unknown[]]>(
  ranges: T[],
  target: number
): T | null {
  let lo = 0;
  let hi = ranges.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    const [, start, count] = ranges[mid];
    if (target < start) {
      hi = mid - 1;
    } else if (target >= start + count) {
      lo = mid + 1;
    } else {
      return ranges[mid];
    }
  }
  return null;
}

function buildFaceOverlayGeometry(slices: FaceSlice[]): THREE.BufferGeometry | null {
  let totalVerts = 0;
  for (const s of slices) totalVerts += s.indexCount;
  if (totalVerts <= 0) return null;

  const positions = new Float32Array(totalVerts * 3);
  const normals = new Float32Array(totalVerts * 3);
  let out = 0;
  const v = new THREE.Vector3();
  const n = new THREE.Vector3();
  const normalMat = new THREE.Matrix3();

  for (const s of slices) {
    const geo = s.mesh.geometry;
    const posAttr = geo.getAttribute("position");
    const nrmAttr = geo.getAttribute("normal");
    const idxAttr = geo.getIndex();
    if (!posAttr || !idxAttr) continue;

    s.mesh.updateWorldMatrix(true, false);
    normalMat.getNormalMatrix(s.mesh.matrixWorld);

    for (let i = 0; i < s.indexCount; i++) {
      const vi = idxAttr.getX(s.firstIndex + i);
      v.fromBufferAttribute(posAttr, vi).applyMatrix4(s.mesh.matrixWorld);
      positions[out * 3] = v.x;
      positions[out * 3 + 1] = v.y;
      positions[out * 3 + 2] = v.z;

      if (nrmAttr) {
        n.fromBufferAttribute(nrmAttr, vi).applyMatrix3(normalMat).normalize();
        normals[out * 3] = n.x;
        normals[out * 3 + 1] = n.y;
        normals[out * 3 + 2] = n.z;
      }
      out++;
    }
  }

  const overlay = new THREE.BufferGeometry();
  overlay.setAttribute("position", new THREE.BufferAttribute(positions.subarray(0, out * 3), 3));
  overlay.setAttribute("normal", new THREE.BufferAttribute(normals.subarray(0, out * 3), 3));
  return overlay;
}

function buildEdgeOverlayPositions(slices: EdgeSlice[]): Float32Array | null {
  let totalVerts = 0;
  for (const s of slices) totalVerts += s.vertexCount;
  if (totalVerts < 2) return null;

  const positions = new Float32Array(totalVerts * 3);
  let out = 0;
  const v = new THREE.Vector3();

  for (const s of slices) {
    const posAttr = s.line.geometry.getAttribute("position");
    if (!posAttr) continue;
    s.line.updateWorldMatrix(true, false);
    for (let i = 0; i < s.vertexCount; i++) {
      v.fromBufferAttribute(posAttr, s.firstVertex + i).applyMatrix4(s.line.matrixWorld);
      positions[out * 3] = v.x;
      positions[out * 3 + 1] = v.y;
      positions[out * 3 + 2] = v.z;
      out++;
    }
  }

  return out >= 2 ? positions.subarray(0, out * 3) : null;
}

function extractFeatureEdgePositions(
  sourceGeo: THREE.BufferGeometry,
  edgeRanges: [number, number, number, string][]
): Float32Array {
  const posAttr = sourceGeo.getAttribute("position");
  if (!posAttr) return new Float32Array(0);
  let totalVerts = 0;
  for (const [, , count, cls] of edgeRanges) {
    if (cls !== "seam" && cls !== "tangent") totalVerts += count;
  }
  const out = new Float32Array(totalVerts * 3);
  let ptr = 0;
  for (const [, start, count, cls] of edgeRanges) {
    if (cls === "seam" || cls === "tangent") continue;
    for (let i = 0; i < count; i++) {
      out[ptr * 3] = posAttr.getX(start + i);
      out[ptr * 3 + 1] = posAttr.getY(start + i);
      out[ptr * 3 + 2] = posAttr.getZ(start + i);
      ptr++;
    }
  }
  return out;
}

export function CadViewport() {
  const containerRef = useRef<HTMLDivElement | null>(null);

  const glbUrl = useViewerStore((s) => s.glbUrl);
  const topology = useViewerStore((s) => s.topology);
  const hoveredElement = useViewerStore((s) => s.hoveredElement);
  const selectedElement = useViewerStore((s) => s.selectedElement);
  const hoveredStep = useViewerStore((s) => s.hoveredStep);
  const showEdges = useViewerStore((s) => s.showEdges);
  const showGrid = useViewerStore((s) => s.showGrid);
  const theme = useViewerStore((s) => s.theme);
  const sectionAxis = useViewerStore((s) => s.sectionAxis);
  const sectionRatio = useViewerStore((s) => s.sectionRatio);
  const cameraRequest = useViewerStore((s) => s.cameraRequest);
  const animations = useViewerStore((s) => s.animations);
  const activeAnimation = useViewerStore((s) => s.activeAnimation);
  const animPlaying = useViewerStore((s) => s.animPlaying);
  const animLoop = useViewerStore((s) => s.animLoop);
  const animSeekRequest = useViewerStore((s) => s.animSeekRequest);
  const animResetSeq = useViewerStore((s) => s.animResetSeq);
  const animPoseSeq = useViewerStore((s) => s.animPoseSeq);

  const sceneRef = useRef<{
    renderer: THREE.WebGLRenderer;
    scene: THREE.Scene;
    camera: THREE.PerspectiveCamera;
    controls: OrbitControls;
    modelRoot: THREE.Group;
    overlayRoot: THREE.Group;
    gridHelper: THREE.GridHelper;
    axesHelper: THREE.AxesHelper;
    clipPlane: THREE.Plane;
    faceMeshes: THREE.Mesh[];
    edgeLines: THREE.LineSegments[];
    displayLines: LineSegments2[];
    faceMap: Map<string, FaceSlice>;
    edgeMap: Map<string, EdgeSlice>;
    mixer: THREE.AnimationMixer | null;
    clips: THREE.AnimationClip[];
    activeAction: THREE.AnimationAction | null;
    restTransforms: Map<
      THREE.Object3D,
      { pos: THREE.Vector3; quat: THREE.Quaternion; scale: THREE.Vector3 }
    >;
    bbox: THREE.Box3;
    fitCamera: (preset: CameraPreset) => void;
  } | null>(null);

  // Initialize Three.js scene once
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const renderer = new THREE.WebGLRenderer({
      antialias: true,
      alpha: false,
      powerPreference: "high-performance",
    });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(container.clientWidth, container.clientHeight);
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.05;
    renderer.localClippingEnabled = true;
    container.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color("#09090b");

    // Z-up CAD camera
    const camera = new THREE.PerspectiveCamera(
      36,
      container.clientWidth / Math.max(container.clientHeight, 1),
      0.1,
      20000
    );
    camera.up.set(0, 0, 1);
    camera.position.set(120, -120, 95);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.screenSpacePanning = true;
    controls.maxDistance = 10000;

    // 3-point CAD studio lighting
    const hemi = new THREE.HemisphereLight(0xf8fafc, 0x27272a, 0.95);
    hemi.position.set(0, 0, 300);
    scene.add(hemi);

    const keyLight = new THREE.DirectionalLight(0xffffff, 1.35);
    keyLight.position.set(180, -160, 260);
    scene.add(keyLight);

    const fillLight = new THREE.DirectionalLight(0xdbeafe, 0.55);
    fillLight.position.set(-200, 150, 100);
    scene.add(fillLight);

    const rimLight = new THREE.DirectionalLight(0xfef3c7, 0.35);
    rimLight.position.set(0, 220, -120);
    scene.add(rimLight);

    // XY ground grid (rotated from Three.js XZ default into Z-up XY plane)
    const gridHelper = new THREE.GridHelper(240, 24, 0x3f3f46, 0x27272a);
    gridHelper.rotation.x = Math.PI / 2;
    scene.add(gridHelper);

    const axesHelper = new THREE.AxesHelper(24);
    scene.add(axesHelper);

    const modelRoot = new THREE.Group();
    const overlayRoot = new THREE.Group();
    scene.add(modelRoot, overlayRoot);

    const clipPlane = new THREE.Plane(new THREE.Vector3(0, -1, 0), 1e9);
    const bbox = new THREE.Box3();

    const fitCamera = (preset: CameraPreset) => {
      const center = new THREE.Vector3();
      const size = new THREE.Vector3();
      if (bbox.isEmpty()) {
        center.set(0, 0, 0);
        size.set(60, 60, 60);
      } else {
        bbox.getCenter(center);
        bbox.getSize(size);
      }
      const radius = Math.max(size.length() * 0.5, 0.5);
      const fovRad = THREE.MathUtils.degToRad(camera.fov);
      const dist = (radius / Math.sin(fovRad / 2)) * 1.15;

      const dir = new THREE.Vector3(1, -1, 0.85).normalize();
      if (preset === "front") dir.set(0, -1, 0);
      else if (preset === "top") dir.set(0, -0.001, 1).normalize();
      else if (preset === "right") dir.set(1, 0, 0);
      else if (preset === "iso" || preset === "fit") dir.set(1, -1, 0.82).normalize();

      camera.position.copy(center).addScaledVector(dir, dist);
      camera.near = Math.max(radius * 0.002, 0.005);
      camera.far = Math.max(radius * 60, 5000);
      camera.updateProjectionMatrix();
      controls.target.copy(center);
      controls.update();
    };

    const ctx = {
      renderer,
      scene,
      camera,
      controls,
      modelRoot,
      overlayRoot,
      gridHelper,
      axesHelper,
      clipPlane,
      faceMeshes: [] as THREE.Mesh[],
      edgeLines: [] as THREE.LineSegments[],
      displayLines: [] as LineSegments2[],
      faceMap: new Map<string, FaceSlice>(),
      edgeMap: new Map<string, EdgeSlice>(),
      mixer: null as THREE.AnimationMixer | null,
      clips: [] as THREE.AnimationClip[],
      activeAction: null as THREE.AnimationAction | null,
      restTransforms: new Map<
        THREE.Object3D,
        { pos: THREE.Vector3; quat: THREE.Quaternion; scale: THREE.Vector3 }
      >(),
      bbox,
      fitCamera,
    };
    sceneRef.current = ctx;

    // Raycasting & picking
    const raycaster = new THREE.Raycaster();
    const pointerNdc = new THREE.Vector2();
    let pointerDownPos: { x: number; y: number } | null = null;
    let rafHover = 0;

    const pickAtClient = (clientX: number, clientY: number): PickedElement | null => {
      const rect = renderer.domElement.getBoundingClientRect();
      pointerNdc.x = ((clientX - rect.left) / rect.width) * 2 - 1;
      pointerNdc.y = -((clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointerNdc, camera);

      const state = useViewerStore.getState();
      const camDist = camera.position.distanceTo(controls.target);
      raycaster.params.Line.threshold = Math.max(camDist * 0.012, 0.02);

      let faceHit: { id: string; distance: number } | null = null;
      if (state.pickMode !== "edge" && ctx.faceMeshes.length > 0) {
        const hits = raycaster.intersectObjects(ctx.faceMeshes, false);
        for (const hit of hits) {
          if (hit.faceIndex == null) continue;
          const mesh = hit.object as THREE.Mesh;
          const extras = (mesh.userData?.ai_cad ?? {}) as AiCadExtras;
          const ranges = extras.face_ranges;
          if (!ranges) continue;
          const found = findRangeBinary(ranges, hit.faceIndex * 3);
          if (found) {
            faceHit = { id: `F${found[0]}`, distance: hit.distance };
            break;
          }
        }
      }

      let edgeHit: { id: string; distance: number } | null = null;
      if (state.pickMode !== "face" && ctx.edgeLines.length > 0) {
        const hits = raycaster.intersectObjects(ctx.edgeLines, false);
        for (const hit of hits) {
          if (hit.index == null) continue;
          const line = hit.object as THREE.LineSegments;
          const extras = (line.userData?.ai_cad ?? {}) as AiCadExtras;
          const ranges = extras.edge_ranges;
          if (!ranges) continue;
          const found = findRangeBinary(ranges, hit.index);
          if (found && found[3] !== "seam") {
            edgeHit = { id: `E${found[0]}`, distance: hit.distance };
            break;
          }
        }
      }

      if (state.pickMode === "edge") return edgeHit ? { kind: "edge", id: edgeHit.id } : null;
      if (state.pickMode === "face") return faceHit ? { kind: "face", id: faceHit.id } : null;

      // Auto mode: prioritize edge if it is on or in front of the hit face
      if (edgeHit && (!faceHit || edgeHit.distance <= faceHit.distance + camDist * 0.015)) {
        return { kind: "edge", id: edgeHit.id };
      }
      if (faceHit) return { kind: "face", id: faceHit.id };
      return null;
    };

    const onPointerDown = (e: PointerEvent) => {
      if (e.button === 0) pointerDownPos = { x: e.clientX, y: e.clientY };
    };

    const onPointerMove = (e: PointerEvent) => {
      if (e.buttons !== 0) return; // Don't raycast while orbiting
      const cx = e.clientX;
      const cy = e.clientY;
      if (rafHover) cancelAnimationFrame(rafHover);
      rafHover = requestAnimationFrame(() => {
        const picked = pickAtClient(cx, cy);
        const cur = useViewerStore.getState().hoveredElement;
        if (cur?.kind !== picked?.kind || cur?.id !== picked?.id) {
          useViewerStore.getState().setHoveredElement(picked);
        }
        renderer.domElement.style.cursor = picked ? "pointer" : "grab";
      });
    };

    const onPointerUp = (e: PointerEvent) => {
      if (e.button !== 0 || !pointerDownPos) return;
      const dx = e.clientX - pointerDownPos.x;
      const dy = e.clientY - pointerDownPos.y;
      pointerDownPos = null;
      if (Math.hypot(dx, dy) > 5) return; // Dragging camera, not clicking
      const picked = pickAtClient(e.clientX, e.clientY);
      useViewerStore.getState().setSelectedElement(picked);
    };

    renderer.domElement.addEventListener("pointerdown", onPointerDown);
    renderer.domElement.addEventListener("pointermove", onPointerMove);
    renderer.domElement.addEventListener("pointerup", onPointerUp);

    const ro = new ResizeObserver(() => {
      const w = container.clientWidth;
      const h = Math.max(container.clientHeight, 1);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
      for (const line of ctx.displayLines) {
        line.material.resolution.set(w, h);
      }
      ctx.overlayRoot.traverse((child) => {
        if (child instanceof LineSegments2) {
          child.material.resolution.set(w, h);
        }
      });
    });
    ro.observe(container);

    let animId = 0;
    const clock = new THREE.Clock();
    let lastTimeSync = 0;
    const animate = () => {
      animId = requestAnimationFrame(animate);
      const dt = Math.min(clock.getDelta(), 0.05);
      const st = useViewerStore.getState();

      if (ctx.mixer && ctx.activeAction && st.animPlaying) {
        if (!ctx.activeAction.isRunning()) {
          ctx.activeAction.enabled = true;
          ctx.activeAction.play();
        }
        ctx.activeAction.paused = false;
        ctx.mixer.update(dt * st.animSpeed);
        const clipDur = ctx.activeAction.getClip().duration;
        const now = performance.now();
        if (!st.animLoop && clipDur > 0 && ctx.activeAction.time >= clipDur - 1e-4) {
          st.setAnimTime(clipDur);
          st.setAnimPlaying(false);
        } else if (now - lastTimeSync >= 50) {
          lastTimeSync = now;
          st.setAnimTime(clipDur > 0 ? ctx.activeAction.time % clipDur : ctx.activeAction.time);
        }
      }

      controls.update();
      renderer.render(scene, camera);
    };
    animate();

    return () => {
      cancelAnimationFrame(animId);
      if (rafHover) cancelAnimationFrame(rafHover);
      ro.disconnect();
      renderer.domElement.removeEventListener("pointerdown", onPointerDown);
      renderer.domElement.removeEventListener("pointermove", onPointerMove);
      renderer.domElement.removeEventListener("pointerup", onPointerUp);
      controls.dispose();
      renderer.dispose();
      container.removeChild(renderer.domElement);
      sceneRef.current = null;
    };
  }, []);

  // Load GLB model whenever glbUrl changes
  useEffect(() => {
    const ctx = sceneRef.current;
    if (!ctx || !glbUrl) return;

    const loader = new GLTFLoader();
    let cancelled = false;

    const clearGroup = (g: THREE.Group) => {
      while (g.children.length > 0) {
        const ch = g.children[0];
        g.remove(ch);
        ch.traverse((obj) => {
          if (obj instanceof THREE.Mesh || obj instanceof THREE.LineSegments) {
            obj.geometry?.dispose();
            const mat = obj.material;
            if (Array.isArray(mat)) mat.forEach((m) => m.dispose());
            else mat?.dispose();
          }
        });
      }
    };

    loader.load(
      glbUrl,
      (gltf) => {
        if (cancelled) return;
        if (ctx.mixer) {
          ctx.mixer.stopAllAction();
          ctx.mixer.uncacheRoot(ctx.mixer.getRoot());
          ctx.mixer = null;
        }
        ctx.clips = [];
        ctx.activeAction = null;

        clearGroup(ctx.modelRoot);
        clearGroup(ctx.overlayRoot);
        ctx.faceMeshes = [];
        ctx.edgeLines = [];
        ctx.displayLines = [];
        ctx.faceMap.clear();
        ctx.edgeMap.clear();
        ctx.restTransforms.clear();

        // Keep gltf.scene hierarchy intact so THREE.AnimationMixer drives both faces & edges
        ctx.modelRoot.add(gltf.scene);

        const loadedObjs: THREE.Object3D[] = [];
        gltf.scene.traverse((obj) => {
          ctx.restTransforms.set(obj, {
            pos: obj.position.clone(),
            quat: obj.quaternion.clone(),
            scale: obj.scale.clone(),
          });
          if (obj instanceof THREE.Mesh || obj instanceof THREE.LineSegments) {
            loadedObjs.push(obj);
          }
        });

        const st = useViewerStore.getState();
        const activePlanes = st.sectionAxis ? [ctx.clipPlane] : [];

        for (const obj of loadedObjs) {
          const extras = (obj.userData?.ai_cad ?? {}) as AiCadExtras;
          if (obj instanceof THREE.Mesh && extras.kind === "part_faces") {
            const origMat = obj.material as THREE.MeshStandardMaterial;
            const baseColor = origMat?.color ? origMat.color.clone() : new THREE.Color("#e4e4e7");
            const mat = new THREE.MeshStandardMaterial({
              color: baseColor,
              roughness: 0.58,
              metalness: 0.14,
              side: THREE.DoubleSide,
              polygonOffset: true,
              polygonOffsetFactor: 1,
              polygonOffsetUnits: 1,
              clippingPlanes: activePlanes,
            });
            obj.material = mat;
            if (Array.isArray(origMat)) origMat.forEach((m) => m.dispose());
            else origMat?.dispose();
            ctx.faceMeshes.push(obj);

            for (const [ord, firstIndex, indexCount] of extras.face_ranges || []) {
              const id = `F${ord}`;
              ctx.faceMap.set(id, { id, ordinal: ord, mesh: obj, firstIndex, indexCount });
            }
          } else if (obj instanceof THREE.LineSegments && extras.kind === "part_edges") {
            const origMat = obj.material;
            // Invisible to WebGLRenderer while keeping object.visible=true for Raycaster picking
            obj.material = new THREE.LineBasicMaterial({ visible: false });
            if (Array.isArray(origMat)) origMat.forEach((m) => m.dispose());
            else origMat?.dispose();
            ctx.edgeLines.push(obj);

            for (const [ord, firstVertex, vertexCount, edgeClass] of extras.edge_ranges || []) {
              const id = `E${ord}`;
              ctx.edgeMap.set(id, {
                id,
                ordinal: ord,
                line: obj,
                firstVertex,
                vertexCount,
                edgeClass,
              });
            }

            const cleanPositions = extractFeatureEdgePositions(
              obj.geometry,
              extras.edge_ranges || []
            );
            if (cleanPositions.length >= 6) {
              const vpW = containerRef.current?.clientWidth || window.innerWidth;
              const vpH = Math.max(containerRef.current?.clientHeight || window.innerHeight, 1);
              const lineGeo = new LineSegmentsGeometry();
              lineGeo.setPositions(cleanPositions);
              const lineMat = new LineMaterial({
                color: 0x18181b,
                linewidth: 1.35,
                worldUnits: false,
                transparent: true,
                opacity: 0.85,
                resolution: new THREE.Vector2(vpW, vpH),
                clipping: activePlanes.length > 0,
                clippingPlanes: activePlanes,
              });
              const displayLine = new LineSegments2(lineGeo, lineMat);
              displayLine.name = `${obj.name}__display`;
              displayLine.visible = st.showEdges;
              (obj.parent ?? ctx.modelRoot).add(displayLine);
              ctx.displayLines.push(displayLine);
            }
          }
        }

        ctx.bbox.setFromObject(ctx.modelRoot);
        const size = new THREE.Vector3();
        ctx.bbox.getSize(size);
        const maxDim = Math.max(size.x, size.y, size.z, 1);
        const gridScale =
          maxDim < 20 ? Math.max(maxDim / 40, 0.05) : Math.max(Math.ceil(maxDim / 80), 1);
        ctx.gridHelper.scale.setScalar(gridScale);
        ctx.gridHelper.position.set(
          0,
          0,
          ctx.bbox.isEmpty() ? 0 : ctx.bbox.min.z - Math.min(maxDim * 0.005, 0.05)
        );
        ctx.axesHelper.scale.setScalar(Math.max(maxDim * 0.018, 0.04));

        ctx.fitCamera("iso");

        if (gltf.animations && gltf.animations.length > 0) {
          ctx.mixer = new THREE.AnimationMixer(gltf.scene);
          ctx.clips = gltf.animations;
          useViewerStore
            .getState()
            .setAnimations(
              gltf.animations.map((c) => ({
                name: c.name || "animation",
                duration: c.duration,
              }))
            );
        } else {
          useViewerStore.getState().setAnimations([]);
        }
      },
      undefined,
      (err) => {
        if (!cancelled) {
          useViewerStore.setState({ error: `GLB 加载失败: ${String(err)}` });
        }
      }
    );

    return () => {
      cancelled = true;
    };
  }, [glbUrl]);

  // Bind active glTF animation clip & loop mode (preserving as-built static pose until played)
  useEffect(() => {
    const ctx = sceneRef.current;
    if (!ctx || !ctx.mixer || !activeAnimation) return;
    const clip = ctx.clips.find((c) => (c.name || "animation") === activeAnimation);
    if (!clip) return;

    const prevTime =
      ctx.activeAction && ctx.activeAction.getClip() === clip ? ctx.activeAction.time : 0;
    ctx.mixer.stopAllAction();
    const action = ctx.mixer.clipAction(clip);
    action.setLoop(animLoop ? THREE.LoopRepeat : THREE.LoopOnce, Infinity);
    action.clampWhenFinished = true;
    action.reset();
    action.time = Math.min(prevTime, clip.duration);
    ctx.activeAction = action;
    if (useViewerStore.getState().animActive) {
      action.play();
      ctx.mixer.update(0);
    }
  }, [animations, activeAnimation, animLoop]);

  // Handle explicit scrub / seek requests
  useEffect(() => {
    const ctx = sceneRef.current;
    if (!ctx || !ctx.mixer || !ctx.activeAction || !animSeekRequest) return;
    const dur = ctx.activeAction.getClip().duration;
    ctx.activeAction.enabled = true;
    ctx.activeAction.play();
    ctx.activeAction.paused = false;
    ctx.activeAction.time = THREE.MathUtils.clamp(animSeekRequest.time, 0, dur);
    ctx.mixer.update(0);
  }, [animSeekRequest]);

  // Restore exact as-built static rest pose when user resets animation
  useEffect(() => {
    if (animResetSeq === 0) return;
    const ctx = sceneRef.current;
    if (!ctx) return;
    if (ctx.mixer) {
      ctx.mixer.stopAllAction();
    }
    if (ctx.activeAction) {
      ctx.activeAction.reset();
      ctx.activeAction.stop();
    }
    for (const [obj, rest] of ctx.restTransforms.entries()) {
      obj.position.copy(rest.pos);
      obj.quaternion.copy(rest.quat);
      obj.scale.copy(rest.scale);
      obj.updateMatrix();
    }
    ctx.modelRoot.updateMatrixWorld(true);
  }, [animResetSeq]);

  // Update theme, grid, edges visibility
  useEffect(() => {
    const ctx = sceneRef.current;
    if (!ctx) return;
    ctx.scene.background = new THREE.Color(theme === "dark" ? "#09090b" : "#f4f5f7");
    ctx.gridHelper.visible = showGrid;
    for (const line of ctx.displayLines) {
      line.visible = showEdges;
    }
  }, [theme, showGrid, showEdges]);

  // Update section clipping plane
  useEffect(() => {
    const ctx = sceneRef.current;
    if (!ctx) return;

    const planes: THREE.Plane[] = [];
    if (sectionAxis && !ctx.bbox.isEmpty()) {
      const min = ctx.bbox.min;
      const max = ctx.bbox.max;
      if (sectionAxis === "x") {
        const x = min.x + (max.x - min.x) * sectionRatio;
        ctx.clipPlane.set(new THREE.Vector3(-1, 0, 0), x);
      } else if (sectionAxis === "y") {
        const y = min.y + (max.y - min.y) * sectionRatio;
        ctx.clipPlane.set(new THREE.Vector3(0, -1, 0), y);
      } else {
        const z = min.z + (max.z - min.z) * sectionRatio;
        ctx.clipPlane.set(new THREE.Vector3(0, 0, -1), z);
      }
      planes.push(ctx.clipPlane);
    }

    for (const mesh of ctx.faceMeshes) {
      const mat = mesh.material as THREE.MeshStandardMaterial;
      mat.clippingPlanes = planes;
      mat.needsUpdate = true;
    }
    for (const line of ctx.displayLines) {
      const mat = line.material;
      mat.clipping = planes.length > 0;
      mat.clippingPlanes = planes;
      mat.needsUpdate = true;
    }
  }, [sectionAxis, sectionRatio, glbUrl]);

  // Handle camera preset requests
  useEffect(() => {
    if (!cameraRequest || !sceneRef.current) return;
    sceneRef.current.fitCamera(cameraRequest.preset);
  }, [cameraRequest]);

  // Update hover / selection / timeline step overlays
  useEffect(() => {
    const ctx = sceneRef.current;
    if (!ctx) return;

    ctx.overlayRoot.visible = !animPlaying;

    while (ctx.overlayRoot.children.length > 0) {
      const ch = ctx.overlayRoot.children[0];
      ctx.overlayRoot.remove(ch);
      if (ch instanceof THREE.Mesh || ch instanceof THREE.LineSegments) {
        ch.geometry?.dispose();
        (ch.material as THREE.Material)?.dispose();
      }
    }

    if (animPlaying) return;

    const activePlanes = sectionAxis ? [ctx.clipPlane] : [];

    // 1. Timeline step highlight (amber)
    if (hoveredStep && topology) {
      const stepEntry = topology.steps.find((s) => s.name === hoveredStep);
      const stepSlices = (stepEntry?.created_face_ids || [])
        .map((fid) => ctx.faceMap.get(fid))
        .filter((x): x is FaceSlice => Boolean(x));
      const geo = buildFaceOverlayGeometry(stepSlices);
      if (geo) {
        const mat = new THREE.MeshBasicMaterial({
          color: 0xf59e0b,
          transparent: true,
          opacity: 0.42,
          side: THREE.DoubleSide,
          depthWrite: false,
          clippingPlanes: activePlanes,
        });
        const overlay = new THREE.Mesh(geo, mat);
        overlay.renderOrder = 20;
        ctx.overlayRoot.add(overlay);
      }
    }

    // 2. Hovered element (sky blue, unless already selected)
    if (
      hoveredElement &&
      (hoveredElement.kind !== selectedElement?.kind || hoveredElement.id !== selectedElement?.id)
    ) {
      if (hoveredElement.kind === "face") {
        const slice = ctx.faceMap.get(hoveredElement.id);
        const geo = slice ? buildFaceOverlayGeometry([slice]) : null;
        if (geo) {
          const mat = new THREE.MeshBasicMaterial({
            color: 0x38bdf8,
            transparent: true,
            opacity: 0.34,
            side: THREE.DoubleSide,
            depthWrite: false,
            clippingPlanes: activePlanes,
          });
          const m = new THREE.Mesh(geo, mat);
          m.renderOrder = 22;
          ctx.overlayRoot.add(m);
        }
      } else {
        const eslice = ctx.edgeMap.get(hoveredElement.id);
        const positions = eslice ? buildEdgeOverlayPositions([eslice]) : null;
        if (positions && positions.length >= 6) {
          const vpW = containerRef.current?.clientWidth || window.innerWidth;
          const vpH = Math.max(containerRef.current?.clientHeight || window.innerHeight, 1);
          const geo = new LineSegmentsGeometry();
          geo.setPositions(positions);
          const mat = new LineMaterial({
            color: 0x38bdf8,
            linewidth: 2.5,
            worldUnits: false,
            depthTest: false,
            resolution: new THREE.Vector2(vpW, vpH),
            clipping: activePlanes.length > 0,
            clippingPlanes: activePlanes,
          });
          const l = new LineSegments2(geo, mat);
          l.renderOrder = 30;
          ctx.overlayRoot.add(l);
        }
      }
    }

    // 3. Selected element (vivid electric blue)
    if (selectedElement) {
      if (selectedElement.kind === "face") {
        const slice = ctx.faceMap.get(selectedElement.id);
        const geo = slice ? buildFaceOverlayGeometry([slice]) : null;
        if (geo) {
          const mat = new THREE.MeshBasicMaterial({
            color: 0x3b82f6,
            transparent: true,
            opacity: 0.56,
            side: THREE.DoubleSide,
            depthWrite: false,
            clippingPlanes: activePlanes,
          });
          const m = new THREE.Mesh(geo, mat);
          m.renderOrder = 25;
          ctx.overlayRoot.add(m);
        }
      } else {
        const eslice = ctx.edgeMap.get(selectedElement.id);
        const positions = eslice ? buildEdgeOverlayPositions([eslice]) : null;
        if (positions && positions.length >= 6) {
          const vpW = containerRef.current?.clientWidth || window.innerWidth;
          const vpH = Math.max(containerRef.current?.clientHeight || window.innerHeight, 1);
          const geo = new LineSegmentsGeometry();
          geo.setPositions(positions);
          const mat = new LineMaterial({
            color: 0x60a5fa,
            linewidth: 2.8,
            worldUnits: false,
            depthTest: false,
            resolution: new THREE.Vector2(vpW, vpH),
            clipping: activePlanes.length > 0,
            clippingPlanes: activePlanes,
          });
          const l = new LineSegments2(geo, mat);
          l.renderOrder = 32;
          ctx.overlayRoot.add(l);
        }
      }
    }
  }, [hoveredElement, selectedElement, hoveredStep, topology, sectionAxis, sectionRatio, animPlaying, animPoseSeq]);

  return <div ref={containerRef} className="w-full h-full relative select-none" />;
}
