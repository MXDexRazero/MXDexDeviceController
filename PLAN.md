# 项目规划（Roadmap）

本文件回答三个问题：项目现在做到哪、还有哪些已知缺口、下一步按什么顺序推进。
使用与实现说明见 `README.md`，已发布版本的变更见 `CHANGELOG.md`，三者分工不重复。

- 当前基线：`v0.12.0`（2026-12-28）
- 维护约定：路线图条目落地后移入 `CHANGELOG.md` 对应版本记录，并从本文档「路线图」中删除；版本号按 `CHANGELOG.md` 的递增规则（重构 → 主版本，新增功能 → 次版本，修改功能 → 修订号）在实施时确定，下文版本号为按当前规则给出的建议目标。
- 状态标记：`待办` / `进行中` / `已完成` / `搁置`。

## 1. 项目定位与原则

MXDexDeviceController 是面向 Windows 10 / 11 x64 的整机硬件统一控制台，覆盖 RGB 灯光、逐控制器风扇、水冷显示屏、NVIDIA GPU 超频、无线外设电量与任务栏监控，提供交互式控制台（TUI）、CLI 子命令、WebView2 可视化面板与后台托盘四种入口。

规划与实现遵循的硬性原则：

| 原则 | 含义 |
|---|---|
| 零第三方 Python 核心依赖 | 核心仅标准库；Pillow 与 ffmpeg 只作为水冷屏可选增强，缺失时自动退化 |
| 直控优先、明确降级 | 优先真实硬件直控（`real`），硬件不可用时退回 `bridge` / `simulated`，并在面板提示与事件日志留痕 |
| 安全边界 | 不刷 BIOS、不安装新的内核过滤驱动；灯控优先板载 USB HID，内存灯控经 inpoutx64 + SMBus 全局互斥串行，不调用有内核风险的 CTIIO `Write_SMB_Block` |
| 最小权限 | 日常运行普通权限；SCSI 屏直连、GPU 超频写入、结束占用进程经一次性 UAC 提权助手（仅 127.0.0.1 + 随机 token） |
| 本机离线 | 页面服务仅绑定 `127.0.0.1` 随机端口、同源加载，不联网、不暴露到局域网 |
| 参数同源 | 全部可调范围集中定义在 `devices/constants.py`，CLI / TUI / 面板 / 适配器共用同一校验 |
| 退出可恢复 | 风扇退出时恢复 BIOS 原始模式；GPU 超频待确认超时自动回滚；内存灯效退出切回内置效果 |

## 2. 现状基线（v0.12.0）

### 2.1 规模与结构

| 项目 | 现状 |
|---|---|
| 当前版本 | `v0.12.0`（`devices/constants.py` 的 `APP_VERSION`） |
| Python 代码 | `devices/` 39 个模块，约 1.6 万行；`tests/` 11 个测试文件，约 240 个 `test_` 用例 |
| 前端 | `devices/ui/webui/index.html` 单文件约 4600 行（HTML / CSS / JS 内联，无构建步骤） |
| 原生宿主 | `native/webview_host.c` → `bin/MXDexWebViewHost.exe` + `bin/WebView2Loader.dll` |
| 配置与状态 | `config/`：设备清单、设备支持列表、无线设备清单、设备覆盖项；`runtime/`：偏好、状态、风扇目标、桥接文件、媒体、助手日志 |
| 架构 | 原生 Win32 WebView2 宿主 → 本地 HTTP/JSON 服务（`devices/ui/web_bridge.py`）→ `DeviceManager`（`devices/core.py`）+ 自动发现的适配器（`devices/adapters/`） |
| 已实机验证环境 | ASRock B650E PG Riptide WiFi（NCT6799D）+ 七彩虹 iGame RTX 4070 Neptune + 利民 Dynamic Vision 960×540 + 寒冰堡垒 320×240 + Monka K100 / 罗技 G502 LIGHTSPEED / 赛睿寒冰豆 / 光威 DDR5 |

### 2.2 功能完成度

| 模块 | 状态 | 已具备能力 |
|---|---|---|
| 总览与监测 | 已完成 | 设备在线状态、遥测、事件日志分类筛选与合并、60 秒自动刷新（隐藏时暂停）、场景预设入口 |
| 设备管理 | 已完成 | 可控制勾选、在线详情（灯珠数 / 转速 / 分辨率）、改名与重置、仅离线设备可删除、独立 `device_support.json` |
| RGB 灯光 | 已完成 | 七彩虹 GPU（NVAPI I2C V1/V2）、华擎主板 USB HID（5V ARGB ×3 + 12V RGB / PCH）、Monka K100、罗技 G502、光威 DDR5 ENE、虚拟灯带；整机同步；接管监测与「拿回灯光控制权」 |
| 风扇控制 | 已完成 | FanControl 配置展开为逐控制器独立设备；NCT6799D SuperIO HWM 端口 I/O 直控；策略 / 曲线 / 停转 / 滞回 / 最低占空比；水泵保护；退出恢复 BIOS |
| 水冷显示屏 | 已完成 | 87AD WinUSB Bulk 960×540 与 0402 SCSI 320×240 实时帧流；10 种内容；主题色（彩虹 / 跟随 RGB）；TRCC 接管与 SCSI 提权助手 |
| GPU 超频 | 已完成 | NVML 核心 / 显存偏移、功耗上限、温度上限、风扇自动 / 手动 / 曲线 / 停转；安全时间自动回滚；原子应用与回读校验；`gpu-oc-helper` 提权助手 |
| 无线设备电量 | 已完成 | K100（Compx 2.4G）、G502（HID++）、寒冰豆（0xB0 状态帧 + 0xB7 充电盒合并显示）；有线 / 无线识别；低电量分级提醒与阈值配置 |
| 任务栏监控 | 已完成 | 处理器 / 显卡 / 内存实时监控条（Win32 GDI 自绘）、显示项开关与独立配置页、背景自适应与全屏收起 |
| 虚拟设备 | 已完成 | 虚拟灯带 / 风扇 / 屏幕仿真，自定义灯珠数、最大转速、分辨率、显示内容并持久化 |
| 通用能力 | 已完成 | 功能开关隐藏功能页、通知逐项开关、开机自启动、单实例、托盘菜单（含重启程序）、窗口位置记忆、左侧导航自定义排序、关于页与更新日志 |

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
| v0.12.0 | 左侧导航自定义排序 |

## 3. 已知限制与技术债

以下问题均来自当前代码与文档的事实，是路线图的输入来源：

| 编号 | 限制 / 技术债 | 位置与说明 |
|---|---|---|
| L1 | 主机渲染的「音乐律动」是按节拍公式合成的动画，**不采集真实音频**（硬件原生音乐模式除外） | `devices/rgb_animation.py` 的 `MUSIC` 分支只使用正弦节拍与色相旋转 |
| L2 | 七彩虹 GPU V2（RTX 40 系 Vulcan / 水神）只支持 122 字节逐灯 Direct 静态帧，呼吸 / 彩虹 / 波浪 / 音乐被映射为静态颜色或逐灯渐变 | `devices/constants.py` 的 `GPU_V2_*`、`devices/adapters/colorful_gpu.py` |
| L3 | Monka K100 仅写内置灯效（常亮 / 呼吸 / 关闭 / 彩虹），不走逐键 / 实时流模式（0x08 会影响打字扫描）；G502 DPI 指示区是否点亮受鼠标固件 DPI 指示灯设置影响 | `devices/adapters/sinowealth_keyboard.py`、`logitech_lightspeed.py`；见 README 第 8 节 |
| L4 | 内存灯条动态灯效需要面板 / 后台进程存活（约 25fps、约 5% 单核），退出后切回硬件内置灯效；强杀进程时不会主动切回 | `devices/adapters/ene_dram.py`、`devices/rgb_takeover.py` |
| L5 | 主板风扇硬件直控只识别 Nuvoton `0xD802`（NCT6799D）；其他 SuperIO 芯片会退回桥接记录 | `devices/fan_hw.py` 的 `SUPPORTED_CHIPS` |
| L6 | 显卡手动 / 曲线风扇依赖 `gpu-oc-helper` 授权，未授权时退回 `bridge`（仅记录，不真实调速）；曲线是每 2 秒软件轮询，退出后硬件保持最后转速 | `devices/gpu_oc.py`、`devices/adapters/nvidia_gpu_oc.py` |
| L7 | GPU 核心电压百分比受驱动限制只能保持 100%（面板置灰，提交其他值报错） | `devices/gpu_oc.py`、`devices/constants.py` 的 `GPU_OC_VOLTAGE_*` |
| L8 | 水冷屏 SCSI 型号每次重启后首次直连需 UAC 启动提权助手；TRCC 重新启动后会再次抢占屏幕，需要再次「接管屏幕」；图片 / GIF / 视频与系统字体渲染依赖可选的 Pillow / ffmpeg | `devices/lcd_transport.py`、`devices/lcd_render.py`、README 第 3.3 / 8 节 |
| L9 | 任务栏监控的显卡数据依赖 `nvidia-smi`（仅 NVIDIA）；内存温度依赖 DDR5 SPD5118 + SMBus，无 inpoutx64 或非 DDR5 时显示 `--°C` | `devices/hardware.py`、`devices/ui/taskbar_monitor.py` |
| L10 | 仅在单台实机验证：缺少多机型兼容性矩阵、硬件自动化回归测试；没有安装包 / 便携分发 / 一键安装脚本，运行前需自备 Python 3.9+ 与系统 WebView2 | 仓库无安装或打包脚本；`native/build.bat` 需 MSVC 工具链 |
| L11 | 前端为单个约 4600 行的 `index.html`（内联 CSS / JS，无构建步骤），后续功能继续叠加会抬高维护成本；`web_bridge` 的静态服务目前只返回 `/` 与 `/index.html` | `devices/ui/webui/index.html`、`devices/ui/web_bridge.py` |
| L12 | 状态文件缺少显式 schema 版本：`runtime/preferences.json`、`runtime/state_*.json`、`runtime/window_state.json`、`runtime/lcd_state*.json` 均无 `schema_version`，新旧字段靠读取时归一化兼容，缺少可追溯的迁移版本（`config/devices_overrides.json`、`runtime/fan_targets.json`、`config/device_support.json`、`config/wireless_devices.json` 已带 `schema_version`） | `devices/preferences.py`、`devices/core.py`、`devices/lcd_transport.py` |
| L13 | 异常退出（强杀 / 断电 / 蓝屏）后的兜底不完整：风扇原始值已写入 `runtime/fan_hw_defaults.json`，但没有启动时的对账与恢复动作；`runtime/*.pid`、`*.port` 与提权助手可能残留失效状态 | `devices/fan_hw.py`、`devices/instance.py`、`devices/gpu_oc.py`、`devices/lcd_transport.py` |

## 4. 路线图

### 4.1 阶段总览

| 阶段 | 建议目标版本 | 主题 | 核心交付 | 优先级 |
|---|---|---|---|---|
| 阶段一 | `v0.13.0` | 稳定性与可诊断性 | 环境自检 `doctor`、异常退出恢复与对账、状态文件 schema 与迁移 | P0（近期） |
| 阶段二 | `v0.14.0` | 功能补全 | 七彩虹 V2 动态灯效、真音频律动、自定义 / 定时场景预设、多硬件适配（按需） | P1（中期） |
| 阶段三 | `v0.15.0` | 交付与工程化 | 安装 / 分发脚本、硬件冒烟与兼容性矩阵、前端拆分 | P2（远期） |

> 说明：阶段二、三中有几项依赖外部条件（额外硬件、协议资料或用户需求确认），未确认前保持「待办」而不排入实施；所有新增功能按版本号规则递增次版本号。

### 4.2 阶段一：v0.13.0 — 稳定性与可诊断性

**1. 一键环境自检（`doctor`）** — 待办，P0

- 目标：把 README 第 8 节分散的依赖与软件冲突排查变成可执行检查，降低「为什么没生效」的沟通与排查成本。
- 检查项：Python 版本；系统 WebView2 Runtime 与 `bin/MXDexWebViewHost.exe`；`nvml.dll` / `nvidia-smi`；`inpoutx64` / `CTIIO`；Pillow 与 ffmpeg（含 `MXDEX_FFMPEG`）；冲突进程（TRCC、iGame Center、Polychrome、SignalRGB、FanControl）；按 `device_support.json` 与 `wireless_devices.json` 匹配各设备的在线探测结果；`gpu-oc-helper` / SCSI 助手状态；配置与状态文件可读性与字段校验。
- 交付：`python MXDexDeviceController.py doctor`（支持 `--json`）；面板「设置」页增加「运行环境自检」卡片，可复制诊断报告。
- 验收：每项给出「通过 / 缺失 / 冲突」与修复建议；无管理员权限、无对应硬件时仍能完整运行；不写入任何硬件或配置；补充单元测试（检查聚合、文案与降级）。
- 涉及：`devices/diagnostics.py`（新增）、`devices/ui/cli.py`、`devices/ui/web_bridge.py`、`devices/ui/webui/index.html`、`tests/`。

**2. 异常退出恢复与状态对账** — 待办，P0

- 目标：强杀 / 断电 / 蓝屏后，重启程序能发现遗留状态并恢复，避免风扇停在手动模式或残留失效的助手 / 端口文件。
- 要点：记录上次运行是否正常退出；启动时检查 `runtime/fan_hw_defaults.json`、`runtime/*.pid`、`*.port`、助手状态文件；对残留风扇手动模式提供「恢复 BIOS 自动模式」或自动恢复；清理失效 pid / port 与过期助手；不误杀当前实例正在使用或仍被面板复用的助手。
- 验收：模拟强杀后重启能识别并恢复；正常退出路径与现有恢复逻辑行为不变；不改变 GPU 超频「重启不静默恢复」的安全设计。
- 涉及：`devices/fan_hw.py`、`devices/instance.py`、`devices/gpu_oc.py`、`devices/lcd_transport.py`、`devices/core.py`。

**3. 状态文件显式 schema 与迁移** — 待办，P0

- 目标：为缺少版本号的持久化文件（`runtime/preferences.json`、`runtime/state_*.json`、`runtime/window_state.json`、`runtime/lcd_state*.json` 等）增加 `schema_version` 与集中迁移函数，替代隐式归一化；对已带 `schema_version` 的文件统一做加载校验。
- 验收：旧版本文件加载结果与现行为一致且不丢数据；迁移可重复执行（幂等）；坏文件仍能回退默认值；补充迁移与容错测试。
- 涉及：`devices/preferences.py`、`devices/core.py`、`devices/instance.py`、`tests/test_mxdex.py` / `test_device_management.py`。

### 4.3 阶段二：v0.14.0 — 功能补全

**4. 七彩虹 GPU V2 动态灯效** — 待办，P1

- 现状：V2 只下发 122 字节逐灯 Direct 帧，动态模式被映射为静态（见 L2）。
- 方案：复用 `devices/rgb_animation.py` 的共享时钟逐灯渲染，按约 20–25fps 主机逐帧下发 V2 帧（参考 ENE DRAM 的实测开销）；若进一步确认 V2 支持硬件动态帧则优先硬件模式。整机同步时与 V1、内存、主板保持同相位。
- 验收：V2 实机呼吸 / 彩虹 / 波浪 / 音乐连续平滑，帧率与 CPU 占用在可接受范围（目标 ≥20fps、单核占用不显著高于内存灯控）；静态 / 关闭路径与 V1 行为不回退；帧构造与映射逻辑有单元测试；无法实机验证时保持现有映射并在本文档记录协议结论。
- 涉及：`devices/adapters/colorful_gpu.py`、`devices/rgb_animation.py`、`devices/rgb_takeover.py`、`tests/test_hid_adapters.py`。

**5. 真音频律动（可选）** — 待办，P1

- 现状：「音乐律动」为主机公式节拍，不依赖真实音频（见 L1）。
- 方案：新增可选音频源（WASAPI loopback，经 ctypes 调用系统接口以保持零第三方依赖），计算频谱能量 / 节拍驱动共享渲染；无音频设备、采集失败或关闭开关时自动回退现有合成节拍；设置页提供开关、灵敏度 / 增益与输入源选择。
- 验收：播放 / 暂停 / 静音时灯效表现符合预期；未开启或采集失败时与现版本完全一致；采集逻辑可注入模拟音频帧进行单元测试；不阻塞界面与后台线程。
- 涉及：新增 `devices/audio_reactive.py`（或同类模块）、`devices/rgb_animation.py`、`devices/core.py`、`devices/ui/web_bridge.py`、`devices/preferences.py`、`tests/`。

**6. 自定义场景预设与定时切换** — 待办，P1

- 现状：`constants.PRESETS` 固定 4 套（`quiet` / `balanced` / `performance` / `lights_off`），CLI、TUI 与面板共用但不可扩展、无定时。
- 方案：支持把当前灯光 / 风扇 / 屏幕配置保存为自定义预设（增删改名、持久化，默认预设保留）；支持按时间段自动应用预设（如夜间静音、白天均衡），规则可启停与预览下次执行时间；后台常驻与面板存活时均生效。
- 约束：遵守可控制开关、功能开关、水泵保护与「批量停转跳过水泵」等现有规则；GPU 超频待确认倒计时期间、手动应用操作期间不自动切换预设；不自动套用 GPU 超频项。
- 验收：自定义预设重启后保留；定时规则修改立即生效、可关闭；CLI `preset` / 面板 / TUI 行为一致；校验与时间计算有单元测试。
- 涉及：`devices/constants.py`、`devices/core.py`、`devices/preferences.py`、`devices/ui/cli.py`、`devices/ui/console.py`、`devices/ui/web_bridge.py`、`devices/ui/webui/index.html`、`tests/`。

**7. 多硬件适配（按需，需先确认机型）** — 待办，P1 / 条件触发

- 多显卡：超频页与配置支持选择 `device_index`，管理多张 NVIDIA 卡的状态与安全倒计时。
- 风扇芯片：`fan_hw.SUPPORTED_CHIPS` 目前只有 NCT6799D（见 L5），扩展其他 Nuvoton 芯片需协议资料与实机验证，不做盲写。
- 无线外设：按现有协议种类（`compx_by` / `logitech_hidpp` / `steelseries_gamebuds`）扩展新机型，优先配置化。
- 验收：新增能力以支持列表 / 配置条目驱动，默认单卡单芯片行为不变；无对应硬件时保持离线 / 降级展示。

### 4.4 阶段三：v0.15.0 — 交付与工程化

**8. 安装与分发体验** — 待办，P2

- 现状：没有安装包、便携包或一键安装脚本，用户需自备 Python 3.9+ 与 WebView2（见 L10）。
- 方案：提供 `install.ps1` / 打包脚本：检测 Python 版本与 WebView2、提示可选 Pillow / ffmpeg、生成开始菜单 / 桌面快捷方式、调用程序自身 `autostart` 注册自启（仍只写 HKCU）；可复用 `doctor` 做安装后验证；同时给出便携目录结构说明（保留 `runtime/` 与 `config/`）。
- 验收：在干净的 Windows 10 / 11 机器上按文档完成安装并能启动 `panel` / `background`；不越权写系统级位置、不安装驱动；卸载说明可清理干净（保留用户数据可选）。
- 涉及：新增 `install.ps1` / 打包脚本、`README.md`、`devices/ui/cli.py`（复用 `doctor`）。

**9. 硬件冒烟与兼容性矩阵** — 待办，P2

- 方案：新增 `tools/hw_smoke.py`：默认只读探测（复用 `probe` 与 `diagnostics`），可选的写入冒烟必须显式加确认参数且每一步都有恢复；输出机型 / 驱动 / 固件 / 适配器结果，用于更新兼容性矩阵（可并入 README 或独立文档）。
- 验收：默认运行不修改任何硬件；写入模式结束后恢复原状态；结果可读、可留档。
- 涉及：新增 `tools/hw_smoke.py`、`README.md`。

**10. 前端可维护性拆分** — 待办，P2

- 现状：`index.html` 约 4600 行内联（见 L11）。
- 方案：在保持「无构建步骤、无第三方依赖」的前提下，把 CSS / JS 拆为 `devices/ui/webui/` 下的独立文件，并按功能页分模块；`web_bridge` 增加仅限 `webui` 目录、白名单后缀的静态资源路由。
- 验收：页面功能与视觉无回归；`/api` 行为不变；全部测试通过；本地服务仍只监听 `127.0.0.1`。
- 涉及：`devices/ui/webui/`、`devices/ui/web_bridge.py`。

## 5. 非目标与红线

以下内容明确不在规划范围内，除非用户重新决策：

- 不刷 BIOS、不安装新的内核过滤驱动、不调用有内核风险的 CTIIO `Write_SMB_Block`。
- 不做键盘逐键 / 实时流灯效（0x08）以免影响打字扫描；保持仅写内置灯效配置。
- 不联网、不做云同步 / 账号 / 自动更新；本地服务始终只绑定 `127.0.0.1`。
- 不提供 GeForce 核心电压调节（当前驱动未向 NVML / NVAPI 暴露电压域，保持置灰）。
- 不在程序重启后静默恢复 GPU 超频设置（安全设计）；不绕过安全时间倒计时自动回滚。
- 不跨平台：仅 Windows 10 / 11 x64；不引入必须安装的第三方 Python 运行依赖。

## 6. 开发与发布约定

- **每次功能改动**：按版本号规则递增 `devices/constants.py` 的 `APP_VERSION`（可用 `devices.about.bump_version()` 计算），并在 `CHANGELOG.md` 顶部追加对应版本记录；侧栏、关于页自动读取同一版本号。纯文档整理不改版本号。
- **文档同步**：功能变化同步更新 `README.md` 受影响章节；规划变化同步更新本文件；关于页致谢清单在引入新的借鉴 / 依赖项目时同步维护 `devices/about.py` 并在关于页不展示版本号规则卡片与提示行（沿用既定约定）。
- **测试门禁**：`python -m unittest discover -s tests -v` 全绿；新增功能至少覆盖校验边界、降级路径与核心计算，硬件相关逻辑优先用模拟后端（如 GPU 超频 `simulate`）。
- **新增设备**：按 README 第 5 节在 `devices/adapters/` 新建适配器，在 `config/device_support.json` 登记型号，在 `config/devices.json` 添加实例；适配器自动发现，无需改 `core.py` 或 UI 分发逻辑。
- **参数与文案**：范围集中 `devices/constants.py`；界面文案保持中文，API / 配置键保持英文枚举值；每次写入后尽量回读确认并在失败时明确提示与记录事件日志。
- **原生宿主**：仅在修改 `native/webview_host.c` 或图标资源后按 README 第 7 节用 `native/build.bat` 重新编译并更新 `bin/` 产物。

## 7. 待确认事项

1. **阶段一范围**：下一版本 `v0.13.0` 是否按「环境自检 `doctor` + 异常退出恢复 + 状态文件 schema」推进，还是先做其中某一项？
2. **硬件排期**：是否有具体新增机型需求（多 NVIDIA 显卡、其他主板 SuperIO 芯片、其他水冷屏或无线外设）？没有的话阶段二第 7 项保持「待定」。
3. **分发方式**：是否需要安装包 / 一键安装脚本，目标机器是否都预装 Python 与 WebView2？
4. **功能取舍**：真音频律动、自定义 / 定时场景预设是否纳入下一阶段？「音乐律动」仅保持内置节拍是否可接受？
5. **前端拆分**：是否接受在保持无构建步骤的前提下拆分 `index.html`，还是后续继续以单文件维护？
