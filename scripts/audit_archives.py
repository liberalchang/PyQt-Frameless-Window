# coding:utf-8
"""Strict whitelist auditor for PySide6-Frameless-Kit wheel and sdist archives."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from email.parser import HeaderParser
from pathlib import Path, PurePosixPath
import re
import tarfile
from typing import Iterable, List, Optional, Sequence, Set, Tuple
import zipfile

DEFAULT_NAME = "PySide6-Frameless-Kit"
DEFAULT_VERSION = "1.0.2"
DEFAULT_PACKAGE = "framelesskit"
DEFAULT_LICENSE = "LGPLv3"

ALLOWED_PKG_EXTS = frozenset({".py", ".qrc", ".svg"})
REQUIRED_PKG_FILES = frozenset(
    {
        "__init__.py",
        "_rc/__init__.py",
        "_rc/resource.py",
        "_rc/resource.qrc",
        "_rc/title_bar/close.svg",
        "linux/__init__.py",
        "linux/window_effect.py",
        "mac/__init__.py",
        "mac/window_effect.py",
        "titlebar/__init__.py",
        "titlebar/title_bar_buttons.py",
        "utils/__init__.py",
        "utils/linux_utils.py",
        "utils/mac_utils.py",
        "utils/win32_utils.py",
        "webengine/__init__.py",
        "windows/__init__.py",
        "windows/backdrop.py",
        "windows/c_structures.py",
        "windows/window_effect.py",
    }
)
ALLOWED_DIST_INFO = frozenset({"METADATA", "WHEEL", "RECORD", "LICENSE", "licenses/LICENSE", "top_level.txt"})
REQUIRED_DIST_INFO = frozenset({"METADATA", "WHEEL", "RECORD", "top_level.txt"})
ALLOWED_SDIST_ROOT = frozenset({"LICENSE", "MANIFEST.in", "PKG-INFO", "README.md", "setup.cfg", "setup.py"})
REQUIRED_SDIST_ROOT = frozenset({"LICENSE", "MANIFEST.in", "PKG-INFO", "README.md", "setup.py"})
ALLOWED_EGG_INFO = frozenset({"PKG-INFO", "SOURCES.txt", "dependency_links.txt", "requires.txt", "top_level.txt"})

_MD_LINK_RE = re.compile(r"(!?\[[^\]]*\])\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")


@dataclass
class AuditResult:
    archive: Path
    kind: str
    ok: bool
    errors: List[str] = field(default_factory=list)
    package_files: List[str] = field(default_factory=list)
    top_level_entries: List[str] = field(default_factory=list)

    def format_report(self) -> str:
        lines = [
            f"[{'PASS' if self.ok else 'FAIL'}] {self.kind}: {self.archive} "
            f"(package_files={len(self.package_files)}, top_level={self.top_level_entries})"
        ]
        lines.extend(f"  - {e}" for e in self.errors)
        return "\n".join(lines)


def _norm_dist(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _norm_pep503(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _check_path(raw: str, *, is_dir: bool = False) -> Tuple[Optional[str], Optional[str]]:
    if not raw:
        return None, "Empty archive member path"
    if "\\" in raw:
        return None, f"Backslash in archive path: {raw!r}"
    if raw.startswith("/"):
        return None, f"Absolute archive path: {raw!r}"
    if re.match(r"^[A-Za-z]:", raw):
        return None, f"Windows drive prefix in archive path: {raw!r}"
    trimmed = raw.rstrip("/") if is_dir else raw
    if trimmed.startswith("./") or "//" in trimmed:
        return None, f"Unsafe path segment in archive path: {raw!r}"
    parts = trimmed.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None, f"Unsafe path segment in archive path: {raw!r}"
    return "/".join(parts), None


def _check_pkg_file(rel: str) -> List[str]:
    errs: List[str] = []
    parts = rel.split("/")
    if "__pycache__" in parts or parts[-1].lower() in (".ds_store", "thumbs.db"):
        errs.append(f"Disallowed cache/metadata file in package: {rel!r}")
    if PurePosixPath(rel).suffix.lower() not in ALLOWED_PKG_EXTS:
        errs.append(f"Disallowed file extension in package: {rel!r}")
    return errs


def _check_relative_links(markdown_text: str) -> List[str]:
    errs: List[str] = []
    fence = ""
    for lineno, line in enumerate(markdown_text.splitlines(), start=1):
        m = _FENCE_RE.match(line)
        if m:
            if not fence:
                fence = m.group(1)[0]
            elif m.group(1)[0] == fence:
                fence = ""
            continue
        if fence:
            continue
        for lm in _MD_LINK_RE.finditer(re.sub(r"`[^`]*`", "", line)):
            target = lm.group(2).strip()
            if not target.startswith(("http://", "https://", "mailto:", "#")):
                errs.append(f"Relative markdown link in description line {lineno}: {target!r}")
    return errs


def _check_metadata(data: bytes, name: str, version: str, lic: str) -> List[str]:
    errs: List[str] = []
    msg = HeaderParser().parsestr(data.decode("utf-8", errors="replace"))
    actual_name = msg.get("Name", "").strip()
    if _norm_pep503(actual_name) != _norm_pep503(name):
        errs.append(f"Metadata Name mismatch: expected {name!r}, got {actual_name!r}")
    actual_ver = msg.get("Version", "").strip()
    if actual_ver != version:
        errs.append(f"Metadata Version mismatch: expected {version!r}, got {actual_ver!r}")
    actual_lic = (msg.get("License") or msg.get("License-Expression") or "").strip()
    if lic and actual_lic != lic:
        errs.append(f"Metadata License mismatch: expected {lic!r}, got {actual_lic!r}")
    payload = msg.get_payload()
    if isinstance(payload, str):
        errs.extend(_check_relative_links(payload))
    return errs


def _check_source_parity(source_root: Optional[Path | str], pkg: str, actual: Set[str]) -> List[str]:
    if source_root is None:
        return []
    pkg_dir = Path(source_root) / pkg
    if not pkg_dir.is_dir():
        return [f"Source package directory not found: {pkg_dir}"]
    expected = {
        "/".join(p.relative_to(pkg_dir).parts)
        for p in pkg_dir.rglob("*")
        if p.is_file()
        and "__pycache__" not in p.relative_to(pkg_dir).parts
        and p.suffix.lower() not in (".pyc", ".pyo", ".pyd", ".so")
        and p.name.lower() not in (".ds_store", "thumbs.db")
    }
    errs: List[str] = []
    if expected - actual:
        errs.append(f"Missing source files in archive: {sorted(expected - actual)}")
    if actual - expected:
        errs.append(f"Extra files in archive not in source tree: {sorted(actual - expected)}")
    return errs


def audit_wheel(
    wheel_path: Path | str,
    *,
    expected_name: str = DEFAULT_NAME,
    expected_version: str = DEFAULT_VERSION,
    expected_package: str = DEFAULT_PACKAGE,
    expected_license: str = DEFAULT_LICENSE,
    source_root: Optional[Path | str] = None,
) -> AuditResult:
    path = Path(wheel_path)
    if not path.is_file():
        return AuditResult(path, "wheel", False, [f"Wheel file not found: {path}"])

    errors: List[str] = []
    pkg_files: List[str] = []
    top_level: Set[str] = set()
    seen: Set[str] = set()
    all_files: Set[str] = set()
    di_dirs: Set[str] = set()
    di_files: Set[str] = set()
    expected_di_norm = f"{_norm_dist(expected_name)}-{expected_version}.dist-info"

    try:
        with zipfile.ZipFile(path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                errors.append(f"Corrupted ZIP member: {bad!r}")
            for info in zf.infolist():
                raw = info.orig_filename
                is_dir = info.is_dir() or raw.endswith("/")
                norm, err = _check_path(raw, is_dir=is_dir)
                if err:
                    errors.append(err)
                    continue
                if norm in seen:
                    errors.append(f"Duplicate archive entry: {norm!r}")
                    continue
                seen.add(norm)
                if is_dir:
                    continue

                all_files.add(norm)
                parts = norm.split("/")
                top = parts[0]
                top_level.add(top)
                if len(parts) < 2:
                    errors.append(f"Unexpected root-level file in wheel: {norm!r}")
                    continue

                rel = "/".join(parts[1:])
                if top == expected_package:
                    pkg_files.append(rel)
                    errors.extend(_check_pkg_file(rel))
                elif top.endswith(".dist-info"):
                    di_dirs.add(top)
                    stem = top[: -len(".dist-info")]
                    norm_di = f"{_norm_dist(stem.rsplit('-', 1)[0])}-{stem.rsplit('-', 1)[1]}.dist-info" if "-" in stem else top.lower()
                    if norm_di != expected_di_norm:
                        errors.append(f"Unexpected dist-info directory {top!r} (expected {expected_di_norm!r})")
                    di_files.add(rel)
                    if rel not in ALLOWED_DIST_INFO:
                        errors.append(f"Unexpected file inside dist-info: {norm!r}")
                else:
                    errors.append(f"Disallowed top-level entry in wheel: {norm!r}")

            if len(di_dirs) != 1:
                errors.append(f"Expected exactly 1 dist-info directory, found {sorted(di_dirs)}")
            else:
                di = next(iter(di_dirs))
                missing_di = sorted(REQUIRED_DIST_INFO - di_files)
                if missing_di:
                    errors.append(f"Missing required dist-info files: {missing_di}")
                if "LICENSE" not in di_files and "licenses/LICENSE" not in di_files:
                    errors.append("Missing LICENSE file in dist-info")
                if "METADATA" in di_files:
                    errors.extend(_check_metadata(zf.read(f"{di}/METADATA"), expected_name, expected_version, expected_license))
                if "top_level.txt" in di_files:
                    tl = [ln.strip() for ln in zf.read(f"{di}/top_level.txt").decode("utf-8", errors="replace").splitlines() if ln.strip()]
                    if tl != [expected_package]:
                        errors.append(f"top_level.txt mismatch: expected [{expected_package!r}], got {tl!r}")
                if "WHEEL" in di_files:
                    wm = zf.read(f"{di}/WHEEL").decode("utf-8", errors="replace")
                    if "Wheel-Version:" not in wm or "Tag:" not in wm:
                        errors.append("Malformed WHEEL metadata file")
                if "RECORD" in di_files:
                    recorded: Set[str] = set()
                    for line in zf.read(f"{di}/RECORD").decode("utf-8", errors="replace").splitlines():
                        if not line.strip():
                            continue
                        rec, rec_err = _check_path(line.split(",", 1)[0])
                        if rec_err:
                            errors.append(f"Invalid RECORD entry: {rec_err}")
                        else:
                            recorded.add(rec)
                    if all_files - recorded:
                        errors.append(f"Files missing from RECORD: {sorted(all_files - recorded)}")
                    if recorded - all_files:
                        errors.append(f"Extra entries in RECORD not in wheel: {sorted(recorded - all_files)}")
    except (zipfile.BadZipFile, OSError) as exc:
        return AuditResult(path, "wheel", False, [f"Invalid wheel archive: {exc}"])

    pkg_set = set(pkg_files)
    if REQUIRED_PKG_FILES - pkg_set:
        errors.append(f"Missing required {expected_package} files in wheel: {sorted(REQUIRED_PKG_FILES - pkg_set)}")
    errors.extend(_check_source_parity(source_root, expected_package, pkg_set))
    return AuditResult(path, "wheel", not errors, errors, sorted(pkg_files), sorted(top_level))


def _check_sdist_entry(rel: str, expected_package: str, expected_egg_norm: str) -> Optional[str]:
    parts = rel.split("/")
    if len(parts) == 1:
        return None if parts[0] in ALLOWED_SDIST_ROOT else f"Disallowed root file in sdist: {rel!r}"
    sub, inner = parts[0], "/".join(parts[1:])
    if sub == expected_package:
        errs = _check_pkg_file(inner)
        return "; ".join(errs) if errs else None
    if sub.endswith(".egg-info"):
        if _norm_dist(sub[: -len(".egg-info")]) + ".egg-info" != expected_egg_norm:
            return f"Unexpected egg-info directory in sdist: {sub!r}"
        return None if inner in ALLOWED_EGG_INFO else f"Unexpected file inside egg-info: {rel!r}"
    return f"Disallowed directory in sdist: {rel!r}"


def audit_sdist(
    sdist_path: Path | str,
    *,
    expected_name: str = DEFAULT_NAME,
    expected_version: str = DEFAULT_VERSION,
    expected_package: str = DEFAULT_PACKAGE,
    expected_license: str = DEFAULT_LICENSE,
    source_root: Optional[Path | str] = None,
) -> AuditResult:
    path = Path(sdist_path)
    if not path.is_file():
        return AuditResult(path, "sdist", False, [f"Sdist file not found: {path}"])

    errors: List[str] = []
    pkg_files: List[str] = []
    top_level: Set[str] = set()
    seen: Set[str] = set()
    root_files: Set[str] = set()
    egg_dirs: Set[str] = set()
    egg_files: Set[str] = set()

    norm_dist = _norm_dist(expected_name)
    expected_roots = {f"{expected_name}-{expected_version}", f"{norm_dist}-{expected_version}", f"{norm_dist.replace('_', '-')}-{expected_version}"}
    expected_egg_norm = f"{norm_dist}.egg-info"

    try:
        with tarfile.open(path, "r:*") as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk():
                    errors.append(f"Forbidden link entry in sdist: {member.name!r}")
                    continue
                if not (member.isfile() or member.isdir()):
                    errors.append(f"Forbidden special entry in sdist: {member.name!r}")
                    continue
                is_dir = member.isdir()
                norm, err = _check_path(member.name, is_dir=is_dir)
                if err:
                    errors.append(err)
                    continue
                if norm in seen:
                    errors.append(f"Duplicate archive entry in sdist: {norm!r}")
                    continue
                seen.add(norm)

                parts = norm.split("/")
                root = parts[0]
                top_level.add(root)
                if root not in expected_roots:
                    errors.append(f"Unexpected sdist root directory {root!r} (expected one of {sorted(expected_roots)})")
                    continue
                if is_dir:
                    continue
                if len(parts) < 2:
                    errors.append(f"Unexpected root-level file in sdist: {norm!r}")
                    continue

                rel = "/".join(parts[1:])
                entry_err = _check_sdist_entry(rel, expected_package, expected_egg_norm)
                if entry_err:
                    errors.append(entry_err)
                if len(parts) == 2:
                    root_files.add(parts[1])
                elif parts[1] == expected_package:
                    pkg_files.append("/".join(parts[2:]))
                elif parts[1].endswith(".egg-info"):
                    egg_dirs.add(parts[1])
                    egg_files.add("/".join(parts[2:]))

            if len(top_level) != 1:
                errors.append(f"Expected exactly 1 sdist root directory, found {sorted(top_level)}")
            else:
                root_dir = next(iter(top_level))
                missing_root = sorted(REQUIRED_SDIST_ROOT - root_files)
                if missing_root:
                    errors.append(f"Missing required root files in sdist: {missing_root}")
                if "PKG-INFO" in root_files:
                    fp = tf.extractfile(f"{root_dir}/PKG-INFO")
                    if fp is not None:
                        errors.extend(_check_metadata(fp.read(), expected_name, expected_version, expected_license))
                if len(egg_dirs) == 1 and "SOURCES.txt" in egg_files:
                    fp = tf.extractfile(f"{root_dir}/{next(iter(egg_dirs))}/SOURCES.txt")
                    if fp is not None:
                        for line in fp.read().decode("utf-8", errors="replace").splitlines():
                            src = line.strip()
                            if not src:
                                continue
                            src_norm, src_err = _check_path(src)
                            if src_err:
                                errors.append(f"Invalid SOURCES.txt entry: {src_err}")
                            else:
                                se = _check_sdist_entry(src_norm, expected_package, expected_egg_norm)
                                if se:
                                    errors.append(f"Disallowed SOURCES.txt entry: {se}")
    except (tarfile.TarError, OSError) as exc:
        return AuditResult(path, "sdist", False, [f"Invalid sdist archive: {exc}"])

    pkg_set = set(pkg_files)
    if REQUIRED_PKG_FILES - pkg_set:
        errors.append(f"Missing required {expected_package} files in sdist: {sorted(REQUIRED_PKG_FILES - pkg_set)}")
    errors.extend(_check_source_parity(source_root, expected_package, pkg_set))
    return AuditResult(path, "sdist", not errors, errors, sorted(pkg_files), sorted(top_level))


def audit_archives(paths: Iterable[Path | str], **kwargs) -> List[AuditResult]:
    results: List[AuditResult] = []
    for raw in paths:
        p = Path(raw)
        low = p.name.lower()
        if low.endswith(".whl"):
            results.append(audit_wheel(p, **kwargs))
        elif low.endswith((".tar.gz", ".tgz")):
            results.append(audit_sdist(p, **kwargs))
        else:
            results.append(AuditResult(p, "unknown", False, [f"Unsupported archive format: {p.name!r}"]))
    return results


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Whitelist audit for wheel/sdist archives.")
    parser.add_argument("archives", nargs="+", help="Paths to .whl or .tar.gz archives")
    parser.add_argument("--expected-name", default=DEFAULT_NAME)
    parser.add_argument("--expected-version", default=DEFAULT_VERSION)
    parser.add_argument("--expected-package", default=DEFAULT_PACKAGE)
    parser.add_argument("--expected-license", default=DEFAULT_LICENSE)
    parser.add_argument("--source-root", default=None)
    args = parser.parse_args(argv)

    results = audit_archives(
        args.archives,
        expected_name=args.expected_name,
        expected_version=args.expected_version,
        expected_package=args.expected_package,
        expected_license=args.expected_license,
        source_root=Path(args.source_root) if args.source_root else None,
    )
    for res in results:
        print(res.format_report())
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
