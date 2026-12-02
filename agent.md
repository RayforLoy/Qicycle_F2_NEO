# QiCycle F2 工程版交接

## 接手时的状态

2026-12-01 已在原装屏幕、独立 12 V 台架上安装恢复版 **256**。一次性 SWD 部署了所有者公钥，整片 Flash 对比只有公钥的 64 字节变化。随后通过 BLE `FE59` 安装 134,100 字节的签名应用，实机读回与包一致，CRC-32 为 `AA703B6B`，FDS 和 UICR 与升级前一致。部署基线为 `1f17dce`。[安装与回退记录](docs/firmware-entrypoints.md#首次签名安装)

- 实机已验证 BLE 重连、`8D` 状态读取、RTC 香港时间写入与读回、灯光请求切换与恢复，以及开机一声。台架没有接入原车控制器和 BMS。
- 2026-12-02 已用 BLE 读取整车上的控制器和 BMS，两类遥测均有效。控制器 `89` 字段为 `[22, 54, 20]`，BMS 为 `[2, 33, 0]`，电量 `66%`。固件镜像和助力限值尚未读到。[整车采样](docs/ble-queries.md#2026-12-02-整车只读采样) · [限速初查](docs/vehicle-control.md#ef1-助力上限与-f2-的接口对照)
- 同日通过 BLE 安装当前恢复版 **257**。停车自动熄屏，BLE 保持可连接，控制器关机请求仍按原流程处理。版本 258 已留给回退包，继续开发可从 259 编号。[257 安装记录](docs/firmware-entrypoints.md#停车唤醒修复-257) · [停车逻辑](docs/vehicle-control.md#息屏与关机)
- 恢复版采用原厂 `0–3` 档，关闭全部档位的 `15 km/h` 提示音。助力就绪两声已在台架以合成回包验证，触发条件包括两类遥测均有效、链路未超时，以及原有电量、充电和故障保护允许助力。车身控制器实际是否执行助力待验证。[档位和提示音](docs/vehicle-control.md#开机和助力就绪提示音)
- 两份原厂转储各通过 68 项 Thumb 仿真。车身 OTA 已在仿真中走到数据转发、长度与 CRC 校验，真实车身部件的 OTA 仍待验证。[仿真和台架范围](README.md#本地仿真与台架验证) · [车身更新通道](docs/transport.md#车身更新通道)

## 回家后从这里继续

1. 断开台架 12 V 供电和 SWD，将仪表装回并接原车线束，使用原车电源。上电时先观察开机声、屏幕和按键。在车辆静止时连 BLE，采集一份 `inspect` 基线。
2. 检查 `debug.telemetry_seen` 是否达到 `3`，其中 bit 0 是 BMS，bit 1 是控制器。分别记录 `01 24 00 A0` 和 `01 24 00 B0` 的回复及原始字段。`01 24` 是缓存返回，需和 `telemetry_seen` 及超时位一起看。核对电量、充电标志、部件身份和版本，并在满足助力条件时记录 `assist_ready` 与两声提示。[BLE 调试字段](docs/ble-queries.md#恢复版调试接口)
3. 核对实体 `+`、`−` 的 `0–3` 档、车灯、车速和里程显示、刹车及关机。分别标注 BLE 回执和车身实际动作。确需核对电气层时再测 `12V`、`RX/H`、`TX/L`、`KEY`、`GND`。仪表 MCU 侧已查到 UARTE0 为 `19200 8N1`，线束侧方向、电平及 `KEY` 作用仍待测。[遥测字段](docs/vehicle-telemetry.md) · [线束与协议](docs/transport.md#车身串口)
4. 后续优先用 BLE 调试车身，仪表固件走签名 OTA。车身固件须先核对真实部件身份与镜像来源。EF1 的已知做法是由仪表转发控制器更新，F2 的 `85` 设置只验证到了仪表 RAM。车身实际助力上限和正式版 EF1 的直接限速调试命令仍缺证据。[EF1 与 F2 对照](docs/vehicle-control.md#ef1-助力上限与-f2-的接口对照)
5. 固件逆向与联车验证完成后，再在同一项目另开对话开发独立安卓控制 App。关键进展同步 Git。

## BLE、构建与 OTA

在仓库根目录运行以下命令。BLE 采集成功后，状态、身份、版本、两类遥测和时钟会保存到本地 `scratch/`。

```powershell
$py = Join-Path $env:LOCALAPPDATA 'QicycleF2Neo\pyocd-venv\Scripts\python.exe'
$flash = '.\backups\f2-original-20261201-152225\flash.read1.bin'
New-Item -ItemType Directory -Path .\scratch -Force | Out-Null
$record = & $py .\ble_debug.py --flash $flash inspect
if ($LASTEXITCODE -ne 0) { throw 'BLE 采集失败' }
$record | Set-Content -Encoding utf8 .\scratch\f2-on-bike-baseline.json
& $py -m simulation
```

| 入口 | 用途 |
| --- | --- |
| BLE `0004` | `22` 查询身份，`24` 查询遥测，`8D` 查询链路状态和时钟或提交灯光请求，`82` 写时钟 |
| BLE `0003` | 车身 `D1` 能力查询和 `D0/D2` 更新通道。`D1` 报告 120 字节，原指令仿真验证 `D2` 可用载荷上限为 117 字节 |
| Nordic `FE59` | 仪表应用 OTA。利用原始 Flash 和同设备 FICR 匹配应用与 `DfuTarg` 广播地址 |
| [发布导出](prepare_f2_release.py) 和 [签名](sign_f2_release.ps1) | 从原厂备份生成恢复应用和 SWD 回退页，再以高于当前版本的编号生成签名 ZIP |
| [仪表 OTA 安装](install_f2_ota.py) | 使用签名 ZIP、原始 Flash、FICR 及记录文件安装。中断时用原包和原记录续传。首装已完成，后续无需为仪表 OTA 拆板 |

完整命令见[后续 OTA](docs/firmware-entrypoints.md#后续-ota)。同一设备后续 OTA 继续使用当前所有者签名密钥。

## 本机资料

| 位置 | 内容 |
| --- | --- |
| `backups/f2-original-20261201-152225/` | 首次双读的 Flash、FICR、UICR 及校验清单 |
| `scratch/f2-release-20261201-193001/` | 恢复应用、候选与回退页、应用校验清单 |
| `scratch/f2-owner-install-20261201-194302/` | 写入前 Flash 和 UICR、所有者与原厂公钥页、`recovery-256.zip`、`factory-application-rollback-257.zip`、`ota-readback.json` 和 `ble-only-service.json`。回退包已离线验签 |
| `%LOCALAPPDATA%\QicycleF2Neo\dfu-owner\owner-private.dpapi` | 当前 Windows 账户保护的签名私钥。回家若使用另一台电脑，可用已签名的 ZIP 做 OTA，生成新签名包需要原签名环境或安全迁移密钥 |

`backups/` 和 `scratch/` 在 `.gitignore` 中，签名私钥位于仓库外。换电脑时，BLE 调试需要单独带上原始 Flash 备份，仪表 OTA 还需要同一设备的 FICR。台架证据、原始镜像和私钥留在本地。
