"""Windows x64: exact drafts for the few straight-line leaf functions Visual C++ makes (WindowsPC.exact_drafts).

Only whole functions of one instruction followed by a plain `ret` are read: a constant, an argument passed back, or
one field read from `this`. The 32-bit shapes of drafts.py (frames, calls, stores, setters, thunks) are deliberately
absent: x64 has one calling convention and MSVC emits different code for them. Everything else gets no draft; the
text written here is a candidate for autopilot to compile and judge, never a claim that the code was understood.

`Abi.X64` says which registers carry arguments: rcx is `this`/arg0 (and is not in `arguments`), rdx/r8/r9 are arg1
to arg3, and rax is the result. A 32-bit write to eax zero-extends into rax, so those drafts use 32-bit C types;
64-bit writes use 64-bit C types. Both are spelled with types that mean the same width on every host (int,
unsigned int, unsigned long long), not Windows' `long`.
"""

from __future__ import annotations

import capstone
from capstone import x86 as cs_x86

from ...arch import x86_fields

ABI = x86_fields.X64  # the Abi instance with Windows x64's registers and calling convention
_READER = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
_READER.detail = True
REG, IMM, MEM = cs_x86.X86_OP_REG, cs_x86.X86_OP_IMM, cs_x86.X86_OP_MEM
MAX_BYTES = 64  # the same limit as drafts.exact: a longer function isn't a leaf template
_RET_BYTES = b"\xc3"  # a plain ret, not ret imm16 (`ret 8`) or a rep-prefixed ret
_PADDING = {"int3", "nop"}  # int3 between functions, a nop alignment filler

# rcx is arg0/this; arguments starts at rdx (arg1) because Abi.this is rcx.
_ARGUMENTS = {ABI.this: 0, **ABI.arguments}
_U32, _U64 = "unsigned int", "unsigned long long"
_TYPES = {4: _U32, 8: _U64}


class _NoShape(Exception):
    """The bytes aren't one of the shapes this module reads."""


def _reg(ins, op) -> str:
    """A register's full name as Abi.X64 names it (ecx -> rcx, r8d -> r8)."""
    if op.type != REG:
        raise _NoShape("not a register")
    return ABI.regs.get(ins.reg_name(op.reg), ins.reg_name(op.reg))


def _literal(value: int, width: int) -> str:
    value &= (1 << (8 * width)) - 1
    if value == 0:
        return "0"
    if value <= 0xFFFF:  # readable for the constants a line of C usually returns
        return str(value)
    return f"0x{value:X}{'ULL' if width == 8 else 'U'}"


def _field(offset: int) -> str:
    return f"unk{offset:X}"


def _shape(ins) -> tuple[str, str, tuple[str, str] | None, int | None]:
    """A leaf's (C type, returned expression, (padding, field) member, argument number) from its one instruction."""
    if ins.mnemonic == "xor":
        if len(ins.operands) != 2:
            raise _NoShape("not xor reg, reg")
        left, right = (_reg(ins, op) for op in ins.operands)
        width = ins.operands[0].size
        if left != right or left != ABI.result or width not in _TYPES:
            raise _NoShape("not xor of the result register with itself")
        return _TYPES[width], "0", None, None
    if ins.mnemonic not in ("mov", "movabs"):
        raise _NoShape("not a move")
    if len(ins.operands) != 2:
        raise _NoShape("not a two-operand move")
    dest, source = ins.operands
    width = dest.size
    if width not in _TYPES or _reg(ins, dest) != ABI.result:
        raise _NoShape("not a 32- or 64-bit write to the result register")
    if source.type == IMM:
        if source.size > 8:
            raise _NoShape("an immediate too wide for a 64-bit register")
        return _TYPES[width], _literal(source.imm, width), None, None
    if source.type == REG:
        number = _ARGUMENTS.get(_reg(ins, source))
        if number is None or source.size != width:  # 32-bit write from a 32-bit arg, 64-bit from a 64-bit one
            raise _NoShape("not a whole argument in its original width")
        return _TYPES[width], f"a{number}", None, number
    if source.type == MEM:
        mem = source.mem
        if source.size != width or mem.base == 0 or ABI.regs.get(ins.reg_name(mem.base)) != ABI.this:
            raise _NoShape("not a load from this")
        if mem.index != 0 or mem.scale != 1 or mem.segment != 0 or ins.addr_size != 8:
            raise _NoShape("an indexed, segmented or 32-bit-address load")
        if mem.disp < 0:
            raise _NoShape("a field before this")
        name = _field(mem.disp)
        pad = f"char pad0[0x{mem.disp:X}];" if mem.disp else ""
        return _TYPES[width], name, (pad, f"{_TYPES[width]} {name};"), None
    raise _NoShape("a move of something other than a constant, argument or field")


def exact(code: bytes, addr: int, relocs, known: str = "") -> list[tuple[str, str]]:
    """The one exact x64 draft of a leaf's bytes at `addr`, as [(prelude, definition)]: [] for any other code.
    `relocs` and `known` are read by drafts.exact; neither can make a leaf template here, so relocations reject it
    and known source text is left alone (a candidate is compiled and judged, not trusted against a declaration)."""
    try:
        if not code or len(code) > MAX_BYTES or relocs:
            return []
        ins = list(_READER.disasm(code, addr))
        if sum(i.size for i in ins) != len(code):  # capstone silently skips bytes it can't decode
            return []
        while ins and ins[-1].mnemonic in _PADDING:
            ins.pop()
        if len(ins) != 2 or ins[-1].mnemonic != "ret" or ins[-1].bytes != _RET_BYTES or ins[-1].operands:
            return []
        ctype, value, field, number = _shape(ins[0])
    except (_NoShape, ValueError, AttributeError, TypeError, IndexError):
        return []
    name = f"func_{addr:08X}"
    sig = f"{ctype} a{number}" if number is not None else "void"
    if field is not None:
        cls = f"C_{addr:08X}"
        pad, member = field
        prelude = (f"struct {cls} {{\n    " + (pad + "\n    " if pad else "") + member
                   + f"\n    {ctype} {name}({sig});\n}};\n")
        head = f"{ctype} {cls}::{name}({sig})"
    else:
        prelude = ""
        head = f"{ctype} {name}({sig})"
    return [(prelude, head + " {\n" + f"    return {value};\n" + "}\n")]
