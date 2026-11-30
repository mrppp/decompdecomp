"""The small exact-draft recognizer for MSVC x64 leaves, and where it is gated in WindowsPC.

The positive bytes are hand-verified MSVC/14.16-x64 shapes (or the instruction encodings those shapes use): compiling
them here would mean starting Wine's prefix and cl.exe, which can take minutes and hangs on this machine, so the
byte-match test is opt-in (DECOMP_X64_MSVC_BYTE_CHECK=1). Every candidate is still compiled and judged by autopilot
before it is used; these tests check only that the shapes are recognised or refused, never that a match was proven.
"""

import json
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from decompnet import consoles, toolchains, wine
from decompnet.consoles.pc import drafts, drafts_x64
from decompnet.consoles.pc import scratch as scratch_pe
from decompnet.forks.project import ForkProject

AT = 0x140001000  # a Windows x64 image base, above 4 GiB
NAME = "func_140001000"
CODE = "b82a000000c3"  # mov eax, 2Ah; ret


def _draft(hexcode: str, relocs=(), known: str = "", addr: int = AT):
    found = drafts_x64.exact(bytes.fromhex(hexcode), addr, [list(r) for r in relocs], known)
    assert len(found) <= 1
    return "".join(found[0]) if found else ""


def test_constant_returns_keep_the_width_of_the_write():
    assert _draft(CODE) == "unsigned int func_140001000(void) {\n    return 42;\n}\n"
    assert "return 0;" in _draft("33c0c3")  # xor eax, eax
    assert "return 0;" in _draft("4833c0c3")  # xor rax, rax: a 64-bit zero
    assert _draft("b8ffffffffc3") == "unsigned int func_140001000(void) {\n    return 0xFFFFFFFFU;\n}\n"


def test_arguments_are_named_by_the_x64_abi_and_keep_their_width():
    assert "unsigned int func_140001000(unsigned int a0) {\n    return a0;\n}" in _draft("8bc1c3")  # eax <- ecx
    assert "unsigned int func_140001000(unsigned int a1) {\n    return a1;\n}" in _draft("8bc2c3")  # eax <- edx
    assert "unsigned int func_140001000(unsigned int a2) {\n    return a2;\n}" in _draft("418bc0c3")  # eax <- r8d
    assert "unsigned int func_140001000(unsigned int a3) {\n    return a3;\n}" in _draft("418bc1c3")  # eax <- r9d
    # 64-bit counterpart: rax <- rdx, which is arg1 (rcx is this/arg0 and absent from Abi.X64.arguments)
    assert "unsigned long long func_140001000(unsigned long long a1) {\n    return a1;\n}" in _draft("488bc2c3")


def test_a_single_field_read_is_a_method_of_a_class():
    text = _draft("8b4108c3")  # mov eax, dword ptr [rcx+8]; ret
    assert "struct C_140001000 {\n    char pad0[0x8];\n    unsigned int unk8;" in text
    assert "unsigned int C_140001000::func_140001000(void) {\n    return unk8;\n}" in text
    text = _draft("488b4110c3")  # mov rax, qword ptr [rcx+10h]; ret
    assert "char pad0[0x10];\n    unsigned long long unk10;" in text
    assert "unsigned long long C_140001000::func_140001000(void) {\n    return unk10;\n}" in text
    text = _draft("8b01c3")  # mov eax, [rcx]: no padding
    assert "struct C_140001000 {\n    unsigned int unk0;" in text and "pad0" not in text


def test_boundaries_above_32_bits_and_addresses_above_4gib():
    # movabs rax, imm64 and a sign-extended mov rax, imm32: both are 64-bit writes, not truncated ints
    assert "unsigned long long func_140001000(void) {\n    return 0x100000000ULL;\n}" in _draft(
        "48b80000000001000000c3")
    assert "unsigned long long func_140001000(void) {\n    return 0xFFFFFFFFFFFFFFFFULL;\n}" in _draft(
        "48c7c0ffffffffc3")
    assert "0xFFFFFFFFU" in _draft("b8ffffffffc3")  # a 32-bit write zero-extends; not a negative long long
    assert "unsigned int func_FFFFFFFF00000000(void) {\n    return 42;\n}\n" in _draft(
        "b82a000000c3", addr=0xFFFFFFFF00000000)


@pytest.mark.parametrize("hexcode, why", [
    ("e800000000c3", "a call"),
    ("eb00c3", "a branch"),
    ("51c3", "a push"),
    ("4883ec20c3", "a stack adjust"),
    ("8bd9c3", "a nonvolatile register written"),
    ("83c001c3", "arithmetic: a chain, not one instruction"),
    ("d94108c3", "x87"),
    ("f30f1001c3", "SIMD"),
    ("8a4108c3", "an 8-bit load"),
    ("668b4108c3", "a 16-bit load"),
    ("488b05aa000000c3", "RIP-relative load"),
    ("894108c3", "a store"),
    ("8b0481c3", "an indexed load"),
    ("8b41088b490cc3", "two loads"),
    ("c20800c3", "ret imm16"),
    ("f3c3", "a prefixed ret"),
    ("c3", "nothing before the ret"),
    ("b82a000000", "no ret: truncated"),
    ("b82a000000c3ff", "undecodable trailing byte"),
    ("8b4108c3" + "00" * 36, "more than 64 bytes"),
    ("", "empty"),
])
def test_shapes_outside_the_templates_get_no_draft(hexcode, why):
    assert _draft(hexcode) == "", why


def test_relocations_and_known_text_cannot_make_a_leaf():
    assert _draft(CODE, relocs=[(1, 20, "_func_140001000", 0)]) == ""
    assert _draft(CODE, known="extern unsigned int D_140002000;") == _draft(CODE)


def _project(root: Path, code: bytes = bytes.fromhex(CODE), **manifest_keys) -> ForkProject:
    root.mkdir(parents=True, exist_ok=True)
    manifest = {"version": "TEST", "platform": "pc", "compiler": "MSVC/14.16-x64", **manifest_keys}
    if "compiler" in manifest_keys and manifest_keys["compiler"] is None:
        manifest.pop("compiler")
    (root / ".decomp.wtf.json").write_text(json.dumps(manifest), encoding="utf-8")
    config = root / "config" / "TEST"
    config.mkdir(parents=True, exist_ok=True)
    (config / "functions.json").write_text(json.dumps({
        "machine": "x64", "units": {"text": [{"name": NAME, "addr": AT, "size": len(code), "relocs": []}]}}),
        encoding="utf-8")
    return ForkProject(root)


def test_only_confirmed_windows_msvc_x64_gets_the_x64_recognizer(tmp_path, monkeypatch):
    pc = consoles.get("pc")
    code = bytes.fromhex(CODE)
    monkeypatch.setattr(scratch_pe, "data_bytes", lambda root, manifest, addr, size: code)

    def dispatched(root, target="x64", **manifest_keys):
        monkeypatch.setattr(type(pc), "target", lambda self, fp: target)
        fp = _project(tmp_path / root, code, **manifest_keys)
        return pc.exact_drafts(fp, NAME)

    def text(found):
        return "".join(found[0]) if found else ""

    assert "return 42;" in text(dispatched("msvc"))
    # a 32-bit compiler, an unknown compiler and another console's program get no x64 draft
    assert dispatched("x86-compiler", compiler="MSVC/14.16") == []
    assert dispatched("no-compiler", compiler=None) == []
    assert dispatched("other-platform", platform="nds") == []
    # a 32-bit target falls through to the old recognizer unchanged, even with an x64 compiler recorded
    assert dispatched("x86-target", target="x86") == drafts.exact(code, AT, [])
    assert "return 42;" in text(drafts.exact(code, AT, []))  # it is not an x64 template only by accident


def test_x86_exact_drafts_are_untouched(tmp_path, monkeypatch):
    pc = consoles.get("pc")
    fp = _project(tmp_path / "x86", compiler="MSVC/6.0")
    monkeypatch.setattr(type(pc), "target", lambda self, fp: "x86")
    monkeypatch.setattr(scratch_pe, "data_bytes", lambda root, manifest, addr, size: bytes.fromhex("8b4108c3"))
    found = pc.exact_drafts(fp, NAME)
    assert "int C_140001000::func_140001000(void) {\n    return unk8;\n}" in "".join(found[0])
    assert "int func_140001000(void);" in found[0][0] and "return unk8;" in found[0][1]
    seen = []
    monkeypatch.setattr(drafts, "exact", lambda code, addr, relocs, known: seen.append((code, addr)) or [])
    assert pc.exact_drafts(fp, NAME, "known") == [] and seen == [(bytes.fromhex("8b4108c3"), AT)]


def test_a_recognizer_failure_does_not_stop_exact_or_compilable_drafts(tmp_path, monkeypatch):
    pc = consoles.get("pc")
    fp = _project(tmp_path / "failure")
    monkeypatch.setattr(type(pc), "target", lambda self, fp: "x64")
    monkeypatch.setattr(scratch_pe, "data_bytes", lambda root, manifest, addr, size: bytes.fromhex(CODE))
    monkeypatch.setattr(drafts_x64, "exact", lambda *args: (_ for _ in ()).throw(RuntimeError("recognizer broke")))
    assert pc.exact_drafts(fp, NAME) == []  # an exact draft failing isn't an error for autopilot
    ghidra = f"int _{NAME}(void)\n{{\n  return 1;\n}}\n"
    made = pc.compilable_draft(fp, NAME, ghidra)
    assert made is not None and '#include "ghidra.h"' in made[1] and f"{NAME}(void)" in made[1]


_MSVC_X64 = (toolchains.installed("msvc2015") is not None and wine.problem() is None and sys.platform != "win32")
_BYTE_CHECK = bool(os.environ.get("DECOMP_X64_MSVC_BYTE_CHECK"))


@pytest.mark.slow
@pytest.mark.tools
@pytest.mark.skipif(not (_MSVC_X64 and _BYTE_CHECK),
                    reason="opt-in: recompiles with 2017's x64 compiler through Wine (DECOMP_X64_MSVC_BYTE_CHECK=1)")
def test_recompiled_leaves_byte_match_the_hand_verified_shapes(tmp_path, monkeypatch):
    pack = toolchains.path("msvc2015") / "14.16-x64"
    cl = pack / "Bin" / "cl.exe"
    prefix = tmp_path / "wine prefix"
    monkeypatch.setenv("DECOMPNET_WINE_PREFIX", str(prefix))
    wine.prepare(log=lambda *_: None, where=prefix)
    cases = {"int f(void) { return 42; }": CODE, "int f(int a) { return a; }": "8bc1c3"}
    for source, expected in cases.items():
        (tmp_path / "t.c").write_text(source + "\n", encoding="ascii")
        done = subprocess.run([wine.find(), str(cl), "/nologo", "/c", "/Ox", "/Fot.obj", "t.c"], cwd=tmp_path,
                              capture_output=True, text=True, timeout=600)
        assert done.returncode == 0, done.stdout + done.stderr
        obj = (tmp_path / "t.obj").read_bytes()
        sections = struct.unpack_from("<H", obj, 2)[0]
        headers = [obj[20 + 40 * i:60 + 40 * i] for i in range(sections)]
        text = next(h for h in headers if h[:8].split(b"\0", 1)[0].startswith(b".text"))
        raw = struct.unpack_from("<I", text, 16)[0]
        code = obj[struct.unpack_from("<I", text, 20)[0]:][:raw]
        assert code.startswith(bytes.fromhex(expected)), source
        shapes = drafts_x64.exact(bytes.fromhex(expected), AT, [])
        assert shapes and "return" in "".join(part for draft in shapes for part in draft)
    wine.stop(prefix)
