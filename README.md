# MXDexDeviceController

整机 RGB 灯光、逐控制器风扇、整机水冷显示屏、NVIDIA GPU 超频调校统一控制台程序。

- 项目简称：**MDC**
- 当前版本：`v0.18.5`
- 运行平台：Windows 10 / 11 x64
- 运行环境：Python 3.9+（核心零第三方 Python 依赖）
- 开源许可：GPL-2.0-or-later，详见[13. 许可证](#13-许可证)

## 文档导航

| 文档 | 内容 |
|---|---|
| [README.md](README.md) | 使用、功能与实现说明（本文件） |
| [LICENSE](LICENSE) | GNU General Public License v2.0 完整条款 |
| [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) | 第三方组件、参考项目与许可说明 |
| [CHANGELOG.md](CHANGELOG.md) | 全部版本更新日志与版本号递增规则 |
| [PLAN.md](PLAN.md) | 项目规划：现状基线、已知限制与技术债、路线图 |
| [DEVICE_ADAPTER_GUIDE.md](DEVICE_ADAPTER_GUIDE.md) | 设备适配指南：面向开发者的适配器架构、接口、配置、测试与提交规范 |
| [requirements.txt](requirements.txt) | Python 运行环境与可选增强依赖说明 |
| [config/device_support.json](config/device_support.json) | 设备支持列表（型号、适配器、能力与默认参数） |
| [config/devices.json](config/devices.json) | 本机设备清单（实例，可引用 `support_id`） |
| [config/wireless_devices.json](config/wireless_devices.json) | 无线外设电池监测清单 |
| [native/build.bat](native/build.bat) | WebView2 原生宿主编译脚本 |
| [tests/](tests/) | 单元测试目录 |

## 目录

- [1. 项目概览](#1-项目概览)
- [2. 运行平台与交互形式](#2-运行平台与交互形式)
- [3. 快速开始](#3-快速开始)
  - [3.1 环境要求](#31-环境要求)
  - [3.2 启动方式](#32-启动方式)
  - [3.3 常用子命令](#33-常用子命令)
- [4. 面板与后台运行](#4-面板与后台运行)
  - [4.1 面板页面与交互](#41-面板页面与交互)
  - [4.2 窗口、托盘与单实例](#42-窗口托盘与单实例)
  - [4.3 任务栏监控](#43-任务栏监控)
  - [4.4 虚拟设备](#44-虚拟设备)
  - [4.5 依赖检查与自动安装](#45-依赖检查与自动安装)
  - [4.6 通知设置](#46-通知设置)
  - [4.7 关于页](#47-关于页)
- [5. 硬件控制指南](#5-硬件控制指南)
  - [5.1 灯光控制](#51-灯光控制)
  - [5.2 风扇控制](#52-风扇控制)
  - [5.3 水冷显示屏控制](#53-水冷显示屏控制)
  - [5.4 GPU 超频调校](#54-gpu-超频调校)
  - [5.5 无线设备电量](#55-无线设备电量)
  - [5.6 场景预设与实时监测](#56-场景预设与实时监测)
  - [5.7 设备管理](#57-设备管理)
  - [5.8 状态监测与持久化](#58-状态监测与持久化)
- [6. 设备映射与执行模式](#6-设备映射与执行模式)
- [7. 扩展新的设备类型](#7-扩展新的设备类型)
- [8. 目录结构](#8-目录结构)
- [9. 测试与重建宿主](#9-测试与重建宿主)
  - [9.1 自动打包与发布](#91-自动打包与发布)
- [10. 注意事项](#10-注意事项)
- [11. 版本号与更新日志](#11-版本号与更新日志)
- [12. 使用与依赖的代码项目和借鉴与参考的代码项目和致谢](#12-使用与依赖的代码项目和借鉴与参考的代码项目和致谢)
  - [12.1 使用与依赖的代码项目](#121-使用与依赖的代码项目)
  - [12.2 借鉴与参考的代码项目](#122-借鉴与参考的代码项目)
  - [12.3 致谢](#123-致谢)
- [13. 许可证](#13-许可证)

## 1. 项目概览

MXDexDeviceController（简称 **MDC**，下同）是面向 Windows 10 / 11 x64 的整机硬件统一控制台，覆盖 RGB 灯光、逐控制器风扇、水冷显示屏、NVIDIA GPU 超频、无线外设电量、任务栏监控与可选依赖安装，提供交互式命令行（TUI）、CLI 子命令、WebView2 可视化面板与后台托盘四种入口。

- **多硬件统一控制**：七彩虹 GPU（NVAPI I2C）、华擎主板 USB HID、Monka K100 键盘、罗技 G502 LIGHTSPEED 鼠标、光威 DDR5 内存灯条（ENE DRAM SMBus）、Nuvoton NCT6799D 风扇控制器、利民 Dynamic Vision / 寒冰堡垒水冷屏、NVIDIA GPU 超频、三款无线外设电量与 Windows 任务栏监控。
- **直控优先、明确降级**：优先真实硬件直控（`real`）；设备不可用时退回桥接文件（`bridge`）或虚拟仿真（`simulated`），并在面板提示与事件日志留痕。
- **零第三方 Python 核心依赖**：仅使用 Python 3.9+ 标准库；Pillow 与 ffmpeg 只作为水冷屏可选增强（缺失时自动退化，可由首次依赖向导安装或手动填写路径，详见 [requirements.txt](requirements.txt)）。
- **本地离线与最小权限**：页面服务仅绑定 `127.0.0.1` 随机端口、同源加载，不联网、不暴露到局域网；日常运行普通权限，SCSI 屏直连、GPU 超频写入与结束占用进程通过一次性 UAC 提权助手完成。
- **安全边界**：不刷 BIOS、不安装新的内核过滤驱动；退出时恢复硬件默认或自动回滚（详见「[10. 注意事项](#10-注意事项)」）。

项目定位、原则、已知限制与后续路线图见 [PLAN.md](PLAN.md)；各版本变更见 [CHANGELOG.md](CHANGELOG.md)。

## 2. 运行平台与交互形式

| 项目 | 说明 |
|---|---|
| 目标平台 | **Windows 10 / 11 x64**（已针对本机 ASRock B650E PG Riptide WiFi + 七彩虹 iGame 水神 RTX 4070 Neptune + 利民水冷验证） |
| 运行时 | Python 3.9+（本机 3.14.7），**核心运行零第三方 Python 依赖**，仅用标准库；GPU 灯控依赖系统自带 `nvapi64.dll`，内存灯控复用系统已有 `inpoutx64.dll`/驱动（iGameCenter 安装）或 ENE `CTIIO` 驱动，界面依赖系统内置 **Microsoft Edge WebView2 Runtime**（Windows 10/11 预装） |
| 交互形式 | **命令行 + WebView2 可视化面板并存**：① 不带参数进入交互式命令行菜单（TUI）；② 带子命令参数以 CLI 执行；③ `panel` 打开 WebView2 网页绘制的现代化面板；④ `background` 后台常驻系统托盘 |
| 界面架构 | 原生 Win32 C 宿主 `bin/MXDexWebViewHost.exe` 承载 Edge WebView2 消息循环 → 加载本地 HTTP/JSON 服务提供的 `webui/index.html` → 通过 `/api/state` 与 `/api/action` 与 Python 核心通信；避免 Python ctypes 与 Chromium 消息循环的 SEH 冲突 |
| 开机自启动 | 通过 `HKCU\...\Run` 注册表项实现（无需管理员权限），使用 `pythonw.exe --background` 无控制台窗口启动，开机后仅托盘常驻，双击托盘再唤起 WebView2 面板 |
| 权限 | 普通用户即可（NVAPI I2C 与标准 USB HID 直控均无需管理员权限、无需内核驱动；内存灯控复用系统已安装的 `inpoutx64` 驱动，同样无需额外安装驱动或管理员权限）；寒冰堡垒 2.4 寸 SCSI 屏首次直连需一次性 UAC 授权（启动本机回环的提权助手进程，无需以管理员运行整个面板）；NVIDIA GPU 超频（NVML）只读监控无需授权，首次写入（应用/确认/默认）同样经一次性 UAC 启动本机回环的 `gpu-oc-helper` 提权助手（`runtime/gpu_oc_helper.json` / `.log`） |
| 安全边界 | 不刷 BIOS、不安装新的内核过滤驱动；主板灯效优先走板载 USB HID 控制器（26CE:01A2）而非 SMBus；内存灯效通过已有 inpoutx64 驱动访问 AMD FCH SMBus，并用 `Global\\Access_SMBUS.HTP.Method` 与 iGameCenter/ASRock 等灯控程序串行；无法直连的设备退回桥接文件协同 |

## 3. 快速开始

### 3.1 环境要求

- Windows 10 / 11 x64，Python 3.9 及以上版本（本机验证环境为 3.14.7）。
- 系统内置 Microsoft Edge WebView2 Runtime（Windows 10/11 预装）。
- 核心运行仅依赖标准库，**无需 `pip install` 任何第三方包**。
- 可选增强依赖见 [requirements.txt](requirements.txt)：Pillow（水冷屏字体 / 图片 / GIF 渲染推荐安装）与 ffmpeg（视频播放及无 Pillow 时转码所需）。首次启动时会自动检查并可引导安装。

### 3.2 启动方式

```powershell
cd C:\path\to\MXDexDeviceController

# 交互式命令行控制台（TUI，不带参数）
python MXDexDeviceController.py

# WebView2 可视化面板（双击 MXDexDeviceController.pyw 亦可无控制台打开）
python MXDexDeviceController.py panel

# 后台常驻托盘（无窗口、无控制台，实时监测）
python MXDexDeviceController.py background

# 退出正在运行的面板/后台程序（托盘不可用时的兜底方式）
python MXDexDeviceController.py stop

# 开机自启动管理
python MXDexDeviceController.py autostart enable   # 启用（开机后后台常驻）
python MXDexDeviceController.py autostart disable  # 关闭
python MXDexDeviceController.py autostart status   # 查看状态与自启命令
```

入口文件：[MXDexDeviceController.py](MXDexDeviceController.py)（CLI / TUI / 子命令）与 [MXDexDeviceController.pyw](MXDexDeviceController.pyw)（双击无控制台打开面板）。

### 3.3 常用子命令

```powershell
# 状态与只读探测
python MXDexDeviceController.py status            # 整机状态与遥测
python MXDexDeviceController.py probe             # 只读硬件探测
python MXDexDeviceController.py ranges            # 查看全部可调参数范围
python MXDexDeviceController.py presets           # 查看场景预设
python MXDexDeviceController.py monitor --interval 1 --duration 10   # 实时轮询监测

# 设备管理：可控制开关 / 改名 / 重置名称 / 在线详情
python MXDexDeviceController.py devices                    # 设备管理列表（可控制 / 在线详情）
python MXDexDeviceController.py devices disable rgb.monka_k100
python MXDexDeviceController.py devices enable rgb.monka_k100
python MXDexDeviceController.py devices rename rgb.gpu_neptune "主显卡灯"
python MXDexDeviceController.py devices reset-name rgb.gpu_neptune
python MXDexDeviceController.py devices delete <已离线设备ID>   # 仅确认完全离线的设备可删除

# 设备支持列表（独立文件 config/device_support.json，可 --json 整体导入数据库）
python MXDexDeviceController.py support
python MXDexDeviceController.py support --json

# 无线设备电池电量（Monka K100 / 罗技 G502 LIGHTSPEED / 赛睿寒冰豆 Arctis GameBuds）
python MXDexDeviceController.py battery
python MXDexDeviceController.py battery --json
```

各硬件的完整命令示例见「[5. 硬件控制指南](#5-硬件控制指南)」，设备管理状态与支持列表见「[5.7 设备管理](#57-设备管理)」。

## 4. 面板与后台运行

### 4.1 面板页面与交互

- 可视化面板由 WebView2（Edge Chromium）绘制，分为「总览与监测 / 无线设备电量 / 设备管理 / RGB 灯光 / 虚拟设备 / 风扇控制 / 水冷显示屏 / GPU 超频 / 任务栏监控 / 设置 / 关于」**11 个标签页**，参数范围与命令行完全一致。
- 支持颜色选择器、左侧导航「自定义排序」（点击后拖动功能页调整顺序并保存到 `runtime/preferences.json` 的 `nav_order`）、渐变灯效预览、圆形占空比仪表、温度-占空比曲线编辑、水冷屏实时 Canvas 预览、类七彩虹 iGC 的 GPU 超频调校页（性能调节 / 散热调节 / 安全时间倒计时 / 实时监测）、设备管理（可控制勾选、在线详情、改名/重置）、设备支持列表与事件日志。
- 设备列表支持按类别「全部 / RGB 灯光 / 风扇 / 水冷屏 / GPU 超频」筛选并显示各类别设备数量；所有虚拟仿真设备（`adapter=virtual`）在设备列表与设备管理列表中统一置底显示。
- 已取消「可控制」勾选的设备不在总览设备列表中显示，仅在列表底部以弱提示显示已隐藏数量，无隐藏设备时不显示该提示。
- 面板显示时每 60 秒自动刷新一次数据；面板关闭或最小化时暂停刷新，重新显示时立即刷新一次并恢复计时。
- 页面服务仅绑定 `127.0.0.1` 随机端口，同源加载，不联网、不暴露到局域网。

### 4.2 窗口、托盘与单实例

- **窗口大小与位置记忆**：默认窗口为 1680×1000（按屏幕工作区自动收缩并居中，设备列表状态列保持单行显示）；用户调整窗口大小/位置或最大化后自动保存到 `runtime/window_state.json`，下次打开面板自动恢复；若保存的位置已不在任何显示器工作区内，则回退为默认居中窗口。
- **后台运行**：点击面板右下角「后台运行」或关闭面板窗口即转入系统托盘，面板最小化/隐藏期间暂停数据刷新（原生宿主通过 WebView2 `IsVisible` 同步页面可见性）；双击托盘图标唤出面板后立即刷新数据并恢复每 60 秒自动刷新。**右键托盘图标**弹出菜单（打开控制面板 / 转入后台运行 / 开机自启动 / 重启程序 / 退出程序），其中「重启程序」会自动退出当前实例并按原模式（面板/后台）重新启动，用于加载最新代码或配置。若 Windows 11 折叠了托盘图标，请点击任务栏「^」展开隐藏图标；也可在面板「设置」页点击「退出程序」，或在命令行执行 `python MXDexDeviceController.py stop` 兜底退出（通过本地控制端口通知后台进程退出，失效时按进程结束）。
- **完全退出**：请通过托盘右键菜单「退出程序」，仅关闭面板窗口不会终止后台服务。
- **单实例运行**：通过命名互斥量 `Local\MXDexDeviceController_SingleInstance` 保证同一时间只运行一个程序；重复启动（双击 `.pyw`、执行 `panel` / `background` 或开机自启时已有实例）不会新增托盘图标，而是直接唤起正在运行实例的面板窗口后自动退出。
- **开机自启动**：面板「设置」页一键开关，或使用 `autostart enable/disable`；写入的启动命令为 `"<pythonw.exe>" "<...>\MXDexDeviceController.py" --background`，开机后不弹控制台窗口。

### 4.3 任务栏监控

功能总开关并入「设置 → 功能开关 → 任务栏监控」，开启后左侧导航显示独立「任务栏监控」配置页（关闭开关后监控条与该页一并隐藏）。默认关闭，配置保存在 `runtime/preferences.json` 的 `taskbar_monitor`（`enabled` 与 `features.taskbar_monitor` 同步；旧版 `show_cpu/show_gpu/show_memory` 自动迁移为 `items`/`order`）。关闭面板转入后台托盘后仍持续刷新，随开机自启动生效。

- **停靠方式（仿 AF-Media-Bar）**：采用任务栏分层子窗口方案（`WS_CHILD` + `WS_EX_LAYERED` + `SetParent(Shell_TrayWnd)`，可显示在 Win11 XAML 任务栏内容之上），随任务栏移动/隐藏，不遮挡程序图标；通过后台 UI Automation 读取任务栏按钮/托盘真实矩形（仿 AF-Media-Bar `TaskbarOccupiedAreaProbe`），结合 Shell 子窗口枚举与任务栏屏幕像素占用识别计算空闲区间，停靠在最右侧空闲区间并采样任务栏背景色自适应深浅配色；监控条背景采用色键透明（`LWA_COLORKEY`，与采样到的任务栏底色同色），不绘制底色，仅显示图标与文字，与任务栏背景融为一体。
- **显示项与顺序**（↑↓ 调整，从上到下即从左到右）：
  - 处理器：频率 / 温度 / 占用
  - 显卡：频率 / 温度 / 占用
  - 内存：已用容量 / 温度 / 占用
  - 实时网速：物理网卡汇总 ↑上传 ↓下载（`GetIfTable`）
  - 硬盘传输速度：`PhysicalDisk(_Total)` PDH 读/写 Bytes/sec
  - 硬盘温度：`IOCTL_STORAGE_QUERY_PROPERTY` 温度属性，NVMe/SATA 多盘取最高，缺失显示 `--°C`
  - 硬盘占用：`% Idle Time` 换算活动时间
- **字体**：字体族 / 字号 8–24 / 粗体 / 斜体，GDI 实时生效。
- **图标指标**（CPU 温度默认、CPU 占用、GPU 温度、GPU 占用、内存温度、内存占用、硬盘温度、硬盘占用）：图标与项目图标同风格（圆角方形渐变 + 白色字母），CPU 类显示 C、GPU 类 G、内存类 M、硬盘类 S；数值 ≤50 为项目图标蓝色、51–75 橙色、>75 红色。
- **右键菜单**：「关闭右键菜单」开关默认开启——开启时右键点击监控条不会弹出本程序的监控菜单，而是短暂鼠标穿透并向任务栏转发右键消息以弹出任务栏自身菜单；关闭该开关后，右键监控条可正常打开本程序的监控菜单「打开控制面板 / 隐藏任务栏监控 / 退出程序」。
- **交互与自适应布局**：左键单击打开控制面板；全屏应用、任务栏自动隐藏或显示器变化时自动收起并在恢复后重新停靠；任务栏图标过多挤压空闲区间时，按显示顺序自动减少显示项（如仅保留处理器/显卡），仍放不下（连首个显示项都放不下）则自动隐藏，并在任务栏监控页顶部以黄色横幅提示可用宽度、所需宽度与被省略的显示项。
- **数据来源与刷新**：每 1 秒刷新一次——CPU 当前频率由 PDH `% Processor Performance` × 标称频率计算（退化到 `CallNtPowerInformation`）、CPU 温度融合管理器遥测，GPU 频率/温度/占用率由 `nvidia-smi` 读取，内存已用容量/占用率来自 `GlobalMemoryStatusEx`、内存温度通过 AMD FCH SMBus 只读扫描 DDR5 SPD5118（MR31，多根取平均，无 SMBus/inpoutx64 或非 DDR5 时显示 `--°C`）。

### 4.4 虚拟设备

面板独立标签页，集中显示与设置全部仿真设备（`adapter=virtual`，内置 `rgb.demo_virtual` 灯带、`fan.demo_virtual` 风扇、`lcd.demo_virtual` 屏幕）：顶部总览表展示状态、设备信息与通道；灯带逐灯珠（1-80 颗）实时渲染常亮/呼吸/彩虹/波浪/音乐律动/温度跟随/关闭 7 种灯效并支持自定义灯珠数量；仿真风扇按「占空比 × 最大转速」换算转速并支持自定义最大转速（100-12000 RPM）与手动占空比；仿真屏幕按分辨率与显示内容实时渲染画面并支持自定义分辨率档位、显示内容、文本与亮度。设备信息保存后立即反映到设备在线详情并持久化到 `config/devices_overrides.json`。

### 4.5 依赖检查与自动安装

首次启动时只检查环境变量、PATH 与常见安装路径（不做全盘搜索）判断 FFmpeg / Pillow 是否就绪；缺失时弹出「首次运行 · 依赖检查」向导，可选择「下载并自动安装」或手动填写缺少的依赖程序路径并点击「自动识别」。

- 下载时实时显示进度与速度，若速度持续低于 100 KB/s 超过 10 秒则自动停止下载并给出手动下载地址；点击「手动下载」会停止当前下载、打开下载页面，并提示安装完成后将对应程序路径粘贴到输入框（自动聚焦输入框）。
- FFmpeg 自动安装到 `runtime/deps/ffmpeg/ffmpeg.exe`，Pillow 从 PyPI 下载适配当前 Python 版本的 Windows wheel 并解压到 `runtime/deps/pillow/`。
- 设置页「首次依赖检查与自动安装」卡片可随时重新检测、下载或修改路径，首次检查完成状态保存在 `runtime/preferences.json` 的 `dependency_setup`，依赖路径保存在 `dependency_paths`。
- 设置页「依赖检查与路径设置」卡片还可查看运行环境/外部依赖详情并自定义 ffmpeg / nvidia-smi / nvml / inpoutx64 / pillow 路径；路径输入后自动保存（约 700ms 防抖，回车立即保存），输入框右侧显示保存状态，留空或点击「恢复自动查找」会清除自定义路径并重新检测。

依赖说明见 [requirements.txt](requirements.txt)。

### 4.6 通知设置

- **桌面通知**：默认关闭，程序不会弹出 Windows 系统通知（托盘气泡），所有操作提示仅在控制面板内以页内提示显示；可在面板「设置」页的「通知设置」中按需逐项开启（启动就绪提醒 / 后台运行提醒 / 开机自启动提醒 / 异常提醒 / 无线设备低电量提醒），开关状态保存在 `runtime/preferences.json`。
- **无线设备低电量提醒**：控制后台巡检发现设备低电量/严重低电量时是否弹出系统托盘通知；该选项下方可修改低电量阈值（默认 10%）、严重低电量阈值（默认 3%）与严重提醒重复间隔（默认 5 分钟），参数保存在 `runtime/preferences.json` 的 `low_battery` 字段。面板内的低电量横幅与页内提醒始终生效，详见「[5.5 无线设备电量](#55-无线设备电量)」。

### 4.7 关于页

左侧导航底部「关于」页显示项目名称与当前版本号（取自 [devices/constants.py](devices/constants.py) 的 `APP_VERSION`，当前 `v0.18.5`）、全部使用与借鉴的代码项目及致谢，并直接读取根目录 [CHANGELOG.md](CHANGELOG.md) 展示完整更新日志（版本号递增规则记录在 `CHANGELOG.md` 与「[11. 版本号与更新日志](#11-版本号与更新日志)」，不在关于页内显示）；数据由 [devices/about.py](devices/about.py) 通过本地接口 `/api/about` 提供，左侧栏底部同步显示当前版本号。规划文档见 [PLAN.md](PLAN.md)。

## 5. 硬件控制指南

### 5.1 灯光控制

```powershell
# 单设备常亮（GPU 走 NVAPI I2C；主板 USB HID / 键盘 / 鼠标走 HID real 直控；虚拟设备为仿真）
python MXDexDeviceController.py rgb rgb.gpu_neptune --mode static --color "#00E5FF" --brightness 80
python MXDexDeviceController.py rgb rgb.monka_k100 --mode static --color "#FFFFFF" --brightness 100
python MXDexDeviceController.py rgb rgb.g502_ls --mode static --color "#FFFFFF" --brightness 100
python MXDexDeviceController.py rgb rgb.memory_dram --mode static --color "#FFFFFF" --brightness 100
python MXDexDeviceController.py rgb rgb.demo_virtual --mode breathing --color "#FF0088" --speed 7

# 整机同步彩虹
python MXDexDeviceController.py rgb all --mode rainbow --speed 6 --direction forward --brightness 90
```

#### 参数范围

| 参数 | 范围 | 说明 |
|---|---|---|
| `mode` | `off` / `static` / `breathing` / `rainbow` / `wave` / `music` / `custom` / `follow` | `custom` 为逐灯自定义（按 `led_colors` 逐颗设置颜色，主机渲染设备支持；面板会按检测到的实际灯珠数生成逐灯编辑器）。GPU V1 原生支持 `off/static/breathing/spectrum`（其余映射为光谱循环，`custom` 使用第 1 颗颜色常亮）；GPU V2（RTX 40 系 Vulcan/水神）使用逐灯 Direct 帧，彩虹 / 波浪 / 音乐 / 逐灯自定义均由主机按检测到的 38 颗灯珠逐灯渲染 |
| `color` | `#000000` ~ `#FFFFFF`（或 `R G B`） | RGB 各通道 0..255 |
| `brightness` | `0..100%` | 映射至硬件字节 `0x00..0xFF` |
| `speed` | `1..10` 档 | GPU V1 自动映射为 0..4 档（呼吸 timing 表 / 光谱 `7-speed`） |
| `direction` | `forward` / `reverse` | 光谱循环方向 |
| `led_count` | `1..80` 颗 | 华擎 5V ARGB 单针脚规格：WS2812B ≤80 颗 / 3A@5V / ≤2m；整机同步（`all`）时面板显示「自动」且不可修改，各设备按自身检测到的灯珠数渲染（整机同步不接受统一的 `led_count` 覆盖） |
| `wave_colors` | 1..8 个 `#RRGGBB` 列表 | 波浪模式颜色顺序（面板波浪编辑器默认 3 色，可添加/删除并上移/下移调整顺序）；为空时退回单色波浪。主机渲染设备按列表顺序循环渐变流动，华擎主板原生波浪使用第一个颜色 |
| `led_colors` | 1..80 个 `#RRGGBB` 列表 | 逐灯自定义模式每颗灯珠颜色（按灯珠顺序；不足循环、超出忽略，反向时倒序映射）；切换到其他模式时自动保留。面板「逐灯自定义」编辑器按设备检测到的实际灯珠数量显示每颗灯珠颜色选择器，支持全部填充 / 彩虹填充 / 反向排列；CLI 可用 `--led-colors "#FF0000,#00FF00,#0000FF"` |

**波浪模式**：`python MXDexDeviceController.py rgb all --mode wave --wave-colors "#FF0000,#00FF00,#0000FF"`。面板选择波浪时会隐藏单色输入并显示多色顺序编辑器，切换其他灯效模式后原波浪调色板自动保留。

#### 音乐律动

`mode=music` 的音频采集与节奏跟随由 [devices/audio_capture.py](devices/audio_capture.py) 通过 Windows WASAPI 回环实现（纯标准库 ctypes）；面板 RGB 页选择「音乐律动」后显示专属设置区。

- **采集源（音频设备 | 音频程序 开关切换列表）**：音频设备列出全部启用的输出设备（含系统默认标记，可选「跟随系统默认输出设备」）；音频程序列出当前/最近有音频会话的进程（显示程序名、PID 与是否正在播放）。选择程序时优先用 `ActivateAudioInterfaceAsync` + `VAD\Process_Loopback` 独占采集该程序（Win10 20348+），不支持或激活失败时自动退回该程序所在输出设备的混音。应用音乐律动时自动启动采集线程，整机无音乐律动设备或退出程序时自动停止。
- **节拍亮度**：对所选频段做 1024 点 FFT 分频段能量分析（低于 -65 dBFS 视为静音/频谱泄漏），自适应峰值归一化后经快速起音/慢速释放包络与鼓点脉冲映射到「最暗亮度」~「最亮亮度」（0-100%，默认 0%-100%）；内存、显卡 V2、罗技鼠标等主机渲染设备共用同一节拍快照，保持整机同步。
- **跟随频段**：可选 `bass` 低音（20-250 Hz）、`low_mid` 中低音（250-500 Hz）、`mid` 中音（500-2000 Hz）、`high_mid` 中高音（2000-4000 Hz）、`high` 高音（4000-8000 Hz）或 `auto` 自动检测（按各频段能量起伏/方差选择节奏最明显者，带迟滞避免抖动）。
- **颜色模式**：`single` 单色（使用当前目标颜色随节拍在 0~最亮间伸缩）或 `rainbow` 彩虹（逐灯流动色相，速度/方向与彩虹模式一致）。
- **配置与接口**：设置保存在 `runtime/preferences.json` 的 `music` 字段（`source_type` / `source_id` / `band` / `color_mode` / `min_brightness` / `max_brightness`）；面板/接口提供 `GET /api/music` 实时状态与 `music_settings`、`music_refresh` 动作。华擎主板、Monka K100 键盘等使用板载原生灯效的设备不参与软件频段渲染；主板保留原生音乐模式。

### 5.2 风扇控制

`config/devices.json` 中的 `fan.fancontrol` 是自动发现模板：启动时读取 FanControl 的 `Configurations/userConfig.json`，把每个已启用的 Control（如 `CPU Radiator Fan`、`Case Fan`、`整体控制`、`CPU Water Pump`、NVIDIA 显卡风扇）展开成独立设备 `fan.fc.<芯片>_c<通道>` / `fan.fc.gpu<序号>`，各自拥有独立策略、曲线与目标占空比；显卡控制器自动跟随 GPU 温度。用 `status` 可查看实际展开出的设备 ID；`--target all` 可统一应用。FanControl 配置不存在时模板退化为单个桥接设备，仍可正常工作。

每个 FanControl Control 对应一个独立设备（`options.control_id`），分别计算/持久化占空比，写入 `runtime/fan_targets.json` 的 `controls[control_id]`（同时生成扁平 `channels` 表）。`options.temp_source` 决定该控制器的温控来源：`cpu` 默认，`gpu` 跟随显卡温度（通过 `nvidia-smi` 读取并带缓存）。显卡控制器的 `rpm` 参考 FanControl 校准表估算。

```powershell
# 多点温控曲线（温度°C:占空比%，2..8 点）+ 停转温度与滞回
python MXDexDeviceController.py fan fan.fc.nct6799d_c0 --strategy curve `
  --curve "30:20,50:45,70:80,85:100" --stop-temp 35 --hysteresis 3 --min-duty 20

# 手动固定占空比 / 静音 / 均衡 / 性能（每个控制器互不影响）
python MXDexDeviceController.py fan fan.fc.nct6799d_c1 --strategy manual --duty 65
python MXDexDeviceController.py fan fan.fc.gpu0 --strategy silent
python MXDexDeviceController.py fan all --strategy balanced
```

> 主板风扇已不再依赖 FanControl 运行：`fan_pwm` 通过 `inpoutx64.dll` 直接访问 Nuvoton NCT6799D SuperIO HWM 寄存器（模式寄存器写 0 进入手动，PWM 命令寄存器写 0..255），可读取真实转速与 CPU 温度；后台线程每秒刷新一次温控策略，退出/关闭程序时自动恢复 BIOS 原始模式与命令值（原始值持久化在 `runtime/fan_hw_defaults.json` 防止异常退出后无法恢复）。
>
> 面板底部「全部风扇控制器范围」可勾选哪些控制器会加入「全部风扇控制器（统一应用）」与场景预设的批量列表；水冷水泵默认不加入，避免被停转或统一调速影响（可在面板底部手动勾选/取消，设置持久化在设备 overrides 中）。
>
> 选中名称含「泵」或 Pump 的水泵控制器时启用保护：停转策略与停转温度自动禁用，温控曲线/手动占空比/最低占空比均不得低于 15%，后端同样强制下限（批量停转自动跳过水泵）。

#### 参数范围

| 参数 | 范围 | 说明 |
|---|---|---|
| `strategy` | `auto` / `silent` / `balanced` / `performance` / `curve` / `manual` / `stop` | 支持多点曲线与策略预设 |
| `duty` | `0..100%` | `manual` 策略下的固定占空比；`0` 为停转 |
| `curve` | `2..8` 点，`20..100°C` 温度严格递增，占空比 `0..100%` 且随温度单调不减 | 分段线性插值计算目标占空比 |
| `stop_temp` | `0..60°C`（0=禁用停转） | 低于该温度停转 |
| `hysteresis` | `1..10°C` | 停转/启动滞回，防止频繁启停 |
| `min_duty` | `0..100%` | 非停转状态下的最低占空比保护 |
| `rpm` | `0..3000 RPM` | 只读遥测（按校准表插值或占空比估算） |
| 安全保护 | `>=85°C` 强制 100% | 过温时忽略策略直接全速 |

### 5.3 水冷显示屏控制

采用**真实硬件直控（real）+ 实时帧流**：面板应用后在后台线程按 `fps` 持续渲染并直接写入屏幕硬件，同时保留 `runtime/lcd_frame.rgb565` / `runtime/lcd_state.json` 桥接输出兼容第三方插件。

> 直连硬件需先完全退出 TRCC；面板「水冷显示屏」页检测到 TRCC 运行时会显示「接管屏幕（结束 TRCC）」按钮（弹出一次 UAC 管理员授权后自动结束 TRCC 占用并应用当前设置）。寒冰堡垒 2.4 寸 SCSI 屏通过 `\\.\PhysicalDriveN` 直连需要管理员权限：首次使用（或重启后）面板会显示「管理员授权（SCSI 屏直连）」按钮，点击并同意 UAC 后启动本机回环（127.0.0.1 + 随机 token）的提权助手，之后点击「应用屏幕设置」或面板自动恢复都可直接下发帧流；助手在面板重启后仍可复用。应用后由后台线程按 fps 持续渲染并直连下发帧流，关闭面板转入后台托盘后仍持续刷新。

**直连协议**：

- **87AD:70DB（WinUSB Bulk · 利民 Dynamic Vision 360 ARGB 5.5 寸 960×540）**：连接设备接口 GUID `{1D4B2365-4749-48EA-B38A-7C6FDDDD7E26}`，64 字节握手读取 `PM/SUB` 自动识别分辨率/编码/旋转（本机实测 `PM=10, SUB=7` → **960×540 JPEG**，线序基准 180°，16 KiB 分块 + 512 对齐 ZLP）。`PM=32/50` 时自动改为 RGB565 大端。
- **0402:3922（SCSI USBLCD · 利民寒冰堡垒 Frozen Warframe 2.4 寸 320×240）**：通过 SetupAPI 定位物理盘编号，打开 `\\.\PhysicalDriveN` 并直接 `IOCTL_SCSI_PASS_THROUGH_DIRECT` 轮询 `0xF5`（本机实测 FBL 50 → **320×240 RGB565 小端**，线序基准 90°）/初始化 `0x1F5`/帧分块 `0x101F5`（`0xE100` 小块）；卷句柄 `\\.\E:` 的 data-out 分块会被存储栈拒绝丢弃（面板只停在未连接 USB 图标），因此必须走 PhysicalDrive。该路径需要管理员权限：非提权面板通过 UAC 启动提权助手 `pythonw MXDexDeviceController.py lcd-scsi-helper --port N --token T`（仅监听 127.0.0.1，JSON 行 + token 鉴权 + 原始帧数据），把初始化与每帧 153600B 转发给助手写入。
- **自动校正分辨率**：首次接管时按硬件握手/轮询结果修正目标分辨率与像素格式，面板预览与设备列表随之显示实际分辨率（960×540 / 320×240 等），不再固定显示 320×320。
- **TRCC 占用接管**：检测 `TRCC.exe / USBLCD.exe / USBLCDNEW.exe`；占用时直控会报错并在面板顶部显示「接管屏幕（结束 TRCC）」按钮，经 UAC 提权结束 TRCC 进程树后自动应用。
- **媒体与监控**：`image/gif/video` 支持面板内上传或指定路径（图片/GIF 用 Pillow 解码，视频由 ffmpeg 解码为 960×540/320×240 原始帧流）；`system_monitor` 实时显示 CPU 占用率、GPU 占用率/温度、内存占用与风扇转速；`gauge` 支持 `gauge_source` 实时绑定 CPU/GPU 温度、占用率、内存或风扇转速。

```powershell
python MXDexDeviceController.py lcd lcd.dynamic_vision --content system_monitor --brightness 85 --fps 10
python MXDexDeviceController.py lcd lcd.frozen_warframe --content clock --brightness 75 --fps 8
python MXDexDeviceController.py lcd lcd.dynamic_vision --content gauge --gauge-source gpu_temp
python MXDexDeviceController.py lcd lcd.frozen_warframe --content gif --media-path "C:\path\to\anim.gif"
python MXDexDeviceController.py lcd lcd.frozen_warframe --content video --media-path "C:\path\to\clip.mp4" --fps 12
python MXDexDeviceController.py stop-trcc   # 结束正在占用屏幕的 TRCC 进程树（需管理员权限）
```

#### 参数范围

| 参数 | 范围 | 说明 |
|---|---|---|
| `content` | `off` / `clock` / `system_info` / `system_monitor` / `text` / `rainbow` / `gauge` / `image` / `gif` / `video` | `system_monitor` 显示 CPU/GPU/RAM 占用与温度；`image/gif/video` 播放素材文件（居中裁剪铺满屏幕） |
| `resolution` | `bulk_960x540`=960×540 / `warframe_320`=320×320 / `dv_320x240`=320×240 / `dv_854x480`=854×480 / `square_480`=480×480 / `custom`=320×240 | 每台设备默认使用其原生分辨率；直连时以硬件握手结果为准并自动校正 |
| `media_path` | 本机文件路径 | 图片( PNG/JPG/BMP/WebP )、GIF、视频(MP4/WebM/MKV/MOV/AVI) 素材；面板内可直接上传到 `runtime/lcd_media/` |
| `gauge_source` | `manual` / `cpu_temp` / `gpu_temp` / `cpu_usage` / `gpu_usage` / `ram_usage` / `fan_rpm` | 仪表数据源；`manual` 使用 `gauge` 固定数值，其余实时绑定遥测；`fan_rpm` 可配合 `gauge_fan_ids` 指定具体风扇控制器（留空为默认风扇转速）；`gauge_sources` 列表顺序即多仪表的显示顺序，面板「各仪表显示项」可用 ↑/↓ 自定义排序 |
| `info_sources` | `{cpu/gpu/ram/fan: 采集源}` | 接口/CLI 兼容字段：系统信息各监控项自定义采集源；面板不再提供通用采集源下拉框，各监控项保持固定含义（CPU / GPU / 内存 / 风扇），仅通过 `info_devices` / `monitor_devices` / `gauge_devices` 选择多设备来源 |
| `monitor_sources` | `{cpu/gpu/ram/fan: 采集源}` | 接口/CLI 兼容字段：系统监控各监控项自定义采集源，取值同 `info_sources`；`monitor_items` 中监控项（`cpu`/`gpu`/`ram`/`fan`）的排列顺序即行顺序，`fan` 排在最后时显示为风扇底栏，移动到其他位置时作为普通行显示；面板「监控项设备/排序」仅在多设备时显示设备下拉框并用 ↑/↓ 排序 |
| `info_devices` / `monitor_devices` | `{cpu/gpu/ram/fan: 设备ID}` | 多设备采集源选择（与风扇源选择方式一致）：GPU 项填 `gpu:0`、`gpu:1`…（多显卡时选择第 N 张卡，标签自动显示 `GPU 2` 等）；内存项填 `mem:0`、`mem:1`… 选择单根内存（留空 = 所有内存平均值），系统信息/系统监控的内存行会附加所选内存（或平均值）温度（如 `15.6/31.1G · 37°C`，选中单根时标签为 `RAM 2`）；风扇项填风扇控制器设备 ID 选择对应风扇（留空 = 默认风扇）。遥测 `gpu_devices` / `mem_modules` 由 `nvidia-smi` 全卡解析与 DDR5 SPD5118 扫描提供；面板中对应项会自动出现设备下拉框 |
| `gauge_devices` | 设备ID 列表（逗号分隔，与 `gauge_sources` 对齐） | 各仪表的多设备采集来源（GPU `gpu:N` / 内存 `mem:N` / 风扇控制器 ID）；原有 `gauge_fan_ids` 继续兼容作为风扇来源回退 |
| `brightness` | `0..100%` | 像素亮度缩放 |
| `font_scale` | `50..200%`（默认 100%） | 全部文字内容（时钟/系统信息/系统监控/文本/仪表/素材叠加文本）的字体大小缩放 |
| `font_family` | `""`（默认 Consolas+微软雅黑）/ `Consolas` / `Microsoft YaHei` / `DengXian` / `SimHei` / `SimSun` / `KaiTi` / `Segoe UI` / `Arial` / `Verdana` / `Times New Roman` 或任意已安装的 Windows 系统字体名称 | 所有含文字内容的字体（时钟 / 系统信息 / 系统监控 / 文本 / 仪表，以及开启「叠加文本」后的图片/GIF/视频）；面板「文字字体」及「各行字体」旁均有「选择系统字体… / …」按钮，点击弹出 Windows 自带字体选择对话框（`ChooseFontW`，按名称解析注册表字体文件，支持 TTC 多字形与本地化字体名）；中文字符在所选 Latin 字体无中文字形时自动回退微软雅黑 |
| `font_bold` / `font_italic` | `true`/`false` | 文字是否加粗（默认 `true`，仅作用于原本加粗的文本，取消勾选后全部文字不加粗）/ 斜体（默认 `false`）；CLI 用 `--font-bold/--no-font-bold`、`--font-italic/--no-font-italic` |
| `font_items` | `{行键: {font_family?, font_bold?, font_italic?, font_size?}}`，`font_size` 为 `50..200%`（默认 100） | 逐行单独设置字体与字号；行键：`clock_time/clock_date/clock_weekday/clock_custom`、`info_title/info_cpu/info_gpu/info_ram/info_fan/info_custom`、`mon_title/mon_time/mon_cpu/mon_gpu/mon_ram/mon_fan/mon_custom`、`gauge_1..gauge_4`、`text_line_1..text_line_12`、`media_line_1..media_line_12`；未设置的字段沿用全局 `font_*`；面板「各行字体」逐行选择字体（含「…」打开 Windows 系统字体对话框）/字号/粗细/斜体，CLI 可用 `--font-items '{...}'` |
| `fps` | `1..30` | 刷新率（后台帧流按此频率渲染，相同画面 0.75s 保活重发） |
| `rotation` | `0` / `90` / `180` / `270` | 屏幕显示方向（叠加设备硬件线序基准；非方屏 90/270 时逻辑画布自动交换宽高后旋转回原生缓冲） |
| `timeout` | `0..60` 分钟（0=常亮） | 自动熄屏（超时发送黑帧） |
| `theme_color` | `#000000` ~ `#FFFFFF`、`rainbow` 或 `follow_rgb` | 主题色；`rainbow` 为彩虹主题（`clock` / `system_info` / `system_monitor` / `text` / `gauge` 与「彩虹」内容同款的横向滚动彩虹渐变着色；`off` / `image` / `gif` / `video` 不受影响），`follow_rgb` 跟随当前 RGB 灯光颜色（RGB 灯效为彩虹或音乐律动颜色模式为彩虹时同步变为动态彩虹，并按彩虹主题样式渲染；面板中「彩虹」与「跟随RGB灯光」互斥，可同时关闭；显示内容为「彩虹」时隐藏主题色选项） |
| `text` | ≤64 字符 | 自定义显示文本 / 系统信息附加名称 |
| `gauge` | `0..100%` | 手动仪表数值（`gauge_source=manual` 时生效） |
| `pixel_order` | `rgb565_le` / `rgb565_be` + `invert_rgb565` | 直连 RGB565 字节序由协议自动匹配；`invert_rgb565` 可修正 R/B 通道颠倒 |

### 5.4 GPU 超频调校

对应 `config/devices.json` 中的 `gpu.oc_nvidia`（`category=gpu`，`adapter=nvidia_gpu_oc`），使用 NVIDIA 驱动自带 `nvml.dll`：核心/显存频率偏移（P0 Clock Offset）、功耗上限%、核心温度上限°C、安全时间（默认 20s，超时未确认自动回滚）、风扇自动/手动/自定义曲线与「风扇停转」。普通权限即可只读监控；写入类操作（应用 / 确认 / 默认）首次会弹出一次 UAC 启动本机回环提权助手 `pythonw MXDexDeviceController.py gpu-oc-helper --port N --token T`，助手在面板重启后仍可复用。

```powershell
# 应用超频（核心 +150 MHz / 显存 +500 MHz / 功耗 110% / 温度上限 88°C，安全时间 20 秒，手动风扇 60%）
python MXDexDeviceController.py gpu gpu.oc_nvidia --core 150 --mem 500 --power 110 --temp 88 `
  --safety 20 --fan-mode manual --fan-speed 60

# 安全时间内确认保留（否则 20 秒后自动恢复默认设置）
python MXDexDeviceController.py gpu gpu.oc_nvidia --confirm

# 自定义风扇曲线（温度°C:转速%，2..8 点）+ 开启风扇停转
python MXDexDeviceController.py gpu gpu.oc_nvidia --core 120 --mem 400 --safety 0 `
  --fan-mode curve --fan-stop --fan-curve "45:0,60:40,75:75,85:100"

# 立即恢复默认设置（频率偏移归零 / 默认功耗与温度 / 自动风扇）
python MXDexDeviceController.py gpu gpu.oc_nvidia --reset

# 仅只读查看 GPU 当前频率/温度/功耗/风扇（probe 不写入硬件、无需管理员权限）
python MXDexDeviceController.py probe
```

**面板「GPU 超频」页**：顶部实时监测（核心/显存频率及偏移、核心温度、功耗、风扇转速、占用率、P-State）；「性能调节」提供安全时间、核心频率、显存频率、电压百分比（当前 NVIDIA 驱动未暴露核心电压域，保持 100% 并置灰）、功耗、核心温度滑杆（带 `(+偏移)` 与实时瓦数），以及「默认 / 应用 / 确认保留 (Ns)」按钮；「散热调节」提供风扇停转开关、风扇模式（自动 / 手动 / 自定义曲线）、风扇转速与可拖拽节点的温控曲线编辑器；应用后顶部徽标显示「待确认」并倒计时，期间点击「确认保留」才保留设置，超时自动恢复默认并在页内与事件日志提示。重启程序后不会静默超频（硬件回到驱动默认，需重新点击「应用」）。

**实现要点**（[devices/gpu_oc.py](devices/gpu_oc.py) 封装系统自带 `nvml.dll`，ctypes，零第三方依赖）：

- 时钟偏移：`nvmlDeviceGetClockOffsets` / `nvmlDeviceSetClockOffsets`（P0，Graphics / Mem，MHz；旧驱动回退 `SetGpcClkVfOffset` / `SetMemClkVfOffset`），写入范围取「程序安全常量 ∩ 驱动上报 min/max」。
- 功耗上限：`nvmlDeviceGetPowerManagementLimitConstraints` 得到本卡允许的最小/最大瓦数，按默认 TDP 换算百分比后经 `nvmlDeviceSetPowerManagementLimit`（毫瓦）写入。
- 温度上限：读取 `nvmlDeviceGetTemperatureThreshold` 的 ACOUSTIC_MIN/CURR/MAX（本机 RTX 4070：65..88°C，默认 84°C）并经 `nvmlDeviceSetTemperatureThreshold`（ACOUSTIC_CURR）写入。
- 风扇：`nvmlDeviceGetNumFans` / `nvmlDeviceGetFanSpeed_v2` 只读，`nvmlDeviceSetFanSpeed_v2` 手动/曲线调速，`nvmlDeviceSetDefaultFanSpeed_v2` 恢复驱动自动策略。
- 原子应用与回读校验：任一步失败立即回滚全部项；全部写入后回读校验偏移/功耗/温度与目标一致，不一致同样回滚并报错。
- 安全时间：`apply` 成功后启动 `threading.Timer`，倒计时内未 `confirm` 则自动回滚并记录警告；重新应用前会先恢复默认避免叠加旧设置；`disconnect()` 时若仍处待确认状态也会回滚。
- 风扇自定义曲线：`compute_gpu_fan_speed()` 按 GPU 核心温度线性插值；适配器后台线程每 2 秒读取温度并在转速变化时下发（需面板或后台进程存活）。未开启「风扇停转」时最低 30%，开启后允许 0%。
- 提权助手：与 SCSI 屏助手同一模式（127.0.0.1 随机端口 + 随机 token + 逐条 JSON 行），只监听本机回环；`gpu-oc-helper` 子命令隐藏于 CLI 帮助。
- 模拟后端：`options.simulate=true`（或环境变量 `MXDEX_GPU_OC_SIMULATE=1`）时使用内存模拟的 RTX 4070 状态，无 NVIDIA 硬件也可完整演示与运行单元测试。

#### 参数范围

| 参数 | 范围 | 说明 |
|---|---|---|
| `core_offset` | `-500..+500 MHz` | 核心频率偏移（与驱动上报范围取交集；步进 5 MHz） |
| `mem_offset` | `-1000..+3000 MHz` | 显存频率偏移（与驱动上报范围取交集；步进 5 MHz） |
| `voltage` | `50..150%`（100=默认） | 电压百分比；当前驱动/NVAPI 未暴露电压域，仅允许 100（非 100 报错，面板置灰） |
| `power_limit` | `50..150%`（受驱动约束收紧，本机 50..115%） | 相对默认 TDP 的功耗上限，界面显示换算后的瓦数 |
| `temp_limit` | `60..95°C`（受驱动约束收紧，本机 65..88°C） | GPU 加速温度墙（ACOUSTIC 阈值），默认取驱动初始值 |
| `safety_seconds` | `0..120 s`（0=关闭，默认 20） | 应用后倒计时内未确认则自动恢复默认 |
| `fan_mode` | `auto` / `manual` / `curve` | 自动（驱动默认）/ 手动固定转速 / 自定义温控曲线（软件 2s 轮询） |
| `fan_speed` | `0..100%`（默认 30） | 手动模式固定转速 |
| `fan_stop` | `true` / `false` | 开启后允许 0% 停转；关闭时手动/曲线最低 30% |
| `fan_curve` | `2..8` 点，`20..100°C → 0..100%`，温度严格递增 | 默认 `45:30, 60:45, 75:70, 85:100` |

### 5.5 无线设备电量

```powershell
python MXDexDeviceController.py battery          # 表格显示各无线设备电量/充电/状态
python MXDexDeviceController.py battery --json   # 完整快照 JSON（面板 /api/state 的 wireless_batteries 字段同源）
```

- **Monka K100（无线 2.4G）**：通过接收器 `3554:FA09` 的 vendor collection `FF02:0002`（20 字节报告）发送只读查询 `13 05 01 00 ...`（型号码）与 `13 4A <pk> 00 ... <sum>`（电量），应答 `13 4A 01 00 02 <电量%> <标志> ... <sum>`，标志高 4 位为 1 表示接通线缆充电。
- **罗技 G502 LIGHTSPEED**：复用/新建 `046D:C539` 接收器的 HID++ 长 FAP 会话，按 `0x1004` Unified Battery → `0x1000` Battery Status → `0x1001` Battery Voltage 顺序读取（本机 G502 支持 `0x1001`，返回电压 mV 与充电标志，按锂离子电压曲线 3.50V→0% / 4.186V→100% 换算为电量百分比，本机 3.93V 约 71%）。
- **赛睿寒冰豆 Arctis GameBuds**：通过接收器 `1038:230A` 的 `FFC0:0001`（65 字节报告）写入 `00 B0 ...` 查询，解析 `0xB0` 状态帧的左右耳状态字节与左右耳电量百分比。协议状态字节不足以可靠判断真实佩戴情况，因此对外只区分**已连接 / 未连接**（不再显示佩戴状态）：至少一只耳机上报有效电量（状态 3 或状态 2 且电量 1..100）时判定为「已连接」（`status="connected"`、`online=true`），分别显示左右耳电量并取较低值作为整体电量；设备未上报有效电量时显示「未连接」（`status="disconnected"`、`online=false`），左右耳各自显示「未连接」，且不显示降噪模式。
- **赛睿寒冰豆充电盒（合并到寒冰豆设备）**：充电盒是独立 USB 设备 `1038:230C`，只有接入 USB 时才会枚举（`FFC0:0001`，65 字节报告），配置在寒冰豆条目的 `case` 字段中（不再作为独立设备列出）。写入 `00 B7 00 ...` 查询后，应答 `B7 64 64 <充电盒电量%> ...` 的 payload[3] 为充电盒电量（0..100，`0xFF` 视为未知；本机实测 45%→48%）。`/api/state` 的 `bat.steelseries_gamebuds` 条目额外携带 `case` 对象：接入时 `present=true`、`online=true`、`percent=<电量>`、`status="charging"` / `"full"`、`status_text="充电中"` / `"已充满"`、`charging=true`（低于 100% 时，因此不触发低电量提醒）、`full`、`protocol_label="SteelSeries · 0xB7 充电盒电量帧"`；充电盒在但查询失败时保留上次读数并标 `stale=true`；未接入 USB 时 `present=false`、`status="unplugged"`、`status_text="未接入 USB"`、`percent=null`。面板在寒冰豆卡片内显示充电盒电量条、百分比与充电状态，明细表电量列附带「充电盒 xx%」，`battery` 命令在耳机详情节输出「充电盒 xx% · 充电中 / 未接入 USB」。只有配置了 `case` 的设备才输出该字段，其他设备 `case=null`。
- **读取失败与休眠处理**：读取失败或设备休眠时不会报错中断：接收器未插入显示「未检测到接收器」，接收器在线但设备未响应时保留上次成功读数（`stale=true`）并标注「上次读数」；无人操作超过 90 秒时跳过键盘电量查询，避免阻止 2.4G 键盘休眠。设备定义与 VID/PID/协议选项位于 [config/wireless_devices.json](config/wireless_devices.json)。
- **有线 / 无线连接模式检测**：设备配置中的 `wired.vid / wired.pid` 指定该设备以 USB 有线模式连接时枚举的 HID 设备——Monka K100 插上 Type-C 数据线后会自动切换到有线模式并枚举 `258A:010C`（`K100-Gaming Keyboard`，无线接收器 `3554:FA09` 仍插在电脑上但不再回应 2.4G 电量查询）；罗技 G502 LIGHTSPEED 接数据线后枚举为 `046D:C08D`（鼠标有线 USB ID，无线接收器为 `046D:C539`，依据罗技官方规格）；赛睿寒冰豆耳机本体仅 2.4G 无线，无有线数据模式；其充电盒作为独立 USB 设备 `1038:230C` 接入，电量与充电状态合并在寒冰豆条目/卡片的 `case` 字段中显示。检测到有线设备存在时 `/api/state` 中该设备 `connection_mode="wired"`、`connection_text="有线（USB）"`、`status="wired"`、`status_text="有线连接（USB）"`、`online=true`，并跳过 2.4G 电量查询与低电量提醒（插线视为充电复位）；拔线后恢复 `connection_mode="wireless"` / `"unplugged"` 与正常电量读取。面板卡片与明细表显示「连接模式」和「有线连接」徽标。
- **低电量提醒**：默认电量低于 10% 记为 `warning`（只提醒一次），低于 3% 记为 `critical`（进入时立即提醒，持续期间每 5 分钟重复提醒一次；充电中不提醒；寒冰豆按较低耳电量判定并在消息中标出低电量耳）。阈值（`warning_percent` / `critical_percent`）与重复间隔（`repeat_minutes`）可在面板「设置 → 通知设置 → 无线设备低电量提醒」下方的输入框修改，保存到 `runtime/preferences.json` 的 `low_battery` 字段，修改后下一次读取立即生效（后端校验：阈值 1-100%，严重阈值必须低于低电量阈值，间隔 1-1440 分钟）。`/api/state` 的 `wireless_batteries.alerts` 列出当前处于低电量状态的设备（`threshold` / `repeat_minutes` / `time` 随提醒生成），`wireless_batteries.thresholds` 同步当前配置，`devices[].alert_level / alert_text` 给出等级与提醒文案；`battery` 命令会在表格下方输出 `[低电量提醒]`。面板在提醒生成时（含每 5 分钟重复提醒）弹出页内提示、在「无线设备电量」页顶部显示横幅、卡片高亮并在左侧导航显示红点；后台巡检线程（`WebPanelApp`，每 60 秒）会把新提醒写入事件日志（警告类），开启通知设置「无线设备低电量提醒」时额外弹出 Windows 托盘通知。充电、电量回升或设备移除后状态复位，之后再次跌破阈值会重新提醒。
- **面板展示**：独立标签页「无线设备电量」，以电池卡片 + 状态明细表显示各无线外设电量与充电状态（见「[4.1 面板页面与交互](#41-面板页面与交互)」与「[4.6 通知设置](#46-通知设置)」）。

### 5.6 场景预设与实时监测

```powershell
python MXDexDeviceController.py preset quiet          # quiet | balanced | performance | lights_off
python MXDexDeviceController.py monitor --interval 1 --duration 10
```

`monitor(interval)` 支持 `0.5..10s` 轮询，实时输出状态与异常；TUI 中按 Ctrl+C 返回菜单。

### 5.7 设备管理

- **可控制开关**：每个设备可勾选是否允许控制（面板「设备管理」页复选框 / `devices enable|disable <设备ID>` / TUI 菜单 7）。关闭后仍会探测并显示在线状态，但单设备指令、整机同步、场景预设与风扇自动重同步都会跳过或拒绝该设备。
- **在线状态详情**：RGB 设备显示灯珠数（按型号/配置读取，如显卡 38 颗、主板 ARGB 头 12 颗、键盘 99 颗）；风扇控制器显示估算转速（RPM）；水冷显示屏在线时显示实际分辨率（如 `960x540`、`320x240`），离线时显示离线。
- **修改/重置设备名**：支持自定义设备名并持久化，重置后恢复 `config/devices.json` 中的原始名称（自动发现的风扇控制器恢复 FanControl 中的名称）。
- **删除离线设备**：设备管理页只对确认完全离线的设备显示「删除」按钮（在线设备显示 `—` 且后端二次探测拒绝删除）；删除前会重新探测确认离线。直接配置的设备会从 `config/devices.json` 中移除，自动发现/展开的设备记录到 `deleted_devices` 列表，重启后不会再次出现。面板同时显示设备总数 / 在线 / 离线数量，并完整列出所有设备（含离线）。
- **管理状态独立保存**：可控制开关与自定义名称保存到设备清单同目录的 `<清单名>_overrides.json`（默认 [config/devices_overrides.json](config/devices_overrides.json)），不污染 `devices.json`。
- **设备支持列表独立文件**：[config/device_support.json](config/device_support.json) 保存受支持设备型号的 `support_id`、名称、类别、厂商、适配器、连接方式、能力、默认灯珠数/分辨率与默认 `options`，结构扁平可直接导入数据库；[config/devices.json](config/devices.json) 每项通过 `support_id` 引用本表补全缺省字段（清单内字段优先），控制台与面板据此调用设备（面板底部同时展示支持列表，`support --json` 可导出整表）。

### 5.8 状态监测与持久化

- 日志按 `command`（指令）/ `auto`（自动同步）/ `system`（系统）/ `warning`（警告）/ `error`（错误）5 类记录并在面板中提供分类筛选与计数；相同日志自动合并为 `×N`，避免风扇温度漂移重同步导致刷屏。
- `refresh()` 通过 SetupAPI 枚举当前物理在线的所有 PnP 设备实例，按 `config/devices.json` 中各项的 `options.detect` 匹配（支持 `|` 分隔多个模式，先匹配先分配）：Dynamic Vision 360 ARGB 为 `VID_87AD&PID_70DB`（USBDISPLAY），寒冰堡垒 Frozen Warframe 为 `VID_0402&PID_3922|VEN_USBLCD`（枚举为 USBLCD USB 存储设备）。拔掉某块屏后对应项标为离线（KPI 显示「已连接 1 / 共 2 台」，列表默认隐藏离线设备，可勾选「显示离线设备」查看），重新插回后刷新自动恢复在线。
- `refresh()` 轮询各适配器 `probe()`，汇总 `cpu_temp`、`fan_rpm` 等遥测；并通过 `hardware.live_stats()` 实时采样 CPU 占用率（`GetSystemTimes`）、CPU 当前频率（PDH `% Processor Performance` × 标称频率，退化到 `CallNtPowerInformation`）、内存占用（`GlobalMemoryStatusEx`）与 DDR5 SPD5118 内存温度（SMBus 只读）、GPU 温度/占用/显存/频率（`nvidia-smi` 单次多字段查询，1s 缓存），供面板、水冷屏 `system_monitor`/`gauge`/`system_info` 与任务栏监控共用。
- 每次指令下发后执行 `readback()` 回读确认；桥接 ack/握手失败会写入事件日志并标记 `last_error`。
- 风扇启用 `auto_resync`：温度漂移导致计算占空比变化时自动重算并下发。
- 目标状态按设备清单名称持久化到 `runtime/state_<清单名>.json`（默认 `state_devices.json`），重启后自动恢复。
- 设备管理状态（可控制开关、自定义设备名）持久化到 `config/<清单名>_overrides.json`（默认 `config/devices_overrides.json`），重启后自动恢复；设备在线详情由 `DeviceManager.device_detail()` / `online_summary()` 统一产出，供 CLI、TUI 与面板共用。

## 6. 设备映射与执行模式

[config/devices.json](config/devices.json) 定义整机设备清单（每项可通过 `support_id` 引用独立的设备支持列表 [config/device_support.json](config/device_support.json)），`status` 中 `模式` 列表示该设备当前执行通道：

| 模式 | 含义 |
|---|---|
| `real` | 真实硬件直控：七彩虹 GPU 通过 NVAPI I2C（`0x61`，port 1）下发数据包 + CRC16。V1（旧款）为 `AA EF 12 03 ...`；V2（RTX 40 系 Vulcan/水神，如本机 4070 水神 `7377:1300`）为 122 字节逐灯帧 `AA EF 01 04 88 26 ...`。握手 `AA EF 81 ...` 无法区分 V1/V2，按 `constants.GPU_V2_SUBSYSTEMS` 子系统 ID 判定，可用 `config/devices.json` 中 `options.protocol`（`auto`/`v1`/`v2`）强制指定 |
| `real` | 华擎主板 `asrock_polychrome_usb`：通过板载 USB HID 灯控 `26CE:01A2`（65 字节报告）直控各 ARGB/RGB/PCH 灯区（`0x10 SET_ZONE`，支持常亮/呼吸/彩虹/波浪/音乐等原生模式），未找到设备时退回 bridge 写 `runtime/asrock_rgb.json` |
| `real` | Monka K100 `sinowealth_keyboard`：通过 `258A:010C` 的 520 字节 Feature 报告 6 读写配置块(0x84/0x04)与颜色表(0x8A/0x0A)，使用键盘内置灯效（常亮/呼吸/关闭/彩虹），无常驻流量、不影响打字；配置块 `5A A5` 标记校验失败或设备不在时退回 bridge |
| `real` | 罗技 G502 LIGHTSPEED `logitech_lightspeed`：通过接收器 `046D:C539` 的 20 字节长 FAP 报告，向配对槽位查询 `HID++ 0x8070` 功能，使用 `0x80 SetSWCtl` + `0x30 SetEffect` 写入 2 个灯区（G LOGO / DPI）；未找到接收器或配对设备时退回 bridge |
| `real` | 光威 DDR5 内存灯条 `ene_dram`：在 AMD FCH SMBus（PCI 00:14.0，`1022:790B`，I/O 基址 `0x0B00`）上扫描 `0x70..0x77` 的 ENE DRAM 控制器（本机 `0x71`/`0x73`，`AUDA0-E6K5-0101`，芯片 ID `0x6802`，每根 8 颗 LED），经已有 `inpoutx64.dll` 端口 I/O 访问（回退 `\\.\CTIIO` 安全 IOCTL）；静态/关闭直接写效果颜色区 `0x8160`（R、B、G 颜色缓冲）并提交 `0x80A0`；呼吸/彩虹/波浪/音乐由主机以约 25fps 统一渲染（每帧约 10ms 块写，实测约 24.7fps、CPU 约 5% 单核）确保两根内存长期同步，程序退出时自动切回控制器内置灯效；使用 `Global\\Access_SMBUS.HTP.Method` 互斥，后端不可用时退回 bridge 写 `runtime/ene_dram_rgb.json` |
| `real` | NVIDIA GPU 超频 `nvidia_gpu_oc`：经系统自带 `nvml.dll` 直控核心/显存时钟偏移、功耗上限、温度上限与风扇；普通权限只读探测，写入经 UAC 提权助手 `gpu-oc-helper` 执行（已以管理员运行时直接写入）；无 NVIDIA 驱动时 GPU 项标记离线 |
| `bridge` | 统一桥接：写入 `runtime/` 下标准文件，由 SignalRGB / FanControl / TRCC 等消费，避免软件抢占同一硬件总线 |
| `simulated` | 虚拟仿真：无硬件时完整演示与测试（如 `rgb.demo_virtual`；GPU 超频可用 `options.simulate=true` 启用模拟后端） |

参考排查的硬件与建议分工一致：

- **七彩虹水神 RTX 4070**：[colorful_gpu.py](devices/adapters/colorful_gpu.py)（`colorful_gpu_v1`，NVAPI 直控，已在本机验证握手 `AA EF 81 02 01 66 83 02`）
- **华擎主板 3× ADDR_LED + 1× RGB_LED + PCH**：[asrock_usb.py](devices/adapters/asrock_usb.py)（`asrock_polychrome_usb`，USB HID `26CE:01A2` 直控；本机灯区映射：ADDR_LED1=zone 2、ADDR_LED2=zone 3、ADDR_LED3=zone 7、RGB_LED1+PCH=zone 0+4）
- **Monka K100 键盘**：[sinowealth_keyboard.py](devices/adapters/sinowealth_keyboard.py)（`sinowealth_keyboard`，HID Feature 报告直控）
- **罗技 G502 LIGHTSPEED**：[logitech_lightspeed.py](devices/adapters/logitech_lightspeed.py)（HID++ 0x8070 直控；G LOGO 灯区已实测可点亮，DPI 指示区是否亮还受鼠标固件 DPI 指示灯设置影响）
- **光威 DDR5 内存灯条（2×8 LED）**：[ene_dram.py](devices/adapters/ene_dram.py)（`ene_dram`，SMBus ENE DRAM 控制器直控，地址 0x71/0x73；RGB 颜色缓冲按 R,B,G 线序写入 0x8160；动态灯效主机统一渲染保证两根同步；DDR5 内存灯条由 ENE 控制器独立驱动，不归属主板 ARGB 头）
- **风扇控制器（CPU 冷排/机箱风扇组/水泵/显卡风扇）**：[fan_controller.py](devices/adapters/fan_controller.py) → `fan_pwm` 从 FanControl `userConfig.json` 自动发现每个 Control；主板 Nuvoton NCT6799D 通道通过 inpoutx64 直接写 SuperIO PWM 模式/命令寄存器实现真实调速（`mode=real`），并后台每秒按实时温度刷新曲线，退出时恢复 BIOS 原始控制；同时输出 `runtime/fan_targets.json` 的 `controls[control_id]` 与 `channels` 作为桥接记录。显卡手动调速复用 GPU 超频的管理员助手（`mode=bridge` 表示尚未授权助手）
- **利民 Dynamic Vision 360 ARGB（87AD:70DB Bulk 960×540）/ 寒冰堡垒 Frozen Warframe（0402:3922 SCSI 320×240）**：[thermalright_lcd.py](devices/adapters/thermalright_lcd.py) → 真实硬件直控（WinUSB Bulk / SCSI 透传）+ 实时帧流；同时生成 `runtime/lcd_frame_<设备ID>.rgb565`、`runtime/lcd_state_<设备ID>.json` 桥接文件（主屏 Dynamic Vision 额外写入共享 `lcd_frame.rgb565` / `lcd_state.json`）。使用 `real` 通道前需退出 TRCC（或使用面板接管按钮）。
- **NVIDIA 显卡超频（本机 RTX 4070）**：[nvidia_gpu_oc.py](devices/adapters/nvidia_gpu_oc.py) → `nvidia_gpu_oc`，NVML 直控（核心/显存偏移、功耗%、温度上限、风扇自动/手动/曲线），提权助手 `gpu-oc-helper` 代写入，安全时间倒计时自动回滚。

## 7. 扩展新的设备类型

完整开发指南（架构流程、接口参考、各类别实现要点、最小可运行示例、测试与提交规范）见 [DEVICE_ADAPTER_GUIDE.md](DEVICE_ADAPTER_GUIDE.md)。快速上手步骤如下：

1. 在 `devices/adapters/` 下新建模块，继承 [DeviceAdapter](devices/adapters/base.py)：
   ```python
   from .base import DeviceAdapter

   class MyDeviceAdapter(DeviceAdapter):
       name = "my_device"
       capabilities = ("rgb", "fan", "lcd")

       def connect(self) -> bool:
           self._mode = "real"
           self.connected = True
           return True

       def apply_rgb(self, target):
           ...  # 校验后下发指令，返回实际状态
           return dict(target)

   ADAPTER_CLASS = MyDeviceAdapter
   ```
2. 在独立的设备支持列表 [config/device_support.json](config/device_support.json) 中登记设备型号（`support_id`、名称、类别、厂商、适配器、连接方式、能力、默认 `options` / 灯珠数或分辨率），便于导入数据库与复用；
3. 在 [config/devices.json](config/devices.json) 的 `devices` 中添加实例，填写 `id` 并引用 `"support_id"`（也可直接写全 `adapter` 等字段，清单字段优先于支持列表）。
4. 适配器通过 `pkgutil.iter_modules` 自动发现，无需修改 `core.py` 或 UI；也可运行时调用 `mgr.register_adapter(MyDeviceAdapter)`。

## 8. 目录结构

```
MXDexDeviceController/
├── MXDexDeviceController.py      # 入口（TUI / CLI / panel / background / autostart）
├── MXDexDeviceController.pyw     # 双击打开 WebView2 面板（无控制台）
├── CHANGELOG.md                  # 全部更新日志与版本号递增规则
├── PLAN.md                       # 项目规划（现状基线、已知限制与技术债、路线图）
├── DEVICE_ADAPTER_GUIDE.md       # 设备适配指南（面向开发者的适配器开发/测试/提交规范）
├── README.md                     # 本文件
├── requirements.txt              # Python 运行环境与可选增强依赖说明
├── LICENSE                       # GNU GPL v2.0 许可证文本
├── THIRD_PARTY_NOTICES.md        # 第三方组件、参考项目与许可说明
├── .gitignore                    # 忽略 runtime/、dist/、缓存与原生编译中间产物
├── .github/
│   └── workflows/release.yml     # GitHub Actions：推送 main 自动打包并发布 Release
├── bin/                          # 原生 WebView2 宿主与加载器
│   ├── MXDexWebViewHost.exe      # Win32 + WebView2 原生消息循环宿主（内嵌应用图标）
│   ├── mxdex.ico                 # 应用图标（网页 brand 同款蓝色渐变 M）
│   └── WebView2Loader.dll        # x64 WebView2 加载器
├── native/                       # 宿主 C 源码与编译脚本（MSVC）
│   ├── webview_host.c
│   ├── app.rc / mxdex.ico        # 窗口/EXE 图标资源
│   ├── build.bat
│   └── include/WebView2.h
├── tools/
│   ├── build_release.py          # 构建 MDC 便携包与安装包（纯标准库 + Inno Setup）
│   └── make_icon.py              # 生成多尺寸图标（纯标准库）
├── config/
│   ├── devices.json              # 设备清单（实例，可引用 support_id）
│   ├── device_support.json       # 设备支持列表（独立文件，可导入数据库）
│   ├── wireless_devices.json     # 无线外设电池监测清单（K100 / G502 / 寒冰豆）
│   └── devices_overrides.json    # 设备管理状态（可控制/自定义名称，运行时生成）
├── runtime/                      # 桥接文件与状态持久化（运行时生成，已由 .gitignore 忽略；deps/ 为自动安装的 FFmpeg/Pillow，downloads/ 为下载缓存）
├── devices/
│   ├── constants.py              # 参数范围、枚举、预设（含 APP_VERSION 版本号）
│   ├── models.py                 # 数据模型、校验、风扇曲线计算
│   ├── about.py                  # 「关于」页数据：版本规则、致谢项目、更新日志解析与 bump_version()
│   ├── dependencies.py           # 运行依赖只读检查与常见路径解析（python/webview2/pillow/ffmpeg/nvidia_smi/nvml/inpoutx64）
│   ├── dependency_setup.py       # 首次依赖向导：下载速度监测、FFmpeg/Pillow 自动安装与手动路径识别
│   ├── audio_capture.py          # 音乐律动音频采集：WASAPI 回环/程序独占采集、FFT 分频段与节拍分析
│   ├── rgb_animation.py          # 整机 RGB 动态灯效共享时钟与逐灯渲染（含音乐律动实时节拍）
│   ├── support.py                # 设备支持列表加载与索引
│   ├── core.py                   # DeviceManager：下发、回读、监测、同步、设备管理
│   ├── adapters/                 # 适配器层（自动发现）
│   │   ├── base.py
│   │   ├── colorful_gpu.py       # 七彩虹 V1/V2 GPU NVAPI I2C
│   │   ├── nvidia_gpu_oc.py      # NVIDIA GPU 超频调校适配器（NVML + 提权助手 + 安全回滚）
│   │   ├── _hid.py               # Windows HID 枚举/读写/Feature 报告工具
│   │   ├── asrock_usb.py         # 华擎 Polychrome USB HID (26CE:01A2) 直控
│   │   ├── sinowealth_keyboard.py # Monka K100 (258A:010C) Feature 报告直控
│   │   ├── logitech_lightspeed.py # 罗技 G502 LIGHTSPEED HID++ 0x8070 直控
│   │   ├── ene_dram.py           # 光威 DDR5 ENE DRAM SMBus 内存灯控（同步动态灯效）
│   │   ├── asrock_rgb.py         # 华擎旧 SMBus/桥接兼容
│   │   ├── signalrgb_bridge.py
│   │   ├── thermalright_lcd.py   # LCD 适配器：硬件握手、后台帧流、桥接输出
│   │   ├── fan_controller.py
│   │   └── virtual.py
│   ├── gpu_oc.py                 # GPU 超频核心：NVML 后端/模拟后端/原子应用/回滚/提权助手 RPC
│   ├── lcd_transport.py          # WinUSB(87AD)/SCSI(0402) 直连协议与 TRCC 接管
│   ├── lcd_render.py             # 多分辨率渲染（时钟/监控/仪表/图片/GIF/视频/彩虹）
│   ├── battery.py                # 无线外设电池监测（Compx 2.4G / Logitech HID++ / GameBuds 0xB0）
│   ├── elevation.py              # 启动自动提权（UAC 管理员权限）
│   ├── lcd_fonts.py              # 水冷屏系统字体枚举、加载与字体选择对话框
│   ├── autostart.py              # Windows 开机自启（HKCU Run）
│   └── ui/                       # console.py / cli.py / web_panel.py / web_bridge.py / tray.py / taskbar_monitor.py / formatting.py
│       └── webui/index.html      # WebView2 面板页面（HTML/CSS/JS）
└── tests/                        # 单元测试（test_mxdex.py / test_lcd_features.py / test_device_management.py / test_hid_adapters.py / test_ene_dram.py / test_wireless_battery.py / test_taskbar_monitor.py / test_gpu_oc.py / test_about.py / test_rgb_animation.py / test_rgb_takeover.py / test_music_rgb.py / test_dependency_setup.py）
```

## 9. 测试与重建宿主

```powershell
python -m unittest discover -s tests -v
```

如需重新编译 WebView2 原生宿主（需 Visual Studio C++ 工具链）：

```powershell
.\native\build.bat
```

测试目录见 [tests/](tests/)，原生宿主源码见 [native/webview_host.c](native/webview_host.c)，编译脚本见 [native/build.bat](native/build.bat)。

### 9.1 自动打包与发布

推送 `main` 分支或在 GitHub Actions 页面手动触发 [`.github/workflows/release.yml`](.github/workflows/release.yml) 时，GitHub 机器人会自动执行打包与发布：

1. 读取 [devices/constants.py](devices/constants.py) 的 `APP_VERSION`，通过 GitHub API 检查标签 `vX.Y.Z` 的 Release 是否已同时包含 `MDC-vX.Y.Z-setup.exe` 与 `MDC-vX.Y.Z-portable.zip`；若已包含则跳过本次构建与发布。
2. 否则运行 [tools/build_release.py](tools/build_release.py)：从当前提交导出仓库文件，下载 Python 3.14.7 embeddable 运行时组装便携包，使用 Inno Setup 6 编译安装包，并生成 `SHA256SUMS.txt` 与发布说明。
3. 以标题 `MDC vX.Y.Z`、标签 `vX.Y.Z` 创建或更新 GitHub Release 并上传两个附件；同一版本已完整打包后再次推送不会重复发布。

本地手动打包（需已安装 Inno Setup 6，Windows 环境）：

```powershell
python tools/build_release.py
# 可选：指定本地 Python embeddable 压缩包或 ISCC.exe
python tools/build_release.py --python-embed-zip C:\path\python-3.14.7-embed-amd64.zip --iscc "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
```

产物输出到 `dist/`（已由 `.gitignore` 忽略）。

## 10. 注意事项

- **软件冲突**：SignalRGB / Polychrome / iGame Center 不可同时接管同一路灯控；FanControl 与主板调速软件同理。若应用白色后显卡仍是默认彩虹灯效，请退出 iGame Center（含后台 `iGameCenterService`）后重新点击"应用灯光"（面板接管监测会识别 `iGameCenter.Service.exe` / `iGameCenter.PresentMon.exe`，点击「拿回灯光控制权」会先停止 `iGameCenterService` 服务并结束占用进程）。若显卡已退出 iGame Center / 停止服务、甚至重启显卡设备后 NVAPI 握手仍失败（灯控 I2C 地址 `0x61` 完全无应答），说明显卡 RGB 主控 MCU 已进入 I2C 死锁状态，需要完全关机并拔掉电源线约 10 秒后再开机，让灯控控制器断电复位。华擎主板灯控被 Polychrome SYNC 占用时同理，可先退出 Polychrome。
- **GPU 超频安全**：NVML 写操作（时钟偏移/功耗/温度/风扇）需要管理员权限，面板或 CLI 首次写入会弹出一次 UAC 启动本机回环的 `gpu-oc-helper`（与 SCSI 屏助手相同机制，助手状态见 `runtime/gpu_oc_helper.json`、日志见 `runtime/gpu_oc_helper.log`；取消授权则保持只读并在页面顶部提示）。「安全时间」默认 20 秒：应用后必须在倒计时内点「确认保留」（CLI 执行 `gpu gpu.oc_nvidia --confirm`），否则自动恢复默认设置；程序退出时若仍在待确认状态也会回滚。程序重启后不会静默超频。超频有风险（花屏/驱动重置/温度升高），请逐项小幅调整、确认散热与电源余量；与 MSI Afterburner / iGame Center 等超频软件同时运行会互相覆盖，建议只保留一个。当前 NVIDIA 驱动未向 NVML/NVAPI 暴露 GeForce 核心电压域，故「电压百分比」保持 100% 且置灰（提交非 100 会报错）。自定义风扇曲线由本程序每 2 秒按 GPU 温度软件下发，退出程序后硬件保持最后一次转速，点击「默认」或重启电脑可恢复驱动自动风扇策略。
- **"应用灯光"对 real 通道立即生效**：显卡（NVAPI）、华擎主板 USB 灯控、Monka K100 键盘、罗技 G502 鼠标、光威 ENE 内存灯条均为 `real` 硬件直控，点击后立即改变实灯；只有找不到对应 HID/NVAPI/SMBus 设备时才降级为 `bridge`（写 `runtime/*.json` 与 `sync_color.txt`）并在面板用黄色 toast 提示。键盘逐键/实时流模式（0x08）会影响打字扫描，本程序不使用；键盘仅写内置灯效配置（常亮/呼吸/关闭/彩虹）。
- **内存灯条（光威 DDR5 / ENE DRAM）**：本机两根内存使用 ENE 控制器（芯片 ID `0x6802`，SMBus 地址 `0x71`/`0x73`，各 8 颗 LED），通过 AMD FCH SMBus + 已安装的 `inpoutx64.dll` 直控，不依赖 SignalRGB/原厂常驻软件。静态/关闭为一次写入；呼吸/彩虹/波浪/音乐由主机在面板/后台进程存活期间以约 25fps 渲染并同步刷新两根内存（实测约 24.7fps、Python 进程 CPU 约 5% 单核；程序退出时自动切回硬件内置灯效）。灯效颜色缓冲线序为 R、B、G；iGameCenter/ASRRGBLED 同时运行时通过全局互斥量 `Global\\Access_SMBUS.HTP.Method` 串行，若二者正在刷新可能互相覆盖，建议只保留一个灯控程序接管。无 inpoutx64/CTIIO 时自动退回 bridge（写 `runtime/ene_dram_rgb.json`），不会调用有内核风险的 CTIIO `Write_SMB_Block`。
- **DPI 指示灯**：G502 LIGHTSPEED 的 DPI 指示区是否点亮受罗技固件 DPI 指示灯设置影响，程序会向两个灯区都写入常亮指令，G LOGO 灯区可正常点亮。
- **电压安全**：5V 3-pin ARGB 与 12V 4-pin RGB 严禁混插。
- **LCD 接管**：使用本程序直连水冷屏或 SignalRGB 利民 LCD 插件前须完全退出 TRCC；本程序面板提供「接管屏幕（结束 TRCC）」按钮（UAC 提权结束 TRCC.exe / USBLCD.exe / USBLCDNEW.exe）。若之后重新启动 TRCC，它会重新占用屏幕，需再次退出。TRCC 自启动请在 TRCC 自身设置或任务管理器启动项中关闭。
- **SCSI 屏管理员授权**：寒冰堡垒 2.4 寸屏（0402:3922）必须通过 `\\.\PhysicalDriveN` 读写，普通权限无法打开（WinError 5）。面板或 CLI 首次应用时会弹出一次 UAC 启动提权助手；取消或未授权时屏幕保持未连接图标，面板顶部会提示并保留「管理员授权（SCSI 屏直连）」按钮。如从沙盒/受限环境运行导致 UAC 被拦截（WinError 5），请从资源管理器正常启动面板，或右键以管理员身份运行 `MXDexDeviceController.pyw`。助手状态见 `runtime/scsi_helper.json`，日志见 `runtime/scsi_helper.log`。
- **LCD 媒体依赖**：基础渲染与 RGB565 输出零第三方依赖；实时监控/时钟/文本在安装 Pillow 时使用系统字体与抗锯齿渲染（未安装时退化为内置 5×7 点阵）。图片/GIF/JPEG 渲染优先使用 Pillow；视频播放及无 Pillow 时的转码需要 ffmpeg（自动查找 PATH 及 `C:\Program Files\TRCCCAP\ffmpeg.exe`，可用环境变量 `MXDEX_FFMPEG` 指定，依赖说明见 [requirements.txt](requirements.txt)）。
- **LCD 刷新率建议**：87AD 960×540 为 JPEG 传输，建议 5–12 fps；0402 320×240 为 RGB565 透传，建议 5–10 fps。后台帧流按 0.75s 保活重发，相同静态画面不会重复刷写。

## 11. 版本号与更新日志

- 当前版本：`v0.18.5`。版本号定义在 [devices/constants.py](devices/constants.py) 的 `APP_VERSION`，控制台、Web 面板侧栏与「关于」页统一读取该值。
- 递增规则：程序重构 `v(n+1).0.0`；新增功能 `vx.(n+1).0`；修改功能 `vx.x.(n+1)`。每次改动功能后应自动递增版本号、更新 `CHANGELOG.md` 顶部记录（可用 [devices/about.py](devices/about.py) 的 `bump_version()` 计算新版本号）。
- 发布命名约定：新建 GitHub Release 时，发布标题统一使用「缩写 + 版本号」格式，即 `MDC vX.Y.Z`（例如 `MDC v0.17.1`）；安装包与便携包文件名统一使用 `MDC-vX.Y.Z-setup.exe` / `MDC-vX.Y.Z-portable.zip`。Git 标签保持 `vX.Y.Z`，以与 `CHANGELOG.md` 及关于页的版本解析规则一致。该流程由 [`.github/workflows/release.yml`](.github/workflows/release.yml) 自动执行，见 [9.1 自动打包与发布](#91-自动打包与发布)。
- 全部更新日志见 [CHANGELOG.md](CHANGELOG.md)；面板「关于」页通过 `/api/about` 实时读取并展示当前版本号、更新日志、使用与借鉴的代码项目及致谢（版本号规则仅记录于本文件与 `CHANGELOG.md`，不在关于页显示）。
- 项目现状、已知限制与技术债、后续路线图见 [PLAN.md](PLAN.md)。

## 12. 使用与依赖的代码项目和借鉴与参考的代码项目和致谢

> 本节与面板「关于」页展示内容一致，数据维护在 [devices/about.py](devices/about.py) 的 `USED_PROJECTS`、`REFERENCED_PROJECTS` 与 `THANKS` 中。

### 12.1 使用与依赖的代码项目

| 项目 | 角色 | 说明 |
|---|---|---|
| [Python 标准库](https://www.python.org/) | 运行时核心 | 核心运行零第三方 Python 依赖：ctypes、http.server、threading、struct、subprocess、winreg 等标准库实现全部控制逻辑。 |
| [Microsoft Edge WebView2](https://developer.microsoft.com/microsoft-edge/webview2/) | 界面渲染引擎 | 承载可视化面板；使用系统 WebView2 Runtime 与项目附带的 WebView2Loader.dll、WebView2.h 构建原生宿主。 |
| [Windows Win32 API](https://learn.microsoft.com/windows/win32/) | 系统接口 | SetupAPI 与 hid.dll 设备枚举/HID 读写、GDI 任务栏监控自绘、PDH 性能计数、WinUSB 与 SCSI 透传直连水冷屏、WASAPI 回环音频采集与音频会话程序枚举（音乐律动）。 |
| [NVIDIA NVAPI](https://developer.nvidia.com/nvapi) | 显卡灯控接口 | 通过系统自带 nvapi64.dll 的 I2C 接口实现七彩虹 iGame 显卡 RGB 灯控（V1/V2 协议握手与逐灯帧下发）。 |
| [NVIDIA NVML / nvidia-smi](https://developer.nvidia.com/nvidia-management-library-nvml) | 显卡超频与遥测 | 通过系统自带 nvml.dll 与 nvidia-smi 实现核心/显存偏移、功耗、温度上限、风扇控制与实时遥测。 |
| [InpOut32 / inpoutx64](https://github.com/highresolutionenterprises/InpOut32) | 端口 I/O | 复用系统已安装的 inpoutx64.dll 访问 AMD FCH SMBus（内存灯条/内存温度）与 Nuvoton SuperIO 风扇 PWM 寄存器。 |
| [FanControl](https://github.com/Rem0o/FanControl.Releases) | 风扇配置与桥接 | 读取 userConfig.json 自动发现并拆分各风扇控制器，输出 runtime/fan_targets.json 桥接文件；显卡转速参考其校准表。 |
| [SignalRGB](https://www.signalrgb.com/) | 灯光生态桥接 | 桥接文件协同与第三方设备灯效兼容，同时兼容 SignalRGB 利民 LCD 插件的帧格式。 |
| [七彩虹 iGameCenter（iGC）](https://www.colorful.cn/) | 交互参考与驱动接口 | GPU 超频页、任务栏监控与灯光控制页的功能/交互参考；复用其安装的 inpoutx64.dll 与 ENE CTIIO 驱动接口。 |
| [华擎 ASRock Polychrome SYNC / ASRRGBLED](https://www.asrock.com/) | 主板灯控兼容 | 主板 USB HID 灯控灯区映射参考与桥接协同目标。 |
| [利民 TRCC / TRCCCAP](https://www.thermalright.com/) | 水冷屏兼容 | 利民水冷显示屏协议兼容、TRCC 进程接管，以及 TRCCCAP 自带 ffmpeg 路径兼容。 |
| [Pillow（PIL）](https://python-pillow.org/) | 可选媒体增强 | 可选依赖：水冷屏抗锯齿字体渲染，以及 PNG/JPG/GIF 图片解码与编码。 |
| [FFmpeg](https://ffmpeg.org/) | 可选媒体增强 | 可选依赖：水冷屏视频解码为 RGB565/JPEG 原始帧流（自动查找 PATH 或 TRCCCAP 目录）。 |

### 12.2 借鉴与参考的代码项目

| 项目 | 角色 | 说明 |
|---|---|---|
| [OpenRGB](https://github.com/CalcProgrammer1/OpenRGB) | 协议实现参考 | 公开协议实现参考：ASRockPolychromeUSBController、ColorfulGPUController、ENESMBusController、Sinowealth10c、LogitechProtocolCommon。 |
| [OpenPyAURA](https://gitlab.com/thelastguardian/openpyaura) | ENE 内存灯控协议参考 | auraramcontroller 给出 ENE DRAM SMBus 设备地址范围、寄存器读写与颜色缓冲布局。 |
| [GccLite（gigabyte-rgb-lite）](https://github.com/jianghuifr/gigabyte-rgb-lite) | ENE 灯效参数逆向资料 | 记录 ENE DDR5 完整写序列与 0x80F2 灯效参数表（静态/呼吸/彩虹等），用于灯效模式映射。 |
| [Mushkin Lumina Dynamic Lighting](https://github.com/ThatMarko/mushkin-lumina-dynamic-lighting) | ENE SMBus 安全访问参考 | 提供 CTIIO 安全访问方式与 `Global\Access_SMBUS.HTP.Method` 互斥量串行方案，避免有风险的块写 IOCTL。 |
| [DeetsRGB](https://github.com/deets-137/DeetsRGB) | Sinowealth 键盘协议文档 | Monka K100（258A:010C）配置块与效果表偏移的协议文档参考。 |
| [dram-rgb（undermoonn）](https://github.com/undermoonn/dram-rgb) | CTIIO 安全 IOCTL 参考 | 直接向 `\\.\CTIIO` 发送 12 字节内联请求的 Rust 实现，验证安全逐字节读写路径。 |
| [WinRing0](https://github.com/GermanAizek/WinRing0) | 端口 I/O 权限调研 | 端口 I/O 与 SMBus 访问权限、IOCTL 资料调研参考（最终优先使用系统已有 inpoutx64）。 |
| [OpenHardwareMonitor](https://github.com/openhardwaremonitor/openhardwaremonitor) | 硬件监控资料参考 | SuperIO 风扇/温度寄存器与硬件监控实现调研参考。 |
| [OpenRazer / OpenRazer-Win32](https://github.com/openrazer/openrazer) | 外设灯控调研 | 开源外设灯控协议与 Windows 端口方案调研参考。 |
| [ckb-next](https://github.com/ckb-next/ckb-next) | 外设灯控调研 | 键盘/鼠标灯效协议调研参考。 |
| [PawnIO](https://pawnio.eu/) | 内核态 I/O 方案调研 | 内核态端口 I/O 方案评估参考；为保持零内核驱动，本项目未引入。 |
| [libusb / hidapi](https://github.com/libusb/hidapi) | USB/HID 方案调研 | USB/HID 访问方案评估参考；最终采用 Win32 SetupAPI + hid.dll 原生封装以保留设备定制行为。 |
| [libe131](https://github.com/hhromic/libe131) | 网络灯光协议调研 | E1.31/sACN 网络 DMX 协议调研参考（本项目控制本机设备，未引入）。 |
| [NVFC](https://github.com/graphitemaster/NVFC) | NVIDIA 控制库调研 | NVIDIA 监控/超频/风扇 C++ 库评估参考；本项目直接使用系统 NVML/NVAPI 以避免驱动兼容与冲突问题。 |
| trcc-linux 协议资料 | 利民 LCD 协议表参考 | 利民水冷屏分辨率与线序旋转（base, invert）协议表参考，与 TRCC 保持一致。 |
| 设备厂商协议资料 | 外设协议分析 | 罗技 HID++ 2.0（LIGHTSPEED 0x8070）、SteelSeries Arctis GameBuds 0xB0/0xB7、Compx 2.4G 0x13/0x4A 等协议分析与实测资料。 |

### 12.3 致谢

感谢 OpenRGB、OpenPyAURA、GccLite、Mushkin Lumina、DeetsRGB、dram-rgb、WinRing0、OpenHardwareMonitor、OpenRazer、ckb-next、PawnIO、libusb/hidapi、libe131、NVFC 等开源项目与社区资料，也感谢 Python、Microsoft Edge WebView2、NVIDIA、FanControl、SignalRGB、InpOut32、七彩虹 iGameCenter、华擎、利民、Pillow 与 FFmpeg 提供的软件与文档支持。没有这些公开的实现、协议资料与工具，本项目无法完成对整机硬件的直控与兼容。

特别感谢深度求索（DeepSeek）的 **DeepSeek-V4.1-Flash-1214** 模型在项目代码实现、调试与文档整理过程中提供的辅助支持。

## 13. 许可证

本项目采用 **GNU General Public License v2.0 或更高版本（GPL-2.0-or-later）** 发布，完整许可证条款见 [LICENSE](LICENSE)。

```text
Copyright (C) 2026 MXDexRazero

This program is free software; you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation; either version 2 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
```

### 13.1 为什么选择 GPL-2.0-or-later

- **与参考实现保持一致**：项目部分硬件协议适配参考并改写了 OpenRGB 的驱动实现（`ASRockPolychromeUSBController`、`ColorfulGPUController`、`LogitechProtocolCommon`、`SinowealthKeyboard10cController`、`ENESMBusController`），OpenRGB 源文件标注 `SPDX-License-Identifier: GPL-2.0-or-later`。按其 GPL 衍生分发要求，项目整体采用兼容的 GPL-2.0-or-later。
- **宽松许可不适用当前代码**：MIT / BSD / Apache-2.0 等许可无法覆盖由 OpenRGB 改写而来的适配实现；若希望改用宽松许可，需先重写或移除相关衍生代码。
- **升级空间**：GPL-2.0-or-later 允许后续按 GPL-3.0 分发，同时可兼容项目参考的 MIT 许可资料（OpenRGB GPL-2.0-or-later、GccLite MIT、Mushkin Lumina MIT、dram-rgb MIT 等）。其余仅作资料参考的项目（如 OpenPyAURA、DeetsRGB 等）具体许可以原仓库为准。
- **第三方组件单独适用其许可**：随仓库或发布包提供的 Microsoft Edge WebView2 SDK / `WebView2Loader.dll`、发布包内置的 Python 3.14.7 embeddable runtime，以及可选的 Pillow / FFmpeg 等不适用本项目 GPL，分别遵循各自许可，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- 以上为基于代码来源的许可证选择说明，不构成法律意见；对外分发或商用前请自行核对相关项目的许可与署名要求。

## 相关文档

- [许可证 LICENSE](LICENSE)
- [第三方组件与许可说明 THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- [更新日志 CHANGELOG.md](CHANGELOG.md)
- [项目规划 PLAN.md](PLAN.md)
- [依赖说明 requirements.txt](requirements.txt)
- [设备支持列表 config/device_support.json](config/device_support.json)
- [设备清单 config/devices.json](config/devices.json)
- [无线设备清单 config/wireless_devices.json](config/wireless_devices.json)
- [原生宿主编译脚本 native/build.bat](native/build.bat)
