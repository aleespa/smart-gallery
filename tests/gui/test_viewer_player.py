"""Video playback in the viewer (player.py and its use in window.py)."""

import shutil
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest

from smart_gallery.gui.viewer.player import (
    CANT_PLAY,
    VideoPlayer,
    clock,
    frame_image,
)
from smart_gallery.gui.viewer.state import ViewerState, load_state, save_state
from tests.gui.test_viewer_window import _open, _rows

VIDEOS = Path(__file__).parents[1] / "resources" / "videos"
CLIP = VIDEOS / "clip.mp4"  # 160x90, 3 s, with sound
ROTATED = VIDEOS / "rotated.mp4"  # 160x90 stored, flagged to show turned 90°
WAIT = 10_000


@pytest.fixture(autouse=True)
def _app_data(tmp_path, monkeypatch):
    monkeypatch.setenv("SG_APP_DATA", str(tmp_path / "appdata"))


def test_clock():
    assert clock(0) == "0:00"
    assert clock(None) == "0:00"
    assert clock(7_900) == "0:07"
    assert clock(750_000) == "12:30"
    assert clock(3_723_000) == "1:02:03"
    assert clock(-5) == "0:00"


class _GpuFrame:
    """What ``QVideoFrame.toImage`` gives for a Pixel phone's HDR (HLG) clip
    in a real window, where Qt converts on the GPU: premultiplied pixels
    whose alpha is a brightness-like value below their colour. (Offscreen,
    as tests run, Qt converts on the CPU and the image is opaque.)"""

    COLOUR = (220, 172, 153)  # bright skin in sun

    def toImage(self) -> QImage:
        image = QImage(8, 4, QImage.Format.Format_RGBA8888_Premultiplied)
        pixels = _pixels(image)
        pixels[..., :3] = self.COLOUR
        pixels[..., 3] = 120
        return image


def _pixels(image: QImage) -> np.ndarray:
    """A writable RGBA view of a 4-byte-per-pixel image."""
    rows = np.frombuffer(image.bits(), np.uint8, image.sizeInBytes())
    rows = rows.reshape(image.height(), image.bytesPerLine())
    return rows[:, : image.width() * 4].reshape(image.height(), image.width(), 4)


def _painted(image: QImage) -> tuple[int, int, int]:
    """The colour of ``image``'s first pixel once painted on the stage."""
    canvas = QImage(image.size(), QImage.Format.Format_RGB32)
    canvas.fill(QColor("#161616"))
    painter = QPainter(canvas)
    painter.drawImage(0, 0, image)
    painter.end()
    return canvas.pixelColor(0, 0).getRgb()[:3]


def test_hdr_frames_are_painted_opaque(qtbot):
    # Painted as Qt gives it, bright skin wraps round to cyan with red edges.
    assert _painted(_GpuFrame().toImage()) != _GpuFrame.COLOUR
    image = frame_image(_GpuFrame())
    assert not image.hasAlphaChannel()
    assert _painted(image) == _GpuFrame.COLOUR


def test_real_frames_keep_their_colour(qtbot):
    player = VideoPlayer()
    frames = _frames(qtbot, player)
    player.load(CLIP)
    qtbot.waitUntil(lambda: bool(frames), timeout=WAIT)
    player.stop()
    assert not frames[-1].hasAlphaChannel()


def _frames(qtbot, player):
    frames = []
    player.frame_ready.connect(frames.append)
    return frames


def test_player_plays_a_clip(qtbot):
    player = VideoPlayer()
    frames = _frames(qtbot, player)
    player.load(CLIP)
    qtbot.waitUntil(lambda: bool(frames), timeout=WAIT)
    assert (frames[-1].width(), frames[-1].height()) == (160, 90)
    qtbot.waitUntil(lambda: player.duration() > 0, timeout=WAIT)
    assert 2_500 <= player.duration() <= 3_500
    assert player.is_playing()
    player.stop()
    assert player.source() is None and not player.is_playing()


def test_rotated_clip_is_shown_upright(qtbot):
    player = VideoPlayer()
    frames = _frames(qtbot, player)
    player.load(ROTATED)
    qtbot.waitUntil(lambda: bool(frames), timeout=WAIT)
    assert (frames[-1].width(), frames[-1].height()) == (90, 160)
    player.stop()


def test_frames_of_the_last_file_are_dropped(qtbot):
    player = VideoPlayer()
    frames = _frames(qtbot, player)
    player.load(CLIP)
    player.load(ROTATED)  # at once, before the clip's frames arrive
    qtbot.waitUntil(lambda: bool(frames), timeout=WAIT)
    qtbot.wait(200)
    assert all(f.width() == 90 for f in frames)
    player.stop()


def test_gif_loops_and_mp4_does_not(qtbot, tmp_path):
    gif = tmp_path / "anim.gif"
    shutil.copy(CLIP, gif)  # FFmpeg reads the content, not the name
    player = VideoPlayer()
    player.load(gif, autoplay=False)
    assert player.loops()
    player.load(CLIP, autoplay=False)
    assert not player.loops()
    player.stop()


def test_seek_is_kept_inside_the_clip(qtbot):
    player = VideoPlayer()
    player.load(CLIP, autoplay=False)
    qtbot.waitUntil(lambda: player.duration() > 0, timeout=WAIT)
    player.seek(-1_000)
    assert player.position() == 0
    player.seek(60_000)
    qtbot.waitUntil(lambda: player.position() >= player.duration() - 100, timeout=WAIT)
    player.stop()


def test_broken_file_fails(qtbot, tmp_path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video at all" * 100)
    player = VideoPlayer()
    with qtbot.waitSignal(player.failed, timeout=WAIT):
        player.load(bad)
    player.stop()


def test_state_keeps_volume_and_mute(tmp_path):
    path = tmp_path / "viewer.json"
    save_state(path, ViewerState(volume=0.4, muted=True))
    state = load_state(path)
    assert state.volume == pytest.approx(0.4) and state.muted
    path.write_text('{"volume": 7, "muted": "yes"}', encoding="utf-8")
    state = load_state(path)
    assert state.volume == 1.0 and not state.muted


# ── in the viewer ───────────────────────────────────────────────────────────
def _video(repo, make_item, rel, source=CLIP):
    path = repo.drive_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(source, path)
    repo.upsert_many(
        [make_item(rel, media_type="video", ext=path.suffix, width=160, height=90)]
    )


def _photo(repo, make_item, rel):
    path = repo.drive_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (300, 200), (90, 120, 160)).save(path, "JPEG")
    repo.upsert_many([make_item(rel, width=300, height=200)])


def _playing_frames(qtbot, viewer):
    qtbot.waitUntil(viewer.has_preview, timeout=WAIT)  # a decoded frame


def test_viewer_plays_a_video_with_controls(qtbot, repo, make_item):
    _video(repo, make_item, "a/1.mp4")
    viewer, _ = _open(qtbot, repo)
    _playing_frames(qtbot, viewer)
    assert viewer.video_bar.isVisible()
    assert viewer.stage.image_size().width() == 160
    qtbot.waitUntil(
        lambda: viewer.video_bar.time_text().endswith("/ 0:03"), timeout=WAIT
    )
    qtbot.waitUntil(viewer.player.is_playing, timeout=WAIT)

    QTest.keyClick(viewer, Qt.Key.Key_Space)
    qtbot.waitUntil(lambda: not viewer.player.is_playing(), timeout=WAIT)
    QTest.keyClick(viewer, Qt.Key.Key_Space)
    qtbot.waitUntil(viewer.player.is_playing, timeout=WAIT)

    QTest.keyClick(viewer, Qt.Key.Key_M)
    assert viewer.player.is_muted()
    QTest.keyClick(viewer, Qt.Key.Key_M)
    assert not viewer.player.is_muted()
    viewer.close()


def test_click_on_the_picture_plays_and_pauses(qtbot, repo, make_item):
    _video(repo, make_item, "a/1.mp4")
    viewer, _ = _open(qtbot, repo)
    _playing_frames(qtbot, viewer)
    qtbot.waitUntil(viewer.player.is_playing, timeout=WAIT)
    centre = viewer.stage.rect().center()
    QTest.mouseClick(viewer.stage, Qt.MouseButton.LeftButton, pos=centre)
    qtbot.waitUntil(lambda: not viewer.player.is_playing(), timeout=WAIT)
    # A drag is not a click.
    QTest.mousePress(viewer.stage, Qt.MouseButton.LeftButton, pos=centre)
    QTest.mouseRelease(
        viewer.stage, Qt.MouseButton.LeftButton, pos=centre + QPoint(30, 0)
    )
    qtbot.wait(100)
    assert not viewer.player.is_playing()
    viewer.close()


def test_shift_arrows_seek_and_plain_arrows_page(qtbot, repo, make_item):
    _video(repo, make_item, "a/1.mp4")
    _photo(repo, make_item, "a/2.jpg")
    viewer, _ = _open(qtbot, repo)
    _playing_frames(qtbot, viewer)
    QTest.keyClick(viewer, Qt.Key.Key_Space)  # pause, so the position holds
    qtbot.waitUntil(lambda: not viewer.player.is_playing(), timeout=WAIT)
    viewer.player.seek(0)
    QTest.keyClick(viewer, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    qtbot.waitUntil(lambda: viewer.player.position() > 2_000, timeout=WAIT)
    assert viewer.field("Position") == "1 / 2"  # seeking did not page

    QTest.keyClick(viewer, Qt.Key.Key_Right)
    assert viewer.field("Position") == "2 / 2"
    assert viewer.player.source() is None  # stopped on leaving the video
    assert not viewer.video_bar.isVisible()


def test_closing_the_viewer_stops_the_video(qtbot, repo, make_item):
    _video(repo, make_item, "a/1.mp4")
    viewer, _ = _open(qtbot, repo)
    _playing_frames(qtbot, viewer)
    viewer.player.set_volume(0.3)
    viewer.close()
    assert viewer.player.source() is None and not viewer.player.is_playing()
    assert load_state(viewer._state_path).volume == pytest.approx(0.3)


def test_video_keys_do_nothing_on_a_photo(qtbot, repo, make_item):
    _photo(repo, make_item, "a/1.jpg")
    viewer, _ = _open(qtbot, repo)
    QTest.keyClick(viewer, Qt.Key.Key_Space)
    QTest.keyClick(viewer, Qt.Key.Key_M)
    assert viewer.player.source() is None
    assert not viewer.player.is_muted()
    assert not viewer.video_bar.isVisible()


def test_video_that_cannot_play_says_so(qtbot, repo, make_item):
    path = repo.drive_root / "a" / "bad.mp4"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a video at all" * 100)
    repo.upsert_many([make_item("a/bad.mp4", media_type="video", ext=".mp4")])
    viewer, _ = _open(qtbot, repo, rows=_rows(repo))
    qtbot.waitUntil(lambda: viewer.stage.message() == CANT_PLAY, timeout=WAIT)
    assert not viewer.video_bar.isVisible()
    assert not viewer.open_btn.isHidden()  # another app may manage it
