# FH6 Livery Importer——地平线6涂装导入器

[![License](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)
![Platform](https://img.shields.io/badge/Platform-Windows-blue)
![Language](https://img.shields.io/badge/Language-Python-3776AB)

这是一个适用于极限竞速：地平线6的，提高从文件导入涂装的效率的辅助工具。

本项目使用 GPT-6 Sol 和 GPT-6 Astra 辅助完成，我只做了开发统筹，UI设计和审核 ~~（震惊瘫坐.jpg）~~

~~当然这个README是我写的~~

> [!IMPORTANT]
> 目前项目处于低频维护状态，近期暂无充足时间进行功能开发和问题修复。
>
> v0.3.0 Beta 已开放测试，部分新增功能仍处于实验阶段，
> 可能存在性能、兼容性及显示异常等问题。
>
> 追求稳定性的用户建议继续使用 v0.2.0 正式版。
> 使用测试版前请务必自行备份游戏存档。
>
> 欢迎通过 Issues 反馈问题，但暂时无法保证回复和修复时间。

## 功能特性

- **批量解包**：支持 ZIP、RAR、7z、嵌套压缩包及已解压的涂装目录。
- **元数据管理**：查看车型、涂装名称和作者信息，支持编辑作者信息。
- **辅助定位**：默认采用基于 Raw Input 的鼠标滚轮辅助定位，无需模拟按键，理论更安全。
- **存档安全**：提供存档备份、写入保护、单条撤销及全量恢复功能。
- **批次管理**：保存导入进度，支持中断后继续处理。

## 使用前必读

> [!IMPORTANT]
>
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

## 从二进制文件运行

1. 前往 [Releases](https://github.com/zch9241/fh6_livery_importer/releases) 下载以 `-win64.zip` 结尾的压缩包，适用于 Windows 10 / 11 x64，无需配置环境。
2. 完整解压到有写入权限的文件夹，保留与 EXE 同级的 `_internal` 目录。
3. 双击 `FH6-Livery-Importer.exe`，等待默认浏览器打开本地界面。使用期间请保持终端窗口开启。

默认备份和批次目录为 EXE 旁的 `backup` 和 `staging`。升级前请保留这两个目录，未完成的批次请保持原路径。

设置和最近记录保存在 `%LOCALAPPDATA%\FH6LiveryImporter`，若不再需要该软件，可安全删除此目录。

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

在 Windows x64 上安装带有 Tcl/Tk 的 Python 3.13、Git、uv、Node.js 和 Visual Studio 2022 的 C++ 桌面开发工具及 Windows SDK。在开发人员 PowerShell 中进入仓库根目录。首次构建时准备两个独立的干净源码目录。

```powershell
git clone https://github.com/GameTechDev/PresentMon.git build/PresentMon
git -C build/PresentMon checkout --detach 95d0312ab564d89f4b98278a3501ba347259f6cb
git clone https://github.com/USCiLab/cereal.git build/cereal
git -C build/cereal checkout --detach ebef1e929807629befafbb2918ea1a08c7194554
```

运行测试并打包。已有对应源码时，可用 `--presentmon` 和 `--cereal` 指定目录。

```powershell
uv sync --locked --group build --python 3.13
$env:PYTHONUTF8 = '1'
uv run --locked --group build python -m unittest discover
node test_cache_storage.mjs
uv run --locked --group build python scripts/build_release.py
```

构建脚本会自检 EXE 并在 `dist/` 生成 ZIP 和 `SHA256SUMS.txt`。

## 工具运行流程

### 1. 启动工具

### 2. 工具的操作流程

#### 2.1 准备文件

把下载的涂装包放进同一个文件夹下。工具会扫描 ZIP、RAR、7z 和嵌套压缩包，也能识别已解压的涂装目录。

#### 2.2 新建导入批次

> [!IMPORTANT]
> 退出 FH6，等存档同步完成后再继续！

在首页点“新建批次”，选择下载目录，核对识别到的游戏账号。

手动选择正式存档时，选存档下的 `current/ContainersRoot` 目录。使用独立存档副本时，选副本的 `ContainersRoot` 并勾选“使用存档副本”。点“核对路径”，确认写入位置和全量恢复范围后点“开始全量备份”。

> [!TIP]
> 暂存目录可以命名为staging，备份目录可以命名为backup
>
> <h3>一个正确示例</h3>
> <img src="./figs/preview_2.png" width="100%" alt="一个正确示例">

#### 2.3 等待备份和查重

工具会先做全量备份，再将要导入的涂装与已有的同车型涂装比较

当 `header`、`C_livery`、`bigThumb.webp` 三个文件都完全一致时，会自动清理多余的暂存副本（下载原件会保留）

#### 2.4 同批审核

先处理列表顶部的同名目录冲突，再查看相似涂装。点同车型的两份涂装上的“对照”可以并排查看，展开“其他候选”可查看普通候选。处理完冲突后点“进入存档审核”。

**目标目录同名的候选最多保留一份！**

同批审核、存档审核和元数据预览都可以按“生成检测（实验性）”筛选。

| 检测结果 | 含义 |
| --- | --- |
| 可能由程序生成 | 发现多色简单图形拼贴，或较大分组中连续同色纹饰的位置跳跃明显（打开详情可查看投影面、命中特征和算法版本） |
| 未发现明显特征 | 没有命中上述规则，包括没有纹饰的涂装。 |
| 无法分析 | 正文缺失、损坏或纹饰结构暂不支持（可在详情中核对原因） |

#### 2.5 存档审核

存档审核默认显示待核对的涂装。可按名称、车型、作者或编号搜索，也可用“上一份”和“下一份”切换。提交审核决定后，待核对列表会继续显示下一份涂装。

有几种情况：

1. 若要导入新涂装，就点“加入待导入”。
2. 如果打算用新版替换旧版（比如新涂装是V2，已有涂装是V1），可先在右侧把旧版涂装“标记为待删除”，再点“加入待导入”。这个标记供稍后进游戏手动清理。

**目标目录已经被占用的候选无法直接覆盖导入！**

#### 2.6 预览并写入

##### 2.6.1 元数据预览

- 在这个版块，你可以核对车型、涂装名、作者、日期和纹饰数量。点按“技术详情”可查看涂装元数据，包括但不限于描述、各投影面计数、分组、遮罩、光栅图形和车漆信息等。
- 修改作者时，可手动填写显示名和身份字段，也可从存档中选择作者填入（程序设计上允许空作者名，但会给出提示）。仅改名会保留两处原始身份字段，即使它们原本不同。身份字段须为 16 位十六进制字符，修改时同步写入 `header` 和 `C_livery`。预览中的修改保存在暂存涂装中，可在导入前还原。

##### 2.6.2 导入与恢复

在这个版块，你可以核对写入位置和待导入清单。在关闭游戏并等待同步完成后，程序才会允许写入存档。

### 3. 在游戏里找到导入的涂装

#### 3.1 动态补偿所需的帧时间采集器

绿色版在 `tools` 目录中附带基于 [PresentMon 2.6.1](https://github.com/GameTechDev/PresentMon/releases/tag/v2.6.1) 自行编译的低延迟命令行版。请完整解压。导入器会优先校验并使用随包文件，无需单独安装。可以在“设置 → 涂装定位器”关闭动态补偿。

从源码运行时，可将官方文件 `PresentMon-2.6.1-x64.exe` 放在 `%LOCALAPPDATA%\FH6LiveryImporter\tools`。绿色版的内置采集器不可用时也会检查这个目录，优先尝试通过校验的本地低延迟版。未收到帧数据时仍可使用原始滚轮计数。

#### 3.2 定位流程

1. 启动 FH6，进入“我的设计”
2. 点目标卡片的“定位”
3. 切回游戏，选中第 1 列第 1 行的涂装（也就是第一个涂装）
4. 按浮窗提示手动滚动，核对目标涂装后即可套用 or 删除

> [!IMPORTANT]
>
> - 首次使用定位前，打开“辅助工具 → 涂装定位器 → 校准”，按提示完成定向和两次滚轮测量。
>
> - 每手动删除一份旧版，返回工具确认位置已刷新（或点击刷新按钮），再回到游戏定位下一份涂装，防止位置变化导致计算出错。
>
> - 定位器中的生成检测为实验性功能。重复标记表示当前存档中有其他涂装的 `C_livery` 正文完全相同。没有标记的涂装仍可能外观相似。

在首页打开涂装定位器后，点击卡片名称即可查看元数据。只读时可搜索和定位。关闭游戏、等待同步结束并结束定位后，可选择“修改作者”。首次修改会先创建并校验全量备份，核对预览后再确认写入。只能修改支持的普通涂装目录。也可以在同一位置撤销上次作者修改。

> [!TIP]
> 在“设置 → 涂装定位器”中可以开关“动态补偿”功能，这是一个有利于提升定位精度的功能，虽然即使开启了这个功能，依旧不能实现完全精准定位，但比单纯监听滚轮输入的精度更高。
>
> 不建议过快地滚动滚轮，这会导致定位偏移变大。

#### 3.3 可选的滚轮偏差实验

> [!NOTE]
> 这个功能一般用不上，是开发过程中用来确认动态补偿定位精度用的，留作纪念。

完成校准并结束当前定位后，打开“涂装定位器 → 测量记录”，展开底部的“高级诊断（偏差实验）”。选中列表中段的当前涂装，选择滚动方式和滚轮模式。实验的帧时间采集选项独立于定位设置，默认自动采集，也可选择“不采集”。

1. 点击“开始实验”，切回游戏，等浮窗显示近期提交帧率后再滚动。每次最多采集 120 秒。
2. 开启帧采集后，浮窗会在滚动时同时显示动态估计和原始列号。下一帧尚未到达时，先按最近的完整帧间隔估计，收到下一帧后自动校正。
3. 等动画结束后切回工具，选中实际停留的涂装，点击“记录所选落点”。
4. 查看原始计数、固定补偿、动态补偿和逐帧合并的结果。

事件与结果保存在 `%LOCALAPPDATA%\FH6LiveryImporter\wheel-navigator\trials`。如果你使用从源码启动本软件，可用 `uv run python wheel_trial.py` 按条件汇总误差。

### 4. 继续批次或撤销导入

在“概览-继续已有批次”界面可以从保存的状态继续审核。

需要回退时，退出游戏并等待同步完成。可以在“导入记录”中对单条涂装使用“撤销新增”或“仅还原作者”，也可以在“备份与恢复”中使用“恢复全量备份”。

> [!IMPORTANT]
> 全量恢复会把整个目标存档回退到备份时的状态，这部分我没有做正式的验证，因此仅作为坏档之后的最后备份手段，也建议使用者手动复制存档而不是使用该功能恢复存档。

## 辅助工具

在“辅助工具”界面提供了一些实用工具，比如涂装定位器，修改涂装作者，清理缓存之类的，这部分留给使用者自行探索吧。

<img src="./figs/preview_3.png" width="100%" alt="辅助工具">

### 3D 涂装预览（原型）

在涂装定位器、修改存档涂装作者、同批审核、元数据预览和导入与恢复中，点击卡片上的“3D 预览”。关闭弹窗后可继续原来的操作。待导入涂装使用暂存副本，已导入涂装使用已核实的存档文件。

也可以在首页打开“辅助工具 → 3D 涂装预览”。需要本机安装 FH6，并使用支持 WebGL 2 的浏览器。无需启动游戏。工具只读取本机资源和涂装，不修改存档。

1. 如果未自动找到游戏，点击“游戏目录”，选择包含 `media` 的 FH6 安装目录。手动选择只在当前页面生效。
2. 点击“从存档选择”，指定 `ContainersRoot` 并读取存档。使用独立副本时勾选“使用存档副本”。可以按涂装名称、作者或车辆 ID 搜索。也可以点击“打开涂装文件”，直接选择解包后的 `C_livery` 或 `*.C_livery`。
3. 拖动旋转，右键拖动平移，滚轮缩放。点击“画质与部件”调整模型精度、纹理精度和可选部件。关闭预览会释放当前模型。

在“画质与部件”中可以查看原厂前后轮规格。原型暂用 [FH6 Livery Viewer 整理的轮组数据](THIRD_PARTY_NOTICES.md#local-3d-preview)，随工具离线提供，目前收录 705 款车型。游戏更新后，新车可能尚未收录。此时工具会按轮拱估算轮胎尺寸，并在预览下方提示。后续计划由本项目从本机游戏数据自行提取和校验规格，跟进新增车型。

预览使用原厂轮组，暂不还原玩家改装的轮胎和悬架设置。卡钳按模型材质和可识别的涂装配色显示。车漆、玻璃、灯具和胎面细节为模拟效果。缺少纹饰或部件时，请留意预览下方的提示。实际效果以游戏内为准。

## 致谢与参考项目

感谢以下开源项目及其开发者为本项目提供的数据、技术参考和基础组件。

- [FH6 Livery Viewer](https://github.com/Hx-zh/fh6-livery-viewer) 提供了 [车型 ID 与名称对照表](https://github.com/Hx-zh/fh6-livery-viewer/blob/main/cars.json) 和 [原厂轮组规格表](https://github.com/Hx-zh/fh6-livery-viewer/blob/17f4880d63d7770d73641e8c2286b1273383d4ad/viewer3d/assets/cars/wheel_sizes.json)。
- [Forza Horizon Livery Inspector](https://github.com/Dr-hydra/forza-horizon-livery-inspector)：为涂装文件格式及图层数据的解析提供参考与代码支持。
- [Forza Livery Gallery](https://github.com/gradbradice/forza-livery-gallery)：为涂装浏览与管理功能的开发提供参考。
- [ForzaLiveryStudio](https://github.com/Arstz/ForzaLiveryStudio) 提供了车辆资源格式、材质和纹饰编号的参考。
- Forza Header Editor (原始仓库未知)：为涂装header解析提供参考。
- [Beer CSS](https://github.com/beercss/beercss)：本项目使用的 Material Design 前端 UI 框架。
- [Material Symbols](https://github.com/google/material-design-icons)：本项目使用的图标字体。

## Special Thanks

- `GPT 6.2 Sol` `GPT 6.2 Astra` `GPT 6.3 Astra`：完成了项目的主要开发工作
- `GPT 6.2 Thinking`：为项目规划和审查提出了宝贵意见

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
