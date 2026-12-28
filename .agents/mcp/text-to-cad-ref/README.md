# `text-to-cad-ref` 项目级只读 MCP 服务

用于让 AI Agent **仅在本项目工作区范围内**安全查阅本地只读参考仓库 `D:\Projects\text-to-cad`，无需修改任何用户级 MCP 列表配置。

## 暴露工具（全只读）

| 工具名 | 说明 | 关键限制 |
| :--- | :--- | :--- |
| `list_files` | 列出目录树与文件大小 | 自动跳过 `.git` / `node_modules` / `__pycache__` / `.venv` |
| `read_file` | 按 1-based 行号分片读取 UTF-8 文本文件 | 单次上限 500 行 / 48 KB，拒绝二进制文件 |
| `search_code` | 子串或正则搜索代码内容 | 自动跳过二进制及 >2 MiB 文件 |

安全机制：
- 仅暴露上述 3 个只读工具，均声明 `readOnlyHint: true`、`destructiveHint: false`。
- 所有路径经 `Path.resolve()` 与 `relative_to(REF_REPO_ROOT)` 校验，拒绝绝对路径、盘符路径、`..` 穿越与 NUL 字节。

## 项目级挂载位置

- **工作区 MCP 配置**：[.agents/mcp_config.json](../../mcp_config.json)（服务名 `text-to-cad-ref`）。
- **服务实现**：`.agents/mcp/text-to-cad-ref/server.py`。
