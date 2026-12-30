import os
import re
import tempfile

import setuptools

REPO_URL = "https://github.com/liberalchang/PySide6-Frameless-Kit"
DOCS_REF = "PySide6"
_MD_LINK_RE = re.compile(r"(!?\[[^\]]*\])\(([^)\s]+)(\s+\"[^\"]*\")?\)")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")


def rewrite_long_description_links(markdown_text: str, *, repo_url: str = REPO_URL, ref: str = DOCS_REF) -> str:
    """Rewrite relative markdown links/images in README for PyPI long_description."""
    out_lines = []
    in_fence = False
    fence_char = ""

    def _replace(match: re.Match) -> str:
        prefix = match.group(1)
        target = match.group(2)
        title = match.group(3) or ""
        if target.startswith(("http://", "https://", "mailto:", "#")):
            return match.group(0)
        clean_target = target.lstrip("./").lstrip("/")
        if prefix.startswith("!"):
            raw_base = repo_url.replace("https://github.com/", "https://raw.githubusercontent.com/")
            abs_url = f"{raw_base}/{ref}/{clean_target}"
        else:
            abs_url = f"{repo_url}/blob/{ref}/{clean_target}"
        return f"{prefix}({abs_url}{title})"

    for line in markdown_text.splitlines():
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
            elif marker[0] == fence_char:
                in_fence = False
                fence_char = ""
            out_lines.append(line)
            continue
        if in_fence:
            out_lines.append(line)
            continue

        # Preserve inline code spans verbatim while rewriting markdown links around them.
        parts = re.split(r"(`[^`]*`)", line)
        for idx in range(0, len(parts), 2):
            parts[idx] = _MD_LINK_RE.sub(_replace, parts[idx])
        out_lines.append("".join(parts))

    trailing_nl = "\n" if markdown_text.endswith("\n") else ""
    return "\n".join(out_lines) + trailing_nl


try:
    from setuptools.command.bdist_wheel import bdist_wheel as _base_bdist_wheel
except ImportError:
    try:
        from wheel.bdist_wheel import bdist_wheel as _base_bdist_wheel
    except ImportError:
        _base_bdist_wheel = None


cmdclass = {}
if _base_bdist_wheel is not None:

    class CleanBdistWheel(_base_bdist_wheel):
        """Build wheels inside a fresh temporary staging directory without deleting user caches."""

        def run(self):
            with tempfile.TemporaryDirectory(prefix="framelesskit-wheel-build-") as staging:
                build_cmd = self.distribution.get_command_obj("build")
                build_py_cmd = self.distribution.get_command_obj("build_py")
                bdist_cmd = self.distribution.get_command_obj("bdist")

                saved_build = {
                    attr: getattr(build_cmd, attr, None)
                    for attr in ("build_base", "build_lib", "build_platlib", "build_purelib", "build_temp", "build_scripts", "finalized")
                }
                saved_build_py = {
                    attr: getattr(build_py_cmd, attr, None)
                    for attr in ("build_lib", "finalized")
                }
                saved_bdist = {
                    attr: getattr(bdist_cmd, attr, None)
                    for attr in ("bdist_base", "finalized")
                }
                saved_self = (self.bdist_dir, self.skip_build, self.plat_name_supplied)
                saved_have_run = dict(self.distribution.have_run)

                try:
                    temp_build_base = os.path.join(staging, "build")
                    temp_build_lib = os.path.join(staging, "lib")
                    temp_bdist_base = os.path.join(staging, "bdist")
                    temp_wheel_dir = os.path.join(staging, "wheel")
                    os.makedirs(temp_build_lib, exist_ok=True)
                    os.makedirs(temp_wheel_dir, exist_ok=True)

                    build_cmd.build_base = temp_build_base
                    build_cmd.build_lib = temp_build_lib
                    build_cmd.build_purelib = temp_build_lib
                    build_cmd.build_platlib = temp_build_lib
                    build_cmd.build_temp = os.path.join(staging, "temp")
                    build_cmd.build_scripts = os.path.join(staging, "scripts")
                    build_cmd.finalized = 0

                    build_py_cmd.build_lib = temp_build_lib
                    build_py_cmd.finalized = 0

                    bdist_cmd.bdist_base = temp_bdist_base
                    bdist_cmd.finalized = 0

                    self.bdist_dir = temp_wheel_dir
                    self.skip_build = False

                    for cmd_name in ("build", "build_py", "build_scripts", "build_clib", "build_ext"):
                        self.distribution.have_run.pop(cmd_name, None)

                    return super().run()
                finally:
                    for attr, val in saved_build.items():
                        setattr(build_cmd, attr, val)
                    for attr, val in saved_build_py.items():
                        setattr(build_py_cmd, attr, val)
                    for attr, val in saved_bdist.items():
                        setattr(bdist_cmd, attr, val)
                    self.bdist_dir, self.skip_build, self.plat_name_supplied = saved_self
                    self.distribution.have_run.clear()
                    self.distribution.have_run.update(saved_have_run)

    cmdclass["bdist_wheel"] = CleanBdistWheel


with open('README.md', encoding='utf-8') as f:
    long_description = rewrite_long_description_links(f.read())

if __name__ == "__main__":
    setuptools.setup(
        name="PySide6-Frameless-Kit",
        version="1.0.1",
        keywords="pyside6 frameless framelesskit",
        author="zhiyiYo",
        maintainer="liber",
        author_email="shokokawaii@outlook.com",
        description="A cross-platform frameless window library based on PySide6, supporting Win32, Linux and macOS.",
        long_description=long_description,
        long_description_content_type='text/markdown',
        license="LGPLv3",
        url=REPO_URL,
        project_urls={
            "Repository": REPO_URL,
            "Documentation": "https://liberalchang.github.io/PySide6-Fluent-Kit/",
            "Companion Widgets": "https://github.com/liberalchang/PySide6-Fluent-Kit",
        },
        packages=setuptools.find_packages(include=["framelesskit", "framelesskit.*"]),
        package_data={"framelesskit._rc": ["resource.qrc", "title_bar/*.svg"]},
        install_requires=[
            "PySide6>=6.4.2",
            "pywin32;platform_system=='Windows'",
            "pyobjc;platform_system=='Darwin'",
            "PyCocoa;platform_system=='Darwin'",
        ],
        classifiers=[
            'Programming Language :: Python :: 3',
            'License :: OSI Approved :: GNU Lesser General Public License v3 (LGPLv3)',
            'Operating System :: OS Independent'
        ],
        cmdclass=cmdclass,
    )
