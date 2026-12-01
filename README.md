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
- [BLE 调试读写](docs/ble-queries.md#恢复版调试接口)
- [仪表 BLE OTA 与签名要求](docs/firmware-entrypoints.md#仪表-ble-ota)
- [骑行及故障历史、离线导出](docs/history.md)

## 本地仿真与台架验证

`simulation` 用 Unicorn 2.1.4 执行备份中的 Cortex-M4 Thumb 指令，校验 MBR、SoftDevice、应用和 Bootloader 代码段，并用原固件的加载表初始化 RAM。测试按用例模拟无线 SVC、UART 驱动、按键时钟、LCD 和 FDS 等外设边界。控制器与 BMS 的回复由测试构造。使用当前项目的 Python 3.12 环境可运行全部用例：

```powershell
$py = Join-Path $env:LOCALAPPDATA 'QicycleF2Neo\pyocd-venv\Scripts\python.exe'
& $py -m simulation -v
& $py -m simulation --flash .\scratch\f2-motor-speed-20261201-180106\readback\flash.read1.bin
```

首次备份与近期 SWD 双读镜像均通过 68 项测试，覆盖原固件、恢复候选、BLE 调试、助力保护、启动提示及车身升级通道。

| 分组 | 本地覆盖 | 台架验证与待测项 |
| --- | --- | --- |
| [启动与广播](simulation/test_boot.py) | 11 项。CRC 覆盖范围、设置页选择、原版复位、候选重试、三页变更和回退 | 实机临时重映射跨过原复位窗口，随后 BLE 查询成功。持久写入和断电重启待测。 |
| [显示与 BLE](simulation/test_display.py) | 9 项。纯色全帧、背光、单位、通知分片、日历 I²C、诊断时限、车速及电量相关画面 | 台架验证纯色、背光、BLE 校时，以及合成回包驱动的车速、充电画面、缓存和 BLE。整车遥测驱动的画面待测。 |
| [BLE 会话、调试与更新](simulation/test_ble_session.py) | 8 项。`0002` 指示、分段解析、会话校验状态、调试读写、`0003` 能力查询和更新分块 | 台架验证 `A0`、`A2`、`D1`、遥测、时钟读回和灯光请求。 |
| [车辆通信与控制](simulation/test_vehicle.py) | 23 项。部件身份、`31` 转发、升级传输、队列、遥测、异常帧、按键、档位、灯光、刹车、轮询及关机引脚 | 台架捕获档位、灯光、轮询、连续零档和关机帧，并回放部件身份与工厂查询。真实回复、整车执行结果及 `KEY` 电平待测。 |
| [遥测掉线与恢复](docs/vehicle-telemetry.md#已连接部件掉线后的缓存) | 异常帧、缓存有效性、持续轮询、BLE 掉线提示及助力归零 | 独立台架回放验证超时、短帧拒绝、车速归零和 BLE `24` 恢复。整车掉线及助力实测待做。 |
| [档位及提示音](docs/vehicle-control.md#开机和助力就绪提示音) | 原厂 `0–3` 档、取消速度提示、开机一声、助力就绪两声和工厂蜂鸣 | 独立台架临时验证开机、就绪和跨速度阈值的蜂鸣状态。 |

本轮独立 12 V 台架复核的日志在本地 `scratch/f2-simulation-bench-20261201-165703/`。8 秒内收到 40 条 CRC 正确的 TX 轮询，共 30 条 `02/24` 和 10 条 `04/24`，RX FIFO 为空。候选与回退的三页 HEX 文件和验证清单位于本地 `scratch/f2-advertising-three-pages/`。用两份 HEX 在后续 SWD 转储上顺次模拟应用和回退，启动 CRC 均正确，回退后完整镜像逐字节一致。

### 合并候选

[`simulation/recovery_image.py`](simulation/recovery_image.py) 生成包含 BLE 广播、`0002` 指示订阅、`0004` 调试读写、遥测掉线恢复、刹车诊断、启动提示和英制车速修正的候选镜像。应用长 `0x20BD4`，CRC 为 `AA703B6B`，Bootloader 计算的备用区从 `0x47000` 开始。

[`prepare_f2_release.py`](prepare_f2_release.py) 可从已校验原始镜像导出应用区和 SWD 回退页。当前产物位于本机 `scratch/f2-release-20261201-193001/`，含用于生成签名 OTA 包的 `application.bin` 和 `application.hex`，以及单独的候选变更页、回退页与清单。离线应用候选和回退均通过 CRC，回退后与基线逐字节一致。原厂仪表已通过实机验证可进入 BLE OTA，安装自行构建的应用需要与 Bootloader 信任公钥匹配的签名。完整候选的持久安装待验证。[仪表 BLE OTA](docs/firmware-entrypoints.md#仪表-ble-ota)

`ble_debug.py` 通过备份中的标识选择本车仪表，使用 BLE 查询控制器和 BMS、读写时钟和灯光请求，以及查询车身更新容量。[命令及协议](docs/ble-queries.md#恢复版调试接口)
