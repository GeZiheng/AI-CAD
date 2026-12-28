"""Strictly read-only Stdio MCP server for inspecting D:\\Projects\\text-to-cad."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROTOCOL_FALLBACK = "2024-11-05"
SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv"})
MAX_READ_LINES = 500
MAX_READ_BYTES = 48 * 1024
MAX_SEARCH_FILE_BYTES = 2 * 1024 * 1024
BINARY_SNIFF_BYTES = 8192

READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_files",
        "description": (
            "List files and directories inside the read-only text-to-cad reference repo."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative directory path inside the reference repo.",
                    "default": ".",
                },
                "max_depth": {
                    "type": "integer",
                    "description": "Maximum directory traversal depth (>= 1).",
                    "default": 2,
                    "minimum": 1,
                    "maximum": 10,
                },
                "glob": {
                    "type": ["string", "null"],
                    "description": "Optional fnmatch pattern on entry name or relative path.",
                    "default": None,
                },
                "max_entries": {
                    "type": "integer",
                    "description": "Maximum number of entries to return.",
                    "default": 200,
                    "minimum": 1,
                    "maximum": 1000,
                },
            },
            "additionalProperties": False,
        },
        "annotations": READ_ONLY_ANNOTATIONS,
    },
    {
        "name": "read_file",
        "description": (
            "Read a UTF-8 text file inside the read-only text-to-cad reference repo "
            "(1-based line numbers, capped at 500 lines / 48 KB per call)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative file path inside the reference repo.",
                },
                "start_line": {
                    "type": "integer",
                    "description": "1-based inclusive start line.",
                    "default": 1,
                    "minimum": 1,
                },
                "end_line": {
                    "type": ["integer", "null"],
                    "description": "1-based inclusive end line (optional).",
                    "default": None,
                    "minimum": 1,
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY_ANNOTATIONS,
    },
    {
        "name": "search_code",
        "description": (
            "Search text or regex matches across files inside the read-only "
            "text-to-cad reference repo."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Literal substring or regular expression to search for.",
                },
                "path": {
                    "type": "string",
                    "description": "Relative directory or file path to search within.",
                    "default": ".",
                },
                "regex": {
                    "type": "boolean",
                    "description": "Treat query as a Python regular expression.",
                    "default": False,
                },
                "case_sensitive": {
                    "type": "boolean",
                    "description": "Whether matching is case-sensitive.",
                    "default": False,
                },
                "file_glob": {
                    "type": ["string", "null"],
                    "description": "Optional fnmatch pattern filtering searched files.",
                    "default": None,
                },
                "max_matches": {
                    "type": "integer",
                    "description": "Maximum number of matching lines to return.",
                    "default": 50,
                    "minimum": 1,
                    "maximum": 500,
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY_ANNOTATIONS,
    },
]


@dataclass(frozen=True)
class RepoViewer:
    """Sandboxed read-only viewer locked to a resolved root directory."""

    root: Path

    @classmethod
    def from_env(cls) -> RepoViewer:
        raw_root = os.environ.get("REF_REPO_ROOT", r"D:\Projects\text-to-cad")
        root = Path(raw_root).resolve(strict=True)
        if not root.is_dir():
            raise NotADirectoryError(f"REF_REPO_ROOT is not a directory: {root}")
        return cls(root=root)

    def safe_resolve(self, rel_path: str) -> Path:
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise ValueError("Path must be a non-empty relative path.")
        if "\x00" in rel_path:
            raise ValueError("Path contains invalid null byte.")
        candidate = Path(rel_path)
        if candidate.is_absolute() or candidate.drive:
            raise ValueError(f"Absolute or drive-qualified paths are not allowed: {rel_path}")
        resolved = (self.root / candidate).resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise ValueError(f"Path escapes repository root: {rel_path}") from exc
        return resolved

    def _rel_posix(self, path: Path) -> str:
        rel = path.relative_to(self.root).as_posix()
        return "." if rel == "" else rel

    def list_files(
        self,
        path: str = ".",
        max_depth: int = 2,
        glob: str | None = None,
        max_entries: int = 200,
    ) -> str:
        if not isinstance(max_depth, int) or max_depth < 1:
            raise ValueError("max_depth must be an integer >= 1.")
        if not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError("max_entries must be an integer >= 1.")

        base = self.safe_resolve(path)
        if not base.exists():
            raise FileNotFoundError(f"Directory does not exist: {path}")
        if not base.is_dir():
            raise NotADirectoryError(f"Path is not a directory: {path}")

        entries: list[str] = []
        truncated = False

        def walk(current: Path, depth: int) -> None:
            nonlocal truncated
            if truncated or depth > max_depth:
                return
            try:
                children = sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError:
                return
            for child in children:
                if child.is_dir() and child.name in SKIP_DIRS:
                    continue
                rel_str = self._rel_posix(child)
                matches = glob is None or fnmatch.fnmatch(child.name, glob) or fnmatch.fnmatch(
                    rel_str, glob
                )
                if matches:
                    if len(entries) >= max_entries:
                        truncated = True
                        return
                    if child.is_dir():
                        entries.append(f"[dir]  {rel_str}/")
                    else:
                        try:
                            size = child.stat().st_size
                        except OSError:
                            size = 0
                        entries.append(f"[file] {rel_str} ({size} B)")
                if child.is_dir() and depth < max_depth:
                    walk(child, depth + 1)
                    if truncated:
                        return

        walk(base, 1)
        header = f"Root: {self._rel_posix(base)} | Entries: {len(entries)}"
        if truncated:
            header += f" (truncated at max_entries={max_entries})"
        if not entries:
            return f"{header}\n(no matching entries)"
        return header + "\n" + "\n".join(entries)

    def read_file(
        self,
        path: str,
        start_line: int = 1,
        end_line: int | None = None,
    ) -> str:
        if not isinstance(start_line, int) or start_line < 1:
            raise ValueError("start_line must be an integer >= 1.")
        if end_line is not None and (not isinstance(end_line, int) or end_line < start_line):
            raise ValueError("end_line must be an integer >= start_line.")

        target = self.safe_resolve(path)
        if not target.exists():
            raise FileNotFoundError(f"File does not exist: {path}")
        if not target.is_file():
            raise IsADirectoryError(f"Path is not a file: {path}")

        raw = target.read_bytes()
        if b"\x00" in raw[:BINARY_SNIFF_BYTES] or b"\x00" in raw:
            raise ValueError(f"Binary file cannot be read as text: {self._rel_posix(target)}")

        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines()
        total_lines = len(lines)
        rel = self._rel_posix(target)

        if total_lines == 0:
            return f"File: {rel} (empty, 0 lines)"
        if start_line > total_lines:
            raise ValueError(
                f"start_line ({start_line}) exceeds total line count ({total_lines}) in {rel}."
            )

        target_end = min(end_line if end_line is not None else total_lines, total_lines)
        max_end_by_lines = min(target_end, start_line + MAX_READ_LINES - 1)

        out_lines: list[str] = []
        byte_count = 0
        actual_end = start_line - 1
        truncated_reason: str | None = None

        for line_no in range(start_line, max_end_by_lines + 1):
            formatted = f"{line_no}: {lines[line_no - 1]}"
            encoded_len = len(formatted.encode("utf-8")) + 1
            if out_lines and byte_count + encoded_len > MAX_READ_BYTES:
                truncated_reason = f"byte limit ({MAX_READ_BYTES} bytes)"
                break
            out_lines.append(formatted)
            byte_count += encoded_len
            actual_end = line_no

        if truncated_reason is None and actual_end < target_end:
            truncated_reason = f"line limit ({MAX_READ_LINES} lines)"

        header = f"File: {rel} (lines {start_line}-{actual_end} of {total_lines})"
        if truncated_reason:
            header += f" [truncated by {truncated_reason}; continue at start_line={actual_end + 1}]"
        elif actual_end < total_lines and end_line is None:
            header += f" [more lines remain; continue at start_line={actual_end + 1}]"
        return header + "\n" + "\n".join(out_lines)

    def search_code(
        self,
        query: str,
        path: str = ".",
        regex: bool = False,
        case_sensitive: bool = False,
        file_glob: str | None = None,
        max_matches: int = 50,
    ) -> str:
        if not isinstance(query, str) or not query:
            raise ValueError("query must be a non-empty string.")
        if not isinstance(max_matches, int) or max_matches < 1:
            raise ValueError("max_matches must be an integer >= 1.")

        base = self.safe_resolve(path)
        if not base.exists():
            raise FileNotFoundError(f"Search path does not exist: {path}")

        pattern: re.Pattern[str] | None = None
        if regex:
            flags = 0 if case_sensitive else re.IGNORECASE
            try:
                pattern = re.compile(query, flags)
            except re.error as exc:
                raise ValueError(f"Invalid regular expression: {exc}") from exc
        needle = query if case_sensitive else query.lower()

        matches: list[str] = []
        truncated = False

        def iter_files(root_target: Path):
            if root_target.is_file():
                yield root_target
                return
            for dirpath, dirnames, filenames in os.walk(root_target):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
                for filename in sorted(filenames):
                    yield Path(dirpath) / filename

        for file_path in iter_files(base):
            if truncated:
                break
            rel = self._rel_posix(file_path)
            if file_glob is not None and not (
                fnmatch.fnmatch(file_path.name, file_glob) or fnmatch.fnmatch(rel, file_glob)
            ):
                continue
            try:
                if file_path.stat().st_size > MAX_SEARCH_FILE_BYTES:
                    continue
                with file_path.open("rb") as fh:
                    head = fh.read(BINARY_SNIFF_BYTES)
                    if b"\x00" in head:
                        continue
                    rest = fh.read()
                raw = head + rest
            except OSError:
                continue
            if b"\x00" in raw:
                continue

            text = raw.decode("utf-8", errors="replace")
            for idx, line in enumerate(text.splitlines(), start=1):
                matched = (
                    pattern.search(line) is not None
                    if pattern is not None
                    else (needle in (line if case_sensitive else line.lower()))
                )
                if matched:
                    matches.append(f"{rel}:{idx}: {line}")
                    if len(matches) >= max_matches:
                        truncated = True
                        break

        header = f"Matches: {len(matches)} (query={query!r}, path={self._rel_posix(base)})"
        if truncated:
            header += f" [truncated at max_matches={max_matches}]"
        if not matches:
            return f"{header}\n(no matches)"
        return header + "\n" + "\n".join(matches)


def _call_tool(viewer: RepoViewer, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    try:
        if name == "list_files":
            text = viewer.list_files(**arguments)
        elif name == "read_file":
            text = viewer.read_file(**arguments)
        elif name == "search_code":
            text = viewer.search_code(**arguments)
        else:
            return {
                "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
                "isError": True,
            }
        return {"content": [{"type": "text", "text": text}], "isError": False}
    except Exception as exc:
        return {
            "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
            "isError": True,
        }


def handle_request(viewer: RepoViewer, request: dict[str, Any]) -> dict[str, Any] | None:
    req_id = request.get("id")
    method = request.get("method")
    params = request.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        return None
    if method == "initialize":
        proto = params.get("protocolVersion") or PROTOCOL_FALLBACK
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "text-to-cad-ref", "version": "0.1.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}
    if method == "resources/templates/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": []}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}
    if method == "logging/setLevel":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            result = {
                "content": [{"type": "text", "text": "Tool arguments must be a JSON object."}],
                "isError": True,
            }
        else:
            result = _call_tool(viewer, tool_name, arguments)
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

    try:
        viewer = RepoViewer.from_env()
    except Exception as exc:
        print(f"Failed to initialize RepoViewer: {exc}", file=sys.stderr, flush=True)
        return 1

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            print(json.dumps(err, ensure_ascii=False), flush=True)
            continue

        if not isinstance(payload, dict):
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }
            print(json.dumps(err, ensure_ascii=False), flush=True)
            continue

        response = handle_request(viewer, payload)
        if response is not None:
            print(json.dumps(response, ensure_ascii=False), flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
