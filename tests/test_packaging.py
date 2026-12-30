# coding:utf-8
"""Packaging, PyPI description link rewriting, archive whitelist audit, and dirty-cache regression tests."""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


setup_mod = _load_module("framelesskit_setup_under_test", REPO_ROOT / "setup.py")
audit_mod = _load_module("framelesskit_audit_archives", REPO_ROOT / "scripts" / "audit_archives.py")


def _copy_repo_for_build(dst: Path) -> None:
    def _ignore(directory: str, names):
        ignored = set()
        for n in names:
            if n in (".git", "build", "dist", "__pycache__", ".venv"):
                ignored.add(n)
            elif n.endswith((".egg-info", ".pyc", ".pyo")):
                ignored.add(n)
        return ignored

    shutil.copytree(REPO_ROOT, dst, ignore=_ignore)


def _rewrite_zip(src: Path, dst: Path, *, add_files=None, drop_files=None, replace_files=None) -> None:
    add_files = add_files or {}
    drop_files = set(drop_files or ())
    replace_files = replace_files or {}

    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            if info.filename in drop_files:
                continue
            data = replace_files.get(info.filename, zin.read(info.filename))
            zout.writestr(info, data)
        for name, data in add_files.items():
            # Bypass ZipInfo's Windows separator normalization so raw backslash tests are faithful.
            info = zipfile.ZipInfo("placeholder")
            info.filename = name
            zout.writestr(info, data)


def _rewrite_tar(src: Path, dst: Path, *, add_files=None, drop_files=None) -> None:
    add_files = add_files or {}
    drop_files = set(drop_files or ())

    with tarfile.open(src, "r:gz") as tin, tarfile.open(dst, "w:gz") as tout:
        for member in tin.getmembers():
            if member.name in drop_files:
                continue
            if member.isfile():
                data = tin.extractfile(member).read()
                tout.addfile(member, io.BytesIO(data))
            else:
                tout.addfile(member)
        for name, data in add_files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tout.addfile(info, io.BytesIO(data))


class TestLongDescriptionLinkRewriting(unittest.TestCase):
    def test_rewrites_relative_links_and_preserves_external_and_code(self):
        sample = "\n".join(
            [
                "See [Demo](examples/demo.py) and [License](LICENSE) and [Icon](assets/logo.png).",
                "Keep [Site](https://example.com/page) and [Anchor](#section) and [Mail](mailto:a@b.c).",
                "Inline `[Ignored](examples/fake.py)` stays verbatim.",
                "```markdown",
                "[InFence](examples/in_fence.py)",
                "```",
                "Image ![Shot](screenshot/demo.png)",
            ]
        )
        rewritten = setup_mod.rewrite_long_description_links(sample)
        self.assertIn(f"[Demo]({setup_mod.REPO_URL}/blob/{setup_mod.DOCS_REF}/examples/demo.py)", rewritten)
        self.assertIn(f"[License]({setup_mod.REPO_URL}/blob/{setup_mod.DOCS_REF}/LICENSE)", rewritten)
        self.assertIn(f"[Icon]({setup_mod.REPO_URL}/blob/{setup_mod.DOCS_REF}/assets/logo.png)", rewritten)
        self.assertIn("[Site](https://example.com/page)", rewritten)
        self.assertIn("[Anchor](#section)", rewritten)
        self.assertIn("[Mail](mailto:a@b.c)", rewritten)
        self.assertIn("`[Ignored](examples/fake.py)`", rewritten)
        self.assertIn("[InFence](examples/in_fence.py)", rewritten)
        raw_base = setup_mod.REPO_URL.replace("https://github.com/", "https://raw.githubusercontent.com/")
        self.assertIn(f"![Shot]({raw_base}/{setup_mod.DOCS_REF}/screenshot/demo.png)", rewritten)

    def test_readme_has_no_unresolved_relative_links_after_rewrite(self):
        readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        # Confirm README itself has local relative links (for GitHub/local browsing)
        readme_rel = audit_mod._check_relative_markdown_links(readme_text)
        self.assertGreater(len(readme_rel), 0)

        rewritten = setup_mod.rewrite_long_description_links(readme_text)
        leftover = audit_mod._check_relative_markdown_links(rewritten)
        self.assertEqual(leftover, [], f"Unresolved relative links remained: {leftover}")


class TestCleanBuildAndArchiveAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="framelesskit-pkg-test-")
        cls.tmp_root = Path(cls._tmpdir.name)
        cls.build_repo = cls.tmp_root / "repo"
        cls.dist_dir = cls.tmp_root / "dist"
        _copy_repo_for_build(cls.build_repo)

        # Pre-populate realistic stale caches across all common setuptools build directories.
        cls.stale_files = {
            cls.build_repo / "build" / "lib" / "qframelesswindow_liber" / "__init__.py": "# stale liber cache\n",
            cls.build_repo / "build" / "lib" / "qfluentwidgets" / "__init__.py": "# stale fluent cache\n",
            cls.build_repo / "build" / "bdist.win-amd64" / "wheel" / "qframelesswindow_liber" / "__init__.py": "# stale bdist wheel\n",
            cls.build_repo / "build" / "lib.win-amd64-cpython-311" / "stale_pkg" / "__init__.py": "# stale platlib\n",
        }
        for path, content in cls.stale_files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

        # Run ordinary python -m build --wheel and --sdist separately (no manual cache deletion).
        cmd_wheel = [
            sys.executable,
            "-m",
            "build",
            "--wheel",
            "--no-isolation",
            "--outdir",
            str(cls.dist_dir),
        ]
        cls.wheel_proc = subprocess.run(cmd_wheel, cwd=cls.build_repo, capture_output=True, text=True)
        if cls.wheel_proc.returncode != 0:
            raise RuntimeError(
                f"wheel build failed ({cls.wheel_proc.returncode}):\n"
                f"STDOUT:\n{cls.wheel_proc.stdout}\nSTDERR:\n{cls.wheel_proc.stderr}"
            )

        cmd_sdist = [
            sys.executable,
            "-m",
            "build",
            "--sdist",
            "--no-isolation",
            "--outdir",
            str(cls.dist_dir),
        ]
        cls.sdist_proc = subprocess.run(cmd_sdist, cwd=cls.build_repo, capture_output=True, text=True)
        if cls.sdist_proc.returncode != 0:
            raise RuntimeError(
                f"sdist build failed ({cls.sdist_proc.returncode}):\n"
                f"STDOUT:\n{cls.sdist_proc.stdout}\nSTDERR:\n{cls.sdist_proc.stderr}"
            )

        wheels = sorted(cls.dist_dir.glob("*.whl"))
        sdists = sorted(cls.dist_dir.glob("*.tar.gz"))
        if len(wheels) != 1 or len(sdists) != 1:
            raise RuntimeError(f"Expected 1 wheel and 1 sdist, got wheels={wheels}, sdists={sdists}")
        cls.wheel_path = wheels[0]
        cls.sdist_path = sdists[0]

    @classmethod
    def tearDownClass(cls):
        cls._tmpdir.cleanup()

    def test_dirty_cache_is_preserved_and_excluded_from_wheel(self):
        for stale_path, original_content in self.stale_files.items():
            self.assertTrue(stale_path.is_file(), f"User cache file was unexpectedly deleted: {stale_path}")
            self.assertEqual(stale_path.read_text(encoding="utf-8"), original_content)

        res = audit_mod.audit_wheel(self.wheel_path, source_root=REPO_ROOT)
        self.assertTrue(res.ok, res.format_report())
        self.assertEqual(len(res.top_level_entries), 2)
        self.assertIn("framelesskit", res.top_level_entries)
        self.assertTrue(any(e.endswith(".dist-info") for e in res.top_level_entries))

        with zipfile.ZipFile(self.wheel_path, "r") as zf:
            names = zf.namelist()
        self.assertFalse(any("qframelesswindow_liber" in n for n in names))
        self.assertFalse(any("qfluentwidgets" in n for n in names))
        self.assertFalse(any("stale_pkg" in n for n in names))

    def test_sdist_passes_strict_whitelist_audit(self):
        res = audit_mod.audit_sdist(self.sdist_path, source_root=REPO_ROOT)
        self.assertTrue(res.ok, res.format_report())

    def test_wheel_auditor_rejects_stale_legacy_package(self):
        bad_wheel = self.tmp_root / "polluted_legacy.whl"
        _rewrite_zip(
            self.wheel_path,
            bad_wheel,
            add_files={"qframelesswindow_liber/__init__.py": b"# stale legacy package\n"},
        )
        res = audit_mod.audit_wheel(bad_wheel)
        self.assertFalse(res.ok)
        self.assertTrue(any("qframelesswindow_liber" in e for e in res.errors), res.errors)

    def test_wheel_auditor_rejects_foreign_package_and_root_file(self):
        bad_wheel = self.tmp_root / "polluted_foreign.whl"
        _rewrite_zip(
            self.wheel_path,
            bad_wheel,
            add_files={
                "qfluentwidgets/__init__.py": b"# foreign\n",
                "stray.py": b"# root file\n",
            },
        )
        res = audit_mod.audit_wheel(bad_wheel)
        self.assertFalse(res.ok)
        self.assertTrue(any("qfluentwidgets" in e for e in res.errors), res.errors)
        self.assertTrue(any("stray.py" in e for e in res.errors), res.errors)

    def test_wheel_auditor_rejects_path_traversal_backslash_and_pyc(self):
        bad_wheel = self.tmp_root / "bad_paths.whl"
        _rewrite_zip(
            self.wheel_path,
            bad_wheel,
            add_files={
                "../escape.py": b"bad",
                "framelesskit\\backslash.py": b"bad",
                "framelesskit/__pycache__/foo.cpython-311.pyc": b"bad",
            },
        )
        res = audit_mod.audit_wheel(bad_wheel)
        self.assertFalse(res.ok)
        joined = "\n".join(res.errors)
        self.assertIn("Unsafe path segment", joined)
        self.assertIn("Backslash", joined)
        self.assertIn("__pycache__", joined)

    def test_wheel_auditor_rejects_bad_metadata_and_missing_resource(self):
        with zipfile.ZipFile(self.wheel_path, "r") as zf:
            di_dir = next(n.split("/")[0] for n in zf.namelist() if n.split("/")[0].endswith(".dist-info"))
            orig_meta = zf.read(f"{di_dir}/METADATA")

        bad_meta = orig_meta.replace(b"Version: 1.0.1", b"Version: 9.9.9") + b"\n[Bad](examples/demo.py)\n"
        bad_wheel = self.tmp_root / "bad_meta.whl"
        _rewrite_zip(
            self.wheel_path,
            bad_wheel,
            drop_files={"framelesskit/_rc/title_bar/close.svg"},
            add_files={f"{di_dir}/extra_junk.txt": b"junk"},
            replace_files={
                f"{di_dir}/METADATA": bad_meta,
                f"{di_dir}/top_level.txt": b"framelesskit\nqframelesswindow_liber\n",
            },
        )
        res = audit_mod.audit_wheel(bad_wheel)
        self.assertFalse(res.ok)
        joined = "\n".join(res.errors)
        self.assertIn("Metadata Version mismatch", joined)
        self.assertIn("Relative markdown link", joined)
        self.assertIn("top_level.txt mismatch", joined)
        self.assertIn("close.svg", joined)
        self.assertIn("extra_junk.txt", joined)

    def test_sdist_auditor_rejects_stale_dirs_and_missing_license(self):
        with tarfile.open(self.sdist_path, "r:gz") as tf:
            root = sorted({m.name.split("/")[0] for m in tf.getmembers()})[0]

        bad_sdist = self.tmp_root / "bad_sdist.tar.gz"
        _rewrite_tar(
            self.sdist_path,
            bad_sdist,
            drop_files={f"{root}/LICENSE"},
            add_files={
                f"{root}/qframelesswindow_liber/__init__.py": b"# stale\n",
                f"{root}/screenshot/cover.jpg": b"img",
                f"{root}/build/lib/foo.py": b"bad",
            },
        )
        res = audit_mod.audit_sdist(bad_sdist)
        self.assertFalse(res.ok)
        joined = "\n".join(res.errors)
        self.assertIn("LICENSE", joined)
        self.assertIn("qframelesswindow_liber", joined)
        self.assertIn("screenshot/cover.jpg", joined)
        self.assertIn("build/lib/foo.py", joined)

    def test_cli_exit_codes_for_clean_and_polluted_archives(self):
        ok_proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(REPO_ROOT / "scripts" / "audit_archives.py"),
                "--source-root",
                str(REPO_ROOT),
                str(self.wheel_path),
                str(self.sdist_path),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(ok_proc.returncode, 0, ok_proc.stdout + ok_proc.stderr)

        bad_wheel = self.tmp_root / "cli_bad.whl"
        _rewrite_zip(
            self.wheel_path,
            bad_wheel,
            add_files={"qframelesswindow_liber/__init__.py": b"# bad\n"},
        )
        bad_proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(REPO_ROOT / "scripts" / "audit_archives.py"),
                str(bad_wheel),
            ],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(bad_proc.returncode, 0)
        self.assertIn("qframelesswindow_liber", bad_proc.stdout + bad_proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
