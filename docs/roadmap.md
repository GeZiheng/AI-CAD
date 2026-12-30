# AI CAD 生成工具初版（v1.0）开发计划与实施路线图

> **文档说明**：基于 [technical_survey.md](./technical_survey.md) 的调研结论及历史外部基线用例（已移出仓库归档至 `D:\Projects\cad_cases\`），本文档明确初版（v1.0）AI CAD 生成工具的技术栈选型、功能边界、系统架构、核心算法设计与分阶段开发排期。

初版产品定位：**面向中小复杂度、规则/参数化机械结构件（支架、法兰、壳体、连接件、治具及轴承等中小轻装配体）的 Antigravity MCP 工具包 + 渐进式 Skill + 自研极简本地 3D 交互预览页（通过 `open-viewer` 与 `viewer-server` 一体化安全拉起；`text-to-cad` 对比基线仍使用其自带 viewer）**（形态 A），直接复用宿主大模型作为推理与编程大脑，重点打通 Text-to-CAD、2D 草图转 3D、多轮修改与本地 3D 参数化微调闭环，导出工业级精确 B-Rep / STEP；暂不覆盖复杂自由曲面（高阶 NURBS 外观）、超大型装配体、完整 FEA 仿真及自研几何扩散模型。

---

## 一、技术栈与技术路线

### 1.1 核心技术路线
* **建模范式：Code-as-CAD + 宿主 Agent 几何/视觉双闭环**
  * 由宿主多模态大模型在渐进式 `SKILL.md` 规范引导下，按统一 **Code-as-Timeline** 契约编写高层 `build123d` Python 参数化脚本，调用本地 `ai-cad` MCP 工具经 **OpenCascade（OCCT）** 内核编译为精确 B-Rep 实体并导出工业标准 STEP 文件，避免直接生成裸 OCCT/pythonOCC 代码或三角网格。
* **产品形态：Project-Local MCP Server + Skill + 按需极简本地 3D 预览页（无独立聊天壳）**
  * **大脑零冗余**：直接依托 Antigravity 宿主大模型与多模态上下文，不在后端重复维护 `LLMRouter`、API Key 或独立对话界面；
  * **工具确定性**：本地 `ai-cad` Stdio MCP Server 负责 AST 安全审计、隔离子进程编译执行、0-Token 参数重算、STEP 拓扑清洗导出、多视角快照/剖切/HLR 投影与 DFM 体检；
  * **自研极简本地 3D 预览页（已落地并与 `open-viewer` 整合）**：通过 `viewer-server`（本地 HTTP/SSE）+ `frontend/` 承载 `ai-cad` 专属的 0-Token `PARAMS` 滑块调参、时间线步进、版本切换、实时剖切与 B-Rep 点选 `made_by` 溯源回传，并由 `open-viewer`（`viewer_launcher.py`）负责端口探活、SSE 热切换与 Windows Job Object 安全开浏览器，不依赖外部 `cad viewer`，也不重复建设重型文件库或聊天壳。

### 1.2 开发语言与具体技术选型

| 层级 | 开发语言 | 核心框架 / 组件 | 选型理由与职责 |
| :--- | :--- | :--- | :--- |
| **MCP 工具协议与 CLI 层** | **Python 3.12**（`uv` 管理） | 标准库 JSON-RPC 2.0 Stdio + `Pydantic v2` + `pydantic-settings` | 零额外网络端口暴露，直接对接 Antigravity / Coding Agent；CLI 兼顾离线脚本执行与检查 |
| **几何内核与建模脚本层** | **Python**（底层 C++ OCCT） | `build123d`（基于 `OCP`）+ 自研 `cad_helpers` | `build123d` 上下文作用域清晰、贴合特征建模心智；`cad_helpers` 封装安全圆角、标准孔系与语义选面 |
| **安全执行沙箱** | **Python** + OS 隔离 | `AST` 静态审计 + 独立 Worker 子进程池（剥离环境变量） | 阻断恶意系统调用与脆弱下标，物理隔离 OCCT C++ Segfault，施加超时与内存限制 |
| **2D 草图解析层（M3）** | **Python** | `OpenCV` / `Pillow` + `ezdxf` + `svgpathtools` | 光栅草图去噪与透视矫正；DXF/SVG 无损图元解析与闭合轮廓提取、轻量 Auto-Constrain |
| **离线渲染与工程投影（M2/M3）** | **Python / OCCT** | **OCCT 原生离屏 OpenGL（`V3d` / `OpenGl_GraphicDriver` / `Graphic3d_ClipPlane`）+ OCCT 原生 `HLRBRep` + `Pillow`** | 零 VTK 依赖、原生支持 Windows 离屏渲染，产出带轮廓边与橙色封口剖切的着色多视角拼图及含虚线隐藏线的 2D HLR 工程线框图，供宿主大模型直接在对话中视觉验收 |
| **极简本地 3D 预览端（M3 已落地）** | **TypeScript** + 轻服务 | `React 19` + `Vite` + `Three.js` + `Zustand` + `Tailwind`（本地 HTTP/SSE 服务 + `open-viewer` 统一拉起） | 仅承载保拓扑 GLB 预览、0-Token `PARAMS` 滑块、时间线/版本切换、实时剖切与 `made_by` 点选回传 |
| **持久化与版本库** | — | `SQLite`（SQLAlchemy 2.0）+ 本地产物目录 | 零运维持久化 `session_id` / `version_id` 谱系、`.py` / `.step` / `.glb` / `.stl` 与 `inspect.json` |

---

## 二、支持的功能（输入指令与输出结果）

### 2.1 允许用户输入的指令与交互形态

1. **Text-to-CAD（对话自然语言建模）**
   * 直接在 Antigravity 对话中用中英文描述零件基准坐标系、尺寸参数、特征顺序、孔系定位、倒角/圆角与目标加工工艺（`无指定 / CNC 铣削 / FDM 3D 打印 / 钣金`）。
   * 缺少关键尺寸（如壁厚）或存在尺寸冲突时，宿主模型先向用户确认或明确输出 `Assumptions` 清单后再调用 `build_cad_model`。

2. **多轮对话增量修改（Conversational Editing）**
   * 用户在对话中下达局部修改指令（如“把底板长度改为 100mm，保持立板总高与电机孔位置不变”）；纯数值参数修改时，宿主直接调用 **`recalculate_params`**（0 Token 改参，无需重写代码）；结构修改时按 `session_id` + `parent_version_id` 迭代构建并留存完整版本树。

3. **2D 草图转 CAD（Sketch-to-CAD，M3）**
   * **路径 A：单视图光栅草图（手绘拍照 / 截图 PNG・JPG・PDF）**：经预处理与 Sketch IR 提取 + 轻量 Auto-Constrain 规整后，由用户确认缺失厚度/模糊尺寸再建模，并通过 **OCCT HLR 投影图**比对验收。
   * **路径 B：精确矢量文件（DXF / SVG）**：通过 MCP 工具自动提取闭合轮廓并赋予 `Profile_A` / `Profile_B` 编号与坐标摘要，宿主模型据此编排拉伸/切除/旋转特征。

4. **自研极简 3D 预览页交互（M3 已落地，由 `open-viewer` 自动拉起）**
   * **0-Token 滑块调参 & 时间线步进**：在本地浏览器预览页拖动 `PARAMS` 滑块或点击 `Code-as-Timeline` 步骤条秒级重算 3D 模型。
   * **B-Rep 拾取与 `made_by` 源码溯源（M3）**：点选 3D 面/边直接反查绑定 `PARAMS` 原地改参，或一键复制/回传包含 `made_by` 上下文、几何事实与宿主面内环聚合信息的精准局部编辑请求给宿主模型。

### 2.2 系统输出结果体系

每次建模或修改完成后，输出四类标准化结果：
1. **可制造工业文件**：
   * 工业标准 **STEP（`.step`，AP214 / AP242）**：强制毫米（`mm`）单位，经 `ShapeUpgrade_UnifySameDomain` 合并共面/共线拓扑与 `BRepCheck_Analyzer` 校验，可直接导入 CATIA / SolidWorks / Fusion / NX；
   * 轻量网格文件：**`.glb`**（3D 预览）与 **`.stl`**（3D 打印切片）。
2. **参数化源码与版本树元数据**：
   * 符合 `Code-as-Timeline` 规范的可复用 **`build123d` Python 源码（`script.py`）**；
   * **`PARAMS` 参数表 JSON**、**特征时间线步骤表**与 SQLite 版本谱系（后续 M3 增补 `topology_map.json`）。
3. **几何体检与工程校验视图**：
   * **定量几何报告（`inspect.json`）**：B-Rep 合法性、水密性、Solid 数量、精确包围盒（X×Y×Z）、体积、表面积、圆柱孔系清单（孔径、轴线与中心坐标）及主平面清单；
   * **多视角快照 / HLR 工程线框图（M2/M3）**与 **基础 DFM 体检报告（M2）**；
   * **Assumptions 清单**：显式记录补全的默认尺寸与工程假设。

---

## 三、项目架构及核心算法设计思路

### 3.1 总体分层架构

```text
┌─────────────────────────────────────────────────────────────────────────┐
│             Host AI Agent (Antigravity / Codex / Claude Code)           │
│   [规划与 Assumptions 澄清] [编写/Diff Code-as-Timeline] [多视角视觉审查] │
│                    ▲                                   │                │
│      渐进式 Skill (.agents/skills/ai-cad/)              │ MCP (Stdio)    │
├────────────────────┴───────────────────────────────────▼────────────────┤
│                 ai-cad MCP Server (backend/app/mcp_server.py)           │
│  [build_cad_model] [recalculate_params] [inspect_step_file]             │
│  [audit_cad_script] [list_models] [get_model]                           │
│  [render_views] [check_dfm] [query_topology] [parse_2d_sketch]          │
├─────────────────────────────────────────────────────────────────────────┤
│          Sandbox & Persistence Layer (backend/app/sandbox & storage)    │
│  [AST 安全审计(禁os/禁faces()[i])] [隔离子进程池(超时/防Segfault)]       │
│  [SQLite 版本树 + 产物目录(STEP/GLB/STL/script.py/inspect.json)]         │
├─────────────────────────────────────────────────────────────────────────┤
│              Pure CAD Runtime (backend/cad_runtime/，零上层依赖)          │
│  [helpers.py: safe_fillet/chamfer, 过切孔, 语义选面]                     │
│  [runner.py: PARAMS 注入, 时间线抽取, verify() 断言, STEP/DFM/渲染调度]  │
│  [inspect_dfm.py: BRepCheck/水密性/孔系 + 多工艺壁厚/悬垂/CNC/钣金 DFM]   │
│  [tessellate.py: UnifySameDomain + AP242 STEP + 保拓扑 GLB]             │
│  [render_hlr.py: OCCT离屏+HLR] [provenance.py: made_by 溯源+内环聚合]   │
├─────────────────────────────────────────────────────────────────────────┤
│  Local 3D Viewer (viewer_server + frontend + app.cli open-viewer)       │
│  [Three.js GLB/B-Rep 拾取] [PARAMS 0-Token 滑块] [Code-as-Timeline]     │
└─────────────────────────────────────────────────────────────────────────┘
```

#### 仓库目录结构（M1～M2 后端 + M3～M4 规划）
```text
D:\Projects\AI_CAD\
├── .agents/
│   ├── mcp_config.json               # 项目级 MCP 注册（ai-cad + 只读 text-to-cad-ref）
│   ├── mcp/text-to-cad-ref/          # 只读查阅 D:\Projects\text-to-cad 的 Stdio MCP
│   └── skills/ai-cad/                # 渐进式 Skill（SKILL.md + references/，含 assemblies.md）
├── backend/
│   ├── app/
│   │   ├── mcp_server.py             # M1/M2/M3: 9 个确定性 CAD MCP 工具（Stdio JSON-RPC 2.0，含 query_topology）
│   │   ├── cli.py                    # M1/M2/M3: run-script / inspect-step / render-views / check-dfm / query-topology / viewer-server / open-viewer / mcp
│   │   ├── viewer_launcher.py        # M2/M3: Windows Job Object 安全的本地 ai-cad 3D 预览页探活、SSE 通知与浏览器拉起封装
│   │   ├── config.py                 # M1: AI_CAD_* 环境配置
│   │   ├── sandbox/                  # M1: AST 静态审计 + 隔离子进程执行器
│   │   ├── storage/                  # M1: SQLite 版本树 + ArtifactStore 产物仓储
│   │   ├── sketch2d/                 # M3: OpenCV 预处理、DXF/SVG 闭合轮廓、Auto-Constrain Lite
│   │   └── viewer_server/            # M3 (按需): 极简本地 3D 预览后端
│   ├── cad_helpers.py                # M1: 顶层别名（import cad_helpers as ch）
│   ├── cad_runtime/                  # M1/M2: 纯几何运行时（与上层服务完全解耦）
│   │   ├── helpers.py                # M1/M3: 语义选面/选边、+0.2mm 过切孔、safe_fillet/chamfer、轻装配体标注与组装原语
│   │   ├── runner.py                 # M1/M2: Code-as-Timeline 执行、PARAMS、verify、STEP/DFM/渲染调度
│   │   ├── inspect_dfm.py            # M1/M2/M3: BRepCheck/水密性/孔系 + 多工艺 DFM + 引擎级 OBB+OCCT 多 Solid 两两干涉检查
│   │   ├── tessellate.py             # M1/M3: 逐叶 UnifySameDomain + STEPCAFControl_Writer AP242（装配树/标签/颜色/材料）+ GLB/STL；M3 待扩展保拓扑映射
│   │   ├── render_hlr.py             # M2: OCCT 原生离屏着色/剖切渲染 + HLR 2D 工程线框投影
│   │   └── provenance.py             # M3: OCCT 历史跟踪 -> made_by 源码溯源
│   └── tests/                        # M1+: 确定性自动化测试与基线校验
├── frontend/                         # M3 (按需): 极简本地 3D 视口（GLB + PARAMS 滑块 + 时间线）
├── docs/                             # technical_survey.md & roadmap.md
└── benchmarks/                       # M4: 分级评测集（L1/L2/L3）与横向对标脚本
```

### 3.2 核心算法与工程机制设计思路

1. **宿主主导的几何/视觉双闭环与防退化规范**
   * **内闭环（≤ 3 轮）**：宿主编写 `Code-as-Timeline` 脚本 → 调用 `build_cad_model`（AST 审计 + 隔离子进程执行 + `verify()` + `BRepCheck`）→ 根据返回的 `failing_step`、`failing_line`、`feature_error` 与 `spec_alignment` 精准修复；
   * **外闭环（M2，≤ 2 轮）**：调用 `render_views` 与 `check_dfm` → 宿主直接“看图查布局 + 查数值报告”，排查特征悬空、方向反向或壁厚/刀具半径违例；
   * **防退化回退**：每次构建留存独立 `version_id` 快照，新修改若导致 B-Rep 退化，可随时切回最优有效版本；Skill 硬性禁止静默删圆角或缩小特征骗过编译。

2. **`Code-as-Timeline` 四段式脚本契约**
   * ① 顶部 `PARAMS` 字典集中声明所有尺寸默认值、上下限与 `mm` 单位；
   * ② 纯函数 `step_01_*` 按“基体 → 凸台/筋 → 孔/槽 → 阵列 → 倒角/圆角置后”顺序构建，禁止 `.faces()[i]` / `.edges()[j]`；
   * ③ `build_part(params)` 调度并支持按步开关；
   * ④ `verify(body, params)` 对固体数量、合法性、包围盒与孔径/位置做确定性 `assert`（校验预期实体数——单件为 1，轻装配体为预期 Solid 数与零干涉——及 B-Rep 合法性、包围盒尺寸与孔系直径/位置/闭合圆口）。

3. **三层沙箱安全与 OCCT 容错/STEP 清洗管线**
   * **三层隔离**：AST 导入/调用/dunder/拓扑下标白名单 → 剥离密钥的独立子进程执行（防 OCCT C++ Segfault 击穿宿主或 MCP Server）→ 超时（15s）强杀进程树。
   * **几何容错与 STEP 清洗**：`cad_helpers` 布尔切除默认在非关键面过切 `+0.2mm` 防共面退化；`safe_fillet` / `safe_chamfer` 绝不静默吞错；导出 STEP 前强制串联 `ShapeUpgrade_UnifySameDomain` → `BRepCheck_Analyzer` → 强制 `MM` 单位输出 AP214/AP242。

4. **B-Rep 拓扑拾取与 `made_by` 源码溯源（M3）**
   * 利用 `Code-as-Timeline` 分步边界与 OCCT 历史跟踪，将每张 `TopoDS_Face` / `TopoDS_Edge` 映射到 `step_xx_*`、行号及 `PARAMS` 键；配合保拓扑 GLB 网格导出，实现轻视口点选 0-Token 改参、宿主面内环批量删孔及带上下文回传。

5. **2D 草图双路径解析、轻量 Auto-Constrain 与 HLR 投影校验（M3）**
   * 光栅图走 OpenCV 矫正 → 宿主视觉解析 Sketch IR → 纯几何正交/闭合/同心/对称规整 → 用户确认缺失厚度 → OCCT HLR 正交投影核对；矢量 DXF/SVG 走 `ezdxf`/`svgpathtools` 精准提取嵌套闭合轮廓供 3D 特征编排。

6. **轻量 DFM 可制造性检查（M2）**
   * 表面采样射线求最小壁厚、按 `+Z` 检查 FDM 悬垂角度、遍历凹内边检查 CNC 最小内角圆角可达性。

---

## 四、初版分阶段开发排期与验收基线

| 阶段 | 状态 / 周期 | 核心交付物 | 验收里程碑 |
| :--- | :--- | :--- | :--- |
| **M1：核心几何引擎与 `ai-cad` MCP 闭环** | **已完成**（第 1～2 周） | `cad_runtime`（`helpers` / `runner` / `inspect_dfm` / `tessellate`）、AST+子进程沙箱、SQLite 版本仓储、`ai-cad` 6 工具 Stdio MCP Server、`.agents/skills/ai-cad/`、CLI 工具 | 宿主大模型通过 MCP 即可端到端生成 NEMA 17 等工业零件并导出清洗后的 AP214/AP242 STEP、GLB、STL，支持 0-Token `recalculate_params` 与 STEP 隔离体检 |
| **M2：多视角/HLR 快照与多工艺 DFM 外闭环** | **已完成**（第 3～4 周） | `render_views`（OCCT 原生离屏着色/橙色封口剖切 + `HLRBRep` 虚线隐藏线 2D 工程投影拼图）、`check_dfm`（基于精确 B-Rep 射线与边二面角的通用壁厚、CNC 尖内角/圆角半径/深窄槽与深小孔、FDM 悬垂/底面豁免、钣金等壁厚/折弯半径/孔边距体检）、2 个新 MCP 工具 + `open-viewer` / `viewer_launcher.py`（Windows Job Object 安全的 3D 浏览器预览启动封装，当前静态看图安全复用外部 `cad viewer`） | 宿主大模型在对话中可调用 `render_views` 看图自检并修复悬空/反向/未贯通，按指定工艺运行 `check_dfm` 定位并消除真实可制造性违例，并在导出后稳定自动弹出 3D 预览 |
| **M3：2D 草图转 CAD、`made_by` 溯源、轻装配体强化与按需极简 3D 预览页** | **核心已完成**（第 5～8 周；精确矢量 DXF/SVG 已闭环，光栅手绘草图按需延后） | **已完成**：轻装配体强化（`STEPCAFControl_Writer` AP242 保留装配树/零件名/颜色/材料元数据、`inspect_dfm.py` 引擎级 OBB+邻近剪枝+OCCT 多 Solid 两两干涉检查与 `check_dfm(process="assembly")`、`helpers.py` 装配体原语、`references/assemblies.md`）；`made_by` 源码溯源与保拓扑 GLB（`provenance.py` 分步追踪 + 面/边解析几何与宿主面内环聚合 + `topology_map.json`、`tessellate.py` 保拓扑 glTF 2.0 与机构动画通道导出、`ch.attach_animation` 沙箱接口、`query_topology` MCP 工具与 CLI）；极简本地 3D 预览页（`backend/app/viewer_server/` HTTP/SSE 服务 + `frontend/` React 19/Three.js 视口，已与 `open-viewer` 收口整合，支持端口探活、SSE 实时切换、Windows 防误杀打开、B-Rep 面/边点选高亮、`made_by` 溯源与 Quick Edit 上下文复制、0-Token `PARAMS` 滑块重算、时间线步进、X/Y/Z 实时剖切与 glTF 2.0 `AnimationMixer` 60fps 机构动画播放条）；精确 2D 矢量草图转 CAD（`backend/app/sketch2d/` DXF/SVG 无损解析、单位换算、块展平、容差缝合、外轮廓/内孔/岛屿嵌套拓扑、`Profile_A`/`Hole_A1` 编号、规则特征识别、编号 2D 预览 PNG、`SketchStore` 持久化、`sketch_id` 沙箱只读注入与 `ch.sketch_face`/`ch.sketch_wire` 精确 OCCT 曲线构造原语、`parse_2d_sketch` MCP 工具与 `parse-sketch` CLI、`references/sketch-to-cad.md`）。**按需延后**：光栅手绘拍照预处理 + Auto-Constrain Lite（当前宿主多模态可直接看图 + `render_views(mode="hlr")` 闭环核验） | 跑通 DXF/SVG 精确矢量轮廓无损转 3D 并保留 0-Token 调参闭环（已达成）；中小多实体装配体零干涉自检且带元数据导出 STEP（已达成）；`made_by` 溯源与保拓扑 GLB 1:1 映射（已达成）；极简本地 3D 预览页实时拖滑块重算、切换时间线、点选溯源与 60fps 机构动画播放（已达成） |
| **M4：分级评测基准与打磨发布** | 第 9～10 周 | 构建 20～30 个分级评测集（L1 基础件 / L2 工业结构件 / L3 2D 草图与多轮编辑），与 `earthtojake/text-to-cad` 横向对标调优、插件打包与使用文档 | L1/L2 经自修复后编译与 B-Rep 合法率 `≥ 90%`，关键尺寸误差 `< 0.1mm` |

---

## 五、后续演进规划：独立 CAE 几何前处理工具（Post-v1.0）

为保持职责边界清晰、避免仿真简化与拓扑切分反向污染设计主模型，**CAD 建模**与 **CAE 几何前处理**按工业标准工作流拆分为两个独立工具，以标准 **STEP（AP214 / AP242）** 作为解耦接口：

- **CAD 建模工具（当前 v1.0 主线）**：面向设计与制造意图，装配体严格保持**非共形（Non-conformal）独立实体**、真实装配间隙、零干涉与完整工程细节（倒角/圆角/槽口/标准件），确保 2D 工程图、CAM 刀路与 BOM/PDM 零件独立性不受破坏。
- **CAE 几何前处理工具（后续独立规划，v2.0+）**：接收本工具导出或任意第三方导入的 STEP 模型，面向有限元（FEA）/ 流体（CFD）/ 热传导网格划分，聚焦三类确定性几何算子：
  1. **拓扑修复（Topological Healing）**：自动检测并修复 CAD 模型中的碎面（sliver faces）、短边（tiny edges）、未缝合微缝隙与局部自相交（OCCT `ShapeFix_*` / `ShapeUpgrade_*`）。
  2. **冗余特征清理（Defeaturing）**：按尺寸或几何规则批量抑制/移除对物理场求解影响微弱、但显著恶化网格质量的细节特征（微小倒角/圆角、装饰性螺纹/防滑槽、刻字与非关键小孔，OCCT `BRepAlgoAPI_Defeaturing`）。
  3. **装配体共形化（Conformalization / 非正则布尔并）**：对需要跨界面共享网格节点的绑定/传热接触域，执行 OCCT 非正则布尔并（`BRepAlgoAPI_BuilderAlgo` / `GeneralFuse` 生成 `CompSolid` 印刻拓扑），在保持各实体/材料域独立的前提下实现接触面共享与边界对齐（同时保留对非线性摩擦/分离接触面维持非共形的策略），直接衔接 Gmsh 等网格器生成高质量共形网格。
