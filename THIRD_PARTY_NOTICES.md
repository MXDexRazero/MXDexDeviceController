# 第三方组件与许可说明

本项目 **MXDexDeviceController**（简称 **MDC**）以 GNU General Public License v2.0 或更高版本（GPL-2.0-or-later）发布，完整条款见 [LICENSE](LICENSE)，项目许可证说明见 [README.md](README.md#13-许可证)。

以下第三方项目的版权归各自作者所有，分别适用其自身许可条款，不属于本项目版权。

## 相关文档

- [项目说明 README.md](README.md)
- [更新日志 CHANGELOG.md](CHANGELOG.md)
- [项目规划 PLAN.md](PLAN.md)
- [设备适配指南 DEVICE_ADAPTER_GUIDE.md](DEVICE_ADAPTER_GUIDE.md)
- [许可证 LICENSE](LICENSE)
- [依赖说明 requirements.txt](requirements.txt)

## 1. 构成衍生实现的 GPL 项目

- **[OpenRGB](https://github.com/CalcProgrammer1/OpenRGB)** — GPL-2.0-or-later（源文件头标注 `SPDX-License-Identifier: GPL-2.0-or-later`）。
  - 本项目部分硬件协议适配改写自或参考了 OpenRGB 的对应驱动实现：ASRock Polychrome USB（`ASRockPolychromeUSBController`）、七彩虹 GPU（`ColorfulGPUController`）、罗技 LIGHTSPEED HID++（`LogitechProtocolCommon`）、Sinowealth 10c 键盘（`SinowealthKeyboard10cController`）与 ENE SMBus（`ENESMBusController`）。
  - 涉及文件：[devices/adapters/asrock_usb.py](devices/adapters/asrock_usb.py)、[devices/adapters/colorful_gpu.py](devices/adapters/colorful_gpu.py)、[devices/adapters/logitech_lightspeed.py](devices/adapters/logitech_lightspeed.py)、[devices/adapters/sinowealth_keyboard.py](devices/adapters/sinowealth_keyboard.py)、[devices/adapters/ene_dram.py](devices/adapters/ene_dram.py)。
  - 本项目整体因此选择兼容的 GPL-2.0-or-later 许可；再分发时须保留 GPL 条款与版权声明。

## 2. 随仓库或发布包分发的第三方组件

- **Microsoft Edge WebView2 SDK / WebView2Loader.dll / WebView2 Runtime** — Microsoft Corporation 版权所有，遵循 Microsoft 软件许可条款及 WebView2 分发条款，不适用本项目的 GPL 许可。
  - 涉及文件：[native/include/WebView2.h](native/include/WebView2.h)、[bin/WebView2Loader.dll](bin/WebView2Loader.dll)、调用 WebView2 Runtime 的 [bin/MXDexWebViewHost.exe](bin/MXDexWebViewHost.exe)。
  - 参考：<https://developer.microsoft.com/microsoft-edge/webview2/>、<https://learn.microsoft.com/microsoft-edge/webview2/>。
- **Python 3.14.7 embeddable runtime** — Python Software Foundation，PSF License Version 2。仅包含在 GitHub Releases 的安装包与便携包中，仓库本身不包含 Python 解释器；发布包内保留 `LICENSE.txt`。
  - 参考：<https://docs.python.org/3/license.html>。

## 3. 可选运行依赖（未随包分发）

以下依赖不包含在仓库与发布包中，由用户手动安装或经首次运行依赖向导下载到 `runtime/deps/`，适用各自许可：

- **Pillow（PIL）** — HPND License，<https://python-pillow.org/>。
- **FFmpeg** — 按其具体构建适用 LGPL-2.1+ 或 GPL 等许可，<https://ffmpeg.org/>。

## 4. 仅作参考的项目

[README.md](README.md#122-借鉴与参考的代码项目) 第 12.2 节列出的 OpenPyAURA、GccLite、Mushkin Lumina Dynamic Lighting、DeetsRGB、dram-rgb、WinRing0、OpenHardwareMonitor、OpenRazer、ckb-next、PawnIO、libusb/hidapi、libe131、NVFC 等项目，仅作为协议实现、逆向资料与接口方案的参考或调研，版权归各自作者所有，具体许可与使用条件以其原仓库为准。

## 5. 其他系统组件与第三方软件接口

NVIDIA NVAPI / NVML / `nvidia-smi`、InpOut32 / `inpoutx64`、FanControl、SignalRGB、七彩虹 iGameCenter、华擎 Polychrome SYNC / ASRRGBLED、利民 TRCC / TRCCCAP、Windows Win32 API 与 WASAPI 等均为系统组件或第三方软件接口，未随本项目分发，其版权与许可归各自权利人所有。
