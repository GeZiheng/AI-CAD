"""Tests for AST static security auditing and Code-as-Timeline contract checks."""

from __future__ import annotations

from app.sandbox.ast_audit import audit_script

VALID_SCRIPT = """
import math
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "length": {"default": 40.0, "min": 10.0, "max": 100.0, "unit": "mm"},
}

def step_01_base(params):
    return bd.Box(params["length"], 20.0, 10.0)

def build_part(params):
    body = step_01_base(params)
    top_faces = body.faces().sort_by(bd.Axis.Z)[-1:]
    assert len(top_faces) == 1
    return ch.ensure_single_solid(body)

def verify(body, params):
    assert len(body.solids()) == 1
"""


def test_audit_accepts_valid_code_as_timeline_script() -> None:
    res = audit_script(VALID_SCRIPT)
    assert res.ok is True
    assert res.security_errors == []
    assert res.contract_errors == []
    assert res.step_functions == ["step_01_base"]
    assert res.has_params is True
    assert res.has_build_part is True
    assert res.has_verify is True


def test_audit_blocks_dangerous_imports_and_builtins() -> None:
    malicious = """
import os
from subprocess import Popen
PARAMS = {"x": 10.0}
def step_01_base(params):
    eval("1+1")
    open("secret.txt", "w")
    return object.__subclasses__()
def build_part(params):
    return step_01_base(params)
def verify(body, params):
    pass
"""
    res = audit_script(malicious)
    assert res.ok is False
    joined = "\n".join(res.security_errors)
    assert "os" in joined
    assert "subprocess" in joined
    assert "eval()" in joined
    assert "open()" in joined
    assert "__subclasses__" in joined


def test_audit_blocks_fragile_topology_indexing() -> None:
    fragile = """
import build123d as bd
PARAMS = {"x": 10.0}
def step_01_base(params):
    b = bd.Box(10, 10, 10)
    f = b.faces()[0]
    e = list(b.edges())[1]
    return b
def build_part(params):
    return step_01_base(params)
def verify(body, params):
    pass
"""
    res = audit_script(fragile)
    assert res.ok is False
    joined = "\n".join(res.security_errors)
    assert ".faces()[...]" in joined
    assert "edges()" in joined


def test_audit_enforces_contract_sections() -> None:
    missing = """
import build123d as bd
def make_box():
    return bd.Box(10, 10, 10)
"""
    res = audit_script(missing, enforce_contract=True)
    assert res.ok is False
    assert any("PARAMS" in err for err in res.contract_errors)
    assert any("build_part" in err for err in res.contract_errors)
    assert any("verify" in err for err in res.contract_errors)
    assert any("step_xx_*" in err for err in res.contract_errors)
