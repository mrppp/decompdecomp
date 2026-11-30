"""The PC x64 helper guide is selected from the compiler target."""
from decompnet.app import tools
from decompnet.consoles import get


def test_up_front_guide_uses_x64_for_64bit_compiler():
    pc = get("pc")
    assert pc.up_front_guide("MSVC/14.16-x64") == "x64"
    assert pc.up_front_guide("MSVC/14.16") == "x86"
    assert pc.up_front_guide("") == "x86"


def test_x64_guide_is_discoverable():
    pc = get("pc")
    assert "x64" in pc.guides
    text = tools.guide_text("x64", "pc")
    assert text.startswith("# x64 and MSVC 2017")
    assert ".pdata" in text and "PE32+" in text
