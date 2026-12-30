# PySide6-Frameless-Kit

面向 PySide6 的跨平台无边框窗口库，提供标题栏、拖动缩放、窗口阴影、系统贴靠、DWM 22621+ 原生背景材质及平台窗口特效。仅维护 `PySide6` 分支。

| 项目 | 当前版本（`1.0.2`） |
| --- | --- |
| GitHub 仓库 | [liberalchang/PySide6-Frameless-Kit](https://github.com/liberalchang/PySide6-Frameless-Kit) |
| PyPI 发行包 | `PySide6-Frameless-Kit` |
| Python 导入名 | `framelesskit` |
| 版本 | `1.0.2` |
| Qt 资源 | `:/framelesskit/close.svg` |
| 配套控件库 | [PySide6-Fluent-Kit](https://github.com/liberalchang/PySide6-Fluent-Kit) |
| 文档站 | [PySide6-Fluent-Kit Docs](https://liberalchang.github.io/PySide6-Fluent-Kit/) |

## 安装与验证

在已激活的 Python 虚拟环境中安装 PyPI 包或源码：

```shell
python -m pip install "PySide6-Frameless-Kit>=1.0.2"
# 或在仓库根目录源码安装
python -m pip install -e .
python -c "import framelesskit as fw; print(fw.__version__, fw.__file__)"
python examples/demo.py
```

依赖 PySide6 6.4.2 或更新版本。Windows 自动安装 `pywin32`，macOS 自动安装 `pyobjc` 和 `PyCocoa`。Linux 需具备 Qt 所需的桌面运行环境。

## 从 1.0.0 升级与共存说明

已发布的 `PySide6-Frameless-Kit==1.0.0` 首版 wheel 因历史 `build/lib/` 缓存未清理，误包含了旧包目录 `qframelesswindow_liber/`（20 个文件）。如果在同一虚拟环境中与包含该包路径的其他发行包混装，升级或卸载时可能覆盖或删除对方文件。

**受影响的 `1.0.0` 用户请按以下步骤清洁升级：**

```shell
python -m pip uninstall -y PySide6-Frameless-Kit
python -m pip install "PySide6-Frameless-Kit>=1.0.2"
python -c "import framelesskit as fw; print(fw.__version__, fw.__file__)"
python -m pip check
```

如果该环境中此前同时安装了其他使用 `qframelesswindow_liber` 路径的包，请在上述命令后对该包执行一次 `python -m pip install --force-reinstall --no-deps <包名>` 以确保文件完整。

自 `1.0.1` 起，发行包仅包含顶层包 `framelesskit`（无旧包名兼容转发垫片，不含 `qframelesswindow` 或 `qframelesswindow_liber` 文件），可与上游或其他独立包在同一虚拟环境中无冲突共存。

## 使用示例

```python
import sys
from PySide6.QtWidgets import QApplication
from framelesskit import FramelessWindow

app = QApplication(sys.argv)
window = FramelessWindow()
window.setWindowTitle("PySide6-Frameless-Kit")
window.resize(900, 600)
window.show()
sys.exit(app.exec())
```

全部独立示例：

- [自定义标题栏窗口](examples/demo.py)
- [主窗口与对话框](examples/main_window.py)
- [亚克力窗口](examples/acrylic_demo.py)
- [DWM 22621+ 背景材质切换与回读](examples/backdrop_demo.py)
- [防截屏过滤器](examples/screen_capture_filter.py)
- [WebEngine 集成](examples/web_engine.py)

## 与配套控件库联调

两个仓库放在同一父目录时，可在同一虚拟环境中以可编辑模式联调：

```shell
python -m pip install -e ./PySide6-Frameless-Kit -e ./PySide6-Fluent-Kit
python -m pip check
```

## 构建、校验与维护

在本仓库根目录构建 wheel 和 sdist。`setup.py` 会将 `bdist_wheel` 的暂存目录隔离到全新的临时目录中，因此即使本地 `build/` 存在陈旧缓存（如历史 `build/lib/qframelesswindow_liber/`），普通 `python -m build --wheel` 也不会将其打入产物，同时不会删除用户缓存目录。`setup.py` 在生成 PyPI `long_description` 时会自动将本文件内的相对路径链接改写为 GitHub `PySide6` 分支的绝对链接。

修改图标或资源前缀后，先用 `pyside6-rcc framelesskit/_rc/resource.qrc -o framelesskit/_rc/resource.py` 重新生成资源。

```shell
python -m pip install build twine setuptools wheel
python -m build --sdist --wheel
# POSIX (bash / zsh / sh)
python -m twine check --strict dist/*
python -B scripts/audit_archives.py --source-root . dist/*.whl dist/*.tar.gz
```

在 Windows PowerShell 中，通配符不会由 Shell 展开传递给原生 Python 命令，请先解析文件路径后再传给审计脚本：

```powershell
python -m twine check --strict dist/*
$archives = Get-ChildItem -Path dist -File | Where-Object { $_.Name -like "*.whl" -or $_.Name -like "*.tar.gz" } | Select-Object -ExpandProperty FullName
python -B scripts/audit_archives.py --source-root . $archives
```

运行完整测试套件（包含 DWM 背景材质与真实脏缓存打包回归测试；`tests/test_packaging.py` 会执行 `--no-isolation` 构建，需预先在当前环境安装 `build`、`setuptools` 和 `wheel`）：

```shell
python -B -m unittest discover -s tests -v
```

窗口库负责原生窗口机制，配套控件库文档与集成指南见 [PySide6-Fluent-Kit 文档站](https://liberalchang.github.io/PySide6-Fluent-Kit/)。Windows 10 拖动亚克力窗口可能卡顿，系统贴靠功能需按平台验证。

## 更新日志

### v1.0.2 (2026-12-30)

- 隔离 `setup.py` 中 `bdist_wheel` 暂存目录，防止陈旧 `build/` 缓存污染 wheel，且不删除用户缓存。
- 在 `setup.py` 中自动改写 PyPI `long_description` 相对链接为绝对 GitHub 链接。
- 新增 `MANIFEST.in` 与可复用归档白名单审计脚本 [scripts/audit_archives.py](scripts/audit_archives.py)，并补充脏缓存与异常归档回归测试 [tests/test_packaging.py](tests/test_packaging.py)。
- 补充 `1.0.0` 受影响用户升级与共存说明，及 Windows PowerShell 归档审计命令。
- 重构 [examples/demo.py](examples/demo.py) 为自包含几何图标（不再依赖外部截图路径），并清理未使用的上游遗留截图资源 `screenshot/`。

### v1.0.1 (2026-12-30)

- 清理旧构建缓存目录 `build/lib/` 后重新打包，修复 `1.0.0` wheel 误包含旧包 `qframelesswindow_liber` 的问题，仅保留 `framelesskit`。

### v1.0.0 (2026-12-30)

- 全面更名为 `PySide6-Frameless-Kit`，Python 顶层包名、导入路径及 Qt 资源前缀统一迁移至 `framelesskit`（无旧包名兼容垫片，可与上游包同环境无冲突共存）。
- 采用独立 SemVer 版本号 `1.0.0`，不再沿用旧 `.post*` 版本后缀。
- 同步更新 `setup.py` 元数据、示例、测试及文档链接至 `PySide6-Frameless-Kit` / `PySide6-Fluent-Kit`。

## 许可与来源

遵循 [LGPLv3](LICENSE) 开源协议。

Originally derived from zhiyiYo/PyQt-Frameless-Window (LGPLv3).
