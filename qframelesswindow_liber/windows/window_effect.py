# coding:utf-8
from ctypes import POINTER, WinDLL
from ctypes.wintypes import BOOL, DWORD, HWND, LONG, LPCVOID, LPVOID
import sys
import warnings

import win32api
import win32con
import win32gui
from PySide6.QtGui import QColor

from .c_structures import DWM_BLURBEHIND, MARGINS, WINDOWCOMPOSITIONATTRIBDATA
from .backdrop import (
    BackdropResult,
    DWMWA_BORDER_COLOR,
    DWM_SYSTEMBACKDROP_MIN_BUILD,
    MODE_MICA,
    MODE_MICA_ALT,
    WIN11_MIN_BUILD,
    _DEFAULT_API,
    apply_backdrop,
    apply_legacy_mica,
    apply_wca_acrylic,
    apply_wca_aero,
    clear_backdrop,
    register_shadow,
    set_dark_title_bar,
    unregister_shadow,
)


class WindowsWindowEffect:
    """ Windows window effect """

    def __init__(self, window=None, *, backdrop_api=None):
        self.window = window
        self._backdrop_api = backdrop_api

        # Legacy ctypes attributes live on private WinDLL instances so callers cannot
        # overwrite Win32BackdropApi's argtypes/restype (nor ctypes.windll's).
        if sys.platform == "win32" and backdrop_api is None:
            self.user32 = WinDLL("user32", use_last_error=True)
            self.dwmapi = WinDLL("dwmapi", use_last_error=True)
            self.SetWindowCompositionAttribute = self.user32.SetWindowCompositionAttribute
            self.DwmExtendFrameIntoClientArea = self.dwmapi.DwmExtendFrameIntoClientArea
            self.DwmEnableBlurBehindWindow = self.dwmapi.DwmEnableBlurBehindWindow
            self.DwmSetWindowAttribute = self.dwmapi.DwmSetWindowAttribute
            self.DwmGetWindowAttribute = self.dwmapi.DwmGetWindowAttribute

            self.SetWindowCompositionAttribute.restype = BOOL
            self.DwmExtendFrameIntoClientArea.restype = LONG
            self.DwmEnableBlurBehindWindow.restype = LONG
            self.DwmSetWindowAttribute.restype = LONG
            self.DwmGetWindowAttribute.restype = LONG

            self.SetWindowCompositionAttribute.argtypes = [
                HWND,
                POINTER(WINDOWCOMPOSITIONATTRIBDATA),
            ]
            self.DwmSetWindowAttribute.argtypes = [HWND, DWORD, LPCVOID, DWORD]
            self.DwmGetWindowAttribute.argtypes = [HWND, DWORD, LPVOID, DWORD]
            self.DwmExtendFrameIntoClientArea.argtypes = [HWND, POINTER(MARGINS)]
            self.DwmEnableBlurBehindWindow.argtypes = [HWND, POINTER(DWM_BLURBEHIND)]

    def _resolveApi(self):
        return _DEFAULT_API if self._backdrop_api is None else self._backdrop_api

    def applyBackdrop(self, hWnd, mode: str, *, dark: bool = False) -> BackdropResult:
        """ Apply native system backdrop (solid/mica/mica_alt/acrylic) via backdrop module. """
        return apply_backdrop(hWnd, mode, dark=dark, api=self._backdrop_api)

    def setAcrylicEffect(self, hWnd, gradientColor="F2F2F299", enableShadow=True, animationId=0) -> BackdropResult:
        """ Add the acrylic effect to the window

        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle

        gradientColor: str
            Hexadecimal acrylic mixed color, corresponding to four RGBA channels

        enableShadow: bool
            Enable window shadows

        animationId: int
            Turn on matte animation
        """
        api = self._resolveApi()
        if not api.is_win10_or_greater():
            warnings.warn("The acrylic effect is only available on Win10+")
            return BackdropResult(False, "solid", None, "acrylic requires Windows 10+", 0)

        return apply_wca_acrylic(
            hWnd,
            gradient_color=gradientColor,
            enable_shadow=enableShadow,
            animation_id=animationId,
            api=self._backdrop_api,
        )

    def setBorderAccentColor(self, hWnd, color: QColor):
        """ Set the border color of the window

        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle

        color: QColor
            Border Accent color
        """
        api = self._resolveApi()
        if api.windows_build() < WIN11_MIN_BUILD:
            return

        hWnd = int(hWnd)
        colorref = color.red() | (color.green() << 8) | (color.blue() << 16)
        api.set_dwm_dword_attribute(hWnd, DWMWA_BORDER_COLOR, colorref)

    def removeBorderAccentColor(self, hWnd):
        """ Remove the border color of the window

        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle
        """
        api = self._resolveApi()
        if api.windows_build() < WIN11_MIN_BUILD:
            return

        hWnd = int(hWnd)
        api.set_dwm_dword_attribute(hWnd, DWMWA_BORDER_COLOR, 0xFFFFFFFF)

    def setMicaEffect(self, hWnd, isDarkMode=False, isAlt=False) -> BackdropResult:
        """ Add the mica effect to the window (Win11 only)

        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle

        isDarkMode: bool
            whether to use dark mode mica effect

        isAlt: bool
            whether to enable mica alt effect
        """
        api = self._resolveApi()
        build = api.windows_build()
        if build < WIN11_MIN_BUILD:
            warnings.warn("The mica effect is only available on Win11")
            return BackdropResult(False, "solid", None, "mica requires Windows 11", 0)

        if build >= DWM_SYSTEMBACKDROP_MIN_BUILD:
            mode = MODE_MICA_ALT if isAlt else MODE_MICA
            return apply_backdrop(hWnd, mode, dark=bool(isDarkMode), api=self._backdrop_api)

        return apply_legacy_mica(hWnd, dark=bool(isDarkMode), api=self._backdrop_api)

    def setAeroEffect(self, hWnd) -> BackdropResult:
        """ Add the aero effect to the window

        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle
        """
        return apply_wca_aero(hWnd, api=self._backdrop_api)

    def removeBackgroundEffect(self, hWnd) -> BackdropResult:
        """ Remove background effect across DWM, legacy Mica, and WCA paths.

        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle
        """
        return clear_backdrop(hWnd, api=self._backdrop_api)

    def setDarkTitleBar(self, hWnd, enabled: bool) -> BackdropResult:
        """ Independently toggle dark title bar attribute without changing backdrop or shadow. """
        return set_dark_title_bar(hWnd, bool(enabled), api=self._backdrop_api)

    @staticmethod
    def moveWindow(hWnd):
        """ Move the window

        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle
        """
        hWnd = int(hWnd)
        win32gui.ReleaseCapture()
        win32api.SendMessage(
            hWnd, win32con.WM_SYSCOMMAND, win32con.SC_MOVE + win32con.HTCAPTION, 0
        )

    def addShadowEffect(self, hWnd):
        """ Add DWM shadow to window

        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle
        """
        return register_shadow(hWnd, api=self._backdrop_api)

    def addMenuShadowEffect(self, hWnd):
        """ Add DWM shadow to menu

        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle
        """
        return register_shadow(hWnd, api=self._backdrop_api)

    def removeShadowEffect(self, hWnd):
        """ Remove DWM shadow from the window

        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle
        """
        return unregister_shadow(hWnd, api=self._backdrop_api)

    @staticmethod
    def removeMenuShadowEffect(hWnd):
        """ Remove shadow from pop-up menu

        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle
        """
        hWnd = int(hWnd)
        style = win32gui.GetClassLong(hWnd, win32con.GCL_STYLE)
        style &= ~0x00020000  # CS_DROPSHADOW
        win32api.SetClassLong(hWnd, win32con.GCL_STYLE, style)

    @staticmethod
    def addWindowAnimation(hWnd):
        """ Enables the maximize and minimize animation of the window

        Parameters
        ----------
        hWnd : int or `sip.voidptr`
            Window handle
        """
        hWnd = int(hWnd)
        style = win32gui.GetWindowLong(hWnd, win32con.GWL_STYLE)
        win32gui.SetWindowLong(
            hWnd,
            win32con.GWL_STYLE,
            style
            | win32con.WS_MINIMIZEBOX
            | win32con.WS_MAXIMIZEBOX
            | win32con.WS_CAPTION
            | win32con.CS_DBLCLKS
            | win32con.WS_THICKFRAME,
        )

    @staticmethod
    def disableMaximizeButton(hWnd):
        """ Disable the maximize button of window

        Parameters
        ----------
        hWnd : int or `sip.voidptr`
            Window handle
        """
        hWnd = int(hWnd)
        style = win32gui.GetWindowLong(hWnd, win32con.GWL_STYLE)
        win32gui.SetWindowLong(
            hWnd,
            win32con.GWL_STYLE,
            style & ~win32con.WS_MAXIMIZEBOX,
        )

    def enableBlurBehindWindow(self, hWnd):
        """ enable the blur effect behind the whole client
        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle
        """
        return self._resolveApi().enable_blur_behind_window(int(hWnd), True)

    def removeWindowAnimation(self, hWnd):
        """ Disables maximize and minimize animation of the window by removing the relevant window styles. """
        hWnd = int(hWnd)
        style = win32gui.GetWindowLong(hWnd, win32con.GWL_STYLE)
        style &= ~win32con.WS_MINIMIZEBOX
        style &= ~win32con.WS_MAXIMIZEBOX
        style &= ~win32con.WS_CAPTION
        style &= ~win32con.WS_THICKFRAME
        win32gui.SetWindowLong(hWnd, win32con.GWL_STYLE, style)
        win32gui.SetWindowPos(
            hWnd,
            None,
            0,
            0,
            0,
            0,
            win32con.SWP_NOMOVE
            | win32con.SWP_NOSIZE
            | win32con.SWP_NOZORDER
            | win32con.SWP_FRAMECHANGED,
        )

    def disableBlurBehindWindow(self, hWnd):
        """ disable the blur effect behind the whole client

        Parameters
        ----------
        hWnd: int or `sip.voidptr`
            Window handle
        """
        return self._resolveApi().enable_blur_behind_window(int(hWnd), False)
