# LCD 接口、像素格式与界面路径

本记录对应 README 中 SHA-256 所标识的工程版 Flash。当前在固件内确认了 SPI 配置、像素布局和绘制路径，并离线渲染了原始启动图。通过 SWD 读取时 SPIM3 处于禁用状态，两次 RAM 读取没有得到同一幅非空画面。面板实物型号和总线波形仍待核对。

## MCU 端接口

`0x3228C` 构建 SPI 配置，`0x36CD0` 初始化 `0x4002F000` 的 SPIM3 并写入引脚、频率和模式。`FREQUENCY=0x14000000` 对应 **32 Mbps**，`CONFIG=0` 对应 SPI 模式 0、最高有效位先发。[Nordic nRF52840 Product Specification](https://docs.nordicsemi.com/r/bundle/ps_nrf52840/page/spim.html)

| 信号 | nRF52840 引脚 | 固件证据 |
| --- | --- | --- |
| SCK | `P1.02` | `0x36DB6` 写 `PSEL.SCK`，引脚号 `0x22` |
| MOSI | `P1.03` | `0x36DBA` 写 `PSEL.MOSI`，引脚号 `0x23` |
| MISO | 未配置 | `0x36DBE` 写断开值 |
| CS | `P1.00` | SPI 配置的片选号 `0x20`，初始化路径 `0x36D8E` |
| D/C | `P1.01` | `0x3C7F2` 发命令前拉低 `0x21`，`0x3C804` 发数据前拉高 |
| RESET | `P1.05` | `0x2ED80` 发初始化命令前执行该线的高、低、高序列 |
| 显示亮灭控制 | `P1.06` | `0x32890` 切换该线并调用面板唤醒或休眠函数，推测为背光控制 |

LCD 初始化发送 `11` 退出休眠，`B1`–`B4` 配置帧速率及反转，`C0`–`C5` 配置电源及 VCOM，`36 00` 设置扫描方向，`3A 05` 选择 16 位像素，`E0/E1` 设置伽马，最后发 `29` 开启显示。该命令组与 **Sitronix ST7735 系列**兼容，固件未通过 MISO 读面板 ID。[Sitronix ST7735S 数据手册](https://e2e.ti.com/cfs-file/__key/communityserver-discussions-components-files/908/ST7735S_5F00_v1.3.pdf)

## 帧缓冲与离线预览

- RAM `0x20006108` 是原生 **128×160** 像素帧缓冲，步长 256 字节，共 **40,960 字节**。`0x3B22C` 写入单像素，先互换 RGB565 中的红、蓝分量，再按高字节在前存入 `2*x + 256*y`。
- `0x3B1A8` 调用 `0x3AAD4` 发送 `2A/2B/2C`，随后传输整块缓冲。代码写入的窗口终值为 `0x80`、`0xA0`，实际像素数由缓冲步长和传输长度确认。
- `0x3DA44` 是启动图，`0x3308C` 将位值 `1` 绘为黑色，位值 `0` 绘为白色。位图头部 6 字节，宽和高为小端 16 位值，像素行高位在前。`0x32C98` 将源坐标 `x` 映射到 `128-x`，`0x384E8` 会裁掉映射到 `128` 的像素。将原生帧转 90° 后可见正向的 `QiCYCLE` 字样。

[`render_display.py`](../render_display.py) 使用 Pillow，可从已验证的 Flash 提取启动图，或解析指定大小的 RAM 帧缓冲。生成图放在本机 `scratch/`。

```powershell
python .\render_display.py --source flash --rotate 90 .\backups\f2-original-20261201-152225\flash.read1.bin .\scratch\f2-boot-display.png
python .\render_display.py --source framebuffer --rotate 90 .\scratch\f2-screen-swd.bin .\scratch\f2-screen.png
```

## 已定位的界面路径

| 界面或控件 | 固件证据 |
| --- | --- |
| 启动画面 | `0x3303C` 初始化 LCD，经 `0x3308C` 绘制启动图并刷新 |
| 常规仪表 | `0x2AE8C` 起的处理读取控制器状态；`0x2B1F6` 格式化时钟，`0x2B21A` 绘制档位，`0x2B352` 格式化里程，`0x2B4A6` 绘制车速 |
| 电量、车灯及 BLE 图标 | `0x2B400` 消费 BMS 遥测并调用 `0x328E0` 绘制电量；`0x2B398` 调用 `0x32F84` 绘制灯光状态；`0x2B3A6` 读取 BLE 状态，后续调用 `0x32A2C` 绘制图标 |
| 刹车诊断及升级提示 | `0x333D8` 实际经 `0x3545C` 渲染文字并调用 `0x32C0C` 刷新屏幕。刹车诊断入口见[按键和 BLE 发现](firmware-entrypoints.md) |

单位换算的选择字节位于 RAM `0x20003434`，初值为 `0`。当该字节为 `1` 时，`0x2B478` 车速路径按 621/1000 换算。已定位持久化的 [BLE 单位设置](vehicle-telemetry.md#ble-单位设置)，实体按键是否另有入口仍待确认。
