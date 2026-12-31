# 设备适配指南（Device Adapter Guide）

本指南面向希望为 **MXDexDeviceController（MDC）** 新增或维护硬件适配器的开发者，说明适配器架构、配置格式、接口约定、各设备类别的实现要点、测试方式与提交规范。

- 适用基线：`v0.18.5`（以 `devices/constants.py` 的 `APP_VERSION` 为准）
- 文档版本：`v1.0`（2026-12-31）
- 运行平台：Windows 10 / 11 x64，Python 3.9+，核心零第三方 Python 依赖

## 相关文档

- [项目说明 README.md](README.md)
- [更新日志 CHANGELOG.md](CHANGELOG.md)
- [项目规划 PLAN.md](PLAN.md)
- [第三方组件与许可说明 THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- [许可证 LICENSE](LICENSE)
- [依赖说明 requirements.txt](requirements.txt)

## 1. 开发前准备

```powershell
git clone https://github.com/MXDexRazero/MXDexDeviceController.git
cd MXDexDeviceController
python -m unittest discover -s tests -v
python MXDexDeviceController.py status
python MXDexDeviceController.py probe
```

开发适配器前建议先阅读：

| 文件 | 作用 |
|---|---|
| [devices/adapters/base.py](devices/adapters/base.py) | `DeviceAdapter` 抽象基类与桥接文件工具 |
| [devices/adapters/__init__.py](devices/adapters/__init__.py) | 适配器自动发现与注册表 |
| [devices/models.py](devices/models.py) | `DeviceDescriptor`、各 `validate_*` 参数校验与 `default_target()` |
| [devices/core.py](devices/core.py) | `DeviceManager` 加载、指令分发、遥测、自动重同步与持久化 |
| [config/device_support.json](config/device_support.json) | 受支持设备型号清单（可整体导入数据库） |
| [config/devices.json](config/devices.json) | 本机设备实例清单 |
| [README.md](README.md) 第 5–7 节 | 现有硬件分工、执行模式与扩展说明 |

## 2. 架构与加载流程

MDC 采用「配置驱动 + 适配器插件」结构：同一类设备（RGB / 风扇 / 水冷屏 / GPU 超频）共用统一的校验、状态机、持久化、CLI/TUI/Web 面板与桥接逻辑，硬件差异全部封装在 `devices/adapters/` 下的适配器中。

```text
config/devices.json（实例）
        │  引用 support_id
        ▼
config/device_support.json（型号元数据）── 合并补全（实例字段优先，options 合并）
        ▼
DeviceDescriptor（id / name / category / adapter / options / ...）
        ▼
adapters.create(descriptor)  ── 按 descriptor.adapter == 适配器类属性 name 查找
        ▼                      （devices/adapters/*.py 模块级 ADAPTER_CLASS 自动发现）
Adapter.connect() → Adapter.probe() → DeviceStatus（online / mode / telemetry / target）
        ▼
指令链路：CLI / TUI / Web 面板
        ▼
DeviceManager.set_rgb / set_fan / set_lcd / set_gpu
        ▼  validate_rgb / validate_fan / validate_lcd / validate_gpu_oc（参数校验与归一化）
core._apply：功能开关检查 → 可控制开关检查 → 类别检查 → 水泵/温度保护 → 调用适配器
        ▼
Adapter.apply_rgb / apply_fan / apply_lcd / apply_gpu  →  Adapter.readback
        ▼
更新 DeviceStatus.actual / mode / 时间戳 → 写入 runtime/state_<清单名>.json → 事件日志
```

适配器无需修改 `core.py`、CLI、TUI 或 Web 面板：只要按约定实现适配器并在配置中登记，设备就会自动出现在状态总览、设备管理、控制页、场景预设、实时监测与 `/api/state` 中。

### 框架已统一保证的事项

以下能力由 `DeviceManager` 统一处理，适配器不要重复实现，也不要绕过：

- 入参范围校验与归一化（颜色 `#RRGGBB`、枚举值、亮度/速度/曲线/分辨率等）；
- 功能开关（`设置 → 功能开关`）、设备「可控制」开关、GPU 超频安全倒计时确认流程；
- 水泵保护：名称含「泵 / Pump」的风扇自动禁用停转策略，曲线/手动/最低占空比强制 ≥ `FAN_PUMP_MIN_DUTY`（15%）；
- 风扇 ≥ `FAN_CRITICAL_TEMP`（85°C）时强制全速保护（由 `compute_fan_duty` 计算）；
- 目标参数持久化（`runtime/state_<清单名>.json`）、设备管理状态持久化（`config/<清单名>_overrides.json`）；
- 相同日志自动合并计数、在线/离线状态变化记录；
- 退出时调用所有适配器的 `disconnect()` 与 `fan_hw.restore_all()`。

## 3. 最小可用适配器：完整示例

下面以「通过桥接 JSON 文件交给外部灯控程序消费」的 RGB 适配器为例。它是可运行的最小实现，适合作为纯桥接设备或真实协议尚未完成时的安全降级通道。

### 3.1 新建适配器文件

在 `devices/adapters/` 下新建 `example_bridge_rgb.py`（**模块名不要以下划线 `_` 开头**，自动发现会跳过 `_` 开头的模块）：

```python
"""示例：Bridge 模式 RGB 灯控适配器（供开发者参考）。"""
from __future__ import annotations

from typing import Any, Dict

from .base import DeviceAdapter


class ExampleBridgeRgbAdapter(DeviceAdapter):
    name = "example_bridge_rgb"          # 注册表键：与配置中的 adapter 字段一致
    capabilities = ("rgb",)              # 元数据能力：与 device_support.json 的 capabilities 对齐

    def __init__(self, descriptor, options=None):
        super().__init__(descriptor, options)
        self.led_count = int(self.options.get("led_count", 16))

    # ---- 生命周期 ----
    def connect(self) -> bool:
        # 找不到真实硬件时不要抛异常，可降级为 bridge，由 probe() 的 online 表达状态
        self._mode = "bridge"
        self.connected = True
        return True

    def disconnect(self) -> None:
        self.connected = False

    # ---- 只读探测与遥测 ----
    def probe(self) -> Dict[str, Any]:
        return {
            "online": self.connected,
            "adapter": self.name,
            "mode": self.mode,
            "led_count": self.led_count,
            "consumer": "外部灯控消费端",
        }

    # ---- 指令下发 ----
    def apply_rgb(self, target: Dict[str, Any]) -> Dict[str, Any]:
        # target 已经过 validate_rgb 校验与归一化，可直接使用
        payload = {
            "device": self.descriptor.id,
            "header": self.options.get("header", "CHANNEL_A"),
            "led_count": target.get("led_count", self.led_count),
            **target,
        }
        self.write_bridge_json("example_rgb.json", payload)
        return {**target, "bridge_file": str(self.bridge_dir / "example_rgb.json")}

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        saved = self.read_bridge_json("example_rgb.json", {})
        return {**target, "bridge_ack": saved.get("device") == self.descriptor.id}


# 必须导出模块级 ADAPTER_CLASS，自动发现依赖该变量
ADAPTER_CLASS = ExampleBridgeRgbAdapter
```

### 3.2 登记设备支持型号与设备实例

在 [config/device_support.json](config/device_support.json) 的 `devices` 数组中登记型号（字段优先供 UI 展示与数据库导入，运行时 `options` 会传给适配器）：

```json
{
  "support_id": "example_bridge_rgb_16",
  "name": "示例 Bridge RGB 灯条（16 颗）",
  "category": "rgb",
  "vendor": "Example",
  "adapter": "example_bridge_rgb",
  "connection": "Bridge JSON（外部灯控消费）",
  "hardware_id": "USB\\VID_1234&PID_5678",
  "capabilities": ["rgb"],
  "default_led_count": 16,
  "options": {"header": "CHANNEL_A", "led_count": 16}
}
```

在 [config/devices.json](config/devices.json) 的 `devices` 数组中添加本机实例。`manifest` 中的字段优先于支持列表，`options` 会与支持列表中的 `options` 合并（同名键以清单为准）：

```json
{
  "id": "rgb.example_strip",
  "support_id": "example_bridge_rgb_16",
  "name": "示例灯条",
  "category": "rgb",
  "vendor": "Example",
  "adapter": "example_bridge_rgb",
  "connection": "Bridge JSON",
  "hardware_id": "USB\\VID_1234&PID_5678",
  "options": {"header": "CHANNEL_A", "led_count": 16}
}
```

### 3.3 运行验证

```powershell
# 确认自动发现到了适配器（name -> 类）
python -c "from devices import adapters; print({k: v.__name__ for k, v in adapters.discover().items()})"

# 查看状态与只读探测
python MXDexDeviceController.py status
python MXDexDeviceController.py probe

# 下发指令（示例）
python MXDexDeviceController.py rgb rgb.example_strip --mode static --color "#00E5FF" --brightness 80
```

## 4. 适配器接口参考

### 4.1 类属性与构造

```python
class DeviceAdapter(ABC):
    name = "base"          # 必填：唯一适配器名，对应配置中的 adapter 字段
    capabilities: tuple = ()  # 元数据能力标签：rgb / fan / lcd / gpu_oc
```

- `__init__(self, descriptor, options=None)`：基类会保存 `self.descriptor`、`self.options`（默认取 `descriptor.options`）、`self.bridge_dir`（默认 `runtime/`，可用 `options.bridge_dir` 覆盖）、`self.connected = False`、`self._mode = "bridge"`。
- 设备实例特有参数（I2C 地址、HID 路径、通道号、灯珠数、检测标识等）统一放入 `options`，不要写死在代码里；同一型号支持多实例时尤其重要。
- `capabilities` 用于支持列表与 CLI/TUI 的能力展示，应与 `device_support.json` 中的 `capabilities` 保持一致；实际指令分发由 `descriptor.category` 决定。

### 4.2 生命周期

| 方法 | 调用时机 | 约定 |
|---|---|---|
| `connect() -> bool` | `DeviceManager.load()` / `add_device()` 时调用一次 | 初始化句柄、线程、探测设备；找不到硬件时可降级 `bridge`/`simulated` 或标记离线。抛出异常会导致该设备离线并记录「适配器初始化失败」。返回值当前仅作约定，在线状态由 `probe()` 的 `online` 决定 |
| `mode` 属性 / `self._mode` | 每次 `probe()` 或 `apply_*` 后由核心同步到 `DeviceStatus.mode` | 取值：`real`（真实硬件直控）、`bridge`（桥接文件）、`simulated`（仿真）、`offline` |
| `disconnect()` | `DeviceManager.shutdown()` / 程序退出 / 面板关闭时调用 | 停止并 `join` 后台线程、关闭 HID / 文件 / DLL 句柄、恢复设备默认或安全状态（如恢复 BIOS 自动风扇、回滚待确认超频、关闭屏幕帧流） |

> 注意：`DeviceManager` 在 `load()` 中只调用 `adapters.create(desc)` 与 `adapter.connect()`，随后立即调用 `probe()`；设备是否在线以 `probe()["online"]` 为准（LCD 配置了 `options.detect` 时还会被物理 PnP 检测覆盖，见 6.3）。

### 4.3 指令方法与回读

| 方法 | 适用类别 | 签名 | 返回 |
|---|---|---|---|
| `apply_rgb(target)` | `category="rgb"` | `target` 为 `validate_rgb()` 结果 | `dict`：实际生效状态（写入 `DeviceStatus.actual`） |
| `apply_fan(target, telemetry=None)` | `category="fan"` | `telemetry` 为全局遥测字典（`cpu_temp`、`gpu_temp` 等） | `dict`：建议包含 `computed_duty` 等实际生效值 |
| `apply_lcd(target, telemetry=None)` | `category="lcd"` | `target` 为 `validate_lcd()` 结果 | `dict`：实际分辨率、传输方式、帧计数等 |
| `apply_gpu(target, telemetry=None)` | `category="gpu"` | `target` 为 `validate_gpu_oc()` 结果 | `dict`：应用后的实时状态 |
| `readback(category, target)` | 所有类别 | 指令下发后立即调用 | `dict`：用于确认下发结果（见下） |
| `confirm_gpu()` | `category="gpu"` | 用户确认保留待确认超频设置时调用 | `dict`：最新探测状态 |
| `revert_gpu()` | `category="gpu"` | 用户点击「恢复默认」时调用 | `dict`：恢复后的状态 |
| `takeover_state(target)` | RGB 可选 | 真实模式（`mode=="real"`）下由抢占监测轮询调用 | `{"supported": True, "taken_over": bool, "reason": str}` 或 `None` |

约定细节：

- `apply_*` 中的 `target` 已经过 `models.validate_*` 校验和归一化（如 `color` 已规范化为 `#RRGGBB`、曲线已校验单调性），直接使用即可；不要假设用户输入的原始格式。
- `apply_*` 返回值会存入 `DeviceStatus.actual` 并用于面板/CLI 展示，建议至少包含 `**target` 与真实硬件回读字段（如 `computed_duty`、`hardware_duty`、`rpm`、`resolution`、`zones` 等）。
- `readback()` 的返回值只用于确认与告警：核心读取 `bridge_ack`（优先）或 `handshake_ok`，若为 `False` 会记录警告并写入 `last_error = "回读确认未通过，请检查桥接服务/设备占用"`；未提供该字段时默认视为通过。真实硬件应尽量回读校验，桥接模式可校验桥接文件中的 `device` 是否为本设备 ID。
- 指令失败时抛出带清晰中文说明的异常（如 `RuntimeError("HID 写入失败：设备已被占用")`）：核心会写入 `last_error` 并记录 `ERROR` 日志。`RGB` / `FAN` 下发失败会把设备标记为离线，`LCD` / `GPU` 失败保持原在线状态以便界面继续排查。
- 所有写入后建议回读确认（风扇 PWM、灯区状态、GPU 偏移、LCD 帧计数等），不要「发送即认为成功」。

### 4.4 探测与遥测字段

`probe()` 应尽量快速、幂等、只读（不要在这里做耗时写入），并在每次轮询时反映当前状态：

| 字段 | 说明 |
|---|---|
| `online` | 必填（或依赖默认值 `True`）；设备是否在线/可操作 |
| `error` | 离线或异常原因（可选） |
| `adapter` / `mode` | 适配器名与当前模式 |
| `led_count` | RGB 设备灯珠数；`device_detail()` 优先取遥测中的值，其次 `options.led_count`、`target.led_count` |
| `fan_rpm` | 风扇转速；风扇设备建议同时在 `actual` 提供 `rpm` |
| `resolution` | LCD 分辨率字符串，如 `"960x540"`；`online_summary()` 显示为「在线 · 960x540」 |
| `gpu_*` | GPU 设备需提供 `core_clock`、`mem_clock`、`core_offset`、`mem_offset`、`applied`、`pending`、`pending_remaining`、`writable`、`needs_admin`、`helper` 等字段供 GPU 超频页与设备详情使用 |
| 传感器键 | `cpu_temp`、`gpu_temp`、`cpu_usage`/`cpu_percent`、`gpu_usage`/`gpu_percent`、`gpu_fan`、`gpu_clock`、`mem_temp` 等会被 `_merge_telemetry()` 合并进全局遥测；仅上报真实传感器值，不要用模拟值覆盖真实读数 |

`probe()` 返回值整体会写入 `DeviceStatus.telemetry`；异常时设备会被置为离线并记录错误日志（`refresh()` 周期轮询，面板/后台/监测命令共用）。

### 4.5 抢占检测（RGB 可选）

`rgb_takeover.detect()` 会遍历所有 `category=rgb` 且 `mode=="real"` 的在线设备，调用其 `takeover_state(target)`。若检测到其他软件改写了灯效，面板会显示接管提示。返回 `None` 表示不支持检测；返回示例：

```python
def takeover_state(self, target):
    actual_mode = self._read_zone_mode()
    expected = map_mode(target)[0]
    if actual_mode == expected:
        return {"supported": True, "taken_over": False, "reason": ""}
    return {"supported": True, "taken_over": True,
            "reason": f"当前模式 {actual_mode}（预期 {expected}），可能被其他灯控软件接管"}
```

### 4.6 桥接工具与日志

基类提供以下桥接文件工具，写入目录为 `self.bridge_dir`（默认 `runtime/`）：

```python
self.write_bridge_text("sync_color.txt", target["color"])
self.write_bridge_json("mydev_rgb.json", {"device": self.descriptor.id, **target})
self.write_bridge_bytes("mydev_frame.bin", payload)
saved = self.read_bridge_json("mydev_state.json", default={})
```

桥接文件命名应带设备或协议前缀，避免与现有文件（`asrock_rgb.json`、`fan_targets.json`、`lcd_frame_<设备ID>.rgb565`、`lcd_state*.json`、`sync_color.txt` 等）冲突；写入时先完成数据组装再一次性写入，频繁刷写场景注意节流。

日志可选：适配器可以定义 `self.log_callback = None` 属性并在运行中调用 `self.log_callback("INFO", "消息")`；`DeviceManager` 在加载与动态新增设备时会自动为拥有该属性的适配器注入回调，把日志归入事件日志（支持 `INFO` / `WARN` / `ERROR` / `OK` 等级）。不要在逐帧循环中打日志。

## 5. 配置与元数据

### 5.1 `config/devices.json`

顶层为 JSON 对象，`devices` 数组每个实例字段：

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 全局唯一设备 ID，建议 `类别.名称` 格式（如 `rgb.asrock_addr1`、`fan.fc.nct6799d_c0`） |
| `name` | 是 | 显示名称（用户可在设备管理中自定义覆盖） |
| `category` | 是 | `rgb` / `fan` / `lcd` / `gpu` 之一（对应 `constants.Category`） |
| `adapter` | 是 | 适配器注册名（适配器类属性 `name`） |
| `vendor` | 否 | 厂商，用于展示与筛选 |
| `connection` | 否 | 连接方式说明（展示用） |
| `hardware_id` | 否 | 硬件标识（如 `USB\VID_26CE&PID_01A2`，展示与设备匹配参考） |
| `options` | 否 | 传给适配器的字典（与支持列表 `options` 合并） |
| `enabled` | 否 | 默认 `true`；设为 `false` 时加载阶段跳过 |
| `support_id` | 否 | 引用 `device_support.json` 中的型号条目 |

支持列表与清单均支持 `schema_version`（当前为 1）与 `description` 等元数据字段。测试时可使用 `DeviceManager(config_path=...)` 指向临时清单；状态文件与覆盖文件按清单文件名派生（`runtime/state_<清单名>.json`、`config/<清单名>_overrides.json`），支持列表默认优先取清单同目录的 `device_support.json`，不存在时回退 `config/device_support.json`。

### 5.2 `config/device_support.json`

顶层为 JSON 对象，`devices` 数组每个型号条目字段：

| 字段 | 说明 |
|---|---|
| `support_id` | 型号唯一标识，供清单引用 |
| `name` / `category` / `vendor` / `adapter` / `connection` / `hardware_id` | 型号元数据，合并进引用它的设备实例 |
| `capabilities` | 能力标签数组（如 `["rgb"]`、`["fan"]`、`["lcd"]`、`["gpu_oc"]`） |
| `options` | 该型号默认适配器参数，与实例 `options` 合并 |
| `default_led_count` 等说明字段 | 仅作元数据展示/数据库导入使用，**不会自动注入适配器 `options`**；需要运行时生效请同时写入 `options` |

合并规则（`DeviceManager._merge_support_entry`）：清单字段覆盖支持列表同名字段，但 `options` 为字典合并——先取支持列表 `options`，再用清单 `options` 覆盖同名键。若 `support_id` 不存在会记录 `WARN` 日志并回退使用清单自身字段。

### 5.3 自动发现模板（可选）

目前 `core._expand_device_items()` 对 `options.auto_discover == "fancontrol"` 提供模板展开：读取 FanControl 配置后把每个 Control 拆成独立设备条目（`fan.fc.*`）。如果新设备也需要从第三方配置动态拆分为多个通道，可在适配器模块提供工厂函数（参考 `fan_controller.discover_fancontrol_devices(options)`），并在 `_expand_device_items()` 中增加对应分支（需要修改 `core.py`，属于扩展点变更，请同步补充测试）。普通的「一实体一设备」或多通道灯区建议直接使用多条 `devices.json` 配置，无需改 `core.py`。

## 6. 各设备类别实现要点

### 6.1 RGB 灯光（`category="rgb"`）

- 校验后的 `target` 字段：`mode`（`off/static/breathing/rainbow/wave/music/follow` 等枚举）、`color`（`#RRGGBB`）、`brightness`（0–100）、`speed`（1–10）、`direction`（`forward/reverse`）、`led_count`（1–80）、`wave_colors`（0 或 2–8 个颜色）、`led_colors`（最多 80 个逐灯颜色）。
- 设备信息：`probe()` 返回 `led_count`，或配置 `options.led_count`；`sync_rgb_all()` 批量应用时会自动移除统一的 `led_count` 覆盖，使各设备保持自身灯珠数。
- 静态 / 关闭可直接下发；动态灯效有两种实现路径：
  1. **硬件原生模式**：如果控制器本身支持常亮 / 呼吸 / 彩虹 / 波浪等模式（如 `asrock_usb.py`），把枚举映射到设备原生命令，避免主机逐帧刷写导致闪烁或占用总线；
  2. **主机渲染**：使用 [devices/rgb_animation.py](devices/rgb_animation.py) 的共享时钟与 `render_colors(mode, base_rgb, brightness, led_count, speed=?, direction=?, wave_colors=?, led_colors=?)` 生成逐灯颜色（音乐律动同时读取音频节拍），在后台线程按约 20–25fps 写入，退出时停止线程并恢复设备默认灯效（参考 `logitech_lightspeed.py`、`ene_dram.py`、`colorful_gpu.py` 的 V2 实现）。
- 多设备动态同步：优先复用 `rgb_animation` 的共享相位/节拍，避免自建随机计时导致整机不同步。
- 桥接降级：真实设备打开失败或写入失败时，可降级写桥接文件并将 `self._mode = "bridge"`（参考 `asrock_usb.py` `connect()` 与 `apply_rgb()`、`asrock_rgb.py` 纯桥接示例）。
- 现有参考：[colorful_gpu.py](devices/adapters/colorful_gpu.py)（NVAPI I2C）、[asrock_usb.py](devices/adapters/asrock_usb.py)（USB HID）、[sinowealth_keyboard.py](devices/adapters/sinowealth_keyboard.py)（HID Feature 报告）、[logitech_lightspeed.py](devices/adapters/logitech_lightspeed.py)（HID++）、[ene_dram.py](devices/adapters/ene_dram.py)（SMBus + inpoutx64）、[asrock_rgb.py](devices/adapters/asrock_rgb.py) 与 [signalrgb_bridge.py](devices/adapters/signalrgb_bridge.py)（纯桥接）。

### 6.2 风扇控制（`category="fan"`）

- 校验后的 `target` 字段：`strategy`（`auto/curve/silent/balanced/performance/stop/manual`）、`duty`、`curve`（2–8 点 `[温度°C, 占空比%]`，温度严格递增、占空比单调不减）、`stop_temp`、`hysteresis`、`min_duty`。
- 在 `apply_fan(target, telemetry)` 中使用 `devices.models.compute_fan_duty(target, temp, is_critical=temp >= C.FAN_CRITICAL_TEMP, min_floor=...)` 计算最终占空比（参考 `fan_controller.py` / `virtual.py`）；`temp` 由控制器 `options.temp_source`（`cpu` / `gpu`）结合遥测选取，可用基类/现有实现 `_resolve_temp()` 或直接读取 `telemetry["cpu_temp"]` / `telemetry["gpu_temp"]`。
- 返回值必须包含 `computed_duty`（核心据此判断是否需要自动重同步），建议同时包含 `hardware_duty`、`hardware_controlled`、`hardware_ack`、`temperature`、`rpm` 等字段。
- 真实硬件写控制时：
  - 设置实例属性 `hardware_controlled = True`，并在 `probe()` / `apply_fan()` 返回真实回读 `hardware_duty` 与 `rpm`；核心后台 `refresh_fans()` 会在占空比变化时自动重发，并对真实硬件每 5 秒重写一次手动模式/占空比，防止 BIOS 或原厂服务抢回控制；
  - 退出或断开时（`disconnect()`）必须恢复 BIOS 原始模式与寄存器值（参考 [devices/fan_hw.py](devices/fan_hw.py) 的 `restore_all()` 与 `fan_controller.py` 的 `_restore_gpu_auto()`）；
  - 多通道控制器可使用 `options.control_id` / `options.channel` / `options.channels` 区分设备实例，避免多个实例写同一通道互相覆盖（参考 `fan_controller.discover_fancontrol_devices()`）。
- 温度源与保护：核心已强制水泵下限 15% 与 ≥85°C 全速保护；适配器不要自行绕过这些保护，也不要对水泵执行 0% 停转写入。
- 桥接降级：可输出 `runtime/fan_targets.json` 供 FanControl 等消费（参考 `fan_controller.py` 的 `_update_bridge()`）。

### 6.3 水冷显示屏（`category="lcd"`）

- 校验后的 `target` 字段较多（内容 `content`、`text`、`brightness`、`fps`、`rotation`、`timeout`、`theme_color`、`gauge*`、`media_path`、`resolution`、`pixel_order`、`invert_rgb565`、字体与监控项配置等），以 [devices/models.py](devices/models.py) 的 `validate_lcd()` 为准；`default_target()` 会从 `options.resolution`、`options.pixel_order`、`options.rotation` 读取默认值。
- 帧渲染与编码：复用 [devices/lcd_render.py](devices/lcd_render.py) 的 `render_frame()`、`encode_wire()`、`MediaManager` 与 `render_frame_*` 系列，不要重复实现时钟/监控/仪表/图片/GIF/视频渲染；素材解码在 Pillow / ffmpeg 缺失时会自动退化，不要强制依赖它们。
- 传输层：可复用 [devices/lcd_transport.py](devices/lcd_transport.py) 的 `LcdProfile`、`WinUsbBulkLcd`、`ScsiLcd` 以及 TRCC 进程检测/接管逻辑；需要管理员权限的 SCSI 写入通过提权助手（`elevation_allowed` / `scsi_helper_available`）转发，不要让整个面板以管理员运行。
- 实时帧流：在适配器内维护后台线程 + `threading.Event` 停止信号，按 `target["fps"]` 持续渲染下发；`apply_lcd()` 只负责更新当前目标并确保线程运行，`disconnect()` 必须停止线程、等待结束并关闭句柄。`probe()` 至少返回 `online`、`resolution`（如 `"960x540"`）、`width`、`height`、`pixel_format`、`frames_sent`、`error` 等字段。
- 热插拔检测：若配置了 `options.detect`（支持 `|` 分隔多个 PnP 实例 ID 匹配串），`_lcd_presence()` 会通过 `hardware.present_device_ids()` 判断物理在线并覆盖 `online`；未配置 `detect` 时使用 `probe()["online"]`。多块同型号屏按配置顺序依次分配。
- 桥接输出：可同时写入 `runtime/lcd_frame_<设备ID>.rgb565`、`runtime/lcd_state_<设备ID>.json` 等文件供其他软件消费（参考 `thermalright_lcd.py`）。
- 现有参考：[thermalright_lcd.py](devices/adapters/thermalright_lcd.py)。

### 6.4 GPU 超频（`category="gpu"`）

- 校验后的 `target` 字段：`core_offset`、`mem_offset`、`voltage`、`power_limit`、`temp_limit`、`safety_seconds`、`fan_mode`（`auto/manual/curve`）、`fan_speed`、`fan_stop`、`fan_curve`；`devices.models.compute_gpu_fan_speed()` 可计算曲线/手动目标转速。
- 必须实现：`apply_gpu(target, telemetry=None)`、`confirm_gpu()`、`revert_gpu()`，以及 `probe()`（返回 `online`、`state` 字段与 `applied`、`pending`、`pending_remaining`、`writable`、`needs_admin`、`helper`、`simulated`、`error` 等；`core.gpu_state()` 与 GPU 超频页依赖这些键）。
- 安全设计（红线）：普通权限只读探测，写入通过一次性 UAC 提权助手（参考 [devices/gpu_oc.py](devices/gpu_oc.py) 的 `GpuHelperClient` / `GpuOcController`）；`safety_seconds > 0` 时必须启动回滚倒计时，超时未确认自动恢复默认；程序重启后**不得静默恢复**上次超频设置；卸载/退出时若存在待确认设置应回滚。
- 测试支持：实现 `options.simulate=true`（或读取环境变量）时切换到内存模拟后端，参考 `nvidia_gpu_oc.py` + `gpu_oc.SimulatedNvmlBackend`，保证无 NVIDIA 硬件也能跑通测试与界面演示。
- 现有参考：[nvidia_gpu_oc.py](devices/adapters/nvidia_gpu_oc.py)。

## 7. 安全、权限与兼容性红线

- **不刷 BIOS、不安装新的内核过滤驱动**、不调用有内核风险的 CTIIO `Write_SMB_Block`。
- **最小权限**：普通权限运行；确需提权的写入（SCSI 屏直连、GPU 超频写 NVML）沿用本机回环提权助手 + 一次性 UAC 的模式；不要以管理员身份启动整个面板。
- **不抢占已占用硬件**：遇到 TRCC、iGame Center、Polychrome、SignalRGB、FanControl 等占用时优先检测并提示/降级 `bridge`，不要强行并发写同一总线。
- **不静默失败**：写入失败抛出明确异常；降级模式变化要在 `probe()` 与日志中体现。
- **不伪造遥测**：真实适配器只上报真实传感器读数；需要模拟演示时显式使用 `simulated` 模式 / `virtual` 适配器。
- **不联网、不全盘扫描**：核心与适配器默认不访问网络；查找外部依赖只允许检查环境变量、PATH 与常见安装路径（见 `devices/dependencies.py`、`devices/dependency_setup.py`），禁止遍历整个磁盘。
- **不引入必装第三方 Python 依赖**：核心仅使用标准库；新外部工具/库需登记到 `devices/dependencies.py` 的 `DEPENDENCY_CATALOG`、支持手动路径填写，并在 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 `devices/about.py` 致谢/许可说明中同步记录；参考或改写 GPL 项目代码时须遵守相应许可与署名要求。
- **参数范围集中管理**：范围常量放 `devices/constants.py`，校验放 `devices/models.py` 的 `validate_*`，界面文案保持中文，配置/API 键使用英文枚举值。

## 8. 测试指南

适配器提交前至少覆盖：参数与协议构造、正常下发、回读确认、硬件缺失时的降级/离线、断开清理与恢复。测试不要依赖真实硬件与网络；协议帧构造、HID 路由、NVML/提权助手等应通过 mock 或临时配置注入。

推荐模式（无需真实硬件）：

```python
import json
import tempfile
import unittest
from pathlib import Path

from devices import constants as C
from devices.adapters.example_bridge_rgb import ExampleBridgeRgbAdapter
from devices.core import DeviceManager
from devices.models import DeviceDescriptor

ROOT = Path(__file__).resolve().parents[1]


class TestExampleBridgeRgb(unittest.TestCase):
    def test_apply_and_readback(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "test_example_adapter_devices.json"
            cfg.write_text(json.dumps({"devices": []}), encoding="utf-8")
            mgr = DeviceManager(cfg)
            try:
                mgr.register_adapter(ExampleBridgeRgbAdapter)
                desc = DeviceDescriptor(
                    "rgb.example", "示例灯", C.Category.RGB, "Example",
                    "example_bridge_rgb", options={"led_count": 16},
                )
                mgr.add_device(desc)
                st = mgr.set_rgb("rgb.example", mode="static", color="#00E5FF", brightness=80)
                self.assertTrue(st.online)
                self.assertEqual(st.actual["color"], "#00E5FF")
                saved = json.loads((Path(st.actual["bridge_file"])).read_text(encoding="utf-8"))
                self.assertEqual(saved["device"], "rgb.example")
                self.assertEqual(saved["led_count"], 16)
            finally:
                mgr.shutdown()
                state = ROOT / "runtime" / "state_test_example_adapter_devices.json"
                if state.exists():
                    state.unlink()


if __name__ == "__main__":
    unittest.main()
```

测试注意点：

- 临时清单命名保持唯一（如 `test_<模块>_devices.json`），并在 `tearDown` 清理 `runtime/state_<清单名>.json`；不要修改用户真实的 `config/devices.json` / `runtime/preferences.json`。
- 真实适配器请为协议包构造、校验边界、错误路径编写单元测试（参考 [tests/test_hid_adapters.py](tests/test_hid_adapters.py)、[tests/test_gpu_oc.py](tests/test_gpu_oc.py)、[tests/test_lcd_features.py](tests/test_lcd_features.py)）；需要时用 `unittest.mock.patch` 模拟设备句柄、`ctypes` 调用、系统 API 与进程检测。
- 新适配器上线后，`devices.adapters.discover()` 的测试应确认注册名与类映射正确（可参考 `tests/test_hid_adapters.py::TestAdapterDiscovery`）。
- 全量测试命令：`python -m unittest discover -s tests -v`。提交前确保全部通过；如某项测试因本机偏好（例如关闭了虚拟设备）受影响，请确认不是由你的改动引入。

## 9. 面板、CLI 与调试

已支持的四类设备会被现有入口自动覆盖，通常无需改动前端：

- CLI：`status`、`probe`、`support`、`devices`、`rgb`、`fan`、`lcd`、`gpu`、`preset`、`monitor`；
- TUI：状态总览、对应控制菜单、设备管理与日志；
- Web 面板：总览设备列表、设备管理、对应功能页（RGB / 风扇控制 / 水冷显示屏 / GPU 超频）与设置中的依赖/功能开关；
- 后台与预设：`sync_*_all()`、`apply_preset()`、`refresh()` / `refresh_fans()`、`auto_resume_*()`。

常用调试命令：

```powershell
python MXDexDeviceController.py status
python MXDexDeviceController.py probe
python MXDexDeviceController.py devices
python MXDexDeviceController.py support
python MXDexDeviceController.py rgb rgb.example_strip --mode static --color "#FF0088"
python MXDexDeviceController.py fan fan.example --strategy manual --duty 50
python MXDexDeviceController.py lcd lcd.example --content text --text "MXDex"
python MXDexDeviceController.py gpu gpu.example --core 50 --mem 100 --power 110 --safety 30
python MXDexDeviceController.py --config config\my_devices.json status
```

面板侧 `/api/state` 会返回设备目标、实际值、遥测、在线摘要与支持列表（见 `devices/ui/web_bridge.py` 的 `state_payload()`）；新增设备参数若希望在面板表单中出现，需要同步扩展 `devices/constants.py`（范围/枚举）、`devices/models.py` 校验、`web_bridge.py` 的 `ranges` 与 `index.html` 表单——提交前请明确区分「仅适配器参数（放 `options`）」与「需要全 UI 暴露的目标参数」。

## 10. 提交与发布流程

1. **创建分支**：从最新 `main` 拉分支（如 `feat/adapter-xxx`），保持改动聚焦，不提交 `runtime/`、`dist/`、`__pycache__/` 与本地临时文件。
2. **完成代码与配置**：新增 `devices/adapters/<name>.py`，更新 `config/device_support.json` 与（如需默认实例）`config/devices.json`。
3. **补充测试**：在 `tests/` 新增或更新测试并跑通 `python -m unittest discover -s tests -v`；如果可以在真实硬件上验证，请记录实测协议握手/回读日志（脱敏）。
4. **同步文档与合规信息**：
   - 更新 [README.md](README.md) 第 6 节设备映射与第 7 节扩展说明；
   - 在 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 `devices/about.py` 记录参考/引入的第三方协议资料与依赖；
   - 如引入新外部依赖，在 `devices/dependencies.py` 与 `requirements.txt` 登记。
5. **版本号与更新日志**（遵循 [CHANGELOG.md](CHANGELOG.md) 的规则）：
   - 新增设备/适配器属于「新增功能」：`devices/constants.py` 的 `APP_VERSION` 次版本号 +1 并清零修订号，在 `CHANGELOG.md` 顶部追加对应版本记录；
   - 修复已有适配器属于「修改功能」：修订号 +1；
   - 纯文档整理不改版本号。
6. **提交 PR**：说明适配的硬件型号、VID/PID、验证环境、测试结果与已知限制；合并到 `main` 后，[.github/workflows/release.yml](.github/workflows/release.yml) 会自动按 `APP_VERSION` 构建并发布 MDC 便携包/安装包（同版本已完整发布时会自动跳过）。

## 11. 常见问题

**Q：加了适配器文件但 `discover()` 找不到？**
A：确认模块名不是 `_` 开头、模块级导出了 `ADAPTER_CLASS = YourAdapter`、类继承 `DeviceAdapter`，且配置里的 `adapter` 与类的 `name` 完全一致（区分大小写）。可用 `python -c "from devices import adapters; print(sorted(adapters.discover()))"` 检查。

**Q：设备加载时显示「适配器初始化失败」？**
A：查看事件日志或 `python MXDexDeviceController.py status` 中的错误信息；通常是 `connect()` 抛出异常或配置字段缺失（`id/name/category/adapter` 必填）。找不到硬件但希望降级桥接时，应在 `connect()` 内捕获异常并切换 `_mode = "bridge"`，而不是让异常冒泡。

**Q：`apply_*` 成功但面板提示「回读确认未通过」？**
A：检查 `readback()` 返回的 `bridge_ack` / `handshake_ok` 是否为 `False`。桥接模式应检查文件内容是否已写入且 `device` 字段匹配；真实硬件应回读寄存器/查询状态确认。

**Q：风扇曲线/策略没有生效或日志显示自动重同步？**
A：`apply_fan` 应按 `compute_fan_duty()` 计算占空比并返回 `computed_duty`；真实硬件需设置 `hardware_controlled = True` 并在 `probe()` 返回回读 `fan_rpm` / `hardware_duty`；若 `computed_duty` 与核心预期不一致，后台 `refresh_fans()` 会反复重发。

**Q：能否新增第五种设备类别（如散热器、电源）？**
A：不建议直接扩展。`constants.Category`、`models.validate_*`、`core._apply()` 的方法映射、CLI/TUI/Web 面板与场景预设均按四类别（`rgb/fan/lcd/gpu`）设计；新增类别需要成体系修改上述模块并补齐前端与协议兼容，请先在 [PLAN.md](PLAN.md) 中讨论确认。

---

参考实现索引：

| 适配器 | 文件 | 类别 | 连接/模式 |
|---|---|---|---|
| `virtual` | [devices/adapters/virtual.py](devices/adapters/virtual.py) | rgb / fan / lcd | 仿真 `simulated` |
| `colorful_gpu_v1` / V2 | [devices/adapters/colorful_gpu.py](devices/adapters/colorful_gpu.py) | rgb | NVAPI I2C `real` + 桥接 |
| `asrock_polychrome_usb` | [devices/adapters/asrock_usb.py](devices/adapters/asrock_usb.py) | rgb | USB HID `real`，失败降级 `bridge` |
| `sinowealth_keyboard` | [devices/adapters/sinowealth_keyboard.py](devices/adapters/sinowealth_keyboard.py) | rgb | HID Feature 报告 `real` / `bridge` |
| `logitech_lightspeed` | [devices/adapters/logitech_lightspeed.py](devices/adapters/logitech_lightspeed.py) | rgb | HID++ 0x8070 `real` / `bridge` |
| `ene_dram` | [devices/adapters/ene_dram.py](devices/adapters/ene_dram.py) | rgb | SMBus + inpoutx64 `real` / `bridge` |
| `asrock_polychrome` | [devices/adapters/asrock_rgb.py](devices/adapters/asrock_rgb.py) | rgb | 纯桥接 `bridge` |
| `signalrgb_bridge` | [devices/adapters/signalrgb_bridge.py](devices/adapters/signalrgb_bridge.py) | rgb | 纯桥接 `bridge` |
| `fan_pwm` | [devices/adapters/fan_controller.py](devices/adapters/fan_controller.py) | fan | 桥接 `bridge` / NCT6799D PWM `real` / GPU 助手 |
| `thermalright_lcd` | [devices/adapters/thermalright_lcd.py](devices/adapters/thermalright_lcd.py) | lcd | WinUSB Bulk / SCSI 透传 `real` + 帧流 |
| `nvidia_gpu_oc` | [devices/adapters/nvidia_gpu_oc.py](devices/adapters/nvidia_gpu_oc.py) | gpu | NVML + 提权助手 `real` / 模拟后端 |
