# 第三方运行时

Windows x64 便携包带有来自 Python Software Foundation 的 CPython 3.14.10 Windows embeddable package。上游许可及第三方声明见 `runtime/LICENSE.txt`。

上游下载地址见 [Python 3.14.10 发布页](https://www.python.org/downloads/release/python-31410/)。原始 x64 嵌入包的 SHA-256 为 `90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159`。

打包时在 `runtime/python314._pth` 中加入了应用目录。Python 运行时的二进制和许可证保持上游文件内容。
