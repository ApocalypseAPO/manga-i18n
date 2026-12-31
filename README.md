<p align="center"><img src="src/resources/icons/icon.svg" width="88" alt=""></p>

# Manga I18n

Manga I18n 是一款漫画翻译桌面应用。你可以在 DeepSeek Harness（DSH）中提出翻译要求，在桌面端逐页审阅、精修和导出。

参考项目　<https://github.com/ogkalu2/comic-translate>

## 直接使用 Windows 版

在本仓库的 **Releases** 页面打开最新版本，展开 **Assets**，按需下载以下文件。

| 文件 | 用途 |
| --- | --- |
| `manga-i18n.exe` | 桌面程序，已内置文字检测、OCR 和图像修复模型，无需安装 Python 或另行下载模型 |
| `manga-i18n-dsh-plugin-<版本号>.zip` | DSH 翻译插件，仅在使用 DSH 翻译时需要 |

### 启动桌面程序

双击 `manga-i18n.exe`。从首页可以打开图片、漫画压缩包、PDF 或已有的 `.mi18n` 工程。只需手动编辑时，可以直接在桌面端操作。

### 用 DSH 翻译漫画

1. **安装插件。** 将插件 ZIP 解压到固定位置。在 DSH 中打开「插件 → 添加插件」，选择解压后包含 `package.json` 的整个 `dsh-plugin` 文件夹，启用「Manga I18n 漫画翻译」。安装后请保留该文件夹。
2. **发起翻译。** 保持桌面程序运行，在 DSH 中选择支持 Skill 和终端工具的预设，新建对话并输入类似下面的请求。

   > /manga-i18n 把 `D:\漫画\第 1 卷.cbz` 翻成简体中文，工程保存在原目录。对白尽量口语化，人名保留日文写法。

3. **逐页审阅。** 在对话中确认工程位置和处理范围。初译完成后，回到 Manga I18n，点击带圆点的页面，在右侧查看修改并接受或拒绝。需要改译时，直接告诉 DSH 页码和要求。
4. **导出成品。** 告诉 DSH 导出格式（CBZ、ZIP 或 PDF）和保存路径。保留 `.mi18n` 工程以便继续编辑，向读者分享导出的成品。

如果找不到技能或连接失败，请确认插件已启用，桌面程序正在运行且本机端口 `18181` 未被其他程序占用。更多说明见 [DSH 插件指南](dsh-plugin/README.md)。

## 在 PyCharm 中打开并运行源码

以下步骤以 Windows、PyCharm 和 Miniconda 为例。源码运行需要单独准备模型。

### 1. 打开项目并配置解释器

1. 克隆仓库或解压源码。在 PyCharm 中选择 **File → Open**，打开包含 `requirements.txt` 和 `src/` 的项目根目录。
2. 点击 Python 解释器选择器，进入 **Settings → Add Interpreter → Add Local Interpreter**，选择 **Conda**。
3. 新建名为 `manga-i18n` 的环境，选择 **Python 3.13**。如果已有这个环境，直接从列表中选用。详见 [PyCharm 的 Conda 配置说明](https://www.jetbrains.com/help/pycharm/conda-support-creating-conda-virtual-environment.html)。

### 2. 安装依赖并准备模型

在 PyCharm 的 **Terminal** 中切换到项目根目录，执行以下命令。若终端已激活 `manga-i18n`，可跳过第一行。若找不到 `conda` 命令，可改用 Miniconda Prompt。

```powershell
conda activate manga-i18n
python -m pip install -r requirements.txt
python src/prepare_models.py --download
```

模型默认保存到 `src/models/`。已有离线模型时，将它们放入该目录，或设置环境变量 `MANGA_I18N_MODELS` 指向模型目录，再运行 `python src/prepare_models.py` 校验即可。应用启动时不会自动下载模型。

### 3. 运行桌面程序

在项目树中右键 [src/manga_i18n.py](src/manga_i18n.py)，选择 **Run 'manga_i18n'**。也可以在项目根目录的终端运行 `python src/manga_i18n.py`。

使用 DSH 时，先关闭已运行的发行版，避免两个程序争用端口 `18181`。可直接将仓库中的 [dsh-plugin](dsh-plugin/) 文件夹按上面的步骤安装到 DSH，无需下载插件 ZIP。

### 可选操作

- **打包 Windows EXE**　在项目根目录运行 `python tools/build_exe.py`。脚本校验默认模型后生成 `dist/manga-i18n.exe`，不打包漫画数据和 DSH 插件。
- **双击工程启动源码版**　在 Windows 上运行一次 `python src/register_mi18n.py`，为当前用户注册 `.mi18n` 文件关联。移动项目或更换 Python 环境后需重新注册。

## 编辑与审阅技巧

- 在「视图：编辑」中调整文本框、原文、译文和排版，切回「视图：渲染」预览成品。
- 清除文字后仍有残字时，在「修复补丁」中用吸管点取邻近底色，再用覆色画笔或矩形填充。
- 审阅中途需要切换工程时，从左栏文件夹选择「暂存审核并打开其他工程…」。保留原路径和文件名，重新打开工程即可继续。
- 旧版 `.ctpr` 可交给 DSH 单独导入为新工程，原文件保持不变。

## 许可与致谢

本项目以 [Apache License 2.0](LICENSE) 开源。感谢[上游项目及贡献者](NOTICE)。模型来源和校验值见[模型登记表](src/modules/utils/download.py)，使用或分发权重时请留意各模型的许可。
