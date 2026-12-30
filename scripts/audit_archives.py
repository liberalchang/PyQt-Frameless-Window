# coding:utf-8
"""Strict whitelist auditor for PySide6-Frameless-Kit wheel and sdist archives.

Validates:
- Path hygiene (no backslashes, traversal segments, absolute paths, or duplicates)
- Top-level package and directory whitelists (rejects stale/foreign packages)
- Distribution metadata (METADATA / PKG-INFO name, version, license, top_level.txt, RECORD)
- Required package source/resource files (and optional exact match against source tree)
- No relative markdown links left in wheel METADATA long_description
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from email.parser import HeaderParser
from pathlib import Path, PurePosixPath
import re
import struct
import sys
import tarfile
from typing import Iterable, List, Optional, Sequence, Set, Tuple
import zipfile

DEFAULT_DIST_NAME = "PySide6-Frameless-Kit"
DEFAULT_VERSION = "1.0.1"
DEFAULT_PACKAGE = "framelesskit"
DEFAULT_LICENSE = "LGPLv3"

ALLOWED_PACKAGE_EXTENSIONS = frozenset({".py", ".qrc", ".svg"})
REQUIRED_PACKAGE_RELPATHS = frozenset(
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

ALLOWED_DIST_INFO_FILES = frozenset(
    {
        "METADATA",
        "WHEEL",
        "RECORD",
        "LICENSE",
        "licenses/LICENSE",
        "top_level.txt",
    }
)
REQUIRED_DIST_INFO_FILES = frozenset({"METADATA", "WHEEL", "RECORD", "top_level.txt"})

ALLOWED_SDIST_ROOT_FILES = frozenset({"LICENSE", "PKG-INFO", "README.md", "setup.cfg", "setup.py"})
REQUIRED_SDIST_ROOT_FILES = frozenset({"LICENSE", "PKG-INFO", "README.md", "setup.py"})
ALLOWED_EGG_INFO_FILES = frozenset(
    {
        "PKG-INFO",
        "SOURCES.txt",
        "dependency_links.txt",
        "requires.txt",
        "top_level.txt",
    }
)

FORBIDDEN_PATH_TOKENS = (
    "qframelesswindow",
    "qfluentwidgets",
    "__pycache__",
    ".ds_store",
    "thumbs.db",
)
FORBIDDEN_SUFFIXES = (".pyc", ".pyo", ".pyd", ".so")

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
        status = "PASS" if self.ok else "FAIL"
        lines = [
            f"[{status}] {self.kind}: {self.archive} "
            f"(package_files={len(self.package_files)}, top_level={self.top_level_entries})"
        ]
        for err in self.errors:
            lines.append(f"  - {err}")
        return "\n".join(lines)


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _normalize_pep503_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _validate_archive_path(raw_name: str, *, is_dir: bool = False) -> Tuple[Optional[str], Optional[str]]:
    if not raw_name:
        return None, "Empty archive member path"
    if "\\" in raw_name:
        return None, f"Backslash in archive path: {raw_name!r}"
    if raw_name.startswith("/"):
        return None, f"Absolute archive path: {raw_name!r}"
    if re.match(r"^[A-Za-z]:", raw_name):
        return None, f"Windows drive prefix in archive path: {raw_name!r}"

    trimmed = raw_name.rstrip("/") if is_dir else raw_name
    if trimmed.startswith("./"):
        return None, f"Leading './' in archive path: {raw_name!r}"
    if "//" in trimmed:
        return None, f"Empty segment '//' in archive path: {raw_name!r}"

    parts = trimmed.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None, f"Unsafe path segment in archive path: {raw_name!r}"

    return "/".join(parts), None


def _check_relative_markdown_links(markdown_text: str) -> List[str]:
    errors: List[str] = []
    in_fence = False
    fence_marker = ""

    for lineno, line in enumerate(markdown_text.splitlines(), start=1):
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_marker = marker[0]
            elif marker[0] == fence_marker:
                in_fence = False
                fence_marker = ""
            continue
        if in_fence:
            continue

        # Strip inline code spans so example markdown syntax is ignored.
        stripped = re.sub(r"`[^`]*`", "", line)
        for match in _MD_LINK_RE.finditer(stripped):
            target = match.group(2).strip()
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            errors.append(f"Relative markdown link in description line {lineno}: {target!r}")
    return errors


def _collect_expected_source_files(source_root: Path, package_name: str) -> Set[str]:
    pkg_dir = source_root / package_name
    if not pkg_dir.is_dir():
        raise FileNotFoundError(f"Package directory not found: {pkg_dir}")

    result: Set[str] = set()
    for path in pkg_dir.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(pkg_dir).parts
        if any(part == "__pycache__" for part in rel_parts):
            continue
        if path.suffix.lower() in FORBIDDEN_SUFFIXES:
            continue
        if path.name.lower() in (".ds_store", "thumbs.db"):
            continue
        result.add("/".join(rel_parts))
    return result


def _validate_metadata(
    meta_bytes: bytes,
    *,
    expected_name: str,
    expected_version: str,
    expected_license: str,
    check_description_links: bool,
) -> List[str]:
    errors: List[str] = []
    text = meta_bytes.decode("utf-8", errors="replace")
    parser = HeaderParser()
    msg = parser.parsestr(text)

    actual_name = msg.get("Name", "").strip()
    if _normalize_pep503_name(actual_name) != _normalize_pep503_name(expected_name):
        errors.append(f"Metadata Name mismatch: expected {expected_name!r}, got {actual_name!r}")

    actual_version = msg.get("Version", "").strip()
    if actual_version != expected_version:
        errors.append(f"Metadata Version mismatch: expected {expected_version!r}, got {actual_version!r}")

    license_val = (msg.get("License") or msg.get("License-Expression") or "").strip()
    if expected_license and license_val != expected_license:
        errors.append(f"Metadata License mismatch: expected {expected_license!r}, got {license_val!r}")

    if check_description_links:
        body = msg.get_payload()
        if isinstance(body, str):
            errors.extend(_check_relative_markdown_links(body))

    return errors


def _validate_package_member(rel_path: str) -> List[str]:
    errors: List[str] = []
    lower = rel_path.lower()
    for token in FORBIDDEN_PATH_TOKENS:
        if token in lower:
            errors.append(f"Forbidden token {token!r} in package path: {rel_path!r}")
    if lower.endswith(FORBIDDEN_SUFFIXES):
        errors.append(f"Forbidden compiled/cache file in package: {rel_path!r}")
    ext = PurePosixPath(rel_path).suffix.lower()
    if ext not in ALLOWED_PACKAGE_EXTENSIONS:
        errors.append(f"Disallowed file extension in package: {rel_path!r}")
    return errors


def _find_raw_zip_backslash_entries(zip_path: Path) -> List[str]:
    """Read raw ZIP central-directory entry names because zipfile normalizes '\\\\' on Windows."""
    bad: List[str] = []
    data = zip_path.read_bytes()
    eocd_sig = b"PK\x05\x06"
    eocd_pos = data.rfind(eocd_sig, max(0, len(data) - 65557))
    if eocd_pos < 0 or eocd_pos + 22 > len(data):
        return bad
    _sig, _disk, _cd_disk, _entries_disk, total_entries, cd_size, cd_offset, _comment_len = struct.unpack_from(
        "<4sHHHHIIH", data, eocd_pos
    )
    pos = cd_offset
    end = min(len(data), cd_offset + cd_size)
    for _ in range(total_entries):
        if pos + 46 > end or data[pos : pos + 4] != b"PK\x01\x02":
            break
        fields = struct.unpack_from("<4sHHHHHHIIIHHHHHII", data, pos)
        name_len, extra_len, comment_len = fields[10], fields[11], fields[12]
        name_start = pos + 46
        name_end = name_start + name_len
        if name_end > end:
            break
        raw_name = data[name_start:name_end].decode("utf-8", errors="replace")
        if "\\" in raw_name:
            bad.append(raw_name)
        pos = name_end + extra_len + comment_len
    return bad


def audit_wheel(
    wheel_path: Path | str,
    *,
    expected_name: str = DEFAULT_DIST_NAME,
    expected_version: str = DEFAULT_VERSION,
    expected_package: str = DEFAULT_PACKAGE,
    expected_license: str = DEFAULT_LICENSE,
    source_root: Optional[Path | str] = None,
) -> AuditResult:
    wheel_path = Path(wheel_path)
    errors: List[str] = []
    package_files: List[str] = []
    top_level_set: Set[str] = set()

    if not wheel_path.is_file():
        return AuditResult(wheel_path, "wheel", False, [f"Wheel file not found: {wheel_path}"])

    expected_norm_dist = _normalize_dist_name(expected_name)
    expected_dist_info_norm = f"{expected_norm_dist}-{expected_version}.dist-info"
    seen_paths: Set[str] = set()
    dist_info_dirs: Set[str] = set()
    dist_info_files: Set[str] = set()
    all_files: Set[str] = set()

    try:
        with zipfile.ZipFile(wheel_path, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                errors.append(f"Corrupted ZIP member: {bad_member!r}")

            for raw_bs in _find_raw_zip_backslash_entries(wheel_path):
                errors.append(f"Backslash in archive path: {raw_bs!r}")

            for info in zf.infolist():
                is_dir = info.is_dir() or info.filename.endswith("/")
                norm_path, path_err = _validate_archive_path(info.filename, is_dir=is_dir)
                if path_err:
                    errors.append(path_err)
                    continue
                if norm_path in seen_paths:
                    errors.append(f"Duplicate archive entry: {norm_path!r}")
                    continue
                seen_paths.add(norm_path)

                if is_dir:
                    continue

                all_files.add(norm_path)
                parts = norm_path.split("/")
                top = parts[0]
                top_level_set.add(top)

                if len(parts) == 1:
                    errors.append(f"Unexpected root-level file in wheel: {norm_path!r}")
                    continue

                rel = "/".join(parts[1:])
                if top == expected_package:
                    package_files.append(rel)
                    errors.extend(_validate_package_member(rel))
                elif top.endswith(".dist-info"):
                    dist_info_dirs.add(top)
                    stem = top[: -len(".dist-info")]
                    if "-" in stem:
                        dist_part, ver_part = stem.rsplit("-", 1)
                        norm_dir = f"{_normalize_dist_name(dist_part)}-{ver_part}.dist-info"
                    else:
                        norm_dir = top.lower()
                    if norm_dir != expected_dist_info_norm:
                        errors.append(
                            f"Unexpected dist-info directory {top!r} (expected normalized {expected_dist_info_norm!r})"
                        )
                    dist_info_files.add(rel)
                    if rel not in ALLOWED_DIST_INFO_FILES:
                        errors.append(f"Unexpected file inside dist-info: {norm_path!r}")
                else:
                    errors.append(f"Disallowed top-level entry in wheel: {norm_path!r}")

            if len(dist_info_dirs) != 1:
                errors.append(f"Expected exactly 1 dist-info directory, found {sorted(dist_info_dirs)}")
            else:
                di_dir = next(iter(dist_info_dirs))
                missing_di = sorted(REQUIRED_DIST_INFO_FILES - dist_info_files)
                if missing_di:
                    errors.append(f"Missing required dist-info files: {missing_di}")

                if "LICENSE" not in dist_info_files and "licenses/LICENSE" not in dist_info_files:
                    errors.append("Missing LICENSE file in dist-info")

                if "METADATA" in dist_info_files:
                    errors.extend(
                        _validate_metadata(
                            zf.read(f"{di_dir}/METADATA"),
                            expected_name=expected_name,
                            expected_version=expected_version,
                            expected_license=expected_license,
                            check_description_links=True,
                        )
                    )

                if "top_level.txt" in dist_info_files:
                    tl_lines = [
                        line.strip()
                        for line in zf.read(f"{di_dir}/top_level.txt").decode("utf-8", errors="replace").splitlines()
                        if line.strip()
                    ]
                    if tl_lines != [expected_package]:
                        errors.append(f"top_level.txt mismatch: expected [{expected_package!r}], got {tl_lines!r}")

                if "RECORD" in dist_info_files:
                    record_path = f"{di_dir}/RECORD"
                    record_lines = zf.read(record_path).decode("utf-8", errors="replace").splitlines()
                    recorded_paths: Set[str] = set()
                    for line in record_lines:
                        if not line.strip():
                            continue
                        entry_path = line.split(",", 1)[0]
                        rec_norm, rec_err = _validate_archive_path(entry_path)
                        if rec_err:
                            errors.append(f"Invalid RECORD entry: {rec_err}")
                            continue
                        recorded_paths.add(rec_norm)
                    missing_in_record = sorted(all_files - recorded_paths)
                    extra_in_record = sorted(recorded_paths - all_files)
                    if missing_in_record:
                        errors.append(f"Files missing from RECORD: {missing_in_record}")
                    if extra_in_record:
                        errors.append(f"Extra entries in RECORD not in wheel: {extra_in_record}")

                if "WHEEL" in dist_info_files:
                    wheel_meta = zf.read(f"{di_dir}/WHEEL").decode("utf-8", errors="replace")
                    if "Wheel-Version:" not in wheel_meta or "Tag:" not in wheel_meta:
                        errors.append("Malformed WHEEL metadata file")

    except zipfile.BadZipFile as exc:
        return AuditResult(wheel_path, "wheel", False, [f"Invalid wheel archive: {exc}"])

    pkg_file_set = set(package_files)
    missing_req = sorted(REQUIRED_PACKAGE_RELPATHS - pkg_file_set)
    if missing_req:
        errors.append(f"Missing required {expected_package} files in wheel: {missing_req}")

    if source_root is not None:
        expected_files = _collect_expected_source_files(Path(source_root), expected_package)
        missing_src = sorted(expected_files - pkg_file_set)
        extra_src = sorted(pkg_file_set - expected_files)
        if missing_src:
            errors.append(f"Missing source files in wheel: {missing_src}")
        if extra_src:
            errors.append(f"Extra files in wheel not present in source tree: {extra_src}")

    return AuditResult(
        archive=wheel_path,
        kind="wheel",
        ok=not errors,
        errors=errors,
        package_files=sorted(package_files),
        top_level_entries=sorted(top_level_set),
    )


def audit_sdist(
    sdist_path: Path | str,
    *,
    expected_name: str = DEFAULT_DIST_NAME,
    expected_version: str = DEFAULT_VERSION,
    expected_package: str = DEFAULT_PACKAGE,
    expected_license: str = DEFAULT_LICENSE,
    source_root: Optional[Path | str] = None,
) -> AuditResult:
    sdist_path = Path(sdist_path)
    errors: List[str] = []
    package_files: List[str] = []
    top_level_set: Set[str] = set()

    if not sdist_path.is_file():
        return AuditResult(sdist_path, "sdist", False, [f"Sdist file not found: {sdist_path}"])

    expected_norm_dist = _normalize_dist_name(expected_name)
    expected_roots = {
        f"{expected_name}-{expected_version}",
        f"{expected_norm_dist}-{expected_version}",
        f"{expected_norm_dist.replace('_', '-')}-{expected_version}",
    }
    expected_egg_info_norm = f"{expected_norm_dist}.egg-info"

    seen_paths: Set[str] = set()
    root_files: Set[str] = set()
    egg_info_dirs: Set[str] = set()
    egg_info_files: Set[str] = set()

    try:
        with tarfile.open(sdist_path, "r:*") as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk():
                    errors.append(f"Forbidden link entry in sdist: {member.name!r}")
                    continue
                if not (member.isfile() or member.isdir()):
                    errors.append(f"Forbidden special entry in sdist: {member.name!r}")
                    continue

                is_dir = member.isdir()
                norm_path, path_err = _validate_archive_path(member.name, is_dir=is_dir)
                if path_err:
                    errors.append(path_err)
                    continue
                if norm_path in seen_paths:
                    errors.append(f"Duplicate archive entry in sdist: {norm_path!r}")
                    continue
                seen_paths.add(norm_path)

                parts = norm_path.split("/")
                root = parts[0]
                top_level_set.add(root)
                if root not in expected_roots:
                    errors.append(f"Unexpected sdist root directory {root!r} (expected one of {sorted(expected_roots)})")
                    continue

                if is_dir:
                    continue

                if len(parts) == 2:
                    fname = parts[1]
                    root_files.add(fname)
                    if fname not in ALLOWED_SDIST_ROOT_FILES:
                        errors.append(f"Disallowed root file in sdist: {norm_path!r}")
                    continue

                subdir = parts[1]
                rel = "/".join(parts[2:])
                if subdir == expected_package:
                    package_files.append(rel)
                    errors.extend(_validate_package_member(rel))
                elif subdir.endswith(".egg-info"):
                    egg_info_dirs.add(subdir)
                    if _normalize_dist_name(subdir[: -len(".egg-info")]) + ".egg-info" != expected_egg_info_norm:
                        errors.append(f"Unexpected egg-info directory in sdist: {subdir!r}")
                    egg_info_files.add(rel)
                    if rel not in ALLOWED_EGG_INFO_FILES:
                        errors.append(f"Unexpected file inside egg-info: {norm_path!r}")
                else:
                    errors.append(f"Disallowed directory in sdist: {norm_path!r}")

            if len(top_level_set) != 1:
                errors.append(f"Expected exactly 1 sdist root directory, found {sorted(top_level_set)}")
            else:
                root_dir = next(iter(top_level_set))
                missing_root = sorted(REQUIRED_SDIST_ROOT_FILES - root_files)
                if missing_root:
                    errors.append(f"Missing required root files in sdist: {missing_root}")

                if "PKG-INFO" in root_files:
                    pkg_info_fp = tf.extractfile(f"{root_dir}/PKG-INFO")
                    if pkg_info_fp is not None:
                        errors.extend(
                            _validate_metadata(
                                pkg_info_fp.read(),
                                expected_name=expected_name,
                                expected_version=expected_version,
                                expected_license=expected_license,
                                check_description_links=True,
                            )
                        )

                if len(egg_info_dirs) == 1 and "SOURCES.txt" in egg_info_files:
                    egg_dir = next(iter(egg_info_dirs))
                    sources_fp = tf.extractfile(f"{root_dir}/{egg_dir}/SOURCES.txt")
                    if sources_fp is not None:
                        sources_text = sources_fp.read().decode("utf-8", errors="replace")
                        for line in sources_text.splitlines():
                            entry = line.strip()
                            if not entry:
                                continue
                            lower = entry.lower()
                            for token in FORBIDDEN_PATH_TOKENS:
                                if token in lower:
                                    errors.append(f"Forbidden token {token!r} in SOURCES.txt: {entry!r}")

    except (tarfile.TarError, OSError) as exc:
        return AuditResult(sdist_path, "sdist", False, [f"Invalid sdist archive: {exc}"])

    pkg_file_set = set(package_files)
    missing_req = sorted(REQUIRED_PACKAGE_RELPATHS - pkg_file_set)
    if missing_req:
        errors.append(f"Missing required {expected_package} files in sdist: {missing_req}")

    if source_root is not None:
        expected_files = _collect_expected_source_files(Path(source_root), expected_package)
        missing_src = sorted(expected_files - pkg_file_set)
        extra_src = sorted(pkg_file_set - expected_files)
        if missing_src:
            errors.append(f"Missing source files in sdist: {missing_src}")
        if extra_src:
            errors.append(f"Extra files in sdist not present in source tree: {extra_src}")

    return AuditResult(
        archive=sdist_path,
        kind="sdist",
        ok=not errors,
        errors=errors,
        package_files=sorted(package_files),
        top_level_entries=sorted(top_level_set),
    )


def audit_archives(
    paths: Iterable[Path | str],
    *,
    expected_name: str = DEFAULT_DIST_NAME,
    expected_version: str = DEFAULT_VERSION,
    expected_package: str = DEFAULT_PACKAGE,
    expected_license: str = DEFAULT_LICENSE,
    source_root: Optional[Path | str] = None,
) -> List[AuditResult]:
    results: List[AuditResult] = []
    for raw in paths:
        path = Path(raw)
        name_lower = path.name.lower()
        if name_lower.endswith(".whl"):
            results.append(
                audit_wheel(
                    path,
                    expected_name=expected_name,
                    expected_version=expected_version,
                    expected_package=expected_package,
                    expected_license=expected_license,
                    source_root=source_root,
                )
            )
        elif name_lower.endswith((".tar.gz", ".tgz")):
            results.append(
                audit_sdist(
                    path,
                    expected_name=expected_name,
                    expected_version=expected_version,
                    expected_package=expected_package,
                    expected_license=expected_license,
                    source_root=source_root,
                )
            )
        else:
            results.append(
                AuditResult(path, "unknown", False, [f"Unsupported archive format: {path.name!r}"])
            )
    return results


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Whitelist audit for wheel/sdist archives.")
    parser.add_argument("archives", nargs="+", help="Paths to .whl or .tar.gz archives")
    parser.add_argument("--expected-name", default=DEFAULT_DIST_NAME)
    parser.add_argument("--expected-version", default=DEFAULT_VERSION)
    parser.add_argument("--expected-package", default=DEFAULT_PACKAGE)
    parser.add_argument("--expected-license", default=DEFAULT_LICENSE)
    parser.add_argument(
        "--source-root",
        default=None,
        help="Optional repository root to verify exact package file parity",
    )
    args = parser.parse_args(argv)

    source_root = Path(args.source_root) if args.source_root else None
    results = audit_archives(
        args.archives,
        expected_name=args.expected_name,
        expected_version=args.expected_version,
        expected_package=args.expected_package,
        expected_license=args.expected_license,
        source_root=source_root,
    )

    all_ok = True
    for res in results:
        print(res.format_report())
        if not res.ok:
            all_ok = False
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
