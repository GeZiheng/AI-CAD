# AI CAD

面向中小复杂度机械结构件与轻装配体的参数化 **AI CAD MCP 工具包**（基于 `build123d` / OpenCascade B-Rep 内核）。通过确定性本地 MCP 服务赋能宿主大模型完成参数化建模、多轮改参、视觉与可制造性验收，并导出工业级精确 B-Rep / STEP 模型。

## 核心功能

- **参数化建模与 0-Token 改参**：执行 `build123d` 参数化脚本，支持直接修改参数重算而无需重写代码，并自动记录 SQLite 版本历史。
- **内置本地 3D 交互预览页**：提供基于 `React 19` + `Three.js` 与本地 HTTP/SSE 服务的轻量 3D 视口，支持保拓扑 B-Rep 面/边拾取、`made_by` 源码溯源、0-Token `PARAMS` 滑块实时重算、时间线高亮与 X/Y/Z 实时剖切。
- **工业级导出**：导出经 `ShapeUpgrade_UnifySameDomain` 清洗与 `BRepCheck` 校验的 **STEP（默认 AP242，保留装配层级、零件名、颜色与材料/密度；兼容 AP214）**、**GLB** 与 **STL**（统一毫米 `mm` 单位）。
- **视觉验收渲染**：基于 OCCT 原生离屏 OpenGL 与 `HLRBRep`，生成多视角着色图、橙色封口剖切图及含虚线隐藏线的 2D 工程线框图。
- **多工艺 DFM 与装配体干涉门禁**：支持 `general` / `cnc` / `fdm` / `sheet_metal` / `assembly` 精确 B-Rep 检查；多实体装配体自动执行两两精确干涉检测与硬门禁拦截。
- **安全隔离执行**：AST 静态审计 + 隔离子进程沙箱（超时与环境隔离），防止恶意调用或内核崩溃影响宿主进程。

## 环境要求

- Python `3.12`
- [`uv`](https://docs.astral.sh/uv/) 包管理器
- （开发/重建前端预览页时可选）Node.js `20+`（仓库内已包含构建好的前端静态产物或可通过 `frontend/` 执行 `npm run build`）

## 快速开始

### 1. 安装依赖

```powershell
cd backend
uv sync --python 3.12
```

### 2. 作为 MCP Server 接入宿主 Agent

本项目提供 Stdio MCP Server（9 个工具：`build_cad_model`、`recalculate_params`、`inspect_step_file`、`audit_cad_script`、`list_models`、`get_model`、`render_views`、`check_dfm`、`query_topology`）：

- 参考 [.agents/mcp_config.json](.agents/mcp_config.json) 配置工作区 MCP（如克隆到不同路径或非 Windows 系统，请将配置中的路径改为本机路径）。
- 或直接通过命令启动：

```powershell
cd backend
uv run python -m app.cli mcp
```

### 3. CLI 常用用法

以下命令均在 `backend/` 目录下运行：

```powershell
# 在沙箱中运行参数化脚本并导出 STEP / GLB / STL
uv run python -m app.cli run-script <script.py> --out <output_dir>

# 体检已有 STEP 文件（合法性、包围盒、孔系、装配零件与干涉）
uv run python -m app.cli inspect-step <model.step>

# 渲染多视角着色 / 剖切 / HLR 工程线框图
uv run python -m app.cli render-views <model.step> --out <views_dir> --mode both --views iso,front,top,section_y

# 执行 B-Rep DFM / 装配体干涉检查（general / cnc / fdm / sheet_metal / assembly）
uv run python -m app.cli check-dfm <model.step> --process cnc

# 在本地浏览器中打开自研 ai-cad 3D 交互预览页（默认打开最新有效版本，自动拉起或复用本地 viewer-server）
uv run python -m app.cli open-viewer
uv run python -m app.cli open-viewer --session <session_id> --version <version_id>

# 也可直接在前台启动本地 3D 预览服务（加 --open 自动打开浏览器）
uv run python -m app.cli viewer-server --host 127.0.0.1 --port 8765 --open
```

### 4. 运行测试与代码检查

```powershell
cd backend
uv run pytest -v
uv run ruff check app cad_runtime cad_helpers.py tests
```

## 相关文档

- 开发路线图与架构设计：[docs/roadmap.md](docs/roadmap.md)
- 技术调研与路线对比：[docs/technical_survey.md](docs/technical_survey.md)
- 开发规范与 Agent 协作约束：[AGENTS.md](AGENTS.md)
- CAD 建模 Skill 说明：[.agents/skills/ai-cad/SKILL.md](.agents/skills/ai-cad/SKILL.md)
