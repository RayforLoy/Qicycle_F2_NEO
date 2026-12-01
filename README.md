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
- [LCD 接口、像素格式与界面路径](docs/display.md)
- [控制器、BMS 遥测与单位设置](docs/vehicle-telemetry.md)
- [实体按键、BLE 控制与关机流程](docs/vehicle-control.md)
- [实机 BLE 设备信息与遥测查询](docs/ble-queries.md)
- [骑行及故障历史、离线导出](docs/history.md)
