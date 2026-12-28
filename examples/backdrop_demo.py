# coding:utf-8
"""Standalone FramelessWindow backdrop demo (independent of qfluentwidgets).

Demonstrates:
- FramelessWindow as a clean no-implicit-material base
- Native DWM 22621+ apply_backdrop() across solid / mica / mica_alt / acrylic
- Independent dark title bar and shadow controls
- Legacy WindowsWindowEffect compatibility switching and unified cleanup
"""

import argparse
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from qframelesswindow_liber import FramelessWindow, StandardTitleBar

if sys.platform == "win32":
    from qframelesswindow_liber.windows.backdrop import (
        BackdropResult,
        apply_backdrop,
        read_system_backdrop,
        set_dark_title_bar,
    )
else:
    apply_backdrop = None
    read_system_backdrop = None
    set_dark_title_bar = None
    BackdropResult = None


class BackdropDemoWindow(FramelessWindow):
    """Frameless window demonstrating native backdrop switching and readback."""

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setTitleBar(StandardTitleBar(self))
        self.setWindowTitle("PySide6-Frameless-Window-Liber Backdrop Demo")
        self.resize(680, 420)

        self._active_transparent = False
        self._is_dark = False
        self._last_result = None

        root = QWidget(self)
        root.setObjectName("demoRoot")
        self._root = root

        layout = QVBoxLayout(root)
        layout.setContentsMargins(20, 48, 20, 20)
        layout.setSpacing(12)

        header = QLabel("Native Backdrop Switcher (qframelesswindow_liber.windows.backdrop)")
        header.setStyleSheet("font-size: 16px; font-weight: 600;")
        layout.addWidget(header)

        mode_row = QHBoxLayout()
        for mode in ("solid", "mica", "mica_alt", "acrylic"):
            btn = QPushButton(f"apply_backdrop('{mode}')")
            btn.clicked.connect(lambda _=False, m=mode: self.switch_backdrop(m))
            mode_row.addWidget(btn)
        layout.addLayout(mode_row)

        legacy_row = QHBoxLayout()
        btn_legacy_mica = QPushButton("Legacy setMicaEffect")
        btn_legacy_mica.clicked.connect(self.apply_legacy_mica)
        btn_legacy_acrylic = QPushButton("Legacy setAcrylicEffect (WCA)")
        btn_legacy_acrylic.clicked.connect(self.apply_legacy_acrylic)
        btn_legacy_clear = QPushButton("Legacy removeBackgroundEffect")
        btn_legacy_clear.clicked.connect(self.apply_legacy_clear)
        legacy_row.addWidget(btn_legacy_mica)
        legacy_row.addWidget(btn_legacy_acrylic)
        legacy_row.addWidget(btn_legacy_clear)
        layout.addLayout(legacy_row)

        toggle_row = QHBoxLayout()
        self._dark_check = QCheckBox("Dark backdrop / dark title")
        self._dark_check.toggled.connect(self.on_dark_toggled)
        self._shadow_check = QCheckBox("Independent DWM shadow")
        self._shadow_check.setChecked(True)
        self._shadow_check.toggled.connect(self.on_shadow_toggled)
        toggle_row.addWidget(self._dark_check)
        toggle_row.addWidget(self._shadow_check)
        toggle_row.addStretch(1)
        layout.addLayout(toggle_row)

        self._status = QLabel("Initial state: FramelessWindow (no implicit backdrop)")
        self._status.setWordWrap(True)
        self._status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self._status)
        layout.addStretch(1)

        self.titleBar.raise_()
        self._update_palette()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._root.setGeometry(self.rect())
        self.titleBar.raise_()

    def paintEvent(self, e):
        super().paintEvent(e)
        painter = QPainter(self)
        painter.setPen(Qt.NoPen)
        if self._active_transparent:
            painter.setCompositionMode(QPainter.CompositionMode_Clear)
            painter.fillRect(self.rect(), Qt.transparent)
            painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
        else:
            bg = QColor(32, 32, 32) if self._is_dark else QColor(243, 243, 243)
            painter.fillRect(self.rect(), bg)

    def _update_palette(self):
        fg = "#F3F3F3" if self._is_dark else "#1B1B1B"
        btn_bg = "rgba(255, 255, 255, 0.08)" if self._is_dark else "rgba(0, 0, 0, 0.06)"
        self._root.setStyleSheet(
            f"#demoRoot {{ background: transparent; color: {fg}; }}"
            f"QLabel, QCheckBox {{ color: {fg}; background: transparent; }}"
            f"QPushButton {{ color: {fg}; background: {btn_bg}; padding: 6px 10px; border-radius: 4px; }}"
        )

    def _format_status(self, action: str, result):
        if sys.platform == "win32" and read_system_backdrop is not None:
            hr, attr38 = read_system_backdrop(self.winId())
            readback_text = f"DwmGetWindowAttribute(38) -> hr={hr}, value={attr38}"
        else:
            readback_text = f"non-Windows platform ({sys.platform})"

        self._status.setText(
            f"Action: {action}\n"
            f"Result: {result}\n"
            f"Live readback: {readback_text}"
        )

    def _set_translucent_for_mode(self, transparent: bool):
        self._active_transparent = bool(transparent)
        if self.testAttribute(Qt.WA_TranslucentBackground) != self._active_transparent:
            self.setAttribute(Qt.WA_TranslucentBackground, self._active_transparent)
        self.update()

    def switch_backdrop(self, mode: str):
        if apply_backdrop is None:
            self._status.setText(f"Non-Windows platform ({sys.platform}); keeping solid surface.")
            return None

        result = apply_backdrop(self.winId(), mode, dark=self._is_dark)
        self._last_result = result
        self._set_translucent_for_mode(result.accepted and mode != "solid")
        self._format_status(f"apply_backdrop({mode!r}, dark={self._is_dark})", result)
        return result

    def apply_legacy_mica(self):
        result = self.windowEffect.setMicaEffect(self.winId(), isDarkMode=self._is_dark)
        self._last_result = result
        accepted = bool(getattr(result, "accepted", False))
        self._set_translucent_for_mode(accepted)
        self._format_status("windowEffect.setMicaEffect", result)
        return result

    def apply_legacy_acrylic(self):
        color = "20202099" if self._is_dark else "F2F2F299"
        result = self.windowEffect.setAcrylicEffect(self.winId(), gradientColor=color)
        self._last_result = result
        accepted = bool(getattr(result, "accepted", False))
        self._set_translucent_for_mode(accepted)
        self._format_status("windowEffect.setAcrylicEffect", result)
        return result

    def apply_legacy_clear(self):
        result = self.windowEffect.removeBackgroundEffect(self.winId())
        self._last_result = result
        self._set_translucent_for_mode(False)
        self._format_status("windowEffect.removeBackgroundEffect", result)
        return result

    def on_dark_toggled(self, checked: bool):
        self._is_dark = bool(checked)
        self._update_palette()
        if set_dark_title_bar is not None:
            res = set_dark_title_bar(self.winId(), self._is_dark)
            self._format_status(f"set_dark_title_bar({self._is_dark})", res)
        self.update()

    def on_shadow_toggled(self, checked: bool):
        if checked:
            res = self.windowEffect.addShadowEffect(self.winId())
            self._format_status("addShadowEffect", res)
        else:
            res = self.windowEffect.removeShadowEffect(self.winId())
            self._format_status("removeShadowEffect", res)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Standalone native backdrop demo")
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Run a non-interactive smoke cycle offscreen and exit",
    )
    args = parser.parse_args(argv)

    app = QApplication.instance() or QApplication(sys.argv)
    demo = BackdropDemoWindow()
    if args.smoke:
        demo.setAttribute(Qt.WA_DontShowOnScreen, True)
        demo.show()
        app.processEvents()
        for mode in ("mica", "mica_alt", "acrylic", "solid"):
            res = demo.switch_backdrop(mode)
            print(f"[smoke] {mode}: {res}")
        demo.close()
        return 0

    demo.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
