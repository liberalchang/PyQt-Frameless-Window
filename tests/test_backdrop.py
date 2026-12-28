# coding:utf-8
import ctypes
from ctypes import c_size_t, sizeof
from ctypes.wintypes import BOOL, HWND
from dataclasses import fields, is_dataclass
import sys
import unittest
import warnings

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget

import qframelesswindow_liber
from qframelesswindow_liber import AcrylicWindow, FramelessDialog, FramelessMainWindow, FramelessWindow
from qframelesswindow_liber.windows import backdrop as bd
from qframelesswindow_liber.windows.backdrop import (
    BackdropResult,
    DWMWA_MICA_EFFECT_LEGACY,
    DWMWA_NCRENDERING_POLICY,
    DWMWA_SYSTEMBACKDROP_TYPE,
    DWMWA_USE_IMMERSIVE_DARK_MODE,
    DWMSBT_MAINWINDOW,
    DWMSBT_NONE,
    DWMSBT_TABBEDWINDOW,
    DWMSBT_TRANSIENTWINDOW,
    DWM_E_COMPOSITIONDISABLED,
    E_FAIL,
    E_HANDLE,
    E_INVALIDARG,
    Win32BackdropApi,
    apply_backdrop,
    clear_backdrop,
    read_system_backdrop,
    set_dark_title_bar,
)
from qframelesswindow_liber.windows.c_structures import (
    ACCENT_STATE,
    DWMNCRENDERINGPOLICY,
    WINDOWCOMPOSITIONATTRIBDATA,
    WINDOWCOMPOSITIONATTRIBDATA_PTR,
)
from qframelesswindow_liber.windows.window_effect import WindowsWindowEffect


def _get_qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class FakeBackdropApi:
    """In-memory fake Win32 DWM/WCA backend with per-HWND state and fault injection."""

    def __init__(
        self,
        *,
        platform_name="win32",
        build=26300,
        win10_or_greater=True,
        composition_enabled=True,
    ):
        self.platform_name = platform_name
        self.build = build
        self.win10_or_greater = win10_or_greater
        self.composition_enabled = composition_enabled

        self.valid_hwnds = None  # None means any positive int is valid
        self.dwm_attrs = {}  # (hwnd, attr) -> int
        self.margins = {}  # hwnd -> (l, r, t, b)
        self.wca_state = {}  # hwnd -> (accent_state, flags, color, anim_id)
        self.blur_behind = {}  # hwnd -> bool
        self.calls = []

        # Fault-injection hooks / overrides
        self.fail_extend_hr = 0
        self.fail_set_attr_hr = {}  # attr -> hr or callable(hwnd, attr, val) -> hr
        self.fail_get_attr_hr = {}  # attr -> hr
        self.override_readback = {}  # attr -> val or list/callable(hwnd, attr) -> (hr, val)
        self.fail_wca = None  # None or (ok, err) or callable(hwnd, state) -> (ok, err)

    def platform(self):
        return self.platform_name

    def windows_build(self):
        return self.build

    def is_win10_or_greater(self):
        return self.win10_or_greater

    def is_window(self, hwnd):
        if hwnd <= 0:
            return False
        if self.valid_hwnds is None:
            return True
        return hwnd in self.valid_hwnds

    def is_composition_enabled(self):
        return self.composition_enabled

    def set_dwm_attribute(self, hwnd, attribute, value):
        self.calls.append(("set_dwm", hwnd, attribute, value))
        hook = self.fail_set_attr_hr.get(attribute)
        if callable(hook):
            hr = hook(hwnd, attribute, value)
            if hr != 0:
                return hr
        elif hook:
            return hook
        self.dwm_attrs[(hwnd, attribute)] = int(value)
        return 0

    def set_dwm_dword_attribute(self, hwnd, attribute, value):
        return self.set_dwm_attribute(hwnd, attribute, value)

    def get_dwm_attribute(self, hwnd, attribute):
        self.calls.append(("get_dwm", hwnd, attribute))
        if attribute in self.fail_get_attr_hr:
            return self.fail_get_attr_hr[attribute], None
        if attribute in self.override_readback:
            ov = self.override_readback[attribute]
            if callable(ov):
                return ov(hwnd, attribute)
            if isinstance(ov, list) and ov:
                return ov.pop(0)
            return 0, ov
        return 0, self.dwm_attrs.get((hwnd, attribute), 0)

    def extend_frame_into_client_area(self, hwnd, left, right, top, bottom):
        self.calls.append(("extend", hwnd, (left, right, top, bottom)))
        if callable(self.fail_extend_hr):
            hr = self.fail_extend_hr(hwnd, (left, right, top, bottom))
            if hr != 0:
                return hr
        elif self.fail_extend_hr != 0:
            return self.fail_extend_hr
        self.margins[hwnd] = (left, right, top, bottom)
        return 0

    def enable_blur_behind_window(self, hwnd, enable):
        self.calls.append(("blur_behind", hwnd, bool(enable)))
        self.blur_behind[hwnd] = bool(enable)
        return 0

    def set_wca_accent(
        self,
        hwnd,
        accent_state,
        *,
        accent_flags=0,
        gradient_color=0,
        animation_id=0,
    ):
        self.calls.append(("wca", hwnd, accent_state, accent_flags, gradient_color, animation_id))
        if callable(self.fail_wca):
            ok, err = self.fail_wca(hwnd, accent_state)
            if not ok:
                return False, err
        elif self.fail_wca is not None:
            ok, err = self.fail_wca
            if not ok:
                return False, err
        self.wca_state[hwnd] = (accent_state, accent_flags, gradient_color, animation_id)
        return True, 0


class TestBackdropContractAndBitWidth(unittest.TestCase):
    def test_result_dataclass_contract(self):
        self.assertTrue(is_dataclass(BackdropResult))
        names = [f.name for f in fields(BackdropResult)]
        self.assertEqual(names, ["accepted", "backend", "readback", "reason", "code"])

    def test_ctypes_64bit_signatures_and_struct_widths(self):
        # WINDOWCOMPOSITIONATTRIBDATA must use SIZE_T (c_size_t), not 32-bit ULONG.
        self.assertEqual(WINDOWCOMPOSITIONATTRIBDATA.SizeOfData.size, sizeof(c_size_t))
        self.assertEqual(WINDOWCOMPOSITIONATTRIBDATA_PTR.SizeOfData.size, sizeof(c_size_t))
        self.assertEqual(sizeof(WINDOWCOMPOSITIONATTRIBDATA), sizeof(WINDOWCOMPOSITIONATTRIBDATA_PTR))

        if sys.platform == "win32":
            api = Win32BackdropApi()
            api._ensure_loaded()
            # HWND must be pointer-width HWND (not 32-bit c_int)
            self.assertIs(api.DwmSetWindowAttribute.argtypes[0], HWND)
            self.assertIs(api.DwmGetWindowAttribute.argtypes[0], HWND)
            self.assertIs(api.DwmExtendFrameIntoClientArea.argtypes[0], HWND)
            self.assertIs(api.DwmEnableBlurBehindWindow.argtypes[0], HWND)
            self.assertIs(api.SetWindowCompositionAttribute.argtypes[0], HWND)
            # WCA restype must be 32-bit Win32 BOOL, not 1-byte c_bool
            self.assertIs(api.SetWindowCompositionAttribute.restype, BOOL)
            self.assertEqual(sizeof(api.SetWindowCompositionAttribute.restype), 4)

            # Legacy WindowsWindowEffect WinDLL handles must be isolated from Win32BackdropApi
            fx = WindowsWindowEffect()
            bd._DEFAULT_API._ensure_loaded()
            self.assertIsNot(fx.dwmapi, bd._DEFAULT_API._dwmapi)
            self.assertIsNot(fx.user32, bd._DEFAULT_API._user32)
            self.assertIsNot(fx.DwmSetWindowAttribute, bd._DEFAULT_API.DwmSetWindowAttribute)
            self.assertIsNot(fx.SetWindowCompositionAttribute, bd._DEFAULT_API.SetWindowCompositionAttribute)

            orig_default_argtypes = list(bd._DEFAULT_API.DwmSetWindowAttribute.argtypes)
            fx.DwmSetWindowAttribute.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
            self.assertEqual(list(bd._DEFAULT_API.DwmSetWindowAttribute.argtypes), orig_default_argtypes)

    def test_64bit_hwnd_not_truncated(self):
        api = FakeBackdropApi(build=22621)
        high_hwnd = 0x00000001_23456789  # > 32-bit unsigned max
        res = apply_backdrop(high_hwnd, "mica", dark=True, api=api)
        self.assertTrue(res.accepted)
        self.assertEqual(res.readback, DWMSBT_MAINWINDOW)
        self.assertEqual(api.dwm_attrs[(high_hwnd, DWMWA_SYSTEMBACKDROP_TYPE)], DWMSBT_MAINWINDOW)

    def test_invalid_hwnd_and_mode_validation(self):
        api = FakeBackdropApi(build=22621)
        for bad_hwnd in (0, -1, None, "abc", True):
            res = apply_backdrop(bad_hwnd, "mica", api=api)
            self.assertFalse(res.accepted)
            self.assertEqual(res.code, E_INVALIDARG)
            self.assertIsNone(res.readback)

        for bad_mode in ("auto", "blur", "", None, 123):
            res = apply_backdrop(100, bad_mode, api=api)
            self.assertFalse(res.accepted)
            self.assertEqual(res.code, E_INVALIDARG)

        api.valid_hwnds = {100}
        res_dead = apply_backdrop(200, "mica", api=api)
        self.assertFalse(res_dead.accepted)
        self.assertEqual(res_dead.code, E_HANDLE)


class TestBackdropDwm22621AndFaultInjection(unittest.TestCase):
    def test_all_four_modes_and_margin_cleanup(self):
        api = FakeBackdropApi(build=22621)
        hwnd = 1001

        for mode, expected in (
            ("mica", DWMSBT_MAINWINDOW),
            ("mica_alt", DWMSBT_TABBEDWINDOW),
            ("acrylic", DWMSBT_TRANSIENTWINDOW),
        ):
            res = apply_backdrop(hwnd, mode, dark=True, api=api)
            self.assertTrue(res.accepted)
            self.assertEqual(res.backend, "dwm")
            self.assertEqual(res.readback, expected)
            self.assertEqual(res.code, 0)
            self.assertEqual(api.margins[hwnd], (-1, -1, -1, -1))
            self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)], 1)
            self.assertEqual(api.wca_state[hwnd][0], ACCENT_STATE.ACCENT_DISABLED.value)

        # Solid sets NONE=1 (never AUTO=0), clears margins to (0,0,0,0), preserves dark title=1
        res_solid = apply_backdrop(hwnd, "solid", dark=False, api=api)
        self.assertTrue(res_solid.accepted)
        self.assertEqual(res_solid.backend, "dwm")
        self.assertEqual(res_solid.readback, DWMSBT_NONE)
        self.assertEqual(res_solid.code, 0)
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_SYSTEMBACKDROP_TYPE)], DWMSBT_NONE)
        self.assertEqual(api.margins[hwnd], (0, 0, 0, 0))
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)], 1)

    def test_fault_extend_frame_rolls_back(self):
        api = FakeBackdropApi(build=22621)
        hwnd = 1002
        api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)] = 1

        # Fail only the (-1,-1,-1,-1) call, allow rollback (0,0,0,0) to succeed
        api.fail_extend_hr = lambda h, m: E_INVALIDARG if m == (-1, -1, -1, -1) else 0
        res = apply_backdrop(hwnd, "mica", dark=False, api=api)
        self.assertFalse(res.accepted)
        self.assertEqual(res.code, E_INVALIDARG)
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_SYSTEMBACKDROP_TYPE)], DWMSBT_NONE)
        self.assertEqual(api.margins[hwnd], (0, 0, 0, 0))
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)], 1)

    def test_fault_set_backdrop_hresult_rolls_back_all_writes(self):
        api = FakeBackdropApi(build=22621)
        hwnd = 1003
        api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)] = 1

        # Fail setting attr 38 to non-NONE, allow rollback NONE=1
        api.fail_set_attr_hr[DWMWA_SYSTEMBACKDROP_TYPE] = (
            lambda h, a, v: E_INVALIDARG if v != DWMSBT_NONE else 0
        )
        res = apply_backdrop(hwnd, "acrylic", dark=False, api=api)
        self.assertFalse(res.accepted)
        self.assertEqual(res.code, E_INVALIDARG)
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_SYSTEMBACKDROP_TYPE)], DWMSBT_NONE)
        self.assertEqual(api.margins[hwnd], (0, 0, 0, 0))
        # Independent dark title bar restored!
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)], 1)

    def test_fault_readback_mismatch_must_rollback(self):
        api = FakeBackdropApi(build=22621)
        hwnd = 1004
        api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)] = 1
        # Simulate OS silently keeping attr 38 = 0 (AUTO) despite S_OK on Set
        api.override_readback[DWMWA_SYSTEMBACKDROP_TYPE] = [(0, 0)]

        res = apply_backdrop(hwnd, "mica", dark=False, api=api)
        self.assertFalse(res.accepted)
        self.assertEqual(res.readback, 0)
        self.assertEqual(res.code, E_FAIL)
        self.assertIn("mismatch", res.reason)
        # Verify rollback explicitly wrote DWMSBT_NONE (1), cleared margins, and restored dark title
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_SYSTEMBACKDROP_TYPE)], DWMSBT_NONE)
        self.assertEqual(api.margins[hwnd], (0, 0, 0, 0))
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)], 1)

    def test_fault_get_attribute_error_must_rollback(self):
        api = FakeBackdropApi(build=22621)
        hwnd = 1005
        api.fail_get_attr_hr[DWMWA_SYSTEMBACKDROP_TYPE] = E_FAIL

        res = apply_backdrop(hwnd, "mica_alt", dark=True, api=api)
        self.assertFalse(res.accepted)
        self.assertIsNone(res.readback)
        self.assertEqual(res.code, E_FAIL)
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_SYSTEMBACKDROP_TYPE)], DWMSBT_NONE)
        self.assertEqual(api.margins[hwnd], (0, 0, 0, 0))

    def test_fault_solid_readback_mismatch_reports_failure(self):
        api = FakeBackdropApi(build=22621)
        hwnd = 1006
        api.override_readback[DWMWA_SYSTEMBACKDROP_TYPE] = [(0, DWMSBT_MAINWINDOW)]

        res = apply_backdrop(hwnd, "solid", api=api)
        self.assertFalse(res.accepted)
        self.assertEqual(res.readback, DWMSBT_MAINWINDOW)
        self.assertNotEqual(res.code, 0)

    def test_fault_wca_clear_blocks_dwm_mutual_exclusion(self):
        api = FakeBackdropApi(build=22621)
        hwnd = 1007
        fx = WindowsWindowEffect(None, backdrop_api=api)
        self.assertTrue(fx.setAcrylicEffect(hwnd).accepted)

        # Inject WCA failure when clearing WCA before DWM Mica
        api.fail_wca = (False, 5)
        res = apply_backdrop(hwnd, "mica", api=api)
        self.assertFalse(res.accepted)
        self.assertEqual(res.code, 5)
        # DWM attr 38 must NOT have been set to MAINWINDOW while WCA remained active
        self.assertNotEqual(api.dwm_attrs.get((hwnd, DWMWA_SYSTEMBACKDROP_TYPE)), DWMSBT_MAINWINDOW)

    def test_fault_wca_acrylic_returns_false_rolls_back(self):
        api = FakeBackdropApi(build=22621)
        hwnd = 1008
        fx = WindowsWindowEffect(None, backdrop_api=api)
        api.fail_wca = lambda h, st: (False, 87) if st == ACCENT_STATE.ACCENT_ENABLE_ACRYLICBLURBEHIND.value else (True, 0)

        res = fx.setAcrylicEffect(hwnd)
        self.assertFalse(res.accepted)
        self.assertEqual(res.code, 87)
        self.assertIn("rolled back", res.reason)
        self.assertEqual(api.wca_state[hwnd][0], ACCENT_STATE.ACCENT_DISABLED.value)

    def test_fault_rollback_failure_diagnostics(self):
        # 1) DWM readback mismatch AND rollback itself fails on attr 38, margins, and dark restore
        api = FakeBackdropApi(build=22621)
        hwnd = 1010
        api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)] = 1
        api.override_readback[DWMWA_SYSTEMBACKDROP_TYPE] = [(0, 0)]
        api.fail_set_attr_hr[DWMWA_SYSTEMBACKDROP_TYPE] = (
            lambda h, a, v: E_HANDLE if v == DWMSBT_NONE else 0
        )
        api.fail_set_attr_hr[DWMWA_USE_IMMERSIVE_DARK_MODE] = (
            lambda h, a, v: E_INVALIDARG if v == 1 else 0
        )
        api.fail_extend_hr = lambda h, m: E_FAIL if m == (0, 0, 0, 0) else 0

        res = apply_backdrop(hwnd, "mica", dark=False, api=api)
        self.assertFalse(res.accepted)
        self.assertEqual(res.code, E_FAIL)
        self.assertIn("rollback incomplete", res.reason)
        self.assertIn("attr38=NONE failed", res.reason)
        self.assertIn("margins restore failed", res.reason)
        self.assertIn("dark_mode restore failed", res.reason)
        # Because margin rollback failed, state must not falsely claim margins were cleared
        state = api._backdrop_state_store.get(hwnd)
        self.assertTrue(state.backdrop_extended_margins)

        # 2) WCA acrylic fails AND rollback WCA disable also fails
        api2 = FakeBackdropApi(build=22621)
        hwnd2 = 1011
        fx2 = WindowsWindowEffect(None, backdrop_api=api2)
        api2.fail_wca = (False, 5)
        res2 = fx2.setAcrylicEffect(hwnd2)
        self.assertFalse(res2.accepted)
        self.assertEqual(res2.code, 5)
        self.assertIn("rollback incomplete", res2.reason)
        self.assertIn("WCA disable failed", res2.reason)

    def test_composition_disabled_returns_solid_fallback(self):
        api = FakeBackdropApi(build=22621, composition_enabled=False)
        hwnd = 1009
        res_mica = apply_backdrop(hwnd, "mica", api=api)
        self.assertFalse(res_mica.accepted)
        self.assertEqual(res_mica.backend, "solid")
        self.assertEqual(res_mica.code, DWM_E_COMPOSITIONDISABLED)

        res_solid = apply_backdrop(hwnd, "solid", api=api)
        self.assertTrue(res_solid.accepted)
        self.assertEqual(res_solid.backend, "solid")


class TestVersionGatingMutualExclusionAndIsolation(unittest.TestCase):
    def test_older_windows_new_api_defaults_to_solid(self):
        for build in (19045, 22000, 22523, 22620):
            api = FakeBackdropApi(build=build)
            hwnd = 2000 + build
            for mode in ("mica", "mica_alt", "acrylic"):
                res = apply_backdrop(hwnd, mode, api=api)
                self.assertFalse(res.accepted, f"build={build} mode={mode}")
                self.assertEqual(res.backend, "solid")
                self.assertIsNone(res.readback)
                self.assertNotIn((hwnd, DWMWA_SYSTEMBACKDROP_TYPE), api.dwm_attrs)

            res_solid = apply_backdrop(hwnd, "solid", api=api)
            self.assertTrue(res_solid.accepted)
            self.assertEqual(res_solid.backend, "solid")

    def test_non_windows_platform_defaults_to_solid(self):
        for plat in ("linux", "darwin"):
            api = FakeBackdropApi(platform_name=plat, build=0, win10_or_greater=False)
            self.assertFalse(apply_backdrop(10, "mica", api=api).accepted)
            res_solid = apply_backdrop(10, "solid", api=api)
            self.assertTrue(res_solid.accepted)
            self.assertEqual(res_solid.backend, "solid")

    def test_legacy_win11_22000_mica_and_wca_mutual_exclusion(self):
        api = FakeBackdropApi(build=22000)
        hwnd = 3001
        fx = WindowsWindowEffect(None, backdrop_api=api)

        # Legacy Mica uses attr 1029 (never attr 38, never WCA host backdrop!)
        res_mica = fx.setMicaEffect(hwnd, isDarkMode=True)
        self.assertTrue(res_mica.accepted)
        self.assertEqual(res_mica.backend, "legacy_mica")
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_MICA_EFFECT_LEGACY)], 1)
        self.assertNotIn((hwnd, DWMWA_SYSTEMBACKDROP_TYPE), api.dwm_attrs)
        self.assertEqual(api.wca_state[hwnd][0], ACCENT_STATE.ACCENT_DISABLED.value)
        self.assertEqual(api.margins[hwnd], (-1, -1, -1, -1))

        # Switching to WCA acrylic clears attr 1029 -> 0 and clears margins first!
        res_acr = fx.setAcrylicEffect(hwnd, gradientColor="202020AA")
        self.assertTrue(res_acr.accepted)
        self.assertEqual(res_acr.backend, "wca")
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_MICA_EFFECT_LEGACY)], 0)
        self.assertEqual(api.margins[hwnd], (0, 0, 0, 0))
        self.assertEqual(api.wca_state[hwnd][0], ACCENT_STATE.ACCENT_ENABLE_ACRYLICBLURBEHIND.value)

        # Unified cleanup clears WCA and keeps dark title
        res_clr = fx.removeBackgroundEffect(hwnd)
        self.assertTrue(res_clr.accepted)
        self.assertEqual(api.wca_state[hwnd][0], ACCENT_STATE.ACCENT_DISABLED.value)
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)], 1)

        # Fault in attr 1029 rolls back margins and dark mode
        api.fail_set_attr_hr[DWMWA_MICA_EFFECT_LEGACY] = lambda h, a, v: E_FAIL if v == 1 else 0
        res_fail = fx.setMicaEffect(hwnd, isDarkMode=False)
        self.assertFalse(res_fail.accepted)
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_MICA_EFFECT_LEGACY)], 0)
        self.assertEqual(api.margins[hwnd], (0, 0, 0, 0))
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)], 1)

    def test_win10_legacy_mica_warns_and_acrylic_works(self):
        api = FakeBackdropApi(build=19045, win10_or_greater=True)
        hwnd = 3002
        fx = WindowsWindowEffect(None, backdrop_api=api)

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            res_mica = fx.setMicaEffect(hwnd)
            self.assertFalse(res_mica.accepted)
            self.assertTrue(any("Win11" in str(item.message) for item in w))

        res_acr = fx.setAcrylicEffect(hwnd, gradientColor="106EBE99")
        self.assertTrue(res_acr.accepted)
        self.assertEqual(api.wca_state[hwnd][2], 0x99BE6E10)

    def test_independent_shadow_and_dark_title_preserved(self):
        api = FakeBackdropApi(build=22621)
        hwnd = 4001
        fx = WindowsWindowEffect(None, backdrop_api=api)

        # Enable independent shadow and dark title bar
        self.assertTrue(fx.addShadowEffect(hwnd).accepted)
        self.assertTrue(set_dark_title_bar(hwnd, True, api=api).accepted)
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_NCRENDERING_POLICY)], DWMNCRENDERINGPOLICY.DWMNCRP_ENABLED.value)
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)], 1)

        # Apply Mica -> Solid -> WCA -> removeBackgroundEffect: shadow & dark title stay intact!
        self.assertTrue(apply_backdrop(hwnd, "mica", dark=True, api=api).accepted)
        self.assertTrue(apply_backdrop(hwnd, "solid", api=api).accepted)
        self.assertEqual(api.margins[hwnd], (-1, -1, -1, -1))
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_NCRENDERING_POLICY)], DWMNCRENDERINGPOLICY.DWMNCRP_ENABLED.value)
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)], 1)

        self.assertTrue(fx.setAcrylicEffect(hwnd).accepted)
        self.assertTrue(fx.removeBackgroundEffect(hwnd).accepted)
        self.assertEqual(api.margins[hwnd], (-1, -1, -1, -1))
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)], 1)

        # Explicitly removing shadow disables NCRP and clears margins to (0,0,0,0)
        self.assertTrue(fx.removeShadowEffect(hwnd).accepted)
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_NCRENDERING_POLICY)], DWMNCRENDERINGPOLICY.DWMNCRP_DISABLED.value)
        self.assertEqual(api.margins[hwnd], (0, 0, 0, 0))
        # Dark title still untouched!
        self.assertEqual(api.dwm_attrs[(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE)], 1)

    def test_cross_hwnd_state_isolation(self):
        api = FakeBackdropApi(build=22621)
        hwnd_a = 5001
        hwnd_b = 5002
        # Share the exact same WindowsWindowEffect instance across two HWNDs
        fx = WindowsWindowEffect(None, backdrop_api=api)

        fx.addShadowEffect(hwnd_a)
        self.assertTrue(fx.setMicaEffect(hwnd_a, isDarkMode=True).accepted)
        self.assertTrue(fx.setAcrylicEffect(hwnd_b, gradientColor="AABBCC80").accepted)

        # Clearing hwnd_a preserves hwnd_a shadow, does not touch hwnd_b WCA
        self.assertTrue(fx.removeBackgroundEffect(hwnd_a).accepted)
        self.assertEqual(api.margins[hwnd_a], (-1, -1, -1, -1))
        self.assertEqual(api.wca_state[hwnd_b][0], ACCENT_STATE.ACCENT_ENABLE_ACRYLICBLURBEHIND.value)
        self.assertEqual(api.wca_state[hwnd_b][2], 0x80CCBBAA)

        # hwnd_b never had shadow: Mica -> Solid clears hwnd_b margins to (0,0,0,0)
        self.assertTrue(apply_backdrop(hwnd_b, "mica", api=api).accepted)
        self.assertTrue(apply_backdrop(hwnd_b, "solid", api=api).accepted)
        self.assertEqual(api.margins[hwnd_b], (0, 0, 0, 0))
        # hwnd_a shadow state unaffected
        self.assertEqual(api.margins[hwnd_a], (-1, -1, -1, -1))


@unittest.skipUnless(
    sys.platform == "win32" and sys.getwindowsversion().build >= 22621,
    "Requires real Windows 11 Build >= 22621",
)
class TestRealWindowsHwndVerification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _get_qapp()

    def _raw_read_dwm_attr(self, hwnd: int, attr: int):
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        fn = dwmapi.DwmGetWindowAttribute
        fn.argtypes = [HWND, ctypes.wintypes.DWORD, ctypes.wintypes.LPVOID, ctypes.wintypes.DWORD]
        fn.restype = ctypes.wintypes.LONG
        val = ctypes.c_int(-999)
        hr = int(fn(HWND(hwnd), attr, ctypes.byref(val), ctypes.sizeof(val)))
        return hr, int(val.value)

    def test_frameless_window_has_no_implicit_material_and_acrylic_window_retained(self):
        calls = []
        monitored = ("setMicaEffect", "setAcrylicEffect", "setAeroEffect", "enableBlurBehindWindow")
        originals = {name: getattr(WindowsWindowEffect, name) for name in monitored}
        try:
            for name, fn in originals.items():
                def make_wrap(n, orig):
                    def wrapped(self_fx, *a, **kw):
                        calls.append(n)
                        return orig(self_fx, *a, **kw)
                    return wrapped
                setattr(WindowsWindowEffect, name, make_wrap(name, fn))

            for cls in (FramelessWindow, FramelessMainWindow, FramelessDialog):
                calls.clear()
                fw = cls()
                fw.setAttribute(Qt.WA_DontShowOnScreen, True)
                fw.show()
                self.app.processEvents()
                try:
                    self.assertEqual(calls, [], f"{cls.__name__} applied implicit material: {calls}")
                    self.assertFalse(fw.testAttribute(Qt.WA_TranslucentBackground))
                    hr, val = self._raw_read_dwm_attr(int(fw.winId()), DWMWA_SYSTEMBACKDROP_TYPE)
                    self.assertEqual(hr, 0)
                    self.assertEqual(val, 0)
                finally:
                    fw.close()

            calls.clear()
            aw = AcrylicWindow()
            aw.setAttribute(Qt.WA_DontShowOnScreen, True)
            aw.show()
            self.app.processEvents()
            try:
                # AcrylicWindow is retained and applies acrylic cleanly once (not duplicated)
                self.assertEqual(calls.count("setAcrylicEffect"), 1)
                self.assertEqual(calls.count("enableBlurBehindWindow"), 1)
                res_clr = aw.windowEffect.removeBackgroundEffect(aw.winId())
                self.assertTrue(res_clr.accepted)
                self.assertEqual(res_clr.readback, DWMSBT_NONE)
            finally:
                aw.close()
        finally:
            for name, fn in originals.items():
                setattr(WindowsWindowEffect, name, fn)

    def test_real_hwnd_50_cycles_four_modes_readback_and_legacy_switching(self):
        # Verify both FramelessWindow (with shadow) and plain QWidget (without shadow)
        for label, factory in (("FramelessWindow", FramelessWindow), ("QWidget", QWidget)):
            win = factory()
            win.setAttribute(Qt.WA_DontShowOnScreen, True)
            win.show()
            self.app.processEvents()
            hwnd = int(win.winId())
            fx = WindowsWindowEffect(win)
            try:
                # 50 cycles x 4 modes = 200 real DWM set + readback checks per window
                sequence = (
                    ("mica", DWMSBT_MAINWINDOW),
                    ("mica_alt", DWMSBT_TABBEDWINDOW),
                    ("acrylic", DWMSBT_TRANSIENTWINDOW),
                    ("solid", DWMSBT_NONE),
                )
                for cycle in range(50):
                    dark = bool(cycle % 2)
                    for mode, expected in sequence:
                        res = apply_backdrop(hwnd, mode, dark=dark)
                        self.assertTrue(
                            res.accepted,
                            f"{label} cycle={cycle} mode={mode} failed: {res}",
                        )
                        self.assertEqual(res.backend, "dwm")
                        self.assertEqual(res.code, 0)
                        self.assertEqual(res.readback, expected)

                        hr, raw_val = self._raw_read_dwm_attr(hwnd, DWMWA_SYSTEMBACKDROP_TYPE)
                        self.assertEqual(hr, 0)
                        self.assertEqual(raw_val, expected)

                # Independent dark title bar preserved across solid / WCA / removeBackgroundEffect
                dark_res = set_dark_title_bar(hwnd, True)
                self.assertTrue(dark_res.accepted)
                self.assertEqual(dark_res.readback, 1)

                # Legacy API switching & unified cleanup verification (multiple rounds)
                for _ in range(5):
                    r_mica = fx.setMicaEffect(hwnd, isDarkMode=False, isAlt=False)
                    self.assertTrue(r_mica.accepted)
                    self.assertEqual(r_mica.readback, DWMSBT_MAINWINDOW)
                    self.assertEqual(self._raw_read_dwm_attr(hwnd, DWMWA_SYSTEMBACKDROP_TYPE), (0, DWMSBT_MAINWINDOW))

                    r_alt = fx.setMicaEffect(hwnd, isDarkMode=True, isAlt=True)
                    self.assertTrue(r_alt.accepted)
                    self.assertEqual(r_alt.readback, DWMSBT_TABBEDWINDOW)
                    self.assertEqual(self._raw_read_dwm_attr(hwnd, DWMWA_SYSTEMBACKDROP_TYPE), (0, DWMSBT_TABBEDWINDOW))

                    # Legacy WCA acrylic must clear DWM 38 -> NONE(1) first
                    r_acr = fx.setAcrylicEffect(hwnd, gradientColor="20202099")
                    self.assertTrue(r_acr.accepted)
                    self.assertEqual(r_acr.backend, "wca")
                    self.assertEqual(r_acr.readback, DWMSBT_NONE)
                    self.assertEqual(self._raw_read_dwm_attr(hwnd, DWMWA_SYSTEMBACKDROP_TYPE), (0, DWMSBT_NONE))

                    # Legacy WCA aero must keep DWM 38 == NONE(1)
                    r_aero = fx.setAeroEffect(hwnd)
                    self.assertTrue(r_aero.accepted)
                    self.assertEqual(r_aero.backend, "wca")
                    self.assertEqual(self._raw_read_dwm_attr(hwnd, DWMWA_SYSTEMBACKDROP_TYPE), (0, DWMSBT_NONE))

                    # Switch back to new API acrylic (3) then unified removeBackgroundEffect -> NONE(1)
                    r_new_acr = apply_backdrop(hwnd, "acrylic", dark=True)
                    self.assertTrue(r_new_acr.accepted)
                    self.assertEqual(r_new_acr.readback, DWMSBT_TRANSIENTWINDOW)

                    r_clr = fx.removeBackgroundEffect(hwnd)
                    self.assertTrue(r_clr.accepted)
                    self.assertEqual(r_clr.readback, DWMSBT_NONE)
                    self.assertEqual(self._raw_read_dwm_attr(hwnd, DWMWA_SYSTEMBACKDROP_TYPE), (0, DWMSBT_NONE))
                    # Dark title bar stayed 1 after removeBackgroundEffect!
                    self.assertEqual(self._raw_read_dwm_attr(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE), (0, 1))
            finally:
                bd.forget_hwnd(hwnd)
                win.close()

    def test_real_two_hwnds_independent(self):
        w1 = FramelessWindow()
        w2 = FramelessWindow()
        for w in (w1, w2):
            w.setAttribute(Qt.WA_DontShowOnScreen, True)
            w.show()
        self.app.processEvents()
        h1, h2 = int(w1.winId()), int(w2.winId())
        try:
            self.assertEqual(apply_backdrop(h1, "mica", dark=False).readback, DWMSBT_MAINWINDOW)
            self.assertEqual(apply_backdrop(h2, "acrylic", dark=True).readback, DWMSBT_TRANSIENTWINDOW)

            # Clear w1 only: w2 must remain acrylic (3) and dark (1)
            self.assertEqual(clear_backdrop(h1).readback, DWMSBT_NONE)
            self.assertEqual(read_system_backdrop(h1), (0, DWMSBT_NONE))
            self.assertEqual(read_system_backdrop(h2), (0, DWMSBT_TRANSIENTWINDOW))
            self.assertEqual(self._raw_read_dwm_attr(h2, DWMWA_USE_IMMERSIVE_DARK_MODE), (0, 1))
        finally:
            bd.forget_hwnd(h1)
            bd.forget_hwnd(h2)
            w1.close()
            w2.close()

    def test_real_wm_ncdestroy_releases_hwnd_state_cache(self):
        # Verify both FramelessWindow (nativeEvent WM_NCDESTROY) and plain QWidget (QAbstractNativeEventFilter)
        for factory in (FramelessWindow, QWidget):
            w = factory()
            w.setAttribute(Qt.WA_DontShowOnScreen, True)
            w.show()
            self.app.processEvents()
            hwnd = int(w.winId())
            self.assertTrue(apply_backdrop(hwnd, "mica").accepted)
            self.assertIsNotNone(bd._DEFAULT_STATE_STORE.get(hwnd))

            # Destroying native window fires WM_NCDESTROY and must immediately evict cached state
            w.close()
            w.deleteLater()
            self.app.processEvents()
            # Ensure native handle teardown runs synchronously
            if bd._DEFAULT_STATE_STORE.get(hwnd) is not None:
                w.destroy()
                self.app.processEvents()
            self.assertIsNone(
                bd._DEFAULT_STATE_STORE.get(hwnd),
                f"{factory.__name__} hwnd state was not released on WM_NCDESTROY",
            )

        # Verify simulated HWND reuse after WM_NCDESTROY does not inherit stale shadow state
        api = FakeBackdropApi(build=22621)
        reused_hwnd = 6001
        fx = WindowsWindowEffect(None, backdrop_api=api)
        self.assertTrue(fx.addShadowEffect(reused_hwnd).accepted)
        self.assertTrue(apply_backdrop(reused_hwnd, "mica", api=api).accepted)
        bd.forget_hwnd(reused_hwnd, api=api)
        # Reused HWND now belongs to a new window without shadow -> solid clears margins to (0,0,0,0)
        self.assertTrue(apply_backdrop(reused_hwnd, "mica", api=api).accepted)
        self.assertTrue(apply_backdrop(reused_hwnd, "solid", api=api).accepted)
        self.assertEqual(api.margins[reused_hwnd], (0, 0, 0, 0))


if __name__ == "__main__":
    print("qframelesswindow_liber.__file__ =", qframelesswindow_liber.__file__)
    unittest.main(verbosity=2)
