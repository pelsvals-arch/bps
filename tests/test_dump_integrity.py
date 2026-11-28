import base64
from pathlib import Path

FIXTURE = Path("tests/adapters/fixtures/winline_frame.bin")


def test_binary_fixture_encodes_without_data_loss(tmp_path):
    """Review dumps are release artifacts; verify the encoding property on the tracked fixture."""
    raw = FIXTURE.read_bytes()
    encoded = base64.b64encode(raw).decode("ascii")
    dump = (
        f"FILE: {FIXTURE.as_posix()}\n"
        + "-" * 80
        + "\n\nENCODING: base64\n\n"
        + encoded
        + "\n"
    )
    dump_path = tmp_path / "generated-dump.txt"
    dump_path.write_text(dump, encoding="utf-8")

    text = dump_path.read_text(encoding="utf-8")

    assert "\ufffd" not in text
    assert f"FILE: {FIXTURE.as_posix()}" in text
    assert "ENCODING: base64" in text
    assert base64.b64decode(encoded) == raw
