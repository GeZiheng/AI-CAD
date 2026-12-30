# AGENTS.md

本项目是一款面向机械结构件的 **Antigravity MCP + 渐进式 Skill 参数化 AI CAD 工具**（复用宿主大模型 + `build123d` / OpenCascade B-Rep 内核，内置极简本地 3D 交互预览页；参考基线 `text-to-cad` 仍各自使用其自带 viewer）。本文件是开发时的总索引与全局铁律；技术方案与演进细节以 `docs/` 中文档为准，勿在此重复长篇设计论述。

## 1. 项目定位与文档索引

- **核心定位**：聚焦中小复杂度、规则/参数化机械结构件（支架、法兰、壳体、连接件、治具等），以**项目级只读/确定性 MCP 工具服务 + 渐进式 Skill**直接赋能宿主大模型完成 Text-to-CAD、2D 草图转 3D、多轮修改与工业级 B-Rep / STEP 导出；**不内置独立聊天壳或重复的后端自调 LLM 路由**。
- **当前明确不覆盖**：复杂自由曲面（高阶 NURBS 外观）、超大型装配体、完整 FEA 仿真、自研 3D 几何扩散模型。

| 文档 / 目录 | 用途与内容 |
| :--- | :--- |
| [docs/roadmap.md](docs/roadmap.md) | **开发主基线**：形态 A（MCP + Skill + 按需轻量 3D 预览）技术栈、功能边界、架构、核心算法与 M1～M4 排期 |
| [docs/technical_survey.md](docs/technical_survey.md) | **调研与规范依据**：行业标杆对比（CATIA / Fusion）、路线取舍原因、提示词工程规范与工程避坑指南 |
| [.agents/skills/ai-cad/SKILL.md](.agents/skills/ai-cad/SKILL.md) | **CAD 建模 Skill**：向宿主大模型注入 `Code-as-Timeline` 契约、反幻觉约束与工艺渐进式参考 |
| `D:\Projects\cad_cases\` | **外部 CAD 案例输出目录**（按 `ai_cad/`、`text_to_cad/` 分工具存放生成产物；盲测隔离，默认仅写入不参考） |

## 2. 仓库结构（M1/M2 已落地现状）

- `.agents/`：项目级 MCP 注册（[mcp_config.json](.agents/mcp_config.json)）、[ai-cad Skill](.agents/skills/ai-cad/SKILL.md) 与只读参考仓服务 [text-to-cad-ref/](.agents/mcp/text-to-cad-ref/README.md)。
- `docs/`：架构与调研基线文档（[roadmap.md](docs/roadmap.md)、[technical_survey.md](docs/technical_survey.md)）。
- `backend/`（M1～M3 已落地的确定性 CAD MCP 服务与安全几何引擎）：
  - `app/`：`mcp_server.py`（10 工具 Stdio MCP Server，含 `query_topology`、`parse_2d_sketch`）、`cli.py`（离线执行 / STEP 检查 / 渲染 / DFM / `query-topology` / `parse-sketch` / `viewer-server` / `open-viewer` / MCP 入口）、`sketch2d/`（精确 DXF/SVG 矢量解析、容差缝合、嵌套轮廓拓扑树、规则特征识别、编号 2D 预览图与 `SketchStore`）、`viewer_server/`（极简本地 3D 预览 HTTP/SSE 服务）、`viewer_launcher.py`（Windows Job Object 安全的 3D 浏览器预览启动封装）、`config.py`、`sandbox/`（AST 白名单审计 + 隔离子进程池）、`storage/`（SQLite 版本树含 `sketch_id` + 本地产物仓储，含 `topology_map.json`）；
  - `cad_helpers.py`（顶层导入别名 `import cad_helpers as ch`，含 `sketch_face` / `sketch_wire` / `sketch_profile_info` 只读轮廓原语）与 `cad_runtime/`（沙箱内纯几何运行时，严禁反向依赖上层服务：`helpers.py`、`runner.py`、`inspect_dfm.py`、`tessellate.py`、`render_hlr.py`、`provenance.py`）；
  - `tests/`：自动化回归测试集。
- `frontend/`（M3 已落地的极简本地 3D 预览页：`React 19` + `Vite` + `Three.js` + `Zustand` + `Tailwind`，支持 B-Rep 面/边拾取、`made_by` 溯源、宿主面内环、0-Token `PARAMS` 滑块重算、时间线高亮、实时剖切与 glTF 2.0 `AnimationMixer` 60fps 机构动画播放）。
- 外部输出目录 `D:\Projects\cad_cases\`（仓库外）：按 `ai_cad/`、`text_to_cad/` 归档生成产物，严禁在盲测时读取参考。
- 完整仓库目录树及 M3～M4 规划模块（`sketch2d/`、`viewer_server/`、`provenance.py`、`frontend/`、`benchmarks/`）以 [docs/roadmap.md](docs/roadmap.md) 为唯一权威基线。

## 3. 本地参考仓库：`D:\Projects\text-to-cad`（只读）

- **只读铁律**：**严禁修改 `D:\Projects\text-to-cad` 内的任何文件**。该仓库仅作为工程实现参考，不得盲目复制代码或引入其与本项目冲突的多余包名，须保持本项目代码整洁与边界清晰。
- **只读 MCP 查阅铁律（强制）**：项目工作区内置只读 MCP 配置 [.agents/mcp_config.json](.agents/mcp_config.json) 与服务说明 [text-to-cad-ref/](.agents/mcp/text-to-cad-ref/README.md)（提供 `list_files` / `read_file` / `search_code`）；查阅 `D:\Projects\text-to-cad` 时**必须**通过 `text-to-cad-ref` MCP 工具（在 Lazy MCP 模式下通过 `call_mcp_tool` 指定 `ServerName="text-to-cad-ref"` 调用），**严禁**直接使用内置 `read_file` 或终端命令访问该外部目录。

| 关注领域 | `D:\Projects\text-to-cad` 参考路径 |
| :--- | :--- |
| 总体规范与设计法则 | `AGENTS.md`、`packages/cad/README.md` |
| `made_by` 溯源与 OCCT 几何分析 | `packages/cad/src/cad/build123d/_producers.py`、`_geometry.py`、`_leaves.py`、`_interference.py` |
| 多工艺 DFM 检查实现 | `packages/cad/src/cad/build123d/_dfm_check.py`、`_dfm_brep.py`、`_dfm_cnc.py`、`_dfm_printing.py`、`_dfm_sheet.py` |
| STEP / GLB 导出与参数机制 | `packages/cad/src/cad/step/__init__.py`、`packages/cad/src/cad/glb/__init__.py`、`packages/cad/src/cad/model/__init__.py` |
| 引擎进程隔离、重算、缓存与渲染 | `packages/cad/src/cad_server/engine/`（`README.md`、`daemon.py`、`supervisor.py`、`parameters.py`、`renders.py`、`checks.py`、`cache.py`） |
| MCP 工具协议封装 | `packages/cad/src/cad_mcp/` |
| Three.js 视口、B-Rep 拾取与 UI | `packages/core/src/lib/viewer/`、`packages/core/src/lib/cadRefs.js`、`packages/ui/src/`、`apps/web/src/` |
| `build123d` Prompt 与渐进式参考库 | `skills/cad/SKILL.md`、`skills/cad/references/` |

## 4. 全局工程与架构铁律（Rules That Hold Everywhere）

### CAD 建模与几何内核
- **高层脚本封装**：统一采用 `build123d` + 自研 `cad_helpers`，**禁止**让 LLM 直接编写裸 C++ OCCT 或裸 `pythonOCC` 代码。
- **硬性单位**：全系统唯一长度单位为毫米（`mm`），严禁 `m` / `mm` 混用。
- **Code-as-Timeline 四段式契约**：脚本必须遵循「顶部集中 `PARAMS` 字典 → `step_xx_*` 分步纯函数 → `build_part(params)` 调度 → `verify(body, params)` 几何断言」；特征构建顺序严格为：**主基体 → 凸台/筋 → 孔/槽 → 阵列 → 倒角/圆角置后**。
- **禁止脆弱下标与硬编码 ID**：严禁使用 `.faces()[i]` / `.edges()[j]` 等索引选面选边；修改已有特征依赖 `made_by` 源码溯源定位参数或步骤，**绝不**将 `face_id` 写入脚本；新增特征必须基于法向/坐标/半径等几何语义过滤器。
- **容错与 STEP 清洗**：布尔切除在非关键面方向默认微元过切（如 `+0.2mm`）防共面退化；导出 STEP（AP214 / AP242）前强制串联 `ShapeUpgrade_UnifySameDomain` + `BRepCheck_Analyzer`，校验 Solid 合法性、水密性与预期实体数（默认单 Solid，多实体轻装配体以 `Compound` 组织并核对预期 Solid 数与零干涉）。

### 沙箱安全
- **严禁在 MCP 主进程 `exec()`**：所有 LLM 生成的脚本必须先通过 `AST` 模块与语法白名单静态审计，再投递至独立 Worker 子进程执行（剥离环境敏感变量，并施加默认 15s 超时与内存配额），物理隔离恶意调用与 OCCT C++ Segfault。

### Skill 引导、反幻觉与闭环纪律
- **CAD 工具选择强制追问铁律**：当用户在本工作区仅提出 CAD 建模、修改或导出需求而**未明确指定工具**时，**必须先追问用户确认选用哪种方案**再开始建模（仅当用户已明确指定工具时可直接执行）：
  1. **自研 `ai-cad`**（[.agents/skills/ai-cad/SKILL.md](.agents/skills/ai-cad/SKILL.md) + `ai-cad` MCP Server）；
  2. **参考基线 `text-to-cad`**（`.agents/plugins/text-to-cad/skills/cad/SKILL.md` + `cad` CLI）；
  3. **两者都做并横向对比**：**必须并行启动两个完全隔离的独立子 Agent** 各自从零独立建模与自修复，完成后再由主 Agent 定量对比 B-Rep 合法性、结构方案、包围盒、孔系、体积、干涉、耗时与导出产物差异。
- **盲测隔离与统一输出目录铁律**：
  - **统一输出目录**：无论使用 `ai-cad` 还是 `text-to-cad`，除非用户另行指定输出路径，生成的建模脚本、STEP/GLB/STL 与预览图统一输出至外部目录 `D:\Projects\cad_cases\`（按工具归档为 `D:\Projects\cad_cases\ai_cad\<case_name>\` 与 `D:\Projects\cad_cases\text_to_cad\<case_name>\`），不在本项目仓库内堆积案例产物。
  - **严格盲测禁止参考（默认仅对新建模型生效，用户可显式放行）**：在**新建独立模型**时，**未经用户明确要求，严禁读取、列出、搜索或参考 `D:\Projects\cad_cases\` 内的任何已有案例、`backend/tests/` 中的基线脚本，以及 `backend/data/sessions/` / `backend/data/ai_cad.db` 中的过往会话，亦不得调用 `list_models` / `get_model` 查阅历史模型**；`D:\Projects\cad_cases\` 仅作为**输出结果目录**。仅当任务属于**修改/续接/回溯已有模型**，或**用户明确要求参考、检查、复用或横向对比某个历史模型/已有案例**时，方可按需调用 `list_models` / `get_model` 或读取用户指定的历史产物。
  - **子 Agent 上下文隔离与同模型续接铁律（方案 A）**：
    - **单工具新建与同模型续接**：新建独立 CAD 模型时（无论是单跑 `ai-cad` 还是单跑 `text-to-cad`），主 Agent 须运行时自主委派 1 个该模型专属的独立子 Agent，仅透传本次模型已确认的需求、对应 Skill 路径与专属输出目录（隔离主会话中其他模型或无关开发的上下文污染）。完成后保持该子 Agent 空闲待命（勿主动 `kill`），同一主会话内对该模型的后续多轮修改直接通过 `send_message` 续接复用其 `conversationId`；仅在新建另一模型或用户明确要求从零重做时另起新子 Agent。
    - **双方案对比并行盲测隔离**：选择「两者都做并横向对比」时，**严禁主 Agent 在同一上下文中串行建模或向两个方案共享几何设计/坐标/尺寸假设**。主 Agent 须并行委派两个彼此隔离的独立子 Agent（分别对应 `ai-cad` 与 `text-to-cad`）：仅原样透传用户原始需求、各自 Skill 路径与专属输出目录，严禁主 Agent 提前拆解结构或补全未指定尺寸；两个子 Agent 各自独立完成规划、建模、自修复、验证与导出，严禁读取对方产物；待两者全部完成后，再由主 Agent 统一对两套独立产出做定量横向对比与视觉评审。对比结束后若用户决定继续修改其中某一方案，可直接 `send_message` 续接对应的子 Agent。
- **生成后自动打开自研 3D 预览铁律**：每次通过自研 `ai-cad`（或双方案对比中的 `ai-cad` 部分）完成建模/修改并成功落库后，除非用户明确说明不需要预览，**必须自动执行 `uv run python -m app.cli open-viewer --session "<session_id>" --version "<version_id>" --agent-mode`**（在 `D:\Projects\AI_CAD\backend` 下通过 `run_command(..., IsDaemon=true, WaitMsBeforeAsync=8000)` 运行），打开自研本地 3D 预览页（支持 0-Token `PARAMS` 滑块重算、时间线高亮与 `made_by` 溯源），并防止 Windows Job Object 的 `KILL_ON_JOB_CLOSE` 在浏览器完成 IPC 接力前或冷启动时误杀浏览器进程。若命令返回退出码 `2`（`status == "server_not_running"`），先在 `D:\Projects\AI_CAD\backend` 通过 `run_command(..., CommandLine="uv run python -m app.cli viewer-server --host 127.0.0.1 --port 8765", IsDaemon=true, WaitMsBeforeAsync=500)` 在后台驻留启动本地预览服务，再重新执行 `uv run python -m app.cli open-viewer --session "<session_id>" --version "<version_id>" --agent-mode --wait-server 10`（`IsDaemon=true, WaitMsBeforeAsync=10000`）；若启动失败，则如实提示并保留产物与离线渲染图。无论是否自动弹出窗口，最终回复中都必须提供可点击的 Markdown 链接 `[打开 3D 预览](<url>)`（勿只输出裸 URL）。该步骤仅由 Agent 在建模交付环节执行，不耦合进无状态 MCP 工具内部以免影响自动化测试；若使用 `text-to-cad` 建模，则继续使用 `text-to-cad` 自带的 viewer。
- **宿主智能 + 渐进式 Skill**：由宿主大模型直接规划、编写并修改建模代码；Core Skill（[SKILL.md](.agents/skills/ai-cad/SKILL.md)）保持精简，工艺红线与 API 范式按需读取 `references/`。
- **四条反幻觉硬约束**：
  1. 严禁为骗过编译、DFM 检查或装配体干涉硬门禁而静默删除圆角/倒角、私自缩小关键特征或违背用户设计意图；若干涉或冲突源于用户需求本身而无法在不改设计的前提下修复，必须如实报错并展示精确干涉/冲突数据请用户核查设计；
  2. **“看图查布局，代码查数值”**：尺寸、孔径、包围盒与体积必须通过 OCCT 查询或 `assert` 验证，禁止靠视觉估算；
  3. 系统补全的未指定尺寸与假设必须显式输出至 `Assumptions` 清单；
  4. 用户未指定制造工艺时，严禁擅自添加拔模斜度或工艺避空槽。
- **双闭环上限与防退化回退**：内闭环（沙箱编译+几何体检）≤ 3 轮，外闭环（DFM+多视角/HLR 视觉审查）≤ 2 轮；保留历史最优版本（`session_id` / `version_id`），新迭代退化时优先回退至最优有效快照。

### 模块边界与文档同步
- `backend/cad_runtime/` 保持纯几何与运行时职责，严禁反向依赖 Web 框架或外部 SDK；MCP 工具保持确定性、无状态风格，所有持久状态统一落入 `SQLite` 与产物目录。
- 关键架构变更或阶段落地后，须在同一变更中同步更新本文件与 [docs/roadmap.md](docs/roadmap.md)。

## 5. 技术栈、开发环境与验证纪律

- **技术栈**：后端 Python 3.12（`uv`、`build123d`/OCCT、`SQLite`/`SQLAlchemy`、`Pydantic`，M2 采用 OCCT 原生离屏 OpenGL / `HLRBRep` + `Pillow` 渲染与多工艺 B-Rep DFM 检查，M3 按需接入 `OpenCV`/`ezdxf`/`svgpathtools` 与轻量本地 HTTP/SSE 预览服务）；轻量前端视口 TypeScript（M3 按需：`React 19`、`Vite`、`Three.js`、`Zustand`、`Tailwind`）。
- **跨平台（Windows 优先）**：本地默认 Shell 为 Windows PowerShell 5.1；脚本、子进程沙箱与离屏渲染实现不得依赖 POSIX 专用命令或路径假设。
- **验证纪律**：几何运行时、沙箱隔离、MCP 工具与后续 2D/DFM 检查必须配备确定性自动化测试（含 `BRepCheck` 与精确几何断言）；生成链路改动需通过 `backend/tests/` 自动化回归测试（及后续 `benchmarks/` 分级评测集）验证，严禁在用户盲测建模时参考外部输出目录 `D:\Projects\cad_cases\` 中的已有案例。

## 常用命令

以下命令默认在 `D:\Projects\AI_CAD\backend` 下以 Windows PowerShell 5.1 执行（前端 `frontend/` 命令待 M3 按需初始化轻量预览页后补充）：

```powershell
# 1. 安装 / 同步后端环境（Python 3.12 + build123d / OCCT / SQLAlchemy）
Set-Location D:\Projects\AI_CAD\backend
uv sync --python 3.12

# 2. 运行全量自动化测试与静态检查
uv run pytest -v
uv run ruff check app cad_runtime cad_helpers.py tests ..\.agents\mcp\text-to-cad-ref\server.py

# 3. 离线在安全沙箱中执行 Code-as-Timeline 脚本并导出 STEP/GLB/STL
uv run python -m app.cli run-script <script.py> --out <output_dir>

# 4. 在隔离沙箱中体检已有 STEP 文件
uv run python -m app.cli inspect-step <model.step>

# 5. 在隔离沙箱中渲染多视角/橙色封口剖切与 HLR 工程线框图
uv run python -m app.cli render-views <model.step> --out <views_dir> --mode both --views iso,front,top,section_y

# 6. 在隔离沙箱中执行精确 B-Rep DFM 与装配体干涉体检（general / cnc / fdm / sheet_metal / assembly）
uv run python -m app.cli check-dfm <model.step> --process cnc

# 7. 启动 ai-cad Stdio MCP Server（通常由 .agents/mcp_config.json 自动拉起）
uv run python -m app.cli mcp

# 8. 通过安全封装在本地浏览器中打开自研 ai-cad 3D 预览页（Agent Shell 加 --agent-mode 配合 IsDaemon=true；不传 --session/--version 默认打开最新有效版本）
uv run python -m app.cli open-viewer --session <session_id> --version <version_id>
uv run python -m app.cli open-viewer --session <session_id> --version <version_id> --agent-mode
# 单独启动本地 3D 预览服务（可选 --open）
uv run python -m app.cli viewer-server --host 127.0.0.1 --port 8765 --open
# 9. 解析 2D 矢量工程草图（DXF / SVG）并生成编号轮廓预览图
uv run python -m app.cli parse-sketch <drawing.dxf> --out <sketch_dir>
```
