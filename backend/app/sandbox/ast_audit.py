"""AST static security audit and Code-as-Timeline contract verification."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field

ALLOWED_IMPORT_ROOTS = frozenset(
    {"build123d", "math", "typing", "dataclasses", "cad_helpers"}
)
ALLOWED_FROM_MODULES = frozenset(
    {"build123d", "math", "typing", "dataclasses", "cad_helpers", "cad_runtime.helpers"}
)
BLOCKED_CALL_NAMES = frozenset(
    {
        "exec",
        "eval",
        "compile",
        "__import__",
        "open",
        "input",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "breakpoint",
    }
)
BLOCKED_DUNDER_NAMES = frozenset({"__builtins__", "__loader__", "__spec__", "__import__"})
FRAGILE_TOPO_METHODS = frozenset({"faces", "edges"})


@dataclass
class AuditResult:
    ok: bool
    security_errors: list[str] = field(default_factory=list)
    contract_errors: list[str] = field(default_factory=list)
    contract_warnings: list[str] = field(default_factory=list)
    step_functions: list[str] = field(default_factory=list)
    has_params: bool = False
    has_build_part: bool = False
    has_verify: bool = False


def _is_topo_call(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr in FRAGILE_TOPO_METHODS:
            return node.func.attr
    return None


def audit_script(code: str, enforce_contract: bool = True) -> AuditResult:
    """Audit LLM-generated CAD Python script before sandbox execution."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return AuditResult(
            ok=False,
            security_errors=[f"SyntaxError at line {exc.lineno}: {exc.msg}"],
        )

    security_errors: list[str] = []
    contract_errors: list[str] = []
    contract_warnings: list[str] = []
    step_functions: list[str] = []
    has_params = False
    has_build_part = False
    has_verify = False

    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "PARAMS":
                    has_params = True
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name) and stmt.target.id == "PARAMS":
                has_params = True
        elif isinstance(stmt, ast.FunctionDef):
            if stmt.name == "build_part":
                has_build_part = True
            elif stmt.name == "verify":
                has_verify = True
            elif stmt.name.startswith("step_"):
                step_functions.append(stmt.name)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_IMPORT_ROOTS:
                    security_errors.append(
                        f"Line {node.lineno}: disallowed import '{alias.name}'."
                    )
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root = mod.split(".")[0]
            if mod not in ALLOWED_FROM_MODULES and root != "build123d":
                security_errors.append(
                    f"Line {node.lineno}: disallowed import from '{mod}'."
                )
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in BLOCKED_CALL_NAMES:
                security_errors.append(
                    f"Line {node.lineno}: disallowed builtin call '{node.func.id}()'."
                )
        elif isinstance(node, ast.Name):
            if node.id in BLOCKED_DUNDER_NAMES:
                security_errors.append(
                    f"Line {node.lineno}: disallowed internal symbol '{node.id}'."
                )
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                security_errors.append(
                    f"Line {node.lineno}: disallowed dunder attribute access '.{node.attr}'."
                )
        elif isinstance(node, ast.Subscript):
            topo_attr = _is_topo_call(node.value)
            if topo_attr is not None:
                security_errors.append(
                    f"Line {node.lineno}: fragile raw topology indexing '.{topo_attr}()[...]' "
                    "is forbidden; use semantic selectors (cad_helpers / filter_by)."
                )
            elif (
                isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id in {"list", "tuple"}
                and node.value.args
            ):
                inner_topo = _is_topo_call(node.value.args[0])
                if inner_topo is not None:
                    security_errors.append(
                        f"Line {node.lineno}: fragile raw topology indexing "
                        f"'{node.value.func.id}(...{inner_topo}())[...]' is forbidden; "
                        "use semantic selectors."
                    )

    if enforce_contract:
        if not has_params:
            contract_errors.append("Missing top-level PARAMS dictionary.")
        if not has_build_part:
            contract_errors.append("Missing required build_part(params) function.")
        if not has_verify:
            contract_errors.append("Missing required verify(body, params) function.")
        if not step_functions:
            contract_errors.append("Missing step_xx_* feature functions (Code-as-Timeline).")
    else:
        if not has_params:
            contract_warnings.append("No top-level PARAMS dictionary found.")
        if not has_verify:
            contract_warnings.append("No verify(body, params) function found.")

    ok = not security_errors and (not contract_errors if enforce_contract else True)
    return AuditResult(
        ok=ok,
        security_errors=security_errors,
        contract_errors=contract_errors,
        contract_warnings=contract_warnings,
        step_functions=step_functions,
        has_params=has_params,
        has_build_part=has_build_part,
        has_verify=has_verify,
    )
