# PySide6-Frameless-Kit

面向 PySide6 的跨平台无边框窗口库，提供标题栏、拖动缩放、窗口阴影、系统贴靠、DWM 22621+ 原生背景材质及平台窗口特效。仅维护 `PySide6` 分支。

| 项目 | 当前源码 |
| --- | --- |
| GitHub 仓库 | [liberalchang/PySide6-Frameless-Kit](https://github.com/liberalchang/PySide6-Frameless-Kit) |
| PyPI 发行包 | `PySide6-Frameless-Kit` |
| Python 导入名 | `framelesskit` |
| 版本 | `1.0.1` |
| Qt 资源 | `:/framelesskit/close.svg` |
| 配套控件库 | [PySide6-Fluent-Kit](https://github.com/liberalchang/PySide6-Fluent-Kit) |
| 文档站 | [PySide6-Fluent-Kit Docs](https://liberalchang.github.io/PySide6-Fluent-Kit/) |

## 安装与验证

在已激活的 Python 虚拟环境中安装源码或 PyPI 包：

```shell
python -m pip install PySide6-Frameless-Kit
# 或在仓库根目录源码安装
python -m pip install -e .
python -c "import framelesskit as fw; print(fw.__version__, fw.__file__)"
python examples/demo.py
```

依赖 PySide6 6.4.2 或更新版本。Windows 自动安装 `pywin32`，macOS 自动安装 `pyobjc` 和 `PyCocoa`。Linux 需具备 Qt 所需的桌面运行环境。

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

更多用法见 [主窗口](examples/main_window.py)、[亚克力窗口](examples/acrylic_demo.py)、[背景材质演示](examples/backdrop_demo.py) 和 [WebEngine](examples/web_engine.py)。

## 与配套控件库联调

两个仓库放在同一父目录时，可在同一虚拟环境中以可编辑模式联调：

```shell
python -m pip install -e ./PySide6-Frameless-Kit -e ./PySide6-Fluent-Kit
python -m pip check
```

## 构建与维护

在本仓库根目录构建 wheel 和 sdist。修改图标或资源前缀后，先用 `pyside6-rcc framelesskit/_rc/resource.qrc -o framelesskit/_rc/resource.py` 重新生成资源。

```shell
python -m pip install build
python -m build --sdist --wheel
```

窗口库负责原生窗口机制，配套控件库文档与集成指南见 [PySide6-Fluent-Kit 文档站](https://liberalchang.github.io/PySide6-Fluent-Kit/)。Windows 10 拖动亚克力窗口可能卡顿，系统贴靠功能需按平台验证。

## 更新日志

### v1.0.1 (2026-12-30)

- 清理旧构建缓存目录 `build/lib/` 后重新打包，修复 `1.0.0` wheel 误包含旧包 `qframelesswindow_liber` 的问题，仅保留 `framelesskit`。

### v1.0.0 (2026-12-30)

- 全面更名为 `PySide6-Frameless-Kit`，Python 顶层包名、导入路径及 Qt 资源前缀统一迁移至 `framelesskit`（无旧包名兼容垫片，可与上游包同环境无冲突共存）。
- 采用独立 SemVer 版本号 `1.0.0`，不再沿用旧 `.post*` 版本后缀。
- 同步更新 `setup.py` 元数据、示例、测试及文档链接至 `PySide6-Frameless-Kit` / `PySide6-Fluent-Kit`。

## 许可与来源

遵循 [LGPLv3](LICENSE) 开源协议。

Originally derived from zhiyiYo/PyQt-Frameless-Window (LGPLv3).
