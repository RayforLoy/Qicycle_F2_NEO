# QiCycle F2 工程版仪表固件逆向

目标是还原工程版仪表的显示、按键与整车控制、无线连接，以及车身控制器和 BMS 通信。固件逆向完成后，独立安卓客户端在同项目另开对话开发。

## 样机与接线

- PCB 丝印 `EF1_V0.2 20190708`，主控为 Nordic `nRF52840-QIAA D0`。
- 用户提供的仪表线束标记为 `12V`、`RX/H`、`TX/L`、`KEY`、`GND`。信号方向、电平和协议待测。
- 当前整车上电后已观察到助力档位切换和灯光开关。

## 首次备份

2026-12-01 拔掉车身 12 V，由 PWLink2 的 VREF 单独供电。在 500 kHz 下读取两遍 Flash、FICR、UICR，三组文件逐字节一致。`APPROTECTSTATUS` 为 `1`，调试访问可用。

| 区域 | 基地址 | 大小 |
| --- | --- | ---: |
| Flash | `0x00000000` | 1,048,576 B |
| FICR | `0x10000000` | 4,096 B |
| UICR | `0x10001000` | 4,096 B |

Flash SHA-256 为 `90f7e9916b788ad098954f3500df7f37d995ae0588a61b5dc536827cef4a9608`。原始分区镜像和校验清单位于本机 `backups/`，其中 FICR 含芯片专属数据。

[`dump_nrf52840.py`](dump_nrf52840.py) 使用 Python 3.12 与 pyOCD 0.46.1，可指定探针 ID 和新的输出目录。脚本先读取调试访问状态，再通过 SWD 双读并校验。探针可通过 `python -m pyocd list --probes` 列出。

## 逆向记录

- [BLE 广播与刹车测试入口](docs/firmware-entrypoints.md)
- [BLE 与车身 UART 帧格式](docs/transport.md)
- [SWD 串口采集工具](capture_swd_uart.py)
- [SWD 与 BLE 同步采集工具](capture_vehicle_link.py)
- [LCD 接口、像素格式与界面路径](docs/display.md)
- [控制器、BMS 遥测与单位设置](docs/vehicle-telemetry.md)
- [实体按键、BLE 控制与关机流程](docs/vehicle-control.md)
- [实机 BLE 设备信息与遥测查询](docs/ble-queries.md)
- [骑行及故障历史、离线导出](docs/history.md)

## 本地仿真与台架验证

`simulation` 用 Unicorn 2.1.4 执行备份中的 Cortex-M4 Thumb 指令，校验 MBR、SoftDevice、应用和 Bootloader 代码段，并用原固件的加载表初始化 RAM。测试按用例模拟无线 SVC、UART 驱动、按键时钟、LCD 和 FDS 等外设边界。控制器与 BMS 的回复由测试构造。使用当前项目的 Python 3.12 环境可运行全部用例：

```powershell
$py = Join-Path $env:LOCALAPPDATA 'QicycleF2Neo\pyocd-venv\Scripts\python.exe'
& $py -m simulation -v
& $py -m simulation --flash .\scratch\f2-motor-speed-20261201-180106\readback\flash.read1.bin
```

首次备份与近期 SWD 双读镜像均通过 71 项测试，覆盖原固件、合并候选、4 档实验及 BLE 会话与车身升级通道。

| 分组 | 本地覆盖 | 台架验证与待测项 |
| --- | --- | --- |
| [启动与广播](simulation/test_boot.py) | 11 项。CRC 覆盖范围、设置页选择、原版复位、候选重试、三页变更和回退 | 实机临时重映射跨过原复位窗口，随后 BLE 查询成功。持久写入和断电重启待测。 |
| [显示与 BLE](simulation/test_display.py) | 9 项。纯色全帧、背光、单位、通知分片、日历 I²C、诊断时限、车速及电量相关画面 | 台架验证纯色、背光、BLE 校时，以及合成回包驱动的车速、充电画面、缓存和 BLE。整车遥测驱动的画面待测。 |
| [BLE 会话与更新](simulation/test_ble_session.py) | 4 项。`0002` 指示、分段解析、会话校验状态、独立业务订阅和 `0003` 能力查询 | 台架验证 `A0`、`A2`、`D1` 和 `0004` 遥测。 |
| [车辆通信与控制](simulation/test_vehicle.py) | 22 项。部件身份、`31` 转发、升级目标、队列、遥测、异常帧、按键、档位、灯光、刹车、轮询及关机引脚 | 台架捕获档位、灯光、轮询、连续零档和关机帧，并回放部件身份与工厂查询。真实回复、整车执行结果及 `KEY` 电平待测。 |
| [遥测掉线与恢复](docs/vehicle-telemetry.md#已连接部件掉线后的缓存) | 异常帧、缓存有效性、持续轮询、BLE 掉线提示及助力归零 | 独立台架回放验证超时、短帧拒绝、车速归零和 BLE `24` 恢复。整车掉线及助力实测待做。 |
| [4 档实验](docs/vehicle-control.md#4-档实验与速度提示) | 档位选择与显示、蜂鸣、保护、关机保存、控制器应答和 BLE `85` | 独立台架临时验证显示 `4` 和提示音切换。真实控制器是否接受 `04` 及其助力限速策略待测。 |

本轮独立 12 V 台架复核的日志在本地 `scratch/f2-simulation-bench-20261201-165703/`。8 秒内收到 40 条 CRC 正确的 TX 轮询，共 30 条 `02/24` 和 10 条 `04/24`，RX FIFO 为空。候选与回退的三页 HEX 文件和验证清单位于本地 `scratch/f2-advertising-three-pages/`。用两份 HEX 在后续 SWD 转储上顺次模拟应用和回退，启动 CRC 均正确，回退后完整镜像逐字节一致。

### 合并候选

[`simulation/recovery_image.py`](simulation/recovery_image.py) 生成包含 BLE 广播、`0002` 指示订阅、遥测掉线恢复、刹车诊断和英制车速修正的候选镜像。较长的替换例程位于原应用末页空白区。应用 CRC 覆盖长度为 `0x209BC`，默认镜像 CRC 为 `AF957D06`，Bootloader 计算的备用区仍从 `0x47000` 开始。

候选、回退 HEX 和页校验在本机 `scratch/f2-recovery-20261201-184633/`。两份 HEX 各包含 `0x28000`、`0x29000`、`0x2A000`、`0x2B000`、`0x2C000`、`0x37000`、`0x39000`、`0x46000`、`0xFE000`、`0xFF000` 十个完整页，离线应用候选及回退均通过应用 CRC，回退后与生成候选所用的 SWD 基线逐字节一致。UART 轮询、掉线判定及 BLE 查询、刹车诊断、英制修正和 `0002` 指示分别通过临时上板验证，完整候选的持久刷写仍待确认。[UART 台架对照](docs/vehicle-telemetry.md#缺少车身回包后的轮询停滞) · [掉线台架对照](docs/vehicle-telemetry.md#已连接部件掉线后的缓存) · [刹车诊断台架对照](docs/firmware-entrypoints.md#独立台架对照) · [车速与英制显示](docs/vehicle-telemetry.md#车速与英制显示)

同一构建器提供 `experimental_gear4=True` 的实验镜像，应用长度 `0x209BC`，CRC 为 `5C2A91F8`。本机 `scratch/f2-recovery-20261201-184633/gear4-experiment/` 中的候选与回退各包含十一个完整页，新增的 `0x32000` 用于 4 档显示。实验镜像允许仪表选择和显示 4 档，并仅在 4 档关闭原 `15 km/h` 速度提示。控制器端助力上限仍待定位。[4 档实验与速度提示](docs/vehicle-control.md#4-档实验与速度提示)
