# FH6 Livery Importer——地平线6涂装导入器

[![License](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)
![Platform](https://img.shields.io/badge/Platform-Windows-blue)
![Language](https://img.shields.io/badge/Language-Python-3776AB)

这是一个适用于极限竞速：地平线6的，提高从文件导入涂装的效率的辅助工具。

本项目使用 GPT-6 Sol 和 GPT-6 Astra 辅助完成，我只做了开发统筹，UI设计和审核 ~~（震惊瘫坐.jpg）~~

~~当然这个README是我写的~~

## 功能特性

- **批量解包**：支持 ZIP、RAR、7z、嵌套压缩包及已解压的涂装目录。
- **重复检测**：检测完全重复及相似涂装，减少重复导入。
- **元数据管理**：查看车型、涂装名称和作者信息，支持编辑作者信息。
- **辅助定位**：默认采用基于 Raw Input 的鼠标滚轮辅助定位，无需模拟按键。
- **存档保护**：提供存档备份、写入保护、单条撤销及全量恢复功能。
- **批次管理**：保存导入进度，支持中断后继续处理。

## 使用前必读

> [!IMPORTANT]
> - 本工具对游戏存档的修改限于涂装相关操作，并在检测到游戏运行或存档同步时限制写入操作。
> - 默认的辅助定位功能通过 Windows Raw Input 监听用户的实际输入，不主动模拟键盘或鼠标操作。[关于 Raw Input](https://learn.microsoft.com/zh-cn/windows/win32/inputdev/about-raw-input)
> - 工具提供导入前的存档备份机制，默认备份目录为 `backup/`。
> - 请在退出游戏并确认存档同步完成后执行导入或恢复操作。

> [!WARNING]
> 模拟按键定位为可选功能，默认关闭，启用该功能可能增加反作弊风险。

> [!CAUTION]
> 本工具属于非官方第三方工具，无法保证使用过程中不存在存档损坏或账号处罚风险。使用者应自行评估相关风险，并对使用行为及其后果负责。

## 截图

<h3>导入界面</h3>
<img src="./figs/preview_0.png" width="100%" alt="主界面">

<h3>涂装定位器</h3>
<img src="./figs/preview_1.png" width="100%" alt="涂装审核界面">

## 开发背景

由于扎啤 PG 的脑瘫操作，地平线6的涂装社区陷入腥风血雨，不少涂装师放弃了游戏内共享，而是转为使用文件形式分享。

通常而言，从文件导入需要这几步：

0. 下载涂装文件
1. 解压压缩包，获得涂装文件
2. 导入游戏存档目录
3. 使用涂装浏览器等工具，手动寻找并去除重复涂装，删除旧版本涂装
4. 在游戏中依次定位去重后的涂装，并套用

为了能够提高从文件导入涂装的效率，本程序部分自动化了上述 1-4 步。

依旧由于脑瘫 PG 的扎啤操作，地平线 6 的 mod 检测变得严格，基于按键模拟输入的涂装定位器不再可用，本程序完成了必要的功能（基于监听输入的半自动定位）。

## Windows 免安装版

1. 前往 [Releases](https://github.com/zch9241/fh6_livery_importer/releases) 下载以 `-win64.zip` 结尾的压缩包，适用于 Windows 10 / 11 x64，无需安装 Python 或 uv。
2. 完整解压到有写入权限的文件夹，保留与 EXE 同级的 `_internal` 目录。
3. 双击 `FH6-Livery-Importer.exe`，等待默认浏览器打开本地界面。使用期间请保持终端窗口开启。

默认备份和批次目录为 EXE 旁的 `backup` 和 `staging`。升级前请保留这两个目录，未完成的批次请保持原路径。设置和最近记录保存在 `%LOCALAPPDATA%\FH6LiveryImporter`。

## 从源码运行
- Windows 10 / 11
- Python 3.13+
- [uv](https://docs.astral.sh/uv/)
- 《极限竞速：地平线 6》

### 快速开始

克隆仓库：

```bash
git clone https://github.com/zch9241/fh6_livery_importer.git
cd fh6_livery_importer
```

安装依赖：

```bash
uv sync
```

启动工具：

```bash
uv run livery_app.py
```

也可以在安装依赖后双击 `start_livery_importer.cmd` 启动。

启动后，工具将在默认浏览器中打开本地 Web UI。
使用期间请保持终端窗口开启。

### 构建和发布（维护者）

在 Windows x64 上安装带有 Tcl/Tk 的 Python 3.13、Git、uv 和 Node.js，在仓库根目录用 PowerShell 执行以下命令。任一步失败时先排查错误。

```powershell
uv sync --locked --group build --python 3.13
$env:PYTHONUTF8 = '1'
.venv\Scripts\python.exe -m unittest discover
node test_cache_storage.mjs
.venv\Scripts\python.exe scripts/build_release.py
```

构建脚本会自检 EXE 并在 `dist/` 生成 ZIP 和 `SHA256SUMS.txt`。界面资源从 Git 跟踪的文件中复制，新增资源需先加入 Git。

在 GitHub Actions 中手动运行 **Windows release** 可以下载测试包。正式发版时，确认 `pyproject.toml` 和 `uv.lock` 中的版本一致，提交并推送所有改动，再为该提交推送对应标签，例如 `git tag v0.1.0` 和 `git push origin v0.1.0`。工作流通过测试和构建后会创建 Release 草稿。下载草稿附件，解压试运行，检查文件选择器、定位浮窗和备份路径，确认无误后手动发布。
## 工具运行流程

### 1. 启动工具

### 2. 从下载涂装到写入存档

#### 2.1 准备文件

把下载的涂装包放进同一个文件夹下。工具会扫描 ZIP、RAR、7z 和嵌套压缩包，也能识别已解压的涂装目录。

#### 2.2 新建导入批次

> [!IMPORTANT]
> 退出 FH6，等存档同步完成后再继续

在首页点“新建批次”，选择下载目录，核对识别到的游戏账号。

手动选择正式存档时，选存档下的 `current/ContainersRoot` 目录。使用独立存档副本时，选副本的 `ContainersRoot` 并勾选“使用存档副本”。点“核对路径”，确认写入位置和全量恢复范围后点“开始全量备份”。

#### 2.3 等待备份和查重

工具会先做全量备份，再将要导入的涂装与已有的同车型涂装比较

当 `header`、`C_livery`、`bigThumb.webp` 三个文件都完全一致时，会自动清理多余的暂存副本（下载原件会保留）

#### 2.4 同批审核

先处理列表顶部的同名目录冲突，再查看相似涂装。点同车型的两份涂装上的“对照”可以并排查看，展开“其他候选”可查看普通候选。处理完冲突后点“进入存档审核”。

**目标目录同名的候选最多保留一份！**

#### 2.5 存档审核

存档审核默认显示待核对的涂装。可按名称、车型、作者或编号搜索，也可用“上一份”和“下一份”切换。提交审核决定后，待核对列表会继续显示下一份涂装。

有几种情况：

1. 若要导入新涂装，就点“加入待导入”。
2. 如果打算用新版替换旧版（比如新涂装是V2，已有涂装是V1），可先在右侧把旧版涂装“标记为待删除”，再点“加入待导入”。这个标记供稍后进游戏手动清理。

**目标目录已经被占用的候选无法直接覆盖导入！**

#### 2.6 预览并写入

- 在“元数据预览”核对车型、涂装名、作者、日期和纹饰数量。“技术详情”可查看描述、各投影面计数、分组、遮罩、光栅图形和车漆信息。记录时间没有时区，来源状态显示存档原值。若声明数量与实际解析结果不同，界面会分别列出。
- 修改作者时，可手动填写显示名和身份字段，也可从存档中选择作者填入。清空显示名会出现提示，仍可确认保存。仅改名会保留两处原始身份字段，即使它们原本不同。身份字段须为 16 位十六进制字符，修改时同步写入 `header` 和 `C_livery`。预览中的修改保存在暂存涂装中，可在导入前还原。
- “修改存档涂装作者”直接处理存档中的普通涂装。先读取并备份，再核对修改前后的值。身份从存档作者列表选择。身份前缀检查只判断格式，无法验证账户是否存在或作品归属。

- 在“导入与恢复”核对写入位置和待导入清单。关闭游戏并等待同步完成，点“确认写入存档”，再在弹窗中点“确认写入”。

### 3. 在游戏里找到导入的涂装

> [!IMPORTANT]
>
> - 首次使用定位前，打开“辅助工具 → 涂装定位器 → 校准”，按提示完成定向和两次滚轮测量。
>
> - 每手动删除一份旧版，返回工具确认位置已刷新（或点击刷新按钮），再回到游戏定位下一份涂装，防止位置变化导致计算出错。

1. 启动 FH6，进入“我的设计”
2. 点目标卡片的“定位”
3. 切回游戏，选中第 1 列第 1 行的涂装（也就是第一个涂装）
4. 按浮窗提示手动滚动，核对目标涂装后即可套用or删除

### 4. 继续批次或撤销导入

打开“批次记录”，从最近批次选择“核对批次”，也可以浏览暂存目录中的 `manifest.json`。核对后可按批次阶段继续查重或审核，有导入记录的批次也提供“查看导入记录”“游戏内位置”和“恢复选项”。

需要回退时，退出游戏并等待同步完成。可以在“导入记录”中对单条涂装使用“撤销新增”或“仅还原作者”，也可以在“备份与恢复”中使用“恢复全量备份”。

全量恢复会把整个目标存档回退到备份时的状态，确认前请核对影响范围。

## 致谢与参考项目

感谢以下开源项目及其开发者为本项目提供的数据、技术参考和基础组件。

- [FH6 Livery Viewer](https://github.com/Hx-zh/fh6-livery-viewer)：本项目使用其维护的 [`cars.json`](https://github.com/Hx-zh/fh6-livery-viewer/blob/main/cars.json) 车型 ID 与名称对照表。
- [Forza Horizon Livery Inspector](https://github.com/Dr-hydra/forza-horizon-livery-inspector)：为涂装文件格式及图层数据的解析提供参考与代码支持。
- [Forza Livery Gallery](https://github.com/gradbradice/forza-livery-gallery)：为涂装浏览与管理功能的开发提供参考。
- Forza Header Editor (原始仓库未知)：为涂装header解析提供参考。
- [Beer CSS](https://github.com/beercss/beercss)：本项目使用的 Material Design 前端 UI 框架。
- [Material Symbols](https://github.com/google/material-design-icons)：本项目使用的图标字体。

## Special Thanks

- `GPT-6.2 Sol` `GPT-6.2 Astra`：完成了项目的主要开发工作
- `GPT 6.2 Thinking`：为前端界面修改提出了宝贵意见

## 开源许可（License）

本项目采用 [GNU Affero General Public License v3.0](LICENSE)（AGPL-3.0）开源。

本项目使用的第三方代码、数据及资源遵循其各自的许可证，具体声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

本项目为非官方社区工具，与 Microsoft、Xbox Game Studios、Playground Games 及 Turn 10 Studios 无官方关联。

## 问题反馈

如果在使用过程中遇到问题，或有新的功能建议，
欢迎通过 [Issues](https://github.com/zch9241/fh6_livery_importer/issues) 反馈。

提交 Bug 时，建议附带以下信息：

- 操作系统及游戏版本
- 工具版本或 Git Commit
- 问题描述及复现步骤
- 相关报错信息或截图

请勿在公开 Issue 中上传包含个人账号信息的完整游戏存档。
