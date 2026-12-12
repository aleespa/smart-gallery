from PySide6.QtGui import QIcon

from smart_gallery.gui.paths import APP_ICON


def test_app_icon_has_every_windows_size(qapp):
    icon = QIcon(str(APP_ICON))
    sizes = {size.width() for size in icon.availableSizes()}
    assert {16, 24, 32, 48, 256} <= sizes
