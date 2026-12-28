# coding:utf-8
from dataclasses import dataclass
import ctypes
from ctypes import POINTER, WinDLL, addressof, byref, c_int, sizeof
from ctypes.wintypes import BOOL, DWORD, HWND, LONG, LPCVOID, LPVOID, MSG
import sys
import threading
from typing import Dict, Optional, Tuple

from .c_structures import (
    ACCENT_POLICY,
    ACCENT_STATE,
    DWMNCRENDERINGPOLICY,
    DWM_BLURBEHIND,
    DWM_SYSTEMBACKDROP_TYPE,
    DWMWINDOWATTRIBUTE,
    MARGINS,
    WINDOWCOMPOSITIONATTRIB,
    WINDOWCOMPOSITIONATTRIBDATA_PTR,
)

DWMWA_NCRENDERING_POLICY = DWMWINDOWATTRIBUTE.DWMWA_NCRENDERING_POLICY.value
DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1 = (
    DWMWINDOWATTRIBUTE.DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1.value
)
DWMWA_USE_IMMERSIVE_DARK_MODE = DWMWINDOWATTRIBUTE.DWMWA_USE_IMMERSIVE_DARK_MODE.value
DWMWA_BORDER_COLOR = DWMWINDOWATTRIBUTE.DWMWA_BORDER_COLOR.value
DWMWA_SYSTEMBACKDROP_TYPE = DWMWINDOWATTRIBUTE.DWMWA_SYSTEMBACKDROP_TYPE.value
DWMWA_MICA_EFFECT_LEGACY = DWMWINDOWATTRIBUTE.DWMWA_MICA_EFFECT.value

DWMSBT_AUTO = DWM_SYSTEMBACKDROP_TYPE.DWMSBT_AUTO.value
DWMSBT_NONE = DWM_SYSTEMBACKDROP_TYPE.DWMSBT_NONE.value
DWMSBT_MAINWINDOW = DWM_SYSTEMBACKDROP_TYPE.DWMSBT_MAINWINDOW.value
DWMSBT_TRANSIENTWINDOW = DWM_SYSTEMBACKDROP_TYPE.DWMSBT_TRANSIENTWINDOW.value
DWMSBT_TABBEDWINDOW = DWM_SYSTEMBACKDROP_TYPE.DWMSBT_TABBEDWINDOW.value

WM_NCDESTROY = 0x0082

DWM_SYSTEMBACKDROP_MIN_BUILD = 22621
WIN11_MIN_BUILD = 22000
WIN10_DARK_TITLE_MIN_BUILD = 17763
WIN10_20H1_MIN_BUILD = 19041

S_OK = 0
E_FAIL = -2147467259  # 0x80004005
E_HANDLE = -2147024890  # 0x80070006
E_INVALIDARG = -2147024809  # 0x80070057
DWM_E_COMPOSITIONDISABLED = -2144980991  # 0x80263001

MODE_SOLID = "solid"
MODE_MICA = "mica"
MODE_MICA_ALT = "mica_alt"
MODE_ACRYLIC = "acrylic"

MODE_TO_DWMSBT = {
    MODE_SOLID: DWMSBT_NONE,
    MODE_MICA: DWMSBT_MAINWINDOW,
    MODE_MICA_ALT: DWMSBT_TABBEDWINDOW,
    MODE_ACRYLIC: DWMSBT_TRANSIENTWINDOW,
}

_ZERO_MARGINS = (0, 0, 0, 0)
_SHEET_OF_GLASS_MARGINS = (-1, -1, -1, -1)
_MAX_TRACKED_HWNDS_BEFORE_PRUNE = 64


@dataclass(frozen=True)
class BackdropResult:
    """ Structured native backdrop result returned by backdrop operations. """

    accepted: bool
    backend: str
    readback: Optional[int]
    reason: str
    code: int


@dataclass
class _HwndBackdropState:
    active_backend: str = "none"
    active_mode: str = MODE_SOLID
    backdrop_extended_margins: bool = False
    shadow_enabled: bool = False
    shadow_margins: Optional[Tuple[int, int, int, int]] = None
    legacy_mica_applied: bool = False
    wca_applied: bool = False
    dwm_backdrop_applied: bool = False


class _HwndStateStore:
    """ Thread-safe per-HWND state registry with WM_NCDESTROY release and dead-HWND pruning. """

    def __init__(self):
        self._lock = threading.Lock()
        self._states: Dict[int, _HwndBackdropState] = {}

    def get_or_create(self, hwnd: int, api) -> _HwndBackdropState:
        with self._lock:
            if len(self._states) >= _MAX_TRACKED_HWNDS_BEFORE_PRUNE:
                dead = [h for h in self._states if h != hwnd and not api.is_window(h)]
                for h in dead:
                    self._states.pop(h, None)
            state = self._states.get(hwnd)
            if state is None:
                state = _HwndBackdropState()
                self._states[hwnd] = state
            return state

    def get(self, hwnd: int) -> Optional[_HwndBackdropState]:
        with self._lock:
            return self._states.get(hwnd)

    def remove(self, hwnd: int) -> None:
        with self._lock:
            self._states.pop(hwnd, None)

    def clear(self) -> None:
        with self._lock:
            self._states.clear()


_DESTROY_FILTER_LOCK = threading.Lock()
_DESTROY_FILTER_INSTANCE = None
_DESTROY_FILTER_APP = None


def _ensure_qt_ncdestroy_filter(store: _HwndStateStore) -> None:
    """ Install a lightweight QAbstractNativeEventFilter once per QCoreApplication to catch WM_NCDESTROY. """
    global _DESTROY_FILTER_INSTANCE, _DESTROY_FILTER_APP
    if sys.platform != "win32":
        return
    try:
        from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication
    except Exception:
        return

    app = QCoreApplication.instance()
    if app is None:
        return

    with _DESTROY_FILTER_LOCK:
        if _DESTROY_FILTER_APP is app and _DESTROY_FILTER_INSTANCE is not None:
            return

        class _NcDestroyFilter(QAbstractNativeEventFilter):
            def __init__(self, state_store: _HwndStateStore):
                super().__init__()
                self._store = state_store

            def nativeEventFilter(self, eventType, message):
                if eventType == b"windows_generic_MSG":
                    try:
                        msg = MSG.from_address(int(message))
                        if msg.message == WM_NCDESTROY and msg.hWnd:
                            self._store.remove(int(msg.hWnd))
                    except Exception:
                        pass
                return False, 0

        flt = _NcDestroyFilter(store)
        app.installNativeEventFilter(flt)
        _DESTROY_FILTER_INSTANCE = flt
        _DESTROY_FILTER_APP = app


class Win32BackdropApi:
    """ Thin ctypes wrapper around private Win32 DWM/WCA WinDLL instances with exact 64-bit signatures. """

    def __init__(self):
        self._loaded = False
        self._lock = threading.Lock()
        self._user32 = None
        self._dwmapi = None
        self.DwmSetWindowAttribute = None
        self.DwmGetWindowAttribute = None
        self.DwmExtendFrameIntoClientArea = None
        self.DwmEnableBlurBehindWindow = None
        self.DwmIsCompositionEnabled = None
        self.SetWindowCompositionAttribute = None
        self.IsWindow = None

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            if sys.platform != "win32":
                raise RuntimeError("Win32BackdropApi is only available on Windows")

            # Dedicated WinDLL instances so argtypes/restype are isolated from windll and legacy wrappers.
            user32 = WinDLL("user32", use_last_error=True)
            dwmapi = WinDLL("dwmapi", use_last_error=True)

            dwm_set = dwmapi.DwmSetWindowAttribute
            dwm_set.argtypes = [HWND, DWORD, LPCVOID, DWORD]
            dwm_set.restype = LONG

            dwm_get = dwmapi.DwmGetWindowAttribute
            dwm_get.argtypes = [HWND, DWORD, LPVOID, DWORD]
            dwm_get.restype = LONG

            dwm_extend = dwmapi.DwmExtendFrameIntoClientArea
            dwm_extend.argtypes = [HWND, POINTER(MARGINS)]
            dwm_extend.restype = LONG

            dwm_blur = dwmapi.DwmEnableBlurBehindWindow
            dwm_blur.argtypes = [HWND, POINTER(DWM_BLURBEHIND)]
            dwm_blur.restype = LONG

            dwm_comp = dwmapi.DwmIsCompositionEnabled
            dwm_comp.argtypes = [POINTER(BOOL)]
            dwm_comp.restype = LONG

            set_wca = user32.SetWindowCompositionAttribute
            set_wca.argtypes = [HWND, POINTER(WINDOWCOMPOSITIONATTRIBDATA_PTR)]
            set_wca.restype = BOOL

            is_window = user32.IsWindow
            is_window.argtypes = [HWND]
            is_window.restype = BOOL

            self._user32 = user32
            self._dwmapi = dwmapi
            self.DwmSetWindowAttribute = dwm_set
            self.DwmGetWindowAttribute = dwm_get
            self.DwmExtendFrameIntoClientArea = dwm_extend
            self.DwmEnableBlurBehindWindow = dwm_blur
            self.DwmIsCompositionEnabled = dwm_comp
            self.SetWindowCompositionAttribute = set_wca
            self.IsWindow = is_window
            self._loaded = True

    def platform(self) -> str:
        return sys.platform

    def windows_build(self) -> int:
        if sys.platform != "win32":
            return 0
        return int(sys.getwindowsversion().build)

    def is_win10_or_greater(self) -> bool:
        if sys.platform != "win32":
            return False
        ver = sys.getwindowsversion()
        return ver.major >= 10

    def is_window(self, hwnd: int) -> bool:
        if hwnd <= 0 or sys.platform != "win32":
            return False
        self._ensure_loaded()
        return bool(self.IsWindow(HWND(hwnd)))

    def is_composition_enabled(self) -> bool:
        if sys.platform != "win32":
            return False
        self._ensure_loaded()
        enabled = BOOL(0)
        hr = int(self.DwmIsCompositionEnabled(byref(enabled)))
        return hr == S_OK and bool(enabled.value)

    def set_dwm_attribute(self, hwnd: int, attribute: int, value: int) -> int:
        self._ensure_loaded()
        attr_val = c_int(int(value))
        return int(
            self.DwmSetWindowAttribute(
                HWND(hwnd),
                DWORD(attribute),
                byref(attr_val),
                DWORD(sizeof(attr_val)),
            )
        )

    def set_dwm_dword_attribute(self, hwnd: int, attribute: int, value: int) -> int:
        self._ensure_loaded()
        attr_val = DWORD(int(value) & 0xFFFFFFFF)
        return int(
            self.DwmSetWindowAttribute(
                HWND(hwnd),
                DWORD(attribute),
                byref(attr_val),
                DWORD(sizeof(attr_val)),
            )
        )

    def get_dwm_attribute(self, hwnd: int, attribute: int) -> Tuple[int, Optional[int]]:
        self._ensure_loaded()
        attr_val = c_int(0)
        hr = int(
            self.DwmGetWindowAttribute(
                HWND(hwnd),
                DWORD(attribute),
                byref(attr_val),
                DWORD(sizeof(attr_val)),
            )
        )
        if hr != S_OK:
            return hr, None
        return hr, int(attr_val.value)

    def extend_frame_into_client_area(
        self, hwnd: int, left: int, right: int, top: int, bottom: int
    ) -> int:
        self._ensure_loaded()
        margins = MARGINS(int(left), int(right), int(top), int(bottom))
        return int(self.DwmExtendFrameIntoClientArea(HWND(hwnd), byref(margins)))

    def enable_blur_behind_window(self, hwnd: int, enable: bool) -> int:
        self._ensure_loaded()
        blur_behind = DWM_BLURBEHIND(1, bool(enable), 0, False)
        return int(self.DwmEnableBlurBehindWindow(HWND(hwnd), byref(blur_behind)))

    def set_wca_accent(
        self,
        hwnd: int,
        accent_state: int,
        *,
        accent_flags: int = 0,
        gradient_color: int = 0,
        animation_id: int = 0,
    ) -> Tuple[bool, int]:
        self._ensure_loaded()
        policy = ACCENT_POLICY()
        policy.AccentState = DWORD(int(accent_state))
        policy.AccentFlags = DWORD(int(accent_flags))
        policy.GradientColor = DWORD(int(gradient_color) & 0xFFFFFFFF)
        policy.AnimationId = DWORD(int(animation_id))

        data = WINDOWCOMPOSITIONATTRIBDATA_PTR()
        data.Attribute = DWORD(WINDOWCOMPOSITIONATTRIB.WCA_ACCENT_POLICY.value)
        data.Data = addressof(policy)
        data.SizeOfData = sizeof(policy)

        ctypes.set_last_error(0)
        ok = bool(self.SetWindowCompositionAttribute(HWND(hwnd), byref(data)))
        err = 0 if ok else int(ctypes.get_last_error() or E_FAIL)
        return ok, err


_DEFAULT_API = Win32BackdropApi()
_DEFAULT_STATE_STORE = _HwndStateStore()


def _resolve_api_and_store(api):
    if api is None:
        _ensure_qt_ncdestroy_filter(_DEFAULT_STATE_STORE)
        return _DEFAULT_API, _DEFAULT_STATE_STORE
    store = getattr(api, "_backdrop_state_store", None)
    if store is None:
        store = _HwndStateStore()
        try:
            setattr(api, "_backdrop_state_store", store)
        except Exception:
            pass
    return api, store


def _parse_hwnd(hwnd) -> Tuple[Optional[int], Optional[BackdropResult]]:
    if isinstance(hwnd, bool):
        return None, BackdropResult(False, "invalid", None, "invalid hwnd: boolean is not allowed", E_INVALIDARG)
    try:
        hwnd_int = int(hwnd)
    except (TypeError, ValueError):
        return None, BackdropResult(False, "invalid", None, "invalid hwnd", E_INVALIDARG)
    if hwnd_int <= 0:
        return None, BackdropResult(False, "invalid", None, "invalid hwnd: must be positive", E_INVALIDARG)
    return hwnd_int, None


def _parse_gradient_color(gradient_color: str) -> Optional[int]:
    if not isinstance(gradient_color, str):
        return None
    raw = gradient_color.strip()
    if raw.startswith("#"):
        raw = raw[1:]
    if len(raw) != 8:
        return None
    try:
        abgr_hex = "".join(raw[i:i + 2] for i in range(6, -1, -2))
        return int(abgr_hex, 16)
    except ValueError:
        return None


def _restore_margins_for_hwnd(api, hwnd_int: int, state: _HwndBackdropState, *, force_clear: bool) -> int:
    """ Clear backdrop-extended margins while preserving independent shadow margins. """
    if state.shadow_enabled and state.shadow_margins is not None:
        if state.backdrop_extended_margins:
            hr = api.extend_frame_into_client_area(hwnd_int, *state.shadow_margins)
            if hr == S_OK:
                state.backdrop_extended_margins = False
            return hr
        return S_OK

    if state.backdrop_extended_margins or force_clear:
        hr = api.extend_frame_into_client_area(hwnd_int, *_ZERO_MARGINS)
        if hr == S_OK:
            state.backdrop_extended_margins = False
        return hr
    return S_OK


def _rollback_backdrop(
    api,
    hwnd_int: int,
    state: _HwndBackdropState,
    *,
    reset_dwm_38: bool = False,
    reset_legacy_1029: bool = False,
    restore_margins: bool = False,
    dark_written: bool = False,
    prev_dark: Optional[int] = None,
) -> str:
    """ Roll back partial backdrop writes, preserving accurate state and reporting rollback failures. """
    failures = []

    if reset_dwm_38:
        hr_bt = api.set_dwm_attribute(hwnd_int, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_NONE)
        if hr_bt == S_OK:
            state.dwm_backdrop_applied = False
        else:
            failures.append(f"attr38=NONE failed (hr={hr_bt})")

    if reset_legacy_1029:
        hr_leg = api.set_dwm_attribute(hwnd_int, DWMWA_MICA_EFFECT_LEGACY, 0)
        if hr_leg == S_OK:
            state.legacy_mica_applied = False
        else:
            failures.append(f"attr1029=0 failed (hr={hr_leg})")

    if restore_margins:
        hr_mg = _restore_margins_for_hwnd(api, hwnd_int, state, force_clear=True)
        if hr_mg != S_OK:
            failures.append(f"margins restore failed (hr={hr_mg})")

    if dark_written and prev_dark is not None:
        hr_dark = api.set_dwm_attribute(hwnd_int, DWMWA_USE_IMMERSIVE_DARK_MODE, prev_dark)
        if hr_dark != S_OK:
            failures.append(f"dark_mode restore failed (hr={hr_dark})")

    if not failures:
        state.active_mode = MODE_SOLID
        return "rolled back"
    return f"rollback incomplete: {'; '.join(failures)}"


def _clear_on_legacy_windows(api, hwnd_int: int, state: _HwndBackdropState, build: int) -> Tuple[bool, str, int]:
    """ Clean up WCA, legacy Mica (1029), and backdrop margins on builds < 22621. """
    errors = []
    first_code = S_OK

    if state.wca_applied or api.is_win10_or_greater():
        wca_ok, wca_err = api.set_wca_accent(hwnd_int, ACCENT_STATE.ACCENT_DISABLED.value)
        if wca_ok:
            state.wca_applied = False
        else:
            errors.append(f"WCA disable failed (code={wca_err})")
            if first_code == S_OK:
                first_code = wca_err or E_FAIL

    if state.legacy_mica_applied:
        hr_leg = api.set_dwm_attribute(hwnd_int, DWMWA_MICA_EFFECT_LEGACY, 0)
        if hr_leg == S_OK:
            state.legacy_mica_applied = False
        else:
            errors.append(f"legacy mica 1029 clear failed (hr={hr_leg})")
            if first_code == S_OK:
                first_code = hr_leg

    if api.is_composition_enabled():
        hr_mg = _restore_margins_for_hwnd(
            api, hwnd_int, state, force_clear=state.backdrop_extended_margins
        )
        if hr_mg != S_OK:
            errors.append(f"margin restore failed (hr={hr_mg})")
            if first_code == S_OK:
                first_code = hr_mg

    if errors:
        return False, "; ".join(errors), first_code

    state.active_backend = "solid"
    state.active_mode = MODE_SOLID
    state.dwm_backdrop_applied = False
    return True, f"solid on windows build {build}", S_OK


def read_system_backdrop(hwnd, *, api=None) -> Tuple[int, Optional[int]]:
    """ Read DWMWA_SYSTEMBACKDROP_TYPE (attribute 38) for an HWND. """
    resolved_api, _ = _resolve_api_and_store(api)
    hwnd_int, err_res = _parse_hwnd(hwnd)
    if err_res is not None:
        return err_res.code, None
    if resolved_api.platform() != "win32":
        return E_FAIL, None
    if not resolved_api.is_window(hwnd_int):
        return E_HANDLE, None
    return resolved_api.get_dwm_attribute(hwnd_int, DWMWA_SYSTEMBACKDROP_TYPE)


def forget_hwnd(hwnd, *, api=None) -> None:
    """ Remove tracked per-HWND state for a destroyed or closed window handle. """
    _, store = _resolve_api_and_store(api)
    hwnd_int, err_res = _parse_hwnd(hwnd)
    if err_res is None and hwnd_int is not None:
        store.remove(hwnd_int)


def register_shadow(
    hwnd,
    margins: Tuple[int, int, int, int] = _SHEET_OF_GLASS_MARGINS,
    *,
    api=None,
) -> BackdropResult:
    """ Enable independent DWM drop shadow and record its margins for the HWND. """
    resolved_api, store = _resolve_api_and_store(api)
    hwnd_int, err_res = _parse_hwnd(hwnd)
    if err_res is not None:
        return err_res
    if resolved_api.platform() != "win32":
        return BackdropResult(False, "solid", None, f"shadow unsupported on {resolved_api.platform()}", S_OK)
    if not resolved_api.is_window(hwnd_int):
        store.remove(hwnd_int)
        return BackdropResult(False, "invalid", None, "invalid or destroyed hwnd", E_HANDLE)
    if not resolved_api.is_composition_enabled():
        return BackdropResult(False, "dwm", None, "dwm composition disabled", DWM_E_COMPOSITIONDISABLED)

    hr_nc = resolved_api.set_dwm_attribute(
        hwnd_int,
        DWMWA_NCRENDERING_POLICY,
        DWMNCRENDERINGPOLICY.DWMNCRP_ENABLED.value,
    )
    if hr_nc != S_OK:
        return BackdropResult(False, "dwm", None, f"DWMNCRP_ENABLED failed (hr={hr_nc})", hr_nc)

    state = store.get_or_create(hwnd_int, resolved_api)
    target_margins = _SHEET_OF_GLASS_MARGINS if state.backdrop_extended_margins else tuple(margins)
    hr_mg = resolved_api.extend_frame_into_client_area(hwnd_int, *target_margins)
    if hr_mg != S_OK:
        return BackdropResult(False, "dwm", None, f"DwmExtendFrameIntoClientArea failed (hr={hr_mg})", hr_mg)

    state.shadow_enabled = True
    state.shadow_margins = tuple(margins)
    return BackdropResult(True, "dwm", None, "dwm shadow enabled", S_OK)


def unregister_shadow(hwnd, *, api=None) -> BackdropResult:
    """ Disable independent DWM drop shadow without disturbing backdrop or dark title. """
    resolved_api, store = _resolve_api_and_store(api)
    hwnd_int, err_res = _parse_hwnd(hwnd)
    if err_res is not None:
        return err_res
    if resolved_api.platform() != "win32":
        return BackdropResult(False, "solid", None, f"shadow unsupported on {resolved_api.platform()}", S_OK)
    if not resolved_api.is_window(hwnd_int):
        store.remove(hwnd_int)
        return BackdropResult(False, "invalid", None, "invalid or destroyed hwnd", E_HANDLE)

    hr_nc = resolved_api.set_dwm_attribute(
        hwnd_int,
        DWMWA_NCRENDERING_POLICY,
        DWMNCRENDERINGPOLICY.DWMNCRP_DISABLED.value,
    )
    if hr_nc != S_OK:
        return BackdropResult(False, "dwm", None, f"DWMNCRP_DISABLED failed (hr={hr_nc})", hr_nc)

    state = store.get_or_create(hwnd_int, resolved_api)
    state.shadow_enabled = False
    state.shadow_margins = None
    if not state.backdrop_extended_margins and resolved_api.is_composition_enabled():
        hr_mg = resolved_api.extend_frame_into_client_area(hwnd_int, *_ZERO_MARGINS)
        if hr_mg != S_OK:
            return BackdropResult(False, "dwm", None, f"margin clear on shadow removal failed (hr={hr_mg})", hr_mg)
    return BackdropResult(True, "dwm", None, "dwm shadow disabled", S_OK)


def set_dark_title_bar(hwnd, enabled: bool, *, api=None) -> BackdropResult:
    """ Independently set DWM immersive dark mode for a window without modifying backdrop or shadow. """
    resolved_api, store = _resolve_api_and_store(api)
    hwnd_int, err_res = _parse_hwnd(hwnd)
    if err_res is not None:
        return err_res
    if resolved_api.platform() != "win32":
        return BackdropResult(False, "solid", None, f"dark title bar unsupported on {resolved_api.platform()}", S_OK)
    if not resolved_api.is_window(hwnd_int):
        store.remove(hwnd_int)
        return BackdropResult(False, "invalid", None, "invalid or destroyed hwnd", E_HANDLE)

    build = resolved_api.windows_build()
    if build < WIN10_DARK_TITLE_MIN_BUILD:
        return BackdropResult(False, "solid", None, f"windows build {build} does not support dark title bar", S_OK)

    attr = DWMWA_USE_IMMERSIVE_DARK_MODE if build >= WIN10_20H1_MIN_BUILD else DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1
    target_val = 1 if enabled else 0
    hr = resolved_api.set_dwm_attribute(hwnd_int, attr, target_val)
    if hr != S_OK:
        return BackdropResult(False, "dwm", None, f"DwmSetWindowAttribute(dark_title={attr}) failed (hr={hr})", hr)

    readback = None
    if build >= WIN11_MIN_BUILD:
        hr_get, val = resolved_api.get_dwm_attribute(hwnd_int, attr)
        if hr_get == S_OK:
            readback = val
            if val != target_val:
                return BackdropResult(
                    False,
                    "dwm",
                    readback,
                    f"dark title readback mismatch: expected {target_val}, got {val}",
                    E_FAIL,
                )
    return BackdropResult(True, "dwm", readback, "dark title bar updated", S_OK)


def apply_backdrop(
    hwnd,
    mode: str,
    *,
    dark: bool = False,
    api=None,
) -> BackdropResult:
    """ Apply a native Windows 11 22621+ system backdrop or clean solid fallback to an HWND.

    Parameters
    ----------
    hwnd : int or voidptr
        Native window handle.
    mode : str
        One of ``'solid'``, ``'mica'``, ``'mica_alt'``, ``'acrylic'``.
    dark : bool, keyword-only
        Whether dark backdrop styling should be requested for non-solid modes.
        Ignored on ``'solid'`` so independent dark title bar settings are preserved.
    """
    resolved_api, store = _resolve_api_and_store(api)

    hwnd_int, err_res = _parse_hwnd(hwnd)
    if err_res is not None:
        return err_res

    if not isinstance(mode, str):
        return BackdropResult(
            False, "invalid", None, f"invalid mode type: {type(mode).__name__}", E_INVALIDARG
        )
    normalized_mode = mode.strip().lower()
    if normalized_mode not in MODE_TO_DWMSBT:
        return BackdropResult(
            False, "invalid", None, f"unsupported backdrop mode: {mode!r}", E_INVALIDARG
        )

    plat = resolved_api.platform()
    if plat != "win32":
        if normalized_mode == MODE_SOLID:
            return BackdropResult(True, "solid", None, f"solid on platform {plat}", S_OK)
        return BackdropResult(
            False, "solid", None, f"backdrop {normalized_mode!r} unsupported on platform {plat}", S_OK
        )

    if not resolved_api.is_window(hwnd_int):
        store.remove(hwnd_int)
        return BackdropResult(False, "invalid", None, "invalid or destroyed hwnd", E_HANDLE)

    state = store.get_or_create(hwnd_int, resolved_api)
    build = resolved_api.windows_build()

    # Older Windows (< 22621): new API defaults to solid after cleaning up any active effect.
    if build < DWM_SYSTEMBACKDROP_MIN_BUILD:
        cleaned, clean_reason, clean_code = _clear_on_legacy_windows(resolved_api, hwnd_int, state, build)
        if normalized_mode == MODE_SOLID:
            return BackdropResult(cleaned, "solid", None, clean_reason, clean_code)
        reason = f"windows build {build} < {DWM_SYSTEMBACKDROP_MIN_BUILD} defaults to solid"
        if not cleaned:
            reason = f"{reason}; cleanup failed: {clean_reason}"
        return BackdropResult(False, "solid", None, reason, clean_code)

    # Windows 11 Build >= 22621: require DWM composition.
    if not resolved_api.is_composition_enabled():
        if state.wca_applied:
            wca_ok, wca_err = resolved_api.set_wca_accent(hwnd_int, ACCENT_STATE.ACCENT_DISABLED.value)
            if wca_ok:
                state.wca_applied = False
            elif normalized_mode == MODE_SOLID:
                return BackdropResult(
                    False, "solid", None, f"dwm composition disabled; WCA clear failed (code={wca_err})", wca_err or E_FAIL
                )
        state.dwm_backdrop_applied = False
        state.backdrop_extended_margins = False
        state.active_backend = "solid"
        state.active_mode = MODE_SOLID
        if normalized_mode == MODE_SOLID:
            return BackdropResult(True, "solid", None, "dwm composition disabled; solid active", S_OK)
        return BackdropResult(
            False, "solid", None, "dwm composition disabled", DWM_E_COMPOSITIONDISABLED
        )

    # Windows 11 Build >= 22621: solid / unified cleanup path.
    if normalized_mode == MODE_SOLID:
        return _apply_dwm_solid(resolved_api, hwnd_int, state)

    # Windows 11 Build >= 22621: mica / mica_alt / acrylic via attribute 38.
    target_backdrop = MODE_TO_DWMSBT[normalized_mode]
    hr_prev_dark, prev_dark = resolved_api.get_dwm_attribute(hwnd_int, DWMWA_USE_IMMERSIVE_DARK_MODE)
    if hr_prev_dark != S_OK:
        prev_dark = None

    def _fail_and_rollback(
        reason: str,
        code: int,
        *,
        readback: Optional[int] = None,
        reset_dwm_38: bool = True,
        restore_margins: bool = True,
        dark_written: bool = False,
    ) -> BackdropResult:
        rb_note = _rollback_backdrop(
            resolved_api,
            hwnd_int,
            state,
            reset_dwm_38=reset_dwm_38,
            restore_margins=restore_margins,
            dark_written=dark_written,
            prev_dark=prev_dark,
        )
        state.active_backend = "dwm"
        return BackdropResult(False, "dwm", readback, f"{reason}; {rb_note}", code)

    # Step 1: Enforce mutual exclusion with WCA and legacy Mica (1029).
    wca_ok, wca_err = resolved_api.set_wca_accent(hwnd_int, ACCENT_STATE.ACCENT_DISABLED.value)
    if not wca_ok:
        return BackdropResult(
            False,
            "dwm",
            None,
            f"failed to clear WCA accent policy before DWM backdrop (code={wca_err})",
            wca_err or E_FAIL,
        )
    state.wca_applied = False

    if state.legacy_mica_applied:
        hr_leg = resolved_api.set_dwm_attribute(hwnd_int, DWMWA_MICA_EFFECT_LEGACY, 0)
        if hr_leg != S_OK:
            return BackdropResult(
                False,
                "dwm",
                None,
                f"failed to clear legacy mica attribute 1029 (hr={hr_leg})",
                hr_leg,
            )
        state.legacy_mica_applied = False

    # Step 2: Extend frame into client area for DWM system backdrop.
    hr_mg = resolved_api.extend_frame_into_client_area(hwnd_int, *_SHEET_OF_GLASS_MARGINS)
    if hr_mg != S_OK:
        return _fail_and_rollback(
            f"DwmExtendFrameIntoClientArea failed (hr={hr_mg})",
            hr_mg,
            dark_written=False,
        )
    state.backdrop_extended_margins = True

    # Step 3: Set dark/light immersive mode for the requested backdrop.
    hr_dark = resolved_api.set_dwm_attribute(
        hwnd_int, DWMWA_USE_IMMERSIVE_DARK_MODE, 1 if dark else 0
    )
    if hr_dark != S_OK:
        return _fail_and_rollback(
            f"DwmSetWindowAttribute(dark_mode) failed (hr={hr_dark})",
            hr_dark,
            dark_written=False,
        )

    # Step 4: Set DWMWA_SYSTEMBACKDROP_TYPE (38).
    hr_bt = resolved_api.set_dwm_attribute(hwnd_int, DWMWA_SYSTEMBACKDROP_TYPE, target_backdrop)
    if hr_bt != S_OK:
        return _fail_and_rollback(
            f"DwmSetWindowAttribute(backdrop={target_backdrop}) failed (hr={hr_bt})",
            hr_bt,
            dark_written=True,
        )

    # Step 5: Read back attribute 38 and rollback on error or mismatch.
    hr_get, readback = resolved_api.get_dwm_attribute(hwnd_int, DWMWA_SYSTEMBACKDROP_TYPE)
    if hr_get != S_OK:
        return _fail_and_rollback(
            f"DwmGetWindowAttribute(backdrop) failed (hr={hr_get})",
            hr_get,
            readback=None,
            dark_written=True,
        )
    if readback != target_backdrop:
        return _fail_and_rollback(
            f"DWM backdrop readback mismatch: expected {target_backdrop}, got {readback}",
            E_FAIL,
            readback=readback,
            dark_written=True,
        )

    state.active_backend = "dwm"
    state.active_mode = normalized_mode
    state.dwm_backdrop_applied = True
    state.backdrop_extended_margins = True
    return BackdropResult(True, "dwm", readback, f"dwm {normalized_mode} applied", S_OK)


def _apply_dwm_solid(api, hwnd_int: int, state: _HwndBackdropState) -> BackdropResult:
    """ Clear WCA, legacy Mica, DWM attribute 38 (-> NONE=1), and backdrop margins on 22621+.

    Preserves independent shadow and independent dark title bar.
    """
    errors = []
    first_code = S_OK

    wca_ok, wca_err = api.set_wca_accent(hwnd_int, ACCENT_STATE.ACCENT_DISABLED.value)
    if wca_ok:
        state.wca_applied = False
    else:
        errors.append(f"WCA disable failed (code={wca_err})")
        if first_code == S_OK:
            first_code = wca_err or E_FAIL

    if state.legacy_mica_applied:
        hr_leg = api.set_dwm_attribute(hwnd_int, DWMWA_MICA_EFFECT_LEGACY, 0)
        if hr_leg == S_OK:
            state.legacy_mica_applied = False
        else:
            errors.append(f"legacy mica 1029 clear failed (hr={hr_leg})")
            if first_code == S_OK:
                first_code = hr_leg

    hr_bt = api.set_dwm_attribute(hwnd_int, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_NONE)
    if hr_bt != S_OK:
        errors.append(f"DwmSetWindowAttribute(DWMSBT_NONE) failed (hr={hr_bt})")
        if first_code == S_OK:
            first_code = hr_bt

    hr_get, readback = api.get_dwm_attribute(hwnd_int, DWMWA_SYSTEMBACKDROP_TYPE)
    if hr_get != S_OK:
        errors.append(f"DwmGetWindowAttribute(backdrop) failed (hr={hr_get})")
        if first_code == S_OK:
            first_code = hr_get
    elif readback != DWMSBT_NONE:
        errors.append(f"DWM solid readback mismatch: expected {DWMSBT_NONE}, got {readback}")
        if first_code == S_OK:
            first_code = E_FAIL
    else:
        state.dwm_backdrop_applied = False

    hr_mg = _restore_margins_for_hwnd(api, hwnd_int, state, force_clear=True)
    if hr_mg != S_OK:
        errors.append(f"margin clear failed (hr={hr_mg})")
        if first_code == S_OK:
            first_code = hr_mg

    if errors:
        return BackdropResult(False, "dwm", readback, "; ".join(errors), first_code)

    state.active_backend = "dwm"
    state.active_mode = MODE_SOLID
    state.dwm_backdrop_applied = False
    state.backdrop_extended_margins = False
    return BackdropResult(True, "dwm", readback, "dwm backdrop cleared to solid", S_OK)


def clear_backdrop(hwnd, *, api=None) -> BackdropResult:
    """ Unified cleanup for all backdrop mechanisms (DWM 38, legacy Mica 1029, WCA, margins). """
    return apply_backdrop(hwnd, MODE_SOLID, dark=False, api=api)


def apply_legacy_mica(hwnd, *, dark: bool = False, api=None) -> BackdropResult:
    """ Legacy Win11 22000-22620 Mica path (attribute 1029), mutually exclusive with WCA. """
    resolved_api, store = _resolve_api_and_store(api)
    hwnd_int, err_res = _parse_hwnd(hwnd)
    if err_res is not None:
        return err_res
    if resolved_api.platform() != "win32":
        return BackdropResult(False, "solid", None, f"legacy mica unsupported on {resolved_api.platform()}", S_OK)
    if not resolved_api.is_window(hwnd_int):
        store.remove(hwnd_int)
        return BackdropResult(False, "invalid", None, "invalid or destroyed hwnd", E_HANDLE)

    build = resolved_api.windows_build()
    if build >= DWM_SYSTEMBACKDROP_MIN_BUILD:
        return apply_backdrop(hwnd_int, MODE_MICA, dark=dark, api=resolved_api)
    if build < WIN11_MIN_BUILD:
        return BackdropResult(False, "solid", None, f"windows build {build} < {WIN11_MIN_BUILD} does not support mica", S_OK)
    if not resolved_api.is_composition_enabled():
        return BackdropResult(False, "solid", None, "dwm composition disabled", DWM_E_COMPOSITIONDISABLED)

    state = store.get_or_create(hwnd_int, resolved_api)

    hr_prev_dark, prev_dark = resolved_api.get_dwm_attribute(hwnd_int, DWMWA_USE_IMMERSIVE_DARK_MODE)
    if hr_prev_dark != S_OK:
        prev_dark = None

    def _fail_legacy(reason: str, code: int, *, reset_1029: bool, dark_written: bool) -> BackdropResult:
        rb_note = _rollback_backdrop(
            resolved_api,
            hwnd_int,
            state,
            reset_legacy_1029=reset_1029,
            restore_margins=True,
            dark_written=dark_written,
            prev_dark=prev_dark,
        )
        return BackdropResult(False, "legacy_mica", None, f"{reason}; {rb_note}", code)

    # Enforce mutual exclusion: disable WCA first and check BOOL.
    wca_ok, wca_err = resolved_api.set_wca_accent(hwnd_int, ACCENT_STATE.ACCENT_DISABLED.value)
    if not wca_ok:
        return BackdropResult(
            False, "legacy_mica", None, f"failed to clear WCA before legacy mica (code={wca_err})", wca_err or E_FAIL
        )
    state.wca_applied = False

    hr_mg = resolved_api.extend_frame_into_client_area(hwnd_int, *_SHEET_OF_GLASS_MARGINS)
    if hr_mg != S_OK:
        return _fail_legacy(
            f"DwmExtendFrameIntoClientArea failed (hr={hr_mg})",
            hr_mg,
            reset_1029=False,
            dark_written=False,
        )
    state.backdrop_extended_margins = True

    hr_dark = resolved_api.set_dwm_attribute(hwnd_int, DWMWA_USE_IMMERSIVE_DARK_MODE, 1 if dark else 0)
    if hr_dark != S_OK:
        return _fail_legacy(
            f"DwmSetWindowAttribute(dark_mode) failed (hr={hr_dark})",
            hr_dark,
            reset_1029=False,
            dark_written=False,
        )

    hr_mica = resolved_api.set_dwm_attribute(hwnd_int, DWMWA_MICA_EFFECT_LEGACY, 1)
    if hr_mica != S_OK:
        return _fail_legacy(
            f"DwmSetWindowAttribute(legacy_mica=1029) failed (hr={hr_mica})",
            hr_mica,
            reset_1029=True,
            dark_written=True,
        )

    state.active_backend = "legacy_mica"
    state.active_mode = MODE_MICA
    state.legacy_mica_applied = True
    state.dwm_backdrop_applied = False
    return BackdropResult(True, "legacy_mica", None, "legacy mica (1029) applied", S_OK)


def _clear_dwm_and_legacy_before_wca(api, hwnd_int: int, state: _HwndBackdropState, build: int) -> Tuple[bool, Optional[int], str, int]:
    """ Clear DWM 38 or legacy Mica 1029 and backdrop margins before enabling WCA. """
    readback = None
    if build >= DWM_SYSTEMBACKDROP_MIN_BUILD and api.is_composition_enabled():
        hr_bt = api.set_dwm_attribute(hwnd_int, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_NONE)
        if hr_bt != S_OK:
            return False, None, f"failed to clear DWM backdrop before WCA (hr={hr_bt})", hr_bt
        hr_get, readback = api.get_dwm_attribute(hwnd_int, DWMWA_SYSTEMBACKDROP_TYPE)
        if hr_get != S_OK:
            return False, None, f"failed to verify DWM backdrop clear before WCA (hr={hr_get})", hr_get
        if readback != DWMSBT_NONE:
            return False, readback, f"DWM backdrop clear readback mismatch before WCA: expected {DWMSBT_NONE}, got {readback}", E_FAIL
        state.dwm_backdrop_applied = False

    if state.legacy_mica_applied:
        hr_leg = api.set_dwm_attribute(hwnd_int, DWMWA_MICA_EFFECT_LEGACY, 0)
        if hr_leg != S_OK:
            return False, readback, f"failed to clear legacy mica 1029 before WCA (hr={hr_leg})", hr_leg
        state.legacy_mica_applied = False

    if api.is_composition_enabled():
        hr_mg = _restore_margins_for_hwnd(api, hwnd_int, state, force_clear=state.backdrop_extended_margins)
        if hr_mg != S_OK:
            return False, readback, f"failed to clear backdrop margins before WCA (hr={hr_mg})", hr_mg

    return True, readback, "", S_OK


def _apply_wca_accent(
    hwnd,
    *,
    accent_state: int,
    mode_label: str,
    accent_flags: int = 0,
    gradient_color: int = 0,
    animation_id: int = 0,
    require_win10: bool = False,
    api=None,
) -> BackdropResult:
    """ Shared WCA application path with DWM/legacy-Mica mutual exclusion and rollback diagnostics. """
    resolved_api, store = _resolve_api_and_store(api)
    hwnd_int, err_res = _parse_hwnd(hwnd)
    if err_res is not None:
        return err_res
    if resolved_api.platform() != "win32":
        return BackdropResult(False, "solid", None, f"wca {mode_label} unsupported on {resolved_api.platform()}", S_OK)
    if require_win10 and not resolved_api.is_win10_or_greater():
        return BackdropResult(False, "solid", None, f"wca {mode_label} requires Windows 10+", S_OK)
    if not resolved_api.is_window(hwnd_int):
        store.remove(hwnd_int)
        return BackdropResult(False, "invalid", None, "invalid or destroyed hwnd", E_HANDLE)

    state = store.get_or_create(hwnd_int, resolved_api)
    build = resolved_api.windows_build()

    ok_pre, readback, pre_reason, pre_code = _clear_dwm_and_legacy_before_wca(
        resolved_api, hwnd_int, state, build
    )
    if not ok_pre:
        return BackdropResult(False, "wca", readback, pre_reason, pre_code)

    wca_ok, wca_err = resolved_api.set_wca_accent(
        hwnd_int,
        accent_state,
        accent_flags=accent_flags,
        gradient_color=gradient_color,
        animation_id=animation_id,
    )
    if not wca_ok:
        rb_ok, rb_err = resolved_api.set_wca_accent(hwnd_int, ACCENT_STATE.ACCENT_DISABLED.value)
        if rb_ok:
            state.wca_applied = False
            state.active_mode = MODE_SOLID
            rb_note = "rolled back"
        else:
            rb_note = f"rollback incomplete: WCA disable failed (code={rb_err})"
        state.active_backend = "wca"
        return BackdropResult(
            False,
            "wca",
            readback,
            f"SetWindowCompositionAttribute({mode_label}) failed (code={wca_err}); {rb_note}",
            wca_err or E_FAIL,
        )

    state.active_backend = "wca"
    state.active_mode = mode_label
    state.wca_applied = True
    state.dwm_backdrop_applied = False
    state.legacy_mica_applied = False
    return BackdropResult(True, "wca", readback, f"wca {mode_label} applied", S_OK)


def apply_wca_acrylic(
    hwnd,
    *,
    gradient_color: str = "F2F2F299",
    enable_shadow: bool = True,
    animation_id: int = 0,
    api=None,
) -> BackdropResult:
    """ Legacy WCA acrylic path (Win10+), checking BOOL and enforcing DWM/legacy-Mica mutual exclusion. """
    abgr_color = _parse_gradient_color(gradient_color)
    if abgr_color is None:
        return BackdropResult(
            False, "wca", None, f"invalid gradientColor: {gradient_color!r}", E_INVALIDARG
        )
    accent_flags = (0x20 | 0x40 | 0x80 | 0x100) if enable_shadow else 0
    return _apply_wca_accent(
        hwnd,
        accent_state=ACCENT_STATE.ACCENT_ENABLE_ACRYLICBLURBEHIND.value,
        mode_label=MODE_ACRYLIC,
        accent_flags=accent_flags,
        gradient_color=abgr_color,
        animation_id=int(animation_id),
        require_win10=True,
        api=api,
    )


def apply_wca_aero(hwnd, *, api=None) -> BackdropResult:
    """ Legacy WCA aero blur-behind path, checking BOOL and enforcing DWM/legacy-Mica mutual exclusion. """
    return _apply_wca_accent(
        hwnd,
        accent_state=ACCENT_STATE.ACCENT_ENABLE_BLURBEHIND.value,
        mode_label="aero",
        api=api,
    )


__all__ = [
    "BackdropResult",
    "Win32BackdropApi",
    "WM_NCDESTROY",
    "DWM_SYSTEMBACKDROP_MIN_BUILD",
    "DWMWA_SYSTEMBACKDROP_TYPE",
    "DWMWA_USE_IMMERSIVE_DARK_MODE",
    "DWMWA_MICA_EFFECT_LEGACY",
    "DWMSBT_AUTO",
    "DWMSBT_NONE",
    "DWMSBT_MAINWINDOW",
    "DWMSBT_TRANSIENTWINDOW",
    "DWMSBT_TABBEDWINDOW",
    "MODE_SOLID",
    "MODE_MICA",
    "MODE_MICA_ALT",
    "MODE_ACRYLIC",
    "apply_backdrop",
    "apply_legacy_mica",
    "apply_wca_acrylic",
    "apply_wca_aero",
    "clear_backdrop",
    "read_system_backdrop",
    "register_shadow",
    "unregister_shadow",
    "set_dark_title_bar",
    "forget_hwnd",
]
