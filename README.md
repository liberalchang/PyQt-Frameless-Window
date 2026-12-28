# PySide6-Frameless-Window-Liber

面向 PySide6 的跨平台无边框窗口库，基于 [zhiyiYo 的 PySide6 分支](https://github.com/zhiyiYo/PyQt-Frameless-Window/tree/PySide6) 独立维护。提供标题栏、拖动缩放、窗口阴影、系统贴靠及平台窗口特效。只维护 `PySide6` 分支。

| 项目 | 当前源码 |
| --- | --- |
| Python 发行包 | `PySide6-Frameless-Window-Liber` |
| Python 导入名 | `qframelesswindow_liber` |
| 版本 | `0.8.2.post1`，基于上游 [fc00919](https://github.com/zhiyiYo/PyQt-Frameless-Window/commit/fc00919f4915c91a2b6320a8ae7eb1d977ca4f57) |
| Qt 资源 | `:/qframelesswindow_liber/close.svg` |
| 配套控件库 | [PySide6-Fluent-Widgets-Liber](https://github.com/liberalchang/PyQt-Fluent-Widgets/tree/PySide6) |

## 安装与验证

首个 Liber 版本使用本地源码或 wheel 安装。以下命令在窗口仓库根目录、已激活的 Python 虚拟环境内执行。

```shell
python -m pip install -e .
python -c "import qframelesswindow_liber as fw; print(fw.__version__, fw.__file__)"
python examples/demo.py
```

依赖 PySide6 6.4.2 或更新版本。Windows 自动安装 pywin32，macOS 自动安装 pyobjc 和 PyCocoa。Linux 需具备 Qt 所需的桌面运行环境。

## 使用示例

```python
import sys
from PySide6.QtWidgets import QApplication
from qframelesswindow_liber import FramelessWindow

app = QApplication(sys.argv)
window = FramelessWindow()
window.setWindowTitle("Fluent")
window.resize(900, 600)
window.show()
sys.exit(app.exec())
```

更多用法见 [主窗口](examples/main_window.py)、[亚克力窗口](examples/acrylic_demo.py) 和 [WebEngine](examples/web_engine.py)。

## 从上游迁移

把业务中的 `from qframelesswindow import ...` 改成 `from qframelesswindow_liber import ...`，子模块路径同样替换。原发行包 `PySideSix-Frameless-Window` 与本包独立，避免在同一窗口中混用两个包的窗口类、按钮或枚举。首轮仅迁移发行名、导入和资源，窗口材质行为与基线保持一致。

两个仓库放在同一父目录时，可在父目录的同一虚拟环境中联调。

```shell
python -m pip install -e ./PyQt-Frameless-Window -e ./PyQt-Fluent-Widgets
python -m pip check
```

## 构建与维护

在本仓库根目录构建 wheel。修改图标或资源前缀后，先用 `pyside6-rcc qframelesswindow_liber/_rc/resource.qrc -o qframelesswindow_liber/_rc/resource.py` 重新生成资源。

```shell
python -m pip install build
python -m build --wheel
```

窗口库负责原生窗口机制。Fluent 主题选择、控件适配和 Gallery 验收见[窗口材质与控件适配方案](https://github.com/liberalchang/PyQt-Fluent-Widgets/blob/PySide6/docs/设计文档/Fluent窗口材质与控件适配架构方案.md)。Windows 10 拖动亚克力窗口可能卡顿，系统贴靠功能需按平台验证。上游资料见[文档](https://pyqt-frameless-window.readthedocs.io/)与[贴靠说明](https://github.com/zhiyiYo/PyQt-Frameless-Window/issues/56)。

## 许可与来源

沿用 [LGPLv3](LICENSE)。Copyright © 2021 by zhiyiYo. Liber 维护 PySide6 分支及独立包命名。
