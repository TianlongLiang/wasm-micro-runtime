import subprocess

import pytest


def test_read_linked_imports(tmp_path):
    from extract import read_imports
    source = tmp_path / "module.wat"
    source.write_text("""(module
      (import "env" "mem" (memory 1))
      (import "foo" "bar" (func (param i64 f64) (result f32)))
      (import "env" "bar" (func (param i32 i32)))
      (import "env" "bar" (func (param i32 i32))))""")
    binary = tmp_path / "module.wasm"
    subprocess.run(["wat2wasm", source, "-o", binary], check=True)
    imports = read_imports(binary)
    assert [i["ordinal"] for i in imports] == [0, 1, 2, 3]
    assert imports[0]["kind"] == "memory"
    assert imports[1]["params"] == ["i64", "f64"]
    assert imports[1]["results"] == ["f32"]
    assert imports[1]["module"] == "foo"
    assert imports[2]["field"] == "bar"
    assert imports[2]["results"] == []
    assert imports[3]["params"] == ["i32", "i32"]


@pytest.mark.parametrize("data", [b"invalid", b"\0asm\1\0\0\0\x02\x07\x01\x01a\x01b\0\x03"])
def test_bad_wasm(tmp_path, data):
    from extract import read_imports
    module = tmp_path / "broken.wasm"
    module.write_bytes(data)
    with pytest.raises(ValueError):
        read_imports(module)
