"""Video playback in the viewer: a ``VideoPlayer`` whose frames are drawn on
the stage, and the ``VideoBar`` of controls under it.

Frames go through a ``QVideoSink`` and are painted by the stage like a photo,
not by a native video window: a native child window in this translucent
viewer is what the Acrylic backdrop fights (see ``backdrop``), and painting
keeps the stage's zoom, arrows and messages working on a video too.

The sink delivers every decoded frame to the UI thread. Only the newest one
is kept and converted when the UI thread gets to it, so a video the machine
cannot convert at full rate (4K) drops frames instead of falling behind.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QSize, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QImage, QPalette
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QToolButton,
    QWidget,
)

from smart_gallery.gui import icons

SEEK_STEP_MS = 5_000  # Shift + Left / Right
BAR_HEIGHT = 44
VOLUME_WIDTH = 80
CANT_PLAY = "This video can't be played here. Try Open in the top bar."
# Animated GIFs are catalogued as videos: they loop, as a browser plays them.
LOOPING_EXTS = frozenset({".gif"})
TIPS = {
    "play": "Play (Space)",
    "pause": "Pause (Space)",
    "volume": "Mute (M)",
    "mute": "Unmute (M)",
    "loop": "Loop",
}


def clock(ms: int | None) -> str:
    """A clip time as a clock: ``0:07``, ``12:30``, ``1:02:03``."""
    seconds = max(0, int(ms or 0)) // 1000
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def frame_image(frame: QVideoFrame) -> QImage:
    """``frame`` as an opaque image, upright (``toImage`` applies rotation).

    Video has no transparency, but Qt fills the alpha of some HDR frames
    (10-bit HLG from a Pixel phone, decoded as P010) with a brightness-like
    value. The image says it is premultiplied, so colour above that alpha
    is invalid, and painting it wrapped bright skin round to cyan with red
    edges. The colour bytes are right: only the alpha is replaced.
    """
    image = frame.toImage()
    if image.isNull() or not image.hasAlphaChannel():
        return image
    if image.format() not in (
        QImage.Format.Format_RGBA8888,
        QImage.Format.Format_RGBA8888_Premultiplied,
    ):
        image = image.convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)
    rows = np.frombuffer(image.bits(), np.uint8, image.sizeInBytes())
    rows = rows.reshape(image.height(), image.bytesPerLine())
    rows[:, 3 : image.width() * 4 : 4] = 255
    image.reinterpretAsFormat(QImage.Format.Format_RGBX8888)
    return image


class VideoPlayer(QObject):
    """Plays one file at a time; ``frame_ready`` carries each shown frame."""

    frame_ready = Signal(QImage)
    position_changed = Signal("qlonglong")  # ms
    duration_changed = Signal("qlonglong")  # ms
    playing_changed = Signal(bool)
    failed = Signal(str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._audio = QAudioOutput(self)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._audio)
        self._player.positionChanged.connect(self.position_changed)
        self._player.durationChanged.connect(self.duration_changed)
        self._player.playbackStateChanged.connect(
            lambda state: self.playing_changed.emit(
                state == QMediaPlayer.PlaybackState.PlayingState
            )
        )
        self._player.errorOccurred.connect(self._on_error)
        self._sink: QVideoSink | None = None
        self._pending: QVideoFrame | None = None
        self._source: Path | None = None

    # ── what plays ──────────────────────────────────────────────────────────
    def load(self, path: Path, *, autoplay: bool = True) -> None:
        """Play ``path`` from the start (or just open it, ``autoplay`` off)."""
        self.stop()
        self._source = Path(path)
        # A new sink per file: frames of the last file still queued for the
        # UI thread come from the old sink and are dropped in ``_on_frame``.
        self._sink = QVideoSink(self)
        self._sink.videoFrameChanged.connect(self._on_frame)
        self._player.setVideoSink(self._sink)
        self.set_loop(self._source.suffix.lower() in LOOPING_EXTS)
        self._player.setSource(QUrl.fromLocalFile(str(self._source)))
        if autoplay:
            self._player.play()

    def stop(self) -> None:
        """Stop and let the file go (the drive can be ejected)."""
        self._player.stop()
        self._player.setSource(QUrl())
        if self._sink is not None:
            self._player.setVideoSink(None)
            self._sink.deleteLater()
            self._sink = None
        self._pending = None
        self._source = None

    def source(self) -> Path | None:
        return self._source

    # ── controls ────────────────────────────────────────────────────────────
    def play(self) -> None:
        if self._source is not None:
            self._player.play()

    def pause(self) -> None:
        self._player.pause()

    def toggle(self) -> None:
        if self.is_playing():
            self.pause()
        else:
            self.play()

    def is_playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def position(self) -> int:
        return self._player.position()

    def duration(self) -> int:
        return self._player.duration()

    def seek(self, ms: int) -> None:
        duration = self._player.duration()
        top = duration if duration > 0 else ms
        self._player.setPosition(max(0, min(int(ms), top)))

    def seek_by(self, ms: int) -> None:
        self.seek(self._player.position() + ms)

    def set_loop(self, on: bool) -> None:
        self._player.setLoops(QMediaPlayer.Loops.Infinite if on else 1)

    def loops(self) -> bool:
        return self._player.loops() == QMediaPlayer.Loops.Infinite

    def set_muted(self, on: bool) -> None:
        self._audio.setMuted(on)

    def is_muted(self) -> bool:
        return self._audio.isMuted()

    def set_volume(self, volume: float) -> None:
        self._audio.setVolume(max(0.0, min(1.0, volume)))

    def volume(self) -> float:
        return self._audio.volume()

    # ── frames ──────────────────────────────────────────────────────────────
    @Slot(QVideoFrame)
    def _on_frame(self, frame: QVideoFrame) -> None:
        if self.sender() is not self._sink or not frame.isValid():
            return  # a late frame of the last file
        first = self._pending is None
        self._pending = frame
        if first:
            QTimer.singleShot(0, self._deliver)

    def _deliver(self) -> None:
        frame, self._pending = self._pending, None
        if frame is None:
            return
        image = frame_image(frame)
        if not image.isNull():
            self.frame_ready.emit(image)

    def _on_error(self, error, message: str) -> None:
        if error != QMediaPlayer.Error.NoError and self._source is not None:
            self.failed.emit(message or CANT_PLAY)


class SeekSlider(QSlider):
    """A slider that jumps to where it is clicked (not a page at a time)."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # arrows page items

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if event.button() == Qt.MouseButton.LeftButton:
            option = QStyleOptionSlider()
            self.initStyleOption(option)
            groove = self.style().subControlRect(
                QStyle.ComplexControl.CC_Slider,
                option,
                QStyle.SubControl.SC_SliderGroove,
                self,
            )
            handle = self.style().subControlRect(
                QStyle.ComplexControl.CC_Slider,
                option,
                QStyle.SubControl.SC_SliderHandle,
                self,
            )
            if not handle.contains(event.position().toPoint()):
                span = max(1, groove.width() - handle.width())
                x = int(event.position().x()) - groove.x() - handle.width() // 2
                value = QStyle.sliderValueFromPosition(
                    self.minimum(), self.maximum(), x, span, option.upsideDown
                )
                self.setSliderDown(True)
                self.setValue(value)
                self.sliderMoved.emit(value)
        super().mousePressEvent(event)


class VideoBar(QWidget):
    """Play/pause, the time, a seek slider, mute, volume and loop.

    Nothing in it takes focus, so the viewer's keys (arrows page items,
    Space plays) keep working after a click here."""

    def __init__(self, player: VideoPlayer, parent: QWidget | None = None):
        super().__init__(parent)
        self.player = player
        self.setFixedHeight(BAR_HEIGHT)
        self._color = self.palette().color(QPalette.ColorRole.WindowText)
        self.play_btn = self._button("play")
        self.time_label = QLabel(clock(0))
        self.time_label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        self.slider = SeekSlider()
        self.mute_btn = self._button("volume")
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setFixedWidth(VOLUME_WIDTH)
        self.volume_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.volume_slider.setToolTip("Volume")
        self.loop_btn = self._button("loop", checkable=True)

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 12, 0)
        row.setSpacing(10)
        row.addWidget(self.play_btn)
        row.addWidget(self.time_label)
        row.addWidget(self.slider, 1)
        row.addWidget(self.mute_btn)
        row.addWidget(self.volume_slider)
        row.addWidget(self.loop_btn)

        self.play_btn.clicked.connect(player.toggle)
        self.slider.sliderMoved.connect(player.seek)
        self.mute_btn.clicked.connect(lambda: self.set_muted(not player.is_muted()))
        self.volume_slider.valueChanged.connect(self._on_volume)
        self.loop_btn.toggled.connect(player.set_loop)
        player.playing_changed.connect(self._show_playing)
        player.position_changed.connect(self._show_position)
        player.duration_changed.connect(self._show_duration)
        self._show_playing(False)
        self.sync()

    def _button(self, name: str, checkable: bool = False) -> QToolButton:
        from smart_gallery.gui.viewer.window import TOOL_STYLE  # no import cycle

        button = QToolButton()
        button.setIcon(icons.icon(name, self._color))
        button.setIconSize(QSize(18, 18))
        button.setToolTip(TIPS[name])
        button.setCheckable(checkable)
        button.setAutoRaise(True)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setStyleSheet(TOOL_STYLE)
        return button

    def sync(self) -> None:
        """Show the player's mute, volume and loop (after a new file)."""
        self._show_muted(self.player.is_muted())
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(round(self.player.volume() * 100))
        self.volume_slider.blockSignals(False)
        self.loop_btn.blockSignals(True)
        self.loop_btn.setChecked(self.player.loops())
        self.loop_btn.blockSignals(False)
        self._show_duration(self.player.duration())
        self._show_position(self.player.position())

    def set_muted(self, on: bool) -> None:
        self.player.set_muted(on)
        self._show_muted(on)

    def _on_volume(self, value: int) -> None:
        self.player.set_volume(value / 100)
        if value and self.player.is_muted():
            self.set_muted(False)

    def _show_muted(self, on: bool) -> None:
        name = "mute" if on else "volume"
        self.mute_btn.setIcon(icons.icon(name, self._color))
        self.mute_btn.setToolTip(TIPS[name])

    def _show_playing(self, playing: bool) -> None:
        name = "pause" if playing else "play"
        self.play_btn.setIcon(icons.icon(name, self._color))
        self.play_btn.setToolTip(TIPS[name])

    def _show_duration(self, ms: int) -> None:
        self.slider.setRange(0, max(0, ms))
        self._show_position(self.player.position())

    def _show_position(self, ms: int) -> None:
        if not self.slider.isSliderDown():  # the user is dragging it
            self.slider.setValue(ms)
        self.time_label.setText(f"{clock(ms)} / {clock(self.player.duration())}")

    def time_text(self) -> str:
        return self.time_label.text()
