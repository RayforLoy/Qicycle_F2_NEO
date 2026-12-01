# F2 工程版 BLE 广播与刹车测试入口

2026-12-01，基于 README 中 SHA-256 对应的 Flash 镜像。下列地址均为 MCU Flash 或 RAM 地址。

## 固件布局

| 地址 | 证据 |
| --- | --- |
| `0x00000` | MBR 向量表 |
| `0x01000` | SoftDevice 向量表 |
| `0x03004` | SoftDevice magic `0x51B1E5DB`，下一字为 `0x26000`，FWID 为 `0x00AE`，对应 S140 6.1.0 |
| `0x26000` | 应用向量表，复位入口 `0x263C4` |
| `0x47000` | 与 `0x26000` 起的 33 个 Flash 页逐页一致，向量仍指向 `0x26000` 区域 |
| `0xF1000` | Bootloader 向量表，UICR `0x10001014` 指向此处。引导程序含 `DfuTarg` 字样 |

SoftDevice 识别依据见 [Nordic Bootloader Information](https://docs.nordicsemi.com/r/bundle/nrf5_sdk_v15.2.0/page/group_nrf_bootloader_info.html) 和 [Nordic S140 发布说明](https://devzone.nordicsemi.com/cfs-file/__key/support-attachments/beef5d1b77644c448dabff31668f3a47-6f0f91ffb34b4a8b9decf66384ca75db/s140_5F00_nrf52_5F00_6.1.1_5F00_release_2D00_notes.pdf#page=4)。

## BLE 广播

- `0x2791C` 是主程序启动期间调用的 BLE 初始化函数。`0x31BA4` 以 SVC `0x7C` 设置两个字节的 GAP 名字，`0x31BF4` 处为 `F2`。
- `0x27700` 配置广告，启用完整设备名，厂商数据 ID 为 `0x0352`，载荷为 10 字节。
- 启动时安排约 200 ms 周期任务。回调 `0x2B88C` 在状态满足时进入 `0x279B0`，等待状态期间还有计数到 15 后尝试广播的路径。`0x288A8` 和 `0x288BA` 通过 SVC `0x72`、`0x73` 分别配置并启动广告。此路径由固件自动执行。
- Windows BLE 扫描收到 `F2`，厂商 ID 和数据长度均与镜像一致。WinRT 将广告标记为可连接。
- `AT^BLE` 在 `0x3D1DC` 的命令表，处理器位于 `0x2F354`。参数分支解析六字节蓝牙地址，并调用持久配置写入路径。

SVC 编号见 [Nordic S140 6.1.0 GAP API](https://docs.nordicsemi.com/r/bundle/s140_v6.1.0_api/page/group_b_l_e_g_a_p_e_n_u_m_e_r_a_t_i_o_n_s.html)。

### 独立供电时的连接窗口

仪表与控制器分离时，一次软重启后，在业务通知订阅成功前观察到约六秒一次的复位，GATT 在订阅过程中曾断开。下次扫描匹配到 `F2` 后，先启用 `0004` 通知再读取 SWD，成功完成启动。LCD 和串口随后持续运行，BLE 断开后仍可再次连接。

`0x2B88C` 在未设置启动标志时每隔 15 次回调调用 `0x279B0`，约三秒一次。`0x288A8` 每次都以非空广播参数调用 `sd_ble_gap_adv_set_configure`。按 Nordic API，这在同一个广播集仍启用时会返回 `NRF_ERROR_INVALID_STATE`。指令仿真用该返回值验证了第 30 次回调会通过 `0x27B40` 和 `0x27AE4` 写入 `AIRCR` 发出系统复位。第 16 次回调前设置启动标志的对照中，第二次广播配置和复位都没有发生。该机制与台架现象吻合，样机当时的 SVC 返回值尚未直接捕获。[Nordic S140 GAP 函数说明](https://docs.nordicsemi.com/r/bundle/s140_v6.0.0_api/page/group_b_l_e_g_a_p_f_u_n_c_t_i_o_n_s.html)

### 实测 GATT

Windows WinRT 枚举出标准 GAP `1800`、GATT `1801`、设备信息 `180A`、Nordic DFU `FE59` 和应用服务 `aa210001-2a75-43c8-9d6f-d757468c80e9`。应用 UUID 基址位于 Flash `0x3CAE0`，在 `0x29358` 有引用。全量特征枚举两次未完成，单独查询应用服务后成功取得以下结果。此次连接只做了服务和特征发现。

| 应用特征 UUID | GATT 属性 |
| --- | --- |
| `aa210002-2a75-43c8-9d6f-d757468c80e9` | Write、Indicate |
| `aa210003-2a75-43c8-9d6f-d757468c80e9` | Write、Notify |
| `aa210004-2a75-43c8-9d6f-d757468c80e9` | Write、Notify |

## 刹车诊断

仪表按键初始化后，依次短按 **`+ − − + + + − − − −`**，从第一次按 `+` 起在约 8 秒内完成。接 12 V 和屏幕的台架已确认能进入诊断，SWD 读到诊断状态和文字画面。用户在另一台车上实测确认长按电源键可退出。两项诊断与实际刹把的对应关系待整车核对。[台架记录](display.md#台架验证)

- 应用启动初始化解压缩 `0x46554` 起的 Flash 数据，写到 `0x20003068`，长度 `0x3F8`。其中 `0x20003324` 的十字节模式为 `19 18 18 19 19 19 18 18 18 18`（十六进制）。
- `0x2985A` 在按下事件调用 `0x29738` 比对序列。错误按键重置进度，可用作新序列首键。`0x2976C` 在首键记下 RTC2 计数，`0x2974A` 在累计达到 `0x1F40`（8000 个计数）时重置，`0x297AC` 要求十个按下事件。`0x38F7C` 将 RTC2 预分频设置为 `32`，标称窗口约 8.06 秒。仿真将首键放在开机约一分钟后，末键距首键 7999 个计数时成功，8000 时重置。[Nordic nRF52840 RTC 规格](https://docs-be.nordicsemi.com/bundle/nRF52-Series-PS/raw/resource/enus/nRF52840_PS_v1.1.pdf#page=364)
- `0x297E4` 将 `0x18` 的短按映射到降档事件 `2`，将 `0x19` 的短按映射到升档事件 `1`。`0x2A3FE` 和 `0x2A426` 分别验证降档和升档方向。
- 序列匹配后，`0x297BA` 调用 `0x2AAF4`，置刹车测试状态并将测试提示交给文本渲染路径。`0x2AB98` 在控制器 `02/24` 遥测载荷的同一字节 `0x1B` 上等待 `01 → 00 → 01`，分别通过第 1 项、确认释放、通过第 2 项。仿真中持续 `01` 只通过第 1 项，完成第 2 项后再经过 22 次调用清除诊断状态。每项对应的实际刹把待实车核对。
