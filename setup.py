import setuptools


with open('README.md', encoding='utf-8') as f:
    long_description = f.read()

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
    url="https://github.com/liberalchang/PySide6-Frameless-Kit",
    project_urls={
        "Repository": "https://github.com/liberalchang/PySide6-Frameless-Kit",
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
    ]
)
