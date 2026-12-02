# BLE 与车身 UART 帧格式

本记录来自当前 F2 工程版备份的静态分析。BLE 特征的存在已在硬件上枚举，车身接口电平和线束抓包仍待验证。下文地址为 Flash 地址。

## 车身串口

`0x2E918` 把 `0x3D160` 的配置传给 `0x27F00`，后者将 RX、TX、RTS、CTS 及通信参数写入驱动结构。`0x350C4` 从地址 `0x40002000` 的串口外设驱动中选择实现，`0x36410` 和 `0x3646E` 将引脚写入 `PSEL`。在仪表使用 12 V 台架电源时，SWD 实测 `ENABLE=0x08`、`PSEL.RXD=0x08`、`PSEL.TXD=0x06`、`BAUDRATE=0x004EA000`、`CONFIG=0`，即 UARTE0 已启用，RX `P0.08`、TX `P0.06`、19200 baud、8N1，无硬件流控。线束 `RX/H` 和 `TX/L` 的方向、电平及中间接口电路待核对。[Nordic UARTE 寄存器](https://docs.nordicsemi.com/r/bundle/ps_nrf52840/page/uarte.html)

- 仪表发出的普通请求由 `0x2C090` 组装，内容为 `[目标号][命令号][可选参数]`。
- `0x2CBA4` 要求应答至少 6 字节，包括 `[0x60][目标号][命令号][0x01][可选载荷][CRC 低位][CRC 高位]`。目标号和命令号要对应当前请求。格式错误不会交给 `0x2BDFC` 的业务分派。
- `0x2CF3C` 把助力及其他仪表设置送到目标 `0x02` 的命令 `0x21`。目标 `0x04` 的回包状态与 BMS 升级提示相连，证据见 `0x2BF84` 起的分派与 `0x2B046` 起的提示路径。固件证据指向 `0x02` 为车身控制器、`0x04` 为 BMS，实车还需抓包确认。
- `0x22`、`0x23`、`0x24` 都有两种目标对应的接收分支。`0x22` 和 `0x23` 分别要求 5 字节和 15 字节载荷。`0x02/0x24` 和 `0x04/0x24` 分别携带 31 和 18 字节。车速、刹车、电量、充电标志的字段见[车辆遥测](vehicle-telemetry.md)。

`0x2BBD4` 在启动期按 `02/22`、`04/22`、`02/23`、`04/23`、`04/24` 的顺序探测，每项依接收标志与计数器最多尝试三次。在启动标志 `0x20003214` 置位前持续轮询 `02/24`。初始化且必要应答已收到后，稳定循环依次发一条 `04/24` 和三条 `02/24`。已在原固件指令仿真中用两类应答验证探测顺序及轮询。

### 控制器和 BMS 身份

`22` 和 `23` 查询只有目标和命令两个字节。应答使用普通 `60 <目标> <命令> 01` 头部，之后分别携带五字节部件信息和十五字节标识。控制器的缓存地址为 `0x200031E6`、`0x2000496E`，BMS 的缓存地址为 `0x200031FD`、`0x200049A0`。`22` 的前三字节见 [BLE 部件信息](ble-queries.md#查询与回复)。第四字节参与 OTA 路径选择及升级提示，第五字节保留为原值，含义待查。

`decode_capture.py` 在 CRC、头部及长度均匹配时为这些帧输出 `uart_component`，保留部件标识及 `22` 各原始字段。`uart_control.assist_level_requested` 记录仪表发出的档位。联车时可用这些字段确认控制器版本和仪表请求，无需打开仪表也可用 BLE 查询部件缓存及链路状态。[原指令仿真](../simulation/test_vehicle.py) · [BLE 调试接口](ble-queries.md#恢复版调试接口)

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

### 串口工厂模式

`P0.16` 的启动采样为低时，应用将 RX 字节累积为文本行，并在收到 LF 或缓冲满时调度 `0x2836C`。命令分派 `0x2F470` 按 `=`、`?` 或 CR 截取命令名，以区分字母大小写的方式匹配 `0x3D1DC` 的命令表。无匹配时通常没有输出。仿真确认裸命令 `AT^VER` 单独用 LF 结束时没有回复，用 CRLF 则返回版本。

| 回放命令，均以 CRLF 结束 | 台架收到的内容 | 固件来源 |
| --- | --- | --- |
| `AT^VER?` | `+XBVER:1.0.28` 及 `OK` | `0x2FB94` 从 RAM `0x2000335A` 读取版本字符串 |
| `AT^BLE?` | `+BLE:AABBCCDDEEFF` 及 `OK` | `0x31FF0` 返回 Flash 中的固定字符串 |
| `AT^BLE` | `+BLE:PASS` 及 `OK` | `0x2F3B6` 检查上述字符串指针是否存在 |
| `AT^EXAMPLE` | 仅两个字节 `OK` | `0x2F554` 处理的特殊命令 |
| `AT^ERRCODE?` | `+ERRCODE:,` 后接五个空白记录和 `OK` | `0x2FDD4` 读取未同步计数，最多循环五次调用故障记录读取 |

`AT^ERRCODE?` 每次固定查 `F007` 的记录键 `0001`，没有沿着 `F006` 的游标查找。台架备份中的八条记录位于键 `0002` 至 `0009`，因此实机回放返回空记录。仿真在键 `0001` 存在时观察到，该命令追加二进制记录字节，再用字符串长度发送，遇到零字节会截断。另一个命令 `AT^SHUTDOWN?` 在仿真中回复成功，但它调用的 `0x2FC54` 直接返回。真实的关机动画、车身请求和 System OFF 路径见[息屏与关机](vehicle-control.md#息屏与关机)。

`0x2F470` 以 8 字节为步长遍历命令表，在 `0x3D224` 的空指针终止。表内九个命令为 `BLE`、`ERP`、`IDKEY`、`SNMAC`、`SN`、`SHUTDOWN`、`REBOOT`、`VER` 和 `ERRCODE`。在这些命令的处理路径中没有找到车身固件读回或通用读地址接口。

独立 12 V 台架仅临时将 RAM 中的模式副本设为工厂模式，并从软件 RX FIFO 回放上述五条查询。芯片引脚 `P0.16` 实测仍为高，显示初始化及应用启动标志在查询完成后均为零。恢复模式并撤销映射后复位，试验前后四个 FDS 页逐字节一致。原始 TX 片段和状态保存在本机 `scratch/f2-factory-uart-20261201-175706/`。线束上是否能访问该模式仍需实物测量。

## BLE 应用服务

`0x29350` 注册 `aa210001-2a75-43c8-9d6f-d757468c80e9` 服务。`0x37F44` 按特征值句柄分类，再把事件交给 `0x39624`。

| 特征短编号 | 写入事件 | 固件处理 |
| --- | ---: | --- |
| `0002` | `0` | `0x3966E` 解码独立缓冲区，并分派 `A0`、`A1`、`A2`。指示订阅的候选修复已通过台架 [会话特征](ble-queries.md#会话特征-0002) |
| `0003` | `5` | `0x39E46` 解码后进入更新相关状态机，有车身通信调用 |
| `0004` | `1` | `0x3974A` 解码后进入车辆业务分派，其中一条分支会调用处理实体 `+`、`−` 的函数 `0x2A39C` |

后两条分支引用同一接收状态 `0x20005AB4`。设备信息与缓存遥测查询已在实机上验证，其他业务和会话流程见后续记录。[BLE 查询与通知分片](ble-queries.md)

### 车身更新通道

仪表自身更新通过独立的 Nordic `FE59`。`0003` 与仪表应用 OTA 各有自己的目标和校验流程。[仪表 BLE OTA](firmware-entrypoints.md#仪表-ble-ota)

运行原厂和恢复版的 BLE 服务初始化，在 `0x2ED16` 截获交给 SoftDevice 的 `0003` 特征元数据。两版属性均为 `0x18`，支持 GATT Write Request 和 Notify，未启用 GATT Read。回包由下面的命令分支发通知。[Nordic GATT 特征属性](https://docs.nordicsemi.com/r/bundle/s140_v7.3.0_api/page/structble_gatt_char_props_t.html)

`0003` 的 `D1` 是只读能力查询。`0x39FE6` 检查请求有两字节载荷，并在 `01 D1` 后固定返回大端 `00 78`，即 120。台架用请求值 20 和 244 都读到该结果，升级状态、接收偏移及 FDS 一致。原指令仿真也确认无车身 UART 发送。实测记录在本机 `scratch/f2-ota-capability-20261201-183824/`。[GATT 仿真](../simulation/test_ble_session.py)

`D0` 的头部由大端四字节应用长度、一字节头部长度及 ASCII 头组成。解析器 `0x2E034` 区分 `mc` 与 `bms`，分别设置 UART 目标 `02` 和 `04`。`D2` 接收大端四字节偏移、大端两字节长度及数据，然后以 `01 D2` 回显偏移、长度及两字节结果，`0` 表示写入暂存缓冲，`1` 表示偏移或状态错误，`2` 表示长度或空间错误。

原固件的 BLE 解码缓冲容量为 128 字节，并在缓冲填满时拒绝结束符。`D2` 的固定字段及 CRC 共占 10 字节，因此数据块最多 117 字节。GATT 仿真将带转义的帧拆成 20 字节写入，117 字节进入暂存缓冲，118 和 120 字节都未收到回复或推进偏移。已验证偏移错误回复和按正确偏移发送下一块。[GATT 分块仿真](../simulation/test_ble_session.py)

车身 UART 原指令仿真按目标发送 `22` 查询版本、`02` 配置上传分组、`07` 查询车身块尺寸、`01` 提交上传模式和长度，再以 `08` 发送实际数据。车身回 `03` 的两项小端 `u32` 为累计长度和 CRC-32。仅当两项与仪表计算一致时才发 `04`，确认该组数据。模拟控制器和 BMS 各返回 64 字节块尺寸时，120 字节样本被完整转发成 64 和 56 字节两帧。长度或 CRC 有误时仪表停止且未发确认。真实组件的升级应答、兼容镜像及完整升级仍待联车验证。[车身传输仿真](../simulation/test_vehicle.py)

2026-12-02 整车联测经 BLE 取得 `01 D1 00 78`，CRC 正确。安装停车唤醒修复 257 后重新验证，`D1` 仍返回 `120`，控制器与 BMS 遥测均有效，车身更新状态为 `0`。[整车只读采样](ble-queries.md#2026-12-02-整车只读采样) · [停车唤醒](vehicle-control.md#息屏与关机)

`0x39EF0` 的跳表仅接受 `D0–D4`。在原厂和 257 的 GATT 仿真中，向其余 251 个命令号各提交一条 CRC 正确的请求，均返回 `02 <命令号>`、没有发出车身 UART 请求。`D3` 回复两字节并推进更新控制。对控制器与 BMS 分别覆盖更新状态 `0x00–0x13`，`D4` 只返回两字节状态 `0000`、`0001` 或 `0002`。在两种目标的模拟 UART `03` 回包末尾附加标记字节，BLE 通知中均未收到这些字节。实车只查询了容量和部件信息。现有 OTA 入口和下游更新应答中没有发现回传已安装镜像字节的分支，两份在机镜像仍待从部件侧读取。

#### Android 客户端交叉核对

公开发行的 QiCYCLE Android 应用 `com.global.iriding.mobile` 1.8.2（132）含 `com.iriding.global.ec2.BlueClient`。该类在 `0003` 上用 `D0` 发送本地文件名和长度，用 `D1` 查容量，用 `D2` 发送读取自本地文件的数据，用 `D3` 结束传输，用 `D4` 查结果。这个类没有实现从设备下载镜像。检查了 XAPK 的基础包和拆分包，没有找到内置车身固件。[应用发行页](https://play.google.com/store/apps/details?id=com.global.iriding.mobile) · [所用归档与校验值](https://apkpure.net/cn/qicycle/com.global.iriding.mobile/download)

同一类引用了 `image.iriding.cc/bike/` 上的历史包名。`DOWN_EF2` 指向仪表 nRF52840 应用包，`DOWN_MC` 与 `DOWN_BMS` 分别指向 `mc_3_3_ff_ff_ff_ota.bin` 和 `bms_1_3_ff_ff_ff_ota.bin`，未找到将后两项绑定到 EF2 的调用。2026-12-02 本机和两个公共解析器均找不到该域名，Internet Archive 的 URL 查询也未返回这三个包的快照。车身包尚未取得，适用车型与实车版本仍未核实。

骑记的 F2 售后说明提到用专用手机应用升级，未提供下载链接。其 C2 故障诊断说明链接到「EC1车辆升级工具」。已离线核对该公开 APK（Manifest 版本 `1.6`，包名 `com.google.jzhou.dfutest`，SHA-256 `f3e9beb80d5e54653f6a989a3e8e037d883a253c4bc2962add1e9739225552cd`）。`DfuUpdateActivity` 从系统文件选择器打开外部 `.bin`，`BlueClient` 经同一个 `0003` 用 `D0–D4` 传送。包内未发现控制器或 BMS 镜像，也未找到该工具经 `0003` 回读镜像的实现。F2 售后实际使用的工具版本仍待确认。[F2 售后说明](https://www.iriding.com/newsinfo/7287964.html) · [C2 官方 APK 入口](https://www.qicycle.cn/newsinfo/7288497.html) · [发布页](https://www.pgyer.com/dfu_china_android)

#### TDR08Z 控制器位置与电池型号

2026-12-02 实物铭牌确认整车型号 `TDR08Z`，额定功率 250 W，整车生产日期 2023 年 6 月。电池为福建飞毛腿动力科技有限公司制造的 `DZ36N-06ES`，36 V、6 Ah、216 Wh，充电限制 42 V、1.7 A，最大工作电流 10 A。骑记中国的 F2 产品页对应 `TDR08Z`。同款电池的公开实物记录显示六个车身接点，各接点功能仍待核对。[骑记 F2 产品参数](https://www.iriding.com/qjdzlzdzhcf2) · [同型号电池实物记录](https://megastorage.tistory.com/580)

骑记的 F2 配件图将独立控制器标在靠近车头的主梁内。壳体一端伸出触点，另一端接出带插头的短线。骑记的 F2 排查资料还标出左前叉内侧电机接头。工程版可先从取出电池后留在车架上的前端触点座确认控制器外壳和标签。[骑记 F2 控制器配件图](https://cdn.shopify.com/s/files/1/0724/8140/7293/files/cont.jpg?v=1710324295) · [骑记 F2 无助力排查](https://www.qicycle.cn/newsinfo/7287550.html)

EF1 拆解第 25 步把控制器主芯片定位在车架侧的电池触点板。该板有 `STM32F100C8` 和 `MCP2003` LIN 收发器，电池壳内有独立的 ATmega328P BMS。国际版 EF1 控制器 `005019000` 更新文件在偏移 `0x14` 处也有 Cortex-M 向量表，复位向量为 `0x0800C115`。EF1 的 SWD 读取准备保存在 [`dump_stm32f100.py`](../dump_stm32f100.py)。[EF1 拆解第 25 步](https://documents.cdn.ifixit.com/pdf/ifixit/guide_67654_zh.pdf#page=17)

2026-12-02 车主拆下 F2 控制器，确认主控丝印为 `STM32F030C8T6`。该 LQFP48 芯片的 `PA13`（34 脚）为 SWDIO，`PA14`（37 脚）为 SWCLK，`NRST` 为 7 脚。若控制器由独立电源供电，PWLink2 使用外部电压参考并与目标共地。[ST 引脚表](https://www.st.com/resource/en/datasheet/stm32f030c8.pdf#page=26) · [PWLink2 电压参考](https://docs.powerwriter.com/en/docs/next/faq/powerwriter/base/Interface_level/)

[`dump_stm32f030.py`](../dump_stm32f030.py) 通过通用 Cortex-M SWD 连接核对 `DEV_ID=0x440`、读保护和 64 KiB Flash 容量。允许读取时双读 `0x08000000–0x0800FFFF` 的 Flash 和 16 字节原始 option bytes。两次读出完全一致后生成 `SHA256SUMS.txt`。程序保持原有读保护设置。[ST 器件资料](https://www.st.com/en/microcontrollers-microprocessors/stm32f030c8) · [ST 参考手册](https://www.st.com/resource/en/reference_manual/dm00091010.pdf)

```powershell
$py = Join-Path $env:LOCALAPPDATA 'QicycleF2Neo\pyocd-venv\Scripts\python.exe'
& $py -m pyocd list --probes
& $py .\dump_stm32f030.py --probe '<CMSIS-DAP-ID>' --output .\backups\f2-controller-stm32f030-original
```

首次接 SWD 后，本机枚举到 PWLink2，但在 100、50 和 20 kHz 均未收到芯片应答，未生成实机备份。

车主确认板上调试接口的 3.3 V 与 GND 分别通到主控的 VDD 与 VSS。主控在板时，接口对地二极管档读数为 `0.004 V`，外供 3.3 V 触发 1 A 限流。取下主控后，板侧相同测点读到 `0.8 V`，单独供 3.3 V 无异常电流。拆下的 MCU 在 VDD 与 VSS 间测得 `1.5 V`，表笔极性与稳态供电电流待确认。下一步用独立夹具给原 MCU 限流供电，稳定后再尝试 SWD 双读。[ST 供电连接图](https://www.st.com/resource/en/datasheet/stm32f030c8.pdf#page=42)

随后以 100 kHz 成功连通 SWD，读到 `DPIDR=0x0BB11477`、`DBGMCU_IDCODE=0x20006440` 和 `FLASH_OBR=0xFFFFFF02`。`DEV_ID=0x440`、`REV_ID=0x2000`，`RDPRT=1`，确认原控制器启用了 RDP Level 1。该等级禁止 SWD 读主 Flash，降至 Level 0 会擦除主 Flash。本次只读取寄存器和 16 字节 option bytes，后者双读一致，SHA-256 为 `47cf264caf31417cc5ed042d3a3248b1a523da0736b93138b23e6c938ebf4c6e`，保存在 `backups/f2-controller-stm32f030-rdp1-options-20261202-145412/`。原控制器固件尚未备份。[ST RDP 访问限制](https://www.st.com/resource/en/reference_manual/dm00091010-stm32f0xxx-advanced-armbased-32bit-mcus-stmicroelectronics.pdf#page=57) · [ST RDP 状态位](https://www.st.com/resource/en/reference_manual/rm0360-stm32f030x4x6x8xc-and-stm32f070x6xb-advanced-armbased-32bit-mcus-stmicroelectronics.pdf#page=64)

#### EF1 同型号电池的备份线索

车主确认这辆 F2 工程车的电池与一代同型号。公开拆解的一代 EF1 BMS 使用 ATmega328P，工程车电池内部的 PCB 修订与 MCU 丝印待确认。用 AVR SPI ISP 只读核对签名 `1E 95 0F`、熔丝和锁定位。Flash 32 KiB 和 EEPROM 1 KiB 均可读时各读两遍，逐字节和 SHA-256 比较。读取被锁定位禁止时保留原状态，停止采集。当前 USB 探针及其 COM29 都属于 PWLink2，公开接口没有列出 AVR SPI ISP。[一代 BMS 拆解](https://documents.cdn.ifixit.com/pdf/ifixit/guide_67654_zh.pdf#page=13) · [ATmega328P 数据手册](https://ww1.microchip.com/downloads/en/DeviceDoc/Atmel-7810-Automotive-Microcontrollers-ATmega328P_Datasheet.pdf#page=244) · [PWLink2 接口](https://docs.powerwriter.com/docs/next/pwlink2/introduce/pwlink2/)

确认 BMS 为 ATmega328P 并接入匹配的 ISP 编程器后，在新建的本机备份目录运行。根据编程器补充 `-P` 端口参数。`-A` 保留尾部 `FF`，`-n` 禁止 `-U` 写入操作。[AVRDUDE 参数](https://avrdudes.github.io/avrdude/8.1/avrdude_4.html)

```powershell
$isp = @('-p', 'm328p', '-c', '<ISP-PROGRAMMER>', '-n', '-A')
avrdude @isp '-Usignature:r:signature.bin:r' '-Ulock:r:lock.bin:r' '-Ulfuse:r:lfuse.bin:r' '-Uhfuse:r:hfuse.bin:r' '-Uefuse:r:efuse.bin:r'
if ($LASTEXITCODE -ne 0) { throw 'BMS identification read failed' }
$signature = [Convert]::ToHexString([IO.File]::ReadAllBytes((Resolve-Path .\signature.bin).Path))
$lock = [IO.File]::ReadAllBytes((Resolve-Path .\lock.bin).Path)[0]
if ($signature -ne '1E950F' -or ($lock -band 3) -notin (2, 3)) { throw 'Unexpected BMS signature or lock bits' }
foreach ($read in 1, 2) {
    avrdude @isp "-Uflash:r:flash.read$read.bin:r" "-Ueeprom:r:eeprom.read$read.bin:r"
    if ($LASTEXITCODE -ne 0) { throw 'BMS memory read failed' }
}
```

用 AVRDUDE 8.1 的 `dryrun` 验证了上述读取命令。模拟输出的 Flash 双读各 32,768 字节，EEPROM 各 1,024 字节，各对文件的 SHA-256 一致。当前本机未枚举到 AVR ISP，工程车 BMS 仍待实读。[ATmega328P 锁定位](https://ww1.microchip.com/downloads/en/DeviceDoc/Atmel-7810-Automotive-Microcontrollers-ATmega328P_Datasheet.pdf#page=241) · [AVRDUDE 的 `dryrun`](https://avrdudes.github.io/avrdude/8.1/avrdude_1.html)

EF1 归档 `otafile_017024022.bin` 的 SHA-256 为 `44a4a69d3dd3e1cf6c24313dbc64c25db8658d7f3b8ce7a05bceee6e96fc7493`。两个记录首部 `FOTFBMSF` 和 `FOTFBMSE` 的长度字段分别为 24,814 和 512 字节。数据从文件偏移 `0x14` 和 `0x6111` 开始，按声明长度正好覆盖到下一记录或文件末尾。Flash 记录开头是 AVR 向量表，复位跳转地址为 `0x5C64`。该归档用于比对文件格式和指令。工程车电池的 `89` 回包字段为 `[2, 33, 0]`，与归档文件名标记 `017024022` 没有已证实的版本对应。[EF1 更新镜像与来源](https://github.com/p1n0-0/APIs-Velomi-Backend-for-Mijia-Qicycle/tree/acba5abdcc31e7e0cb14b386c89cbc98e1652066/public/files/china/bms)

EF1 归档应用的 USART0 接收入口 `0x3AEE` 读取 `UDR0`，接收分支识别同步字节 `55`，并单独处理 `BA`、`FB`。后二者分别符合 LIN 标识 `3A`、`3B` 的保护标识规则。该证据指向 EF1 电池端的 LIN 通信。F2 仪表 MCU 侧的 `04` 请求采用本文所述 UART 帧格式，实际电池触点一侧的协议及两段链路之间的转发逻辑待测。[LIN 帧头与保护标识](https://developerhelp.microchip.com/xwiki/bin/view/applications/lin/data-link-layer/)

## 线上编码

- 两条链路都用 `0xC0` 结束帧。`0xC0` 和 `0xDB` 在帧内分别编码为 `DB DC` 和 `DB DD`。编码位置为 `0x3AF46`，流式解码位置为 `0x3AEB2`。[RFC 1055 字节转义](https://www.rfc-editor.org/rfc/rfc1055)
- `0x2F2C8` 计算 CRC-16/IBM-3740，初值 `0xFFFF`，多项式 `0x1021`。CRC 覆盖转义前的头和载荷。UART 低字节在前，见 `0x2CAE2` 与 `0x2CBDE`。BLE 高字节在前，见 `0x39482` 与 `0x396C2`。
- [`decode_capture.py`](../decode_capture.py) 离线读取原始字节，输出每帧的偏移、解码后的头与载荷以及 CRC 校验结果。校验通过且长度正确的 UART 和 BLE `0x24` 遥测回包同时输出 `telemetry` 字段。UART 收发方向各保存一个文件。BLE 按特征和方向分别拼接原始特征值。

```powershell
python .\decode_capture.py --link uart .\scratch\bike-tx.bin
python .\decode_capture.py --link ble .\scratch\ble-business.bin
```
