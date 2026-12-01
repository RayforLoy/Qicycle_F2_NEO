# BLE 与车身 UART 帧格式

本记录来自当前 F2 工程版备份的静态分析。BLE 特征的存在已在硬件上枚举，车身接口电平和线束抓包仍待验证。下文地址为 Flash 地址。

## 车身串口

`0x2E918` 把 `0x3D160` 的配置传给 `0x27F00`，后者将 RX、TX、RTS、CTS 及通信参数写入驱动结构。`0x350C4` 从地址 `0x40002000` 的串口外设驱动中选择实现，`0x36410` 和 `0x3646E` 将引脚写入 `PSEL`。在仪表使用 12 V 台架电源时，SWD 实测 `ENABLE=0x08`、`PSEL.RXD=0x08`、`PSEL.TXD=0x06`、`BAUDRATE=0x004EA000`、`CONFIG=0`，即 UARTE0 已启用，RX `P0.08`、TX `P0.06`、19200 baud、8N1，无硬件流控。线束 `RX/H` 和 `TX/L` 的方向、电平及中间接口电路待核对。[Nordic UARTE 寄存器](https://docs.nordicsemi.com/r/bundle/ps_nrf52840/page/uarte.html)

- 仪表发出的普通请求由 `0x2C090` 组装，内容为 `[目标号][命令号][可选参数]`。
- `0x2CBA4` 要求应答至少 6 字节，包括 `[0x60][目标号][命令号][0x01][可选载荷][CRC 低位][CRC 高位]`。目标号和命令号要对应当前请求。格式错误不会交给 `0x2BDFC` 的业务分派。
- `0x2CF3C` 把助力及其他仪表设置送到目标 `0x02` 的命令 `0x21`。目标 `0x04` 的回包状态与 BMS 升级提示相连，证据见 `0x2BF84` 起的分派与 `0x2B046` 起的提示路径。固件证据指向 `0x02` 为车身控制器、`0x04` 为 BMS，实车还需抓包确认。
- `0x22`、`0x23`、`0x24` 都有两种目标对应的接收分支。`0x22` 和 `0x23` 分别要求 5 字节和 15 字节载荷。`0x02/0x24` 和 `0x04/0x24` 分别携带 31 和 18 字节。车速、刹车、电量、充电标志的字段见[车辆遥测](vehicle-telemetry.md)。

`0x2BBD4` 在启动期按 `02/22`、`04/22`、`02/23`、`04/23`、`04/24` 的顺序探测，每项依接收标志与计数器最多尝试三次。在启动标志 `0x20003214` 置位前持续轮询 `02/24`。初始化且必要应答已收到后，稳定循环依次发一条 `04/24` 和三条 `02/24`。已在原固件指令仿真中用两类应答验证探测顺序及轮询。

### 台架上的遥测轮询

仪表独立使用 12 V 且处于刹车诊断界面时，通过 SWD 从串口发送环形缓冲 `0x20004EBC` 读取 256 字节。去掉两端截断部分，剩余 50 帧 CRC 正确，包含 37 条控制器请求 `02 24 8B 1F C0` 和 13 条 BMS 请求 `04 24 2D B5 C0`。接收缓冲 `0x20004DBC` 的 256 字节均为零。这是仪表缓冲中的轮询记录，线束上的电平、时序和真实回复需联机抓包。原始快照保存在本机 `scratch/f2-serial-buffer-*-20261201-160041.bin`。

### 按时间顺序采集 UART 字节

[`capture_swd_uart.py`](../capture_swd_uart.py) 只读采集运行中的两个 FIFO，根据固件写入计数重组字节。`0x27F00` 初始化 RX 描述符 `0x200042D0` 和 TX 描述符 `0x200042E0`，两个 FIFO 各有 256 字节。描述符偏移 `0` 是缓冲地址，`4` 是索引掩码，`8`、`0C` 分别为 32 位读写计数。`0x31196` 先写缓冲再更新计数，`0x31158` 取出数据后推进读计数。

```powershell
python .\capture_swd_uart.py --probe '<CMSIS-DAP-ID>' --seconds 8 --output .\scratch\f2-uart
python .\decode_capture.py --link uart .\scratch\f2-uart\tx.bin
python .\decode_capture.py --link uart .\scratch\f2-uart\rx.bin
```

工具输出 FIFO 的 `rx.bin`、`tx.bin` 和 `capture.json`，记录初末计数及开始采集时的串口和 GPIO 状态。采集跨过缓冲末尾时按写计数重排。若轮询间隔内有覆盖风险，工具保留先前结果并在报告中标记中断。采集起止处可能出现不完整帧。

在当前独立 12 V 台架上采了 8 秒，TX 写计数增加 195，得到连续 39 帧，CRC 全部正确，其中 `02/24` 29 帧、`04/24` 10 帧。RX 写计数保持为零。本次采集证实了仪表端字节顺序。线束端电气时序需通过实物信号测量。原始文件在本机 `scratch/f2-swd-uart-20261201-162353/`。

### 联合采集 SWD 和 BLE

[`capture_vehicle_link.py`](../capture_vehicle_link.py) 需要 pyOCD 和 Bleak。它从备份读取仪表标识并匹配 `F2` 广播，订阅 `0004`，在同一进程内启动 SWD FIFO 采样。BLE 端轮流发送 `00 24 00 A0` 和 `00 24 00 B0` 读取遥测缓存，并接收主动 `86` 通知。对车身 UART 仅做 SWD 读取。

```powershell
python .\capture_vehicle_link.py --probe '<CMSIS-DAP-ID>' --flash .\backups\f2-original-20261201-152225\flash.read1.bin --seconds 30 --output .\scratch\f2-paired
```

输出保存四路原始字节、`chunks.jsonl` 和按时间排序的 `frames.jsonl`。`elapsed_ns` 使用同一个主机单调时钟，来自完成帧的最后一个采样块。`uart/capture.json` 另记录 SWD 采样窗口，可选取两条链路重叠的区间。由于经过 BLE 回调调度和 SWD 轮询，该时间适合依时间对照帧及字段，线束上的位时序仍需逻辑分析仪。缓存字段可能经过仪表处理，比较前应参照[车辆遥测](vehicle-telemetry.md#uart-遥测回包)。

一次较晚启动的独立台架采集同时得到 16 条 CRC 正确的 BLE 缓存回复、7 条 `86` 通知和 60 条 UART `02/21 FF 00 FF FF FF FF FF FF`。12 秒内 UART RX 为空，UART TX 全部为零档请求。原始文件在 `scratch/f2-paired-20261201-170121/`。该现象对应[缺少车身回包后的轮询停滞](vehicle-telemetry.md#缺少车身回包后的轮询停滞)。

### UART 接收模式和事务

`0x2E974` 在初始化时配置并采样 `P0.16`，将值存入 `0x2000327C` 和 `0x20003278`。`0x2CCAC` 按保存的值选择接收模式。高电平走 SLIP，低电平走以换行或 128 字节为边界的工厂命令处理。指令仿真在初始化后翻转模拟 GPIO，接收仍沿用启动采样值。台架上 `P0.16` 的 `PIN_CNF=0x0C`，对应上拉输入，实时输入和两个保存值均为 `1`。`P0.08` 为无上拉输入，台架采样为高。`P0.16` 与线束 `KEY` 的物理关系仍待核对。[Nordic GPIO 寄存器](https://docs.nordicsemi.com/r/bundle/ps_nrf52840/page/gpio.html)

从原固件的 RX 回调 `0x3BF64` 逐字节注入两种合成回包后，原 FIFO、SLIP 解码、CRC 和请求匹配路径能正确写入两个遥测缓存，包括载荷内转义的 `C0` 和 `DB`。请求建立时 `0x2CA0C` 设置应答等待，实机 RAM `0x20003284` 读到超时值 180 ms。目标不符或 CRC 错误会清除本次等待，分别留下状态位 `0x80` 或 `0x200`。超时记为 `0x20`。仿真确认无等待事务时到达的遥测帧不会写入缓存。

## BLE 应用服务

`0x29350` 注册 `aa210001-2a75-43c8-9d6f-d757468c80e9` 服务。`0x37F44` 按特征值句柄分类，再把事件交给 `0x39624`。

| 特征短编号 | 写入事件 | 固件处理 |
| --- | ---: | --- |
| `0002` | `0` | `0x3966E` 解码独立缓冲区，并分派 `A0`、`A1`、`A2` 的会话握手 |
| `0003` | `5` | `0x39E46` 解码后进入更新相关状态机，有车身通信调用 |
| `0004` | `1` | `0x3974A` 解码后进入车辆业务分派，其中一条分支会调用处理实体 `+`、`−` 的函数 `0x2A39C` |

后两条分支引用同一接收状态 `0x20005AB4`。设备信息与缓存遥测查询已在实机上验证，其他业务和会话流程见后续记录。[BLE 查询与通知分片](ble-queries.md)

## 线上编码

- 两条链路都用 `0xC0` 结束帧。`0xC0` 和 `0xDB` 在帧内分别编码为 `DB DC` 和 `DB DD`。编码位置为 `0x3AF46`，流式解码位置为 `0x3AEB2`。[RFC 1055 字节转义](https://www.rfc-editor.org/rfc/rfc1055)
- `0x2F2C8` 计算 CRC-16/IBM-3740，初值 `0xFFFF`，多项式 `0x1021`。CRC 覆盖转义前的头和载荷。UART 低字节在前，见 `0x2CAE2` 与 `0x2CBDE`。BLE 高字节在前，见 `0x39482` 与 `0x396C2`。
- [`decode_capture.py`](../decode_capture.py) 离线读取原始字节，输出每帧的偏移、解码后的头与载荷以及 CRC 校验结果。校验通过且长度正确的 UART 和 BLE `0x24` 遥测回包同时输出 `telemetry` 字段。UART 收发方向各保存一个文件。BLE 按特征和方向分别拼接原始特征值。

```powershell
python .\decode_capture.py --link uart .\scratch\bike-tx.bin
python .\decode_capture.py --link ble .\scratch\ble-business.bin
```
