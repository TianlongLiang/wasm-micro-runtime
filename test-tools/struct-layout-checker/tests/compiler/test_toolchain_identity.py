"""Reports identify the checker implementation and actual extractor content."""

from utils.compiler import identity


def test_extractor_build_follows_selected_content_and_invocation_scope(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.write_bytes(b"extractor build one")
    second.write_bytes(b"extractor build two")
    with identity.identity_scope():
        identity.record_extractor(first)
        identity.record_extractor(first)
        (record,) = identity.toolchain_identity()["extractors"]
        assert record["executable"] == str(first)
        assert record["build"].startswith("sha256:")
    with identity.identity_scope():
        identity.record_extractor(second)
        (other,) = identity.toolchain_identity()["extractors"]
        assert other["build"] != record["build"]
    assert identity.toolchain_identity()["extractors"] == []


def test_checker_content_identity_survives_relocation_and_changes_with_implementation(
    tmp_path, monkeypatch
):
    for dirname in ("first", "second"):
        root = tmp_path / dirname
        module = root / "utils/compiler/identity.py"
        module.parent.mkdir(parents=True)
        module.write_text("identity implementation\n")
        (root / "main.py").write_text("main implementation\n")
    monkeypatch.setattr(identity, "__file__", str(tmp_path / "first/utils/compiler/identity.py"))
    first = identity.toolchain_identity()["checker"]["version"]
    monkeypatch.setattr(identity, "__file__", str(tmp_path / "second/utils/compiler/identity.py"))
    assert identity.toolchain_identity()["checker"]["version"] == first
    (tmp_path / "second/main.py").write_text("changed implementation\n")
    assert identity.toolchain_identity()["checker"]["version"] != first


def test_missing_extractor_records_unavailable_build(tmp_path):
    with identity.identity_scope():
        identity.record_extractor(tmp_path / "absent")
        (record,) = identity.toolchain_identity()["extractors"]
        assert "build" not in record
        assert "FileNotFoundError" in record["build_error"]
