"""ExifTool never opens a console window, whatever launched the CLI."""

import subprocess
import sys

import pytest

from smart_gallery.analysis import extract
from smart_gallery.services import raw_to_jpeg

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture
def calls(monkeypatch, tmp_path):
    seen = []

    def fake_run(args, **kwargs):
        seen.append(kwargs)
        return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return seen


def test_every_exiftool_call_hides_its_window(calls, tmp_path):
    photo = tmp_path / "a.jpg"
    photo.touch()
    extract.run_exiftool_batch([photo])
    extract.run_exiftool_argfile(["-ver"])
    raw_to_jpeg._read_tags([photo])
    assert len(calls) == 3
    for kwargs in calls:
        assert kwargs.get("creationflags", 0) & subprocess.CREATE_NO_WINDOW
