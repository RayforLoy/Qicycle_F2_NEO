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
| `0xFF000`、`0xFE000` | Nordic DFU v1 设置页和备份，两页在原始镜像中逐字节一致 |

SoftDevice 识别依据见 [Nordic Bootloader Information](https://docs.nordicsemi.com/r/bundle/nrf5_sdk_v15.2.0/page/group_nrf_bootloader_info.html) 和 [Nordic S140 发布说明](https://devzone.nordicsemi.com/cfs-file/__key/support-attachments/beef5d1b77644c448dabff31668f3a47-6f0f91ffb34b4a8b9decf66384ca75db/s140_5F00_nrf52_5F00_6.1.1_5F00_release_2D00_notes.pdf#page=4)。

### Bootloader 应用校验

设置页偏移 `0x18`、`0x1C`、`0x20` 分别记录主应用长度 `0x20644`、CRC-32 `D8F8F485` 和有效应用标志 `1`。`0xF4910` 从 SoftDevice 信息定位应用区 `0x26000`。在要求校验应用内容时，`0xF48DC` 对 `0x26000–0x46643` 调用 `0xF381C` 计算 CRC-32。备用应用内容从 `0x47000` 开始，设置页中的 `bank_1.code=0` 表示当前无待启用的第二个应用。[Nordic DFU v1 设置结构](https://docs.nordicsemi.com/r/bundle/nrf5_sdk_v15.0.0/page/structnrf_dfu_settings_t.html)

`0xF3858` 检查设置页首字的 CRC-32，其覆盖偏移 `0x04–0x5B`。当两份设置均通过 CRC 时，`0xF4EE8` 还比较 `0x04–0x57` 和 `0x5C–0x15B`。用原 Thumb 指令仿真验证了三种情况。两份设置一致时，主应用通过校验。主设置有效但与同样有效的备份不一致时，Bootloader 选用备份。若备份仍保存旧应用的 CRC，这会导致修改后的应用校验失败。主设置的 CRC 损坏而备份有效时，也会选用备份。存储初始化和写回在外设边界截获。

[`inspect_boot_image.py`](../inspect_boot_image.py) 可读取 1 MiB SWD 镜像，检查两份设置、所选设置页及应用 CRC，并比较备用区字节。首次备份与测试后双读的备份都通过校验。

```powershell
python .\inspect_boot_image.py .\backups\f2-original-20261201-152225\flash.read1.bin
```

## 仪表 BLE OTA

原厂应用的 `FE59` 提供无绑定 Buttonless DFU 特征 `8EC90003-F315-4F60-9FB8-838830DAEA50`。独立台架启用指示后写入进入请求，收到 `20 01 01`，随后能连接 `DfuTarg`。引导服务的 `8EC90001` 接收控制请求并发通知，`8EC90002` 接收数据。实机 `SELECT` 返回的命令对象和数据对象容量分别为 256 和 4096 字节，初始偏移均为零。此版本的数据对象回复末字为 `0x00047000`，与备用区地址一致。[Nordic Buttonless DFU](https://docs.nordicsemi.com/r/bundle/nrf5_sdk_v17.1.1/page/service_dfu.html)

台架向命令对象传入 59 字节应用元数据，并读取对象 CRC 确认完整到达。执行校验返回 `60 04 0B 08`，对应缺少签名。该测试只传初始化对象，应用、引导设置和 FDS 复读一致。原始记录在本机 `scratch/f2-native-dfu-20261201-193001/`。[Nordic DFU 错误码](https://docs.nordicsemi.com/r/bundle/nrf5_sdk_v15.0.0/page/group_nrf_dfu_rescodes.html)

该 Bootloader 从 `0xF7A88` 导入 P‑256 信任公钥，应用 DFU 的硬件版本检查在 `0xF52F8`，值为 52。原 Thumb 仿真以主机 SHA‑256 和 P‑256 运算模拟 CryptoCell。临时所有者密钥签名的应用元数据在原厂公钥下被拒绝，换成该所有者的公钥后被接受，备用区起点为 `0x47000`，数据长度与候选一致。破坏签名后再次被拒绝。[Nordic 签名验证](https://docs.nordicsemi.com/r/bundle/nrf5_sdk_v15.0.0/page/lib_bootloader_dfu_validation.html)

`prepare_f2_release.py` 导出仅含应用区的 `application.hex`。Nordic nRF Util 已用临时测试密钥、版本 256、硬件版本 52 和 S140 FWID `0x00AE` 生成签名包。取出的应用数据与导出文件逐字节相同，142 字节签名命令通过安装对应公钥的 Bootloader 仿真。后续 OTA 需使用与仪表上信任公钥对应的私钥。[Nordic OTA 打包工具](https://docs.nordicsemi.com/r/bundle/nrfutil/page/nrfutil-nrf5sdk-tools/nrfutil-nrf5sdk-tools-pkg.html/basic-usage)

[`prepare_owner_dfu.py`](../prepare_owner_dfu.py) 接收 P‑256 公钥并导出 `0xF7000` 的候选页、原厂回退页及校验清单。离线读回验证改动只落在 64 字节公钥范围。工具只生成文件。

### 首次签名安装

2026-12-01 经授权完成一次 SWD 信任公钥部署。目标页由 nRF52840 NVMC 写入，整片读回比对仅有 64 字节公钥发生变化，UICR 与写入前一致。随后，原厂 Bootloader 通过 BLE 接受所有者签名的应用版本 256，逐块校验并接收全部 134,100 字节。应用区读回与签名包逐字节一致，CRC 为 `AA703B6B`，FDS 与升级前一致。常规复位后记录到一次开机脉冲，`8D` 状态与 RTC 可再次读回。应用进入 `DfuTarg` 时使用 FICR 默认 BLE 地址加一，原厂应用使用另一地址。更新脚本依据原始备份和同一设备的 FICR 识别两个阶段。[Nordic NVMC](https://docs.nordicsemi.com/r/bundle/ps_nrf52840/page/nvmc.html)

本机 `scratch/f2-owner-install-20261201-194302/` 包含写入前备份、所有者与原厂公钥页、`recovery-256.zip` 及所有者签名的原厂应用回退包 `factory-application-rollback-257.zip`。回退包对应当前版本 256，内容与原厂应用一致，已通过更新后 Bootloader 的签名仿真。实机保持恢复版。

OTA 完成后，仅通过 BLE 将 RTC 按香港时间校准并读回，切换并恢复灯光请求状态，重新读取车身 `0003` 容量 `120`。真实控制器及 BMS 的联车验证仍待进行。结果保存在同目录 `ota-readback.json` 和 `ble-only-service.json`。

### 停车唤醒修复 257

2026-12-02 经仪表 `FE59` 安装 257。签名初始化包被接受，Bootloader 的分块偏移和 CRC 校验通过，共 134,100 字节，应用 CRC 为 `E22CFE55`。与此前实机读回的 256 应用逐字节比较，唯一变化位于 `0x2B831`。安装后自动重启并经 BLE 读到 `telemetry_seen=3`、`uart_timeout_flags=0`，静止车速为 `0`，BMS 电量为 `66%`。257 的签名包、传输记录和恢复 256 应用内容的签名回退包 `prior-recovery-258.zip` 位于本机 `scratch/f2-parking-257-20261202-120906/`。[停车逻辑](vehicle-control.md#息屏与关机)

### 后续 OTA

所有者私钥加密保存在本机 `%LOCALAPPDATA%\QicycleF2Neo\dfu-owner\owner-private.dpapi`，由当前 Windows 账户解锁。导出新应用后，用 [`sign_f2_release.ps1`](../sign_f2_release.ps1) 和安装了 `nrf5sdk-tools` 的 nRF Util 生成更高版本的签名包。用 [`install_f2_ota.py`](../install_f2_ota.py) 通过 BLE 安装。每个新包使用新的记录文件。传输中断时，同一个包和同一个记录文件用于续传。

```powershell
$flash = '.\backups\f2-original-20261201-152225\flash.read1.bin'
$ficr = '.\backups\f2-original-20261201-152225\ficr.read1.bin'
$kit = (Resolve-Path .\scratch\nordic-dfu-tools).Path
$env:NRFUTIL_HOME = Join-Path $kit 'runtime'
.\sign_f2_release.ps1 -ApplicationHex .\scratch\release\application.hex -Version 259 -Output .\scratch\release\recovery-259.zip -NrfUtil (Join-Path $kit 'nrfutil.exe')
python .\install_f2_ota.py --flash $flash --ficr $ficr --package .\scratch\release\recovery-259.zip --journal .\scratch\release\ota-259.json
```

## BLE 广播

- `0x2791C` 是主程序启动期间调用的 BLE 初始化函数。`0x31BA4` 以 SVC `0x7C` 设置两个字节的 GAP 名字，`0x31BF4` 处为 `F2`。
- `0x27700` 配置广告，启用完整设备名，厂商数据 ID 为 `0x0352`，载荷为 10 字节。
- 启动时安排约 200 ms 周期任务。回调 `0x2B88C` 在状态满足时进入 `0x279B0`，等待状态期间还有计数到 15 后尝试广播的路径。`0x288A8` 和 `0x288BA` 通过 SVC `0x72`、`0x73` 分别配置并启动广告。此路径由固件自动执行。
- Windows BLE 扫描收到 `F2`，厂商 ID 和数据长度均与镜像一致。WinRT 将广告标记为可连接。
- 串口工厂命令 `AT^BLE` 的裸命令返回 `PASS`，查询返回固定值 `AABBCCDDEEFF`。参数分支则调用持久地址配置路径。仪表的广播由应用启动路径控制。[串口工厂模式](transport.md#串口工厂模式)

SVC 编号见 [Nordic S140 6.1.0 GAP API](https://docs.nordicsemi.com/r/bundle/s140_v6.1.0_api/page/group_b_l_e_g_a_p_e_n_u_m_e_r_a_t_i_o_n_s.html)。

### 独立供电时的连接窗口

仪表与控制器分离时，一次软重启后，在业务通知订阅成功前观察到约六秒一次的复位，GATT 在订阅过程中曾断开。下次扫描匹配到 `F2` 后，先启用 `0004` 通知再读取 SWD，成功完成启动。LCD 和串口随后持续运行，BLE 断开后仍可再次连接。

`0x2B88C` 在未设置启动标志时每隔 15 次回调调用 `0x279B0`，约三秒一次。`0x288A8` 每次都以非空广播参数调用 `sd_ble_gap_adv_set_configure`。按 Nordic API，这在同一个广播集仍启用时会返回 `NRF_ERROR_INVALID_STATE`。在原固件台架上经 SWD 硬件断点读到，周期计数 `16` 时首次配置和启动的 SVC 均返回 `0`。周期计数 `31` 时再次配置返回 `8`，原固件带着同值进入 `0x27B40`。指令仿真沿用这一返回值，经 `0x27AE4` 写入 `AIRCR` 触发复位。本地记录为 `scratch/f2-advertising-svc-20261201-164826.json`。[Nordic S140 GAP 函数说明](https://docs.nordicsemi.com/r/bundle/s140_v6.0.0_api/page/group_b_l_e_g_a_p_f_u_n_c_t_i_o_n_s.html)

离线候选镜像将 `0x288AA` 起的 8 字节替换为 `08 28 10 D0 00 B1 5C E7`，只在配置广告的 SVC 返回 `NRF_ERROR_INVALID_STATE` 时跳到该函数的成功返回。仿真中首次配置和广播正常，第 30 次回调的重复配置不复位，第 45 次回调在可重新配置时能启动广播。其他配置错误、广播启动失败、模块尚未初始化的错误仍走原处理。两份设置页更新为同一个应用 CRC `DEBCD94E`，原 Bootloader 的 CRC 路径通过。完整候选镜像保存在本机 `scratch/f2-advertising-candidate.bin`，持久刷写尚待验证。

台架用 Cortex-M4 FPB 将两条取指地址对应的机器字临时映射至候选内容。BLE 运行期间无断点停核。未订阅时周期计数经过 `15`、`30`、`45`、`60`。约 13 秒后连接 `F2`，订阅 `0004` 并收到 CRC 正确的 `01 22` 设备信息回复。周期计数推进到 `75`，启动和 LCD 初始化标志均置位。撤销重映射后，独立 SWD 读回确认应用页 `0x28000` 和两份 Bootloader 设置页与备份逐字节一致，硬件断点比较器已清除。实测记录位于本机 `scratch/f2-advertising-remap-20261201-165126.json`。[Arm Cortex-M4 FPB 参考](https://documentation-service.arm.com/static/5fce431be167456a35b36ade#page=82)

### 实测 GATT

Windows WinRT 枚举出标准 GAP `1800`、GATT `1801`、设备信息 `180A`、Nordic DFU `FE59` 和应用服务 `aa210001-2a75-43c8-9d6f-d757468c80e9`。应用 UUID 基址位于 Flash `0x3CAE0`，在 `0x29358` 有引用。全量特征枚举两次未完成，单独查询应用服务后成功取得以下结果。此次连接只做了服务和特征发现。

| 应用特征 UUID | GATT 属性 |
| --- | --- |
| `aa210002-2a75-43c8-9d6f-d757468c80e9` | Write、Indicate |
| `aa210003-2a75-43c8-9d6f-d757468c80e9` | Write、Notify |
| `aa210004-2a75-43c8-9d6f-d757468c80e9` | Write、Notify |

## 刹车诊断

逐字节 UART 仿真确认，启动标志 `0x20003214=1` 时，原固件在 `0x2BF02` 清掉控制器缓存中的 `0x1B`。串口收到带正确 CRC 的 `01 → 00 → 01` 三帧后，两项诊断仍等待输入。诊断入口只设置诊断标志，保留现有启动状态。整车复核时需同时观察 `0x1B` 的线束原值、诊断进度及两支刹把的对应关系。[控制器缓存记录](vehicle-telemetry.md#uart-遥测回包)

合并候选在 `0x2BF02` 清除缓存之前，仅在诊断活动期间保存原始刹车样本的分类。`0x2ABDA`、`0x2ACBC` 调用新例程读取该值。有效 `00` 和 `01` 仍分别表示释放和按下，其余值不推进诊断。合并镜像的逐字节 UART 仿真通过两项诊断，随后按原流程自动退出。实测目标仍是确认两个刹把各自产生的线束数据。普通模式缓存的 31 字节、BLE 查询里的 `0x1B` 和 `0x0F` 控制规则均已用原版对照验证。

### 独立台架对照

仪表接 12 V 和原装屏幕，车身控制器和 BMS 未接入。调试代码通过原仪表的 `0x2C090` 建立 `02/24` 请求，再使用 `0x27B9E` 和 `0x2CDDC` 逐字节向软件 RX FIFO 回放五条合成应答。SLIP 解码、CRC、事务匹配、缓存处理和界面均由实机执行。第二轮用 FPB 临时重映射启用与合并候选相同的刹车逻辑。

| 合成应答的 `0x1B` | 原版诊断 | 临时启用候选的诊断 |
| --- | --- | --- |
| `01` | 等待第 1 项 | 第 1 项通过，等待释放 |
| `00`，CRC 错误 | 等待第 1 项 | 保持等待释放 |
| `02`，CRC 正确 | 等待第 1 项 | 保持等待释放 |
| `00`，CRC 正确 | 等待第 1 项 | 确认释放，等待再次按下 |
| `01` | 等待第 1 项 | 第 2 项通过，随后自动退出 |

两轮各消费 190 个接收字节，在候选画面中分别读到第一项及两项通过的提示。原版和候选的常规刹车缓存 `0x2000499A` 始终为 `00`。采集记录及三张帧缓冲保存在本机 `scratch/f2-brake-ab-20261201-173609/`。该对照验证了从接收 FIFO 到 LCD 的路径。两支实体刹把分别输出哪些值、线束信号电平及实际灯光动作仍需整车验证。

撤销临时映射并重启后，SWD 双读确认应用仍通过原版 CRC `D8F8F485`，程序、启动设置页、FICR 和 UICR 与前一次完整转储逐字节一致。两次转储之间只有 FDS 页 `0xE8000` 发生变化，记录新增一条控制器和 BMS 缺少应答时的 `0x3000` 故障并更新对应索引，443 条骑行记录一致。复核转储位于同一采集目录的 `readback/`。[故障码条件](vehicle-telemetry.md#故障码与电量画面)

### 按键入口

仪表按键初始化后，依次短按 **`+ − − + + + − − − −`**，从第一次按 `+` 起在约 8 秒内完成。接 12 V 和屏幕的台架已确认能进入诊断，SWD 读到诊断状态和文字画面。用户在另一台车上实测确认长按电源键可退出。[台架记录](display.md#台架验证)

- 应用启动初始化解压缩 `0x46554` 起的 Flash 数据，写到 `0x20003068`，长度 `0x3F8`。其中 `0x20003324` 的十字节模式为 `19 18 18 19 19 19 18 18 18 18`（十六进制）。
- `0x2985A` 在按下事件调用 `0x29738` 比对序列。错误按键重置进度，可用作新序列首键。`0x2976C` 在首键记下 RTC2 计数，`0x2974A` 在累计达到 `0x1F40`（8000 个计数）时重置，`0x297AC` 要求十个按下事件。`0x38F7C` 将 RTC2 预分频设置为 `32`，标称窗口约 8.06 秒。仿真将首键放在开机约一分钟后，末键距首键 7999 个计数时成功，8000 时重置。[Nordic nRF52840 RTC 规格](https://docs-be.nordicsemi.com/bundle/nRF52-Series-PS/raw/resource/enus/nRF52840_PS_v1.1.pdf#page=364)
- `0x297E4` 将 `0x18` 的短按映射到降档事件 `2`，将 `0x19` 的短按映射到升档事件 `1`。`0x2A3FE` 和 `0x2A426` 分别验证降档和升档方向。
- 序列匹配后，`0x297BA` 调用 `0x2AAF4`，置刹车测试状态并将测试提示交给文本渲染路径。`0x2AB98` 在控制器 `02/24` 遥测载荷的同一字节 `0x1B` 上等待 `01 → 00 → 01`，分别通过第 1 项、确认释放、通过第 2 项。仿真中持续 `01` 只通过第 1 项，完成第 2 项后再经过 22 次调用清除诊断状态。
