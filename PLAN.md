# 项目规划（Roadmap）

本文件回答三个问题：项目现在做到哪、还有哪些已知缺口、下一步按什么顺序推进。
使用与实现说明见 [README.md](README.md)，已发布版本的变更见 [CHANGELOG.md](CHANGELOG.md)，第三方组件与许可说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，三者分工不重复。

- 项目简称：**MDC**（MXDexDeviceController）
- 文档版本：`v2.0`（2026-12-28）
- 当前基线：`v0.16.4`（`devices/constants.py` 的 `APP_VERSION`）
- 维护约定：路线图条目落地后记入 [CHANGELOG.md](CHANGELOG.md) 对应版本记录，并从本文档「路线图」中移除；版本号按 `CHANGELOG.md` 的递增规则（重构 → 主版本，新增功能 → 次版本，修改功能 → 修订号）在实施时确定，下文版本号为按当前规则给出的建议目标。
- 状态标记：`待办` / `进行中` / `已完成` / `搁置`。

## 相关文档

- [项目说明 README.md](README.md)
- [更新日志 CHANGELOG.md](CHANGELOG.md)
- [设备适配指南 DEVICE_ADAPTER_GUIDE.md](DEVICE_ADAPTER_GUIDE.md)
- [第三方组件与许可说明 THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- [许可证 LICENSE](LICENSE)
- [依赖说明 requirements.txt](requirements.txt)

### 文档修订记录

| 文档版本 | 日期 | 基线代码版本 | 修订内容 |
|---|---|---|---|
| v1.0 | 2026-12-28 | v0.12.0 | 初版：项目定位与原则、现状基线、已知限制 L1–L13、三阶段路线图、非目标与待确认事项 |
| v2.0 | 2026-12-28 | v0.16.4 | 同步 `v0.12.1`–`v0.16.4` 共 13 个版本进展；新增「上一版规划落地回顾」「计划外新增」；重估规模与限制清单（L1–L15）；重排路线图为 `v0.17.0`–`v0.19.0`；补充依赖自动安装带来的联网边界与完整性校验事项 |

## 1. 项目定位与原则

MXDexDeviceController（简称 **MDC**，下同）是面向 Windows 10 / 11 x64 的整机硬件统一控制台，覆盖 RGB 灯光、逐控制器风扇、水冷显示屏、NVIDIA GPU 超频、无线外设电量、任务栏监控与可选依赖安装，提供交互式控制台（TUI）、CLI 子命令、WebView2 可视化面板与后台托盘四种入口。

规划与实现遵循的硬性原则：

| 原则 | 含义 |
|---|---|
| 零第三方 Python 核心依赖 | 核心仅标准库；Pillow 与 ffmpeg 只作为水冷屏可选增强（缺失时可经首次依赖向导安装或手动填路径），缺失时自动退化 |
| 直控优先、明确降级 | 优先真实硬件直控（`real`），硬件不可用时退回 `bridge` / `simulated`，并在面板提示与事件日志留痕 |
| 安全边界 | 不刷 BIOS、不安装新的内核过滤驱动；灯控优先板载 USB HID，内存灯控经 inpoutx64 + SMBus 全局互斥串行，不调用有内核风险的 CTIIO `Write_SMB_Block` |
| 最小权限 | 日常运行普通权限；SCSI 屏直连、GPU 超频写入、结束占用进程经一次性 UAC 提权助手（仅 127.0.0.1 + 随机 token） |
| 本机离线 | 页面服务仅绑定 `127.0.0.1` 随机端口、同源加载，不暴露到局域网；无云同步 / 账号 / 自动更新。唯一的外网访问是用户确认后的「依赖检查与自动安装」（访问 ffmpeg 发布页与 PyPI 下载可选依赖，见 L10） |
| 参数同源 | 全部可调范围集中定义在 `devices/constants.py`，CLI / TUI / 面板 / 适配器共用同一校验 |
| 退出可恢复 | 风扇退出时恢复 BIOS 原始模式；GPU 超频待确认超时自动回滚；内存灯效退出切回内置效果；音乐采集线程在退出音乐模式或程序退出时自动停止 |

## 2. 现状基线（v0.16.4）

### 2.1 规模与结构

| 项目 | 现状 | 较 v0.12.0 |
|---|---|---|
| 当前版本 | `v0.16.4` | 13 个版本条目 |
| Python 代码 | `devices/` 42 个 `.py`（含 `adapters/`、`ui/`），约 2.1 万行 | 39 个 / 约 1.6 万行 |
| 测试 | `tests/` 13 个文件，约 304 个 `test_` 用例 | 11 个文件 / 约 240 个用例 |
| 前端 | `devices/ui/webui/index.html` 单文件约 5900 行 / 343 KB（HTML / CSS / JS 内联，无构建步骤） | 约 4600 行 / 272 KB |
| 原生宿主 | `native/webview_host.c` → `bin/MXDexWebViewHost.exe` + `bin/WebView2Loader.dll` | 未变 |
| 新增模块 | `devices/audio_capture.py`（WASAPI 回环与节拍分析，约 1260 行）、`devices/dependencies.py`（运行依赖检查与路径解析）、`devices/dependency_setup.py`（首次依赖向导与自动安装） | 新增 |
| 配置与状态 | `config/`：设备清单、设备支持列表、无线设备清单、设备覆盖项；`runtime/`：偏好（含 `music` / `dependency_paths` / `dependency_setup` / `taskbar_monitor`）、状态、风扇目标（schema v2）、窗口状态、LCD 状态、媒体、助手日志；`runtime/` 已被 `.gitignore` 忽略 | 偏好字段扩展 |
| 架构 | 原生 Win32 WebView2 宿主 → 本地 HTTP/JSON 服务（`devices/ui/web_bridge.py`）→ `DeviceManager`（`devices/core.py`）+ 自动发现的适配器（`devices/adapters/`）；音频采集线程通过 `MusicReactor` 向 `rgb_animation.render_colors()` 提供实时节拍 | 新增音频采集与依赖管理子系统 |
| 本地接口 | `/api/state`、`/api/stats`、`/api/rgb_takeover`、`/api/music`、`/api/about`、`/api/dependency_setup`、`/api/media`、`/api/upload`、`/api/action` | 新增 `/api/music`、`/api/dependency_setup` 等 |
| 版本控制 | 已初始化 Git 仓库并关联 GitHub 远程（`MXDexRazero/MXDexDeviceController`），初始提交即 `v0.16.4`，随后 2 次提交（文档 / RGB 接管 / 显卡握手提示） | 新增 |
| 已实机验证环境 | ASRock B650E PG Riptide WiFi（NCT6799D）+ 七彩虹 iGame RTX 4070 Neptune + 利民 Dynamic Vision 960×540 + 寒冰堡垒 320×240 + Monka K100 / 罗技 G502 LIGHTSPEED / 赛睿寒冰豆 / 光威 DDR5 | 未变（仍为单机验证） |

### 2.2 功能完成度

| 模块 | 状态 | 已具备能力 |
|---|---|---|
| 总览与监测 | 已完成 | 设备在线状态、遥测、事件日志分类筛选与合并、60 秒自动刷新（隐藏时暂停）、场景预设入口（固定 4 套） |
| 设备管理 | 已完成 | 可控制勾选、在线详情（灯珠数 / 转速 / 分辨率）、改名与重置、仅离线设备可删除、独立 `device_support.json` |
| RGB 灯光 | 已完成 | 八种模式：`off` / `static` / `breathing` / `rainbow` / `wave`（2–8 色顺序，`wave_colors`）/ `music`（真实音频节拍）/ `custom`（逐灯自定义最多 80 色，`led_colors`）/ `follow`；七彩虹 GPU（V1 原生、V2 主机 30fps 逐灯帧流）、华擎主板 USB HID（5V ARGB ×3 + 12V RGB / PCH）、Monka K100、罗技 G502、光威 DDR5 ENE、虚拟灯带；整机同步；音乐律动采集源（音频设备 / 音频程序，WASAPI 回环、FFT 分频段、自动频段、单色 / 彩虹、最暗–最亮亮度）；彩虹模式隐藏固定颜色输入；接管监测（识别 `iGameCenter.Service.exe` / `iGameCenterService` / `PresentMon`，先停服务再结束进程）与「拿回灯光控制权」 |
| 风扇控制 | 已完成 | FanControl 配置展开为逐控制器独立设备；NCT6799D SuperIO HWM 端口 I/O 直控；策略 / 曲线 / 停转 / 滞回 / 最低占空比；水泵保护；退出恢复 BIOS；`fan_targets.json` 升级为 schema v2 |
| 水冷显示屏 | 已完成 | 87AD WinUSB Bulk 960×540 与 0402 SCSI 320×240 实时帧流；10 种内容；主题色（彩虹 / 跟随 RGB，RGB 为彩虹或音乐彩虹模式时跟随为动态彩虹）；TRCC 接管与 SCSI 提权助手；Pillow / ffmpeg 可选增强并可自动安装 |
| GPU 超频 | 已完成 | NVML 核心 / 显存偏移、功耗上限、温度上限、风扇自动 / 手动 / 曲线 / 停转；安全时间自动回滚；原子应用与回读校验；`gpu-oc-helper` 提权助手；显卡 PCI 设备 ID 解析修复（低 16 位厂商 ID、高 16 位设备 ID） |
| 无线设备电量 | 已完成 | K100（Compx 2.4G）、G502（HID++）、寒冰豆（0xB0 状态帧 + 0xB7 充电盒合并显示）；有线 / 无线识别；低电量分级提醒与阈值配置 |
| 任务栏监控 | 已完成 | 任务栏分层子窗口方案（`WS_CHILD` + `WS_EX_LAYERED` + `SetParent(Shell_TrayWnd)`）；7 类监控项（处理器 / 显卡 / 内存 / 实时网速 / 硬盘传输速度 / 硬盘温度 / 硬盘占用）及顺序调整、字体（族 / 8–24 号 / 粗体 / 斜体）、8 种图标指标（C/G/M/S 圆角渐变图标，≤50 蓝 / 51–75 橙 / >75 红）、右键透传开关、拥挤时自动省略显示项并横幅提示、背景自适应与全屏收起；数据覆盖 PDH、`GetIfTable`、`IOCTL_STORAGE_QUERY_PROPERTY`、`nvidia-smi`、DDR5 SPD5118 SMBus |
| 虚拟设备 | 已完成 | 虚拟灯带（含逐灯自定义编辑与多色波浪）/ 风扇 / 屏幕仿真，自定义灯珠数、最大转速、分辨率、显示内容并持久化 |
| 依赖检查与安装 | 已完成 | 首次启动仅检查环境变量 / PATH / 常见路径（不遍历磁盘）；缺失 FFmpeg / Pillow 时弹出向导；支持自动下载安装到 `runtime/deps/ffmpeg/`、`runtime/deps/pillow/`，实时进度与速度监测、低速（<100 KB/s 持续 10 秒）自动中止并给手动下载地址；支持手动填路径与「自动识别」；设置页提供「首次依赖检查与自动安装」「依赖检查与路径设置」卡片；`dependencies.py` 登记 7 项运行依赖（Python / WebView2 / Pillow / ffmpeg / nvidia-smi / nvml / inpoutx64） |
| 通用能力 | 已完成 | 功能开关隐藏功能页、通知逐项开关、开机自启动、单实例、托盘菜单（含重启程序）、窗口位置记忆、左侧导航自定义排序、关于页与更新日志（当前 `v0.16.4`） |

面板现有 11 个页面：总览与监测 / 无线设备电量 / 设备管理 / RGB 灯光 / 虚拟设备 / 风扇控制 / 水冷显示屏 / GPU 超频 / 任务栏监控 / 设置 / 关于；左侧导航支持自定义排序（`runtime/preferences.json` 的 `nav_order`）。

### 2.3 已发布里程碑

| 版本 | 主题 |
|---|---|
| v0.1.0 | 初始版本：TUI / CLI / WebView2 面板 / 后台托盘 / 原生宿主 / 单实例 / 自启动 |
| v0.2.x | 虚拟设备独立页、窗口记忆、自动刷新策略、设备类别筛选 |
| v0.3.0 | 功能开关与通知逐项开关 |
| v0.4.0 | GPU 超频页、安全时间、提权助手 |
| v0.5.0 | 水冷屏直控与多内容渲染 |
| v0.6.0 | 多设备 RGB 硬件直控、灯光接管监测 |
| v0.7.0 | 设备管理与独立设备支持列表 |
| v0.8.0 | 无线设备电量与低电量提醒 |
| v0.9.0 | 任务栏监控 |
| v0.10.x | 逐控制器风扇、曲线编辑、NCT6799D 硬件直控 |
| v0.11.x | 关于页、CHANGELOG 与版本号规则 |
| v0.12.x | 左侧导航自定义排序及按钮紧凑化 |
| v0.13.x | 真实音频音乐律动（WASAPI 回环 + FFT + 自动频段）、彩虹模式隐藏颜色、LCD 跟随动态彩虹主题 |
| v0.14.0 | 多色波浪灯效（2–8 色顺序编辑） |
| v0.15.x | 首次依赖检查与自动安装（FFmpeg / Pillow）、依赖路径设置、音乐律动 UI 优化 |
| v0.16.0 | 逐灯自定义灯效（`led_colors`、逐灯编辑器、CLI `--led-colors`） |
| v0.16.1–v0.16.4 | 逐灯 / 桥接灯珠数修复、整机同步灯珠数自动；RGB 接管增强（iGameCenter 服务 / PresentMon）；GPU V2 30fps 帧流与失败指数退避；PCI 设备 ID 解析修复 |

### 2.4 上一版规划（v1.0）落地回顾

| v1.0 条目 | 状态 | 落地情况与证据 |
|---|---|---|
| 阶段一-1 一键环境自检（`doctor`） | 部分完成 | `v0.15.0` 已实现运行依赖检查（`dependencies.py` 7 项）、首次依赖向导与自动安装（`dependency_setup.py`）、设置页两张依赖卡片、`/api/dependency_setup` 与 `check_dependencies` 等动作；仍缺 CLI 子命令（`cli.py` 无 `doctor`）、冲突进程（TRCC / iGame Center / Polychrome / SignalRGB / FanControl）检查、提权助手状态、逐设备探测汇总、配置校验与可复制诊断报告 |
| 阶段一-2 异常退出恢复与状态对账 | 未开始 | `instance.py` / `fan_hw.py` / `core.py` 仍无上次运行标记、启动对账或残留助手清理（见 L14） |
| 阶段一-3 状态文件显式 schema 与迁移 | 未开始 | 仅 `fan_targets.json` 有 `schema_version: 2`；`preferences.json`、`state_*.json`、`window_state.json`、`lcd_state*.json` 仍无版本号（见 L13） |
| 阶段二-4 七彩虹 GPU V2 动态灯效 | 已完成 | `v0.16.4`：`colorful_gpu.py` 以 30fps 主机逐灯帧流渲染，写入失败指数退避（上限 1s）；`v0.16.0` 起 `custom` 逐灯自定义与彩虹 / 波浪 / 音乐均由主机按 38 颗灯珠渲染 |
| 阶段二-5 真音频律动 | 已完成 | `v0.13.0`：`audio_capture.py`（WASAPI 回环、程序独占采集与设备混音回退、1024 点 FFT 分频段、自适应归一化、自动频段、节拍包络）、`preferences.music`、`/api/music`、`music_settings` / `music_refresh` 动作、`tests/test_music_rgb.py` |
| 阶段二-6 自定义场景预设与定时切换 | 未开始 | `constants.PRESETS` 仍固定 4 套（`quiet` / `balanced` / `performance` / `lights_off`），无自定义与定时 |
| 阶段二-7 多硬件适配（按需） | 未开始 | 风扇直控 `SUPPORTED_CHIPS` 仍仅 `0xD802`（NCT6799D）；无线外设仍 3 款；GPU 仍默认单卡配置 |
| 阶段三-8 安装与分发体验 | 部分完成 | 已有首次依赖检查 / 自动安装与依赖路径配置；仍无安装包、便携包、一键安装脚本或卸载说明（见 L11） |
| 阶段三-9 硬件冒烟与兼容性矩阵 | 未开始 | 仍无 `tools/hw_smoke.py` 或兼容性矩阵文档 |
| 阶段三-10 前端可维护性拆分 | 未开始 | 仍为单文件内联，且增至约 5900 行 / 343 KB；`web_bridge` 静态服务仍只返回 `/` 与 `/index.html` |

### 2.5 计划外新增（`v0.12.1`–`v0.16.4`）

- **多色波浪**（v0.14.0）：`wave` 模式支持 2–8 个颜色的顺序编辑器（增删、上移 / 下移），`wave_colors` 字段与 CLI `--wave-colors`；主机渲染设备按顺序循环渐变，华擎主板原生波浪取首色。
- **逐灯自定义**（v0.16.0）：`custom` 模式与 `led_colors`（1–80 个 `#RRGGBB`），面板逐颗灯珠编辑器（全部填充 / 彩虹填充 / 反向排列）与实时预览；虚拟灯带同步支持；华擎主板 / K100 / GPU V1 等板载原生设备退化为使用第 1 颗颜色。
- **RGB 与 LCD 联动细节**：彩虹模式隐藏「颜色」输入（v0.13.1）；LCD 主题色「跟随 RGB」在 RGB 为彩虹（或音乐彩虹）时变为动态彩虹（v0.13.1）；音乐律动颜色模式为彩虹时隐藏单色输入（v0.15.2）；音乐设置区单行紧凑显示（v0.15.1）。
- **任务栏监控增强**：7 类监控项、排序、字体设置、8 种图标指标（圆角渐变字母图标）、右键透传、任务栏分层子窗口与 UIA 占用矩形布局、拥挤自动省略；**尚未在 `CHANGELOG.md` 中找到对应条目**（见 L15）。
- **依赖管理子系统**（v0.15.0）：`dependencies.py`、`dependency_setup.py`、`tests/test_dependency_setup.py`（12 个用例）、设置页两卡片与首次运行向导。
- **RGB 接管增强**（v0.16.4）：识别实际运行的 `iGameCenter.Service.exe` 与 `iGameCenter.PresentMon.exe`，桥接模式显卡参与占用进程检测；「拿回灯光控制权」先停止 `iGameCenterService` 服务再结束进程，并让显卡适配器恢复 `real` 模式重新下发灯光；补充显卡灯控 MCU 需完全断电冷启动复位的排障说明。
- **工程**：初始化 Git 仓库并推送 GitHub；`.gitignore` 忽略 `runtime/` 与原生构建中间产物。

## 3. 已知限制与技术债

以下问题均来自当前代码与文档的事实，是下一阶段路线图的输入来源：

| 编号 | 限制 / 技术债 | 位置与说明 |
|---|---|---|
| L1 | 音乐律动音频采集仅 Windows；按程序采集以**进程 PID** 作为 `source_id`，目标程序重启导致 PID 变化后采集失败并每 2 秒重试，需要在面板重新选择采集源；程序独占采集需 Win10 20348+，不支持时退回该程序所在输出设备的混音（会混入其他程序声音）；纯 Python 1024 点 FFT 在采集线程计算；华擎主板 / K100 等原生灯效设备不参与软件频段渲染 | `devices/audio_capture.py`（`_open_capture` 将 `source_id` 转为 `int` PID）、`devices/rgb_animation.py`、`devices/preferences.py` 的 `music`；README 第 3.1 节 |
| L2 | 主机渲染设备（GPU V2 / 内存 / G502 / 虚拟灯带）的动态灯效与逐灯自定义依赖进程存活，GPU V2 常驻 30fps 逐灯帧流线程（写失败指数退避至 1s）；仅板载原生灯效的设备（华擎主板、K100、GPU V1）对 `custom` / 多色波浪退化为使用第 1 个颜色或原生映射 | `devices/adapters/colorful_gpu.py`、`devices/rgb_animation.py`、README 第 3.1 节 |
| L3 | Monka K100 仅写内置灯效（常亮 / 呼吸 / 关闭 / 彩虹），不走逐键 / 实时流模式（0x08 会影响打字扫描）；G502 DPI 指示区是否点亮受鼠标固件 DPI 指示灯设置影响 | `devices/adapters/sinowealth_keyboard.py`、`logitech_lightspeed.py`；README 第 8 节 |
| L4 | 内存灯条动态灯效需要面板 / 后台进程存活（约 25fps、约 5% 单核），正常退出切回硬件内置灯效；**强杀进程时不会主动切回**；与 iGameCenter / ASRRGBLED 同时运行时靠 `Global\Access_SMBUS.HTP.Method` 串行，可能互相覆盖 | `devices/adapters/ene_dram.py`、`devices/rgb_takeover.py`；README 第 8 节 |
| L5 | 主板风扇硬件直控只识别 Nuvoton `0xD802`（NCT6799D）；其他 SuperIO 芯片会退回桥接记录 | `devices/fan_hw.py` 的 `SUPPORTED_CHIPS` |
| L6 | 显卡手动 / 曲线风扇依赖 `gpu-oc-helper` 授权，未授权时退回 `bridge`（仅记录，不真实调速）；曲线是每 2 秒软件轮询，退出后硬件保持最后转速；程序重启后不静默恢复超频设置 | `devices/gpu_oc.py`、`devices/adapters/nvidia_gpu_oc.py`、README 第 8 节 |
| L7 | GPU 核心电压百分比受驱动限制只能保持 100%（面板置灰，提交其他值报错）；GPU 超频默认面向单卡配置（`device_index: 0`），多卡未实机验证 | `devices/gpu_oc.py`、`devices/constants.py` 的 `GPU_OC_VOLTAGE_*`、`config/device_support.json` |
| L8 | 水冷屏 SCSI 型号每次重启后首次直连需 UAC 启动提权助手；TRCC 重新启动后会再次抢占屏幕，需要再次「接管屏幕」；Pillow / ffmpeg 为可选增强（自动安装依赖网络，手动路径可离线） | `devices/lcd_transport.py`、`devices/lcd_render.py`、README 第 3.3 / 8 节 |
| L9 | 任务栏监控的显卡数据依赖 `nvidia-smi`（仅 NVIDIA）；内存温度依赖 DDR5 SPD5118 + SMBus（无 inpoutx64 或非 DDR5 显示 `--°C`）；硬盘温度依赖 `IOCTL_STORAGE_QUERY_PROPERTY`，不暴露温度的设备显示 `--°C`；可用宽度不足时按顺序省略监控项甚至整体隐藏 | `devices/ui/taskbar_monitor.py`、`devices/hardware.py`；README 第 2 节「任务栏监控」 |
| L10 | 依赖自动安装从 `gyan.dev`（FFmpeg 压缩包）与 `pypi.org`（Pillow wheel）HTTPS 下载，未发现固定 SHA-256 / 签名校验逻辑（模块内无 `hashlib` / `sha256` 校验）；下载解压到 `runtime/deps/`，无卸载 / 回滚入口；需要外网，低速（<100 KB/s 持续 10 秒）会中止 | `devices/dependency_setup.py`（`FFMPEG_URL` / `PYPI_PILLOW_JSON`）、`runtime/deps/` |
| L11 | 仅在单台实机验证：缺少多机型兼容性矩阵、硬件自动化回归测试；没有安装包 / 便携分发 / 一键安装 / 卸载脚本，运行前需自备 Python 3.9+ 与系统 WebView2 | 仓库无安装或打包脚本；`native/build.bat` 需 MSVC 工具链 |
| L12 | 前端为单个约 5900 行 / 343 KB 的 `index.html`（内联 CSS / JS，无构建步骤），较 v0.12.0 增长约 26%；`web_bridge` 的静态服务目前只返回 `/` 与 `/index.html` | `devices/ui/webui/index.html`、`devices/ui/web_bridge.py` |
| L13 | 状态文件缺少显式 schema 版本：`runtime/preferences.json`、`runtime/state_*.json`、`runtime/window_state.json`、`runtime/lcd_state*.json`、`runtime/asrock_rgb.json` 均无 `schema_version`，新旧字段靠读取时归一化兼容（`config/devices_overrides.json`、`runtime/fan_targets.json`、`config/device_support.json`、`config/wireless_devices.json` 已带版本号；`fan_targets.json` 当前为 v2） | `devices/preferences.py`、`devices/core.py`、`devices/adapters/fan_controller.py`、`devices/lcd_transport.py` |
| L14 | 异常退出（强杀 / 断电 / 蓝屏）后的兜底不完整：风扇原始值已写入 `runtime/fan_hw_defaults.json`，但没有启动时的对账与恢复动作；`runtime/panel.pid`、`panel.port`、`runtime/gpu_oc_helper.json`、`runtime/scsi_helper.json` 与提权助手进程可能残留失效状态 | `devices/fan_hw.py`、`devices/instance.py`、`devices/gpu_oc.py`、`devices/lcd_transport.py` |
| L15 | 文档一致性：任务栏监控增强（7 类监控项 / 排序 / 字体 / 图标指标 / 右键透传 / 分层子窗口）在代码、README 与偏好字段中均已存在，但 `CHANGELOG.md` 没有对应版本条目；README 第 2 节仍写「10 个标签页」，与实际 11 个页面不符 | `CHANGELOG.md`、`README.md` 第 2 节（第 64 行）、`devices/preferences.py` 的 `TASKBAR_*` |

## 4. 路线图

### 4.1 阶段总览

| 阶段 | 建议目标版本 | 主题 | 核心交付 | 优先级 |
|---|---|---|---|---|
| 阶段一 | `v0.17.0` | 可靠性收口与诊断闭环 | 异常退出恢复与对账、状态文件 schema 与迁移、诊断收口（CLI `doctor` + 冲突 / 助手 / 设备探测）、依赖下载完整性校验与清理、文档补账 | P0（近期） |
| 阶段二 | `v0.18.0` | 体验补全与发布准备 | 自定义 / 定时场景预设、音乐采集源健壮性、安装分发与发布流程、多硬件适配（按需） | P1（中期） |
| 阶段三 | `v0.19.0` | 工程化与长期演进 | 前端拆分、硬件冒烟与兼容性矩阵、长期候选（更多生态支持，需评估） | P2（远期） |

> 说明：阶段二有部分条目依赖外部条件（额外硬件、协议资料或用户需求确认），未确认前保持「待办」而不排入实施；所有新增功能按版本号规则递增次版本号，修改类递增修订号。

### 4.2 阶段一：v0.17.0 — 可靠性收口与诊断闭环

**1. 异常退出恢复与状态对账** — 待办，P0（承接自 v1.0）

- 目标：强杀 / 断电 / 蓝屏后，重启程序能发现遗留状态并恢复，避免风扇停在手动模式或残留失效的助手 / 端口文件。
- 要点：写入上次运行标记并在正常退出时清除；启动时检查 `runtime/fan_hw_defaults.json`、`runtime/panel.pid`、`runtime/panel.port`、`runtime/gpu_oc_helper.json`、`runtime/scsi_helper.json`；对残留风扇手动模式提供「恢复 BIOS 自动模式」或自动恢复；清理失效 pid / port 与过期助手；不误杀当前实例正在使用或仍被面板复用的助手。
- 验收：模拟强杀后重启能识别并恢复；正常退出路径与现有恢复逻辑行为不变；不改变 GPU 超频「重启不静默恢复」的安全设计；补充单元测试（标记读写、失效 pid / 助手判定）。
- 涉及：`devices/fan_hw.py`、`devices/instance.py`、`devices/gpu_oc.py`、`devices/lcd_transport.py`、`devices/core.py`、`tests/`。

**2. 状态文件显式 schema 与迁移** — 待办，P0（承接自 v1.0）

- 目标：为缺少版本号的持久化文件（`runtime/preferences.json`、`runtime/state_*.json`、`runtime/window_state.json`、`runtime/lcd_state*.json`、`runtime/asrock_rgb.json` 等）增加 `schema_version` 与集中迁移函数，替代隐式归一化；对已带 `schema_version` 的文件（`fan_targets.json` v2、`devices_overrides.json` 等）统一做加载校验。
- 验收：旧版本文件加载结果与现行为一致且不丢数据；迁移可重复执行（幂等）；坏文件仍能回退默认值；补充迁移与容错测试。
- 涉及：`devices/preferences.py`、`devices/core.py`、`devices/instance.py`、`devices/lcd_transport.py`、`tests/test_mxdex.py` / `test_device_management.py`。

**3. 诊断收口：CLI `doctor` + 冲突 / 助手 / 设备探测** — 待办，P0（完善 v1.0 阶段一-1）

- 现状：`dependencies.py` 已登记 7 项运行依赖并提供检测与路径解析，`dependency_setup.py` 负责首次依赖向导与自动安装；但仅在面板设置页可见，且不含冲突进程、提权助手与逐设备探测。
- 目标：把所有「为什么没生效」的排查收敛为一个可复制报告。
- 检查项补充：冲突进程（TRCC、iGame Center / `iGameCenterService`、Polychrome、SignalRGB、FanControl）；`gpu-oc-helper` / SCSI 助手状态与端口；按 `device_support.json` 与 `wireless_devices.json` 匹配各设备的只读在线探测与当前执行模式（`real` / `bridge` / `simulated`）；配置与状态文件可读性与字段校验；任务栏监控布局与运行状态（可用宽度 / 是否需要省略）。
- 交付：`python MXDexDeviceController.py doctor`（支持 `--json`）；面板「设置」页增加「系统诊断」卡片（复用依赖卡片并汇总其余项），可一键复制诊断报告。
- 验收：每项给出「通过 / 缺失 / 冲突 / 降级」与修复建议；无管理员权限、无对应硬件时仍能完整运行；不写入任何硬件或配置；补充单元测试（检查聚合、文案与降级）。
- 涉及：`devices/dependencies.py`、`devices/diagnostics.py`（新增）、`devices/ui/cli.py`、`devices/ui/web_bridge.py`、`devices/ui/webui/index.html`、`tests/`。

**4. 依赖下载完整性校验与清理回滚** — 待办，P0（新增，来自 L10）

- 目标：补齐 v0.15.0 自动安装链路的安全与可维护性。
- 要点：下载后 / 解压前校验 SHA-256（固定已知版本哈希，或从发布页获取校验值并核对），校验失败拒绝安装并提示手动路径；记录已安装依赖的来源 URL、版本、哈希与安装时间（写入 `preferences.dependency_paths` 或独立记录）；设置页提供「移除自动安装的依赖」并回退为未安装 / 手动路径状态；保留低速中止与手动下载路径。
- 验收：错误 / 被篡改的包不会解压到 `runtime/deps/`；可一键清理 `runtime/deps/ffmpeg/` 与 `runtime/deps/pillow/`；测试覆盖校验失败、版本不匹配与清理流程；无网络时行为与现版本一致（不阻塞、可手动填路径）。
- 涉及：`devices/dependency_setup.py`、`devices/dependencies.py`、`devices/ui/web_bridge.py`、`devices/ui/webui/index.html`、`tests/test_dependency_setup.py`。

**5. 文档补账（CHANGELOG / README 一致性）** — 待办，P0（新增，来自 L15）

- 待确认：任务栏监控增强（7 类监控项 / 字体 / 图标指标 / 右键透传 / 分层子窗口）在 `CHANGELOG.md` 中缺少归属版本——补记为新增条目（次版本）还是并入既有版本记录，需要用户确认；README 第 2 节「10 个标签页」应同步为 11 个（含任务栏监控页）。
- 说明：纯文档修订不改功能代码、不递增版本号；如涉及为缺失功能补记版本，则按版本号规则在确认后处理。
- 验收：`CHANGELOG.md`、`README.md`、`PLAN.md` 与代码现状一致；关于页读取 `/api/about` 正常展示。

### 4.3 阶段二：v0.18.0 — 体验补全与发布准备

**6. 自定义场景预设与定时切换** — 待办，P1（承接自 v1.0）

- 现状：`constants.PRESETS` 固定 4 套（`quiet` / `balanced` / `performance` / `lights_off`），CLI / TUI / 面板共用但不可扩展、无定时。
- 方案：支持把当前灯光 / 风扇 / 屏幕配置保存为自定义预设（增删改名、持久化，默认预设保留）；支持按时间段自动应用预设（如夜间静音、白天均衡），规则可启停与预览下次执行时间；后台常驻与面板存活时均生效。预设与规则可存放在 `runtime/preferences.json` 或独立状态文件（随阶段一 schema 一并规划）。
- 约束：遵守可控制开关、功能开关、水泵保护与「批量停转跳过水泵」等现有规则；GPU 超频待确认倒计时期间、手动应用操作期间不自动切换预设；不自动套用 GPU 超频项；不自动切换音乐律动采集源。
- 验收：自定义预设重启后保留；定时规则修改立即生效、可关闭；CLI `preset` / 面板 / TUI 行为一致；校验与时间计算有单元测试。
- 涉及：`devices/constants.py`、`devices/core.py`、`devices/preferences.py`、`devices/ui/cli.py`、`devices/ui/console.py`、`devices/ui/web_bridge.py`、`devices/ui/webui/index.html`、`tests/`。

**7. 音乐律动采集源健壮性** — 待办，P1（新增，来自 L1）

- 现状：程序采集源以 PID 保存，目标程序重启后 PID 变化会导致采集失败并每 2 秒重试，需要手动重选。
- 方案：记录程序名称 / 可执行文件路径与 PID 的对应关系，目标进程退出后若同名进程重新出现则自动重绑定；否则在音乐设置区明确提示「采集源程序已退出，请重新选择」并提供快捷重选；可选「程序退出时回退到系统默认输出设备 / 暂停采集」策略。
- 验收：重启目标程序后无需手动重选即可恢复采集（或给出明确可操作提示）；无程序源时行为与现版本一致；测试覆盖 PID 失效、同名重绑与回退逻辑。
- 涉及：`devices/audio_capture.py`、`devices/core.py`、`devices/preferences.py`、`devices/ui/web_bridge.py`、`tests/test_music_rgb.py`。

**8. 安装分发与发布流程** — 待办，P1（承接 v1.0 阶段三-8，v0.15.0 已完成依赖向导部分）

- 现状：没有安装包、便携包、一键安装脚本或卸载说明；已有首次依赖检查 / 自动安装可作为安装后置步骤；Git 仓库已关联 GitHub 远程。
- 方案：提供 `install.ps1` / 打包脚本：检测 Python 版本与 WebView2、生成开始菜单 / 桌面快捷方式、调用程序自身 `autostart` 注册自启（仍只写 HKCU）、安装后运行依赖检查；便携目录结构说明（保留 `runtime/` 与 `config/`）；版本发布清单：递增版本号 → 更新 CHANGELOG → 打 Git tag → GitHub Release 说明（可附依赖校验哈希）。
- 验收：在干净的 Windows 10 / 11 机器上按文档完成安装并能启动 `panel` / `background`；不越权写系统级位置、不安装驱动；卸载说明可清理干净（保留用户数据可选）；发布清单可直接复用。
- 涉及：新增 `install.ps1` / 打包脚本、`README.md`、`devices/ui/cli.py`（复用 `doctor`）、Git 仓库 tag / Release。

**9. 多硬件适配（按需，需先确认机型）** — 待办，P1 / 条件触发（承接自 v1.0）

- 多显卡：超频页与配置支持选择 `device_index`，管理多张 NVIDIA 卡的状态与安全倒计时。
- 风扇芯片：`fan_hw.SUPPORTED_CHIPS` 目前只有 NCT6799D（见 L5），扩展其他 Nuvoton 芯片需协议资料与实机验证，不做盲写。
- 无线外设：按现有协议种类（`compx_by` / `logitech_hidpp` / `steelseries_gamebuds`）扩展新机型，优先配置化。
- 验收：新增能力以支持列表 / 配置条目驱动，默认单卡单芯片行为不变；无对应硬件时保持离线 / 降级展示。

### 4.4 阶段三：v0.19.0 — 工程化与长期演进

**10. 前端可维护性拆分** — 待办，P2（承接自 v1.0；优先级因文件增长而上升）

- 现状：`index.html` 约 5900 行 / 343 KB 内联（见 L12）。
- 方案：在保持「无构建步骤、无第三方依赖」的前提下，把 CSS / JS 拆为 `devices/ui/webui/` 下的独立文件，并按功能页分模块；`web_bridge` 增加仅限 `webui` 目录、白名单后缀的静态资源路由。
- 验收：页面功能与视觉无回归；`/api` 行为不变；全部测试通过；本地服务仍只监听 `127.0.0.1`。
- 涉及：`devices/ui/webui/`、`devices/ui/web_bridge.py`。

**11. 硬件冒烟与兼容性矩阵** — 待办，P2（承接自 v1.0）

- 方案：新增 `tools/hw_smoke.py`：默认只读探测（复用 `probe` 与 `doctor` 的依赖 / 设备探测），可选的写入冒烟必须显式加确认参数且每一步都有恢复；输出机型 / 驱动 / 固件 / 适配器结果，用于更新兼容性矩阵（可并入 README 或独立文档）。
- 验收：默认运行不修改任何硬件；写入模式结束后恢复原状态；结果可读、可留档。
- 涉及：新增 `tools/hw_smoke.py`、`README.md`。

**12. 长期候选（仅登记，不排期）** — 待办，P2，需评估

- 非 NVIDIA 显卡的任务栏监控（当前 GPU 数据仅 `nvidia-smi`）与更广泛的硬件 / 水冷屏 / 外设生态支持。
- 任务栏监控更多数据来源（当前 CPU 温度融合管理器遥测、硬盘温度依赖设备暴露温度属性）的兼容性改进。
- 依赖下载源镜像与离线依赖包（与 L10 校验机制配套）。
- 注：以上条目未做技术验证与需求确认，不构成承诺。

## 5. 非目标与红线

以下内容明确不在规划范围内，除非用户重新决策：

- 不刷 BIOS、不安装新的内核过滤驱动、不调用有内核风险的 CTIIO `Write_SMB_Block`。
- 不做键盘逐键 / 实时流灯效（0x08）以免影响打字扫描；保持仅写内置灯效配置。
- 不做云同步 / 账号 / 自动更新；本地服务始终只绑定 `127.0.0.1`；除用户确认的依赖自动安装（FFmpeg / Pillow 下载）外不主动访问外网。
- 不提供 GeForce 核心电压调节（当前驱动未向 NVML / NVAPI 暴露电压域，保持置灰）。
- 不在程序重启后静默恢复 GPU 超频设置（安全设计）；不绕过安全时间倒计时自动回滚。
- 不跨平台：仅 Windows 10 / 11 x64；不引入必须安装的第三方 Python 运行依赖。

## 6. 开发与发布约定

- **每次功能改动**：按版本号规则递增 `devices/constants.py` 的 `APP_VERSION`（可用 `devices.about.bump_version()` 计算），并在 `CHANGELOG.md` 顶部追加对应版本记录；侧栏、关于页自动读取同一版本号。纯文档整理不改版本号。
- **文档同步**：功能变化同步更新 `README.md` 受影响章节；规划变化同步更新本文件；关于页致谢清单在引入新的借鉴 / 依赖项目时同步维护 `devices/about.py` 并在关于页不展示版本号规则卡片与提示行（沿用既定约定）。
- **网络与依赖**：新增可选依赖必须在 `dependencies.py` 的 `DEPENDENCY_CATALOG` 登记并支持手动路径；引入任何下载安装流程必须同时提供完整性校验与失败降级（见阶段一第 4 项）；不得增加必装第三方 Python 依赖。
- **测试门禁**：`python -m unittest discover -s tests -v` 全绿；新增功能至少覆盖校验边界、降级路径与核心计算，硬件与网络相关逻辑优先用模拟后端（如 GPU 超频 `simulate`、依赖下载模拟响应）。
- **新增设备**：按 [DEVICE_ADAPTER_GUIDE.md](DEVICE_ADAPTER_GUIDE.md) 与 README 第 7 节在 `devices/adapters/` 新建适配器，在 `config/device_support.json` 登记型号，在 `config/devices.json` 添加实例；适配器自动发现，无需改 `core.py` 或 UI 分发逻辑。
- **参数与文案**：范围集中 `devices/constants.py`；界面文案保持中文，API / 配置键保持英文枚举值；每次写入后尽量回读确认并在失败时明确提示与记录事件日志。
- **原生宿主**：仅在修改 `native/webview_host.c` 或图标资源后按 README 第 7 节用 `native/build.bat` 重新编译并更新 `bin/` 产物。
- **版本控制与发布**：仓库远程为 `MXDexRazero/MXDexDeviceController`（GitHub）；`.gitignore` 已忽略 `runtime/`、`dist/` 与构建中间产物；版本提交应与 `APP_VERSION`、`CHANGELOG.md` 顶部条目对应，发布时创建同名 Git tag（如 `v0.17.0`）并附发布说明。新建 GitHub Release 的标题与附件文件名统一采用「缩写 + 版本号」：标题 `MDC vX.Y.Z`（如 `MDC v0.17.0`），附件 `MDC-vX.Y.Z-setup.exe` / `MDC-vX.Y.Z-portable.zip`。已配置 GitHub Actions 工作流 `.github/workflows/release.yml`，推送 `main` 后自动运行 `tools/build_release.py` 构建并发布；若同版本 Release 已同时包含上述两个附件则自动跳过。

## 7. 待确认事项

1. **阶段一范围**：下一版本 `v0.17.0` 是否按「异常退出恢复 + 状态文件 schema + 诊断收口 `doctor` + 依赖下载校验」全部推进，还是先做其中某几项？
2. **文档补账归属**：任务栏监控增强（7 类监控项 / 字体 / 图标指标 / 右键透传 / 分层子窗口）应补记为哪个版本（新增条目按「新增功能」递增次版本，还是并入既有版本记录）？README 第 2 节「10 个标签页」是否同步改为 11 个？
3. **音乐采集源健壮性**：程序采集源在目标程序重启后需手动重选（L1），是否纳入 `v0.18.0`？
4. **功能取舍**：自定义 / 定时场景预设是否纳入 `v0.18.0`？「场景预设」是否保持固定 4 套即可？
5. **硬件排期**：是否有具体新增机型需求（多 NVIDIA 显卡、其他主板 SuperIO 芯片、其他水冷屏或无线外设）？没有的话阶段二第 9 项保持「待定」。
6. **分发与发布**：是否需要安装包 / 便携包 / 一键安装脚本与 GitHub Release 流程？目标机器是否都预装 Python 与 WebView2？
7. **前端拆分**：是否接受在保持无构建步骤的前提下拆分 `index.html`（第 10 项），还是后续继续以单文件维护？
