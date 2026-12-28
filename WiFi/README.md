# WiFi 守护流程

守护程序在 Windows 上监测指定的无线网卡，默认使用 `WLAN` 连接 `ZJUWLAN-Secure`。它会在确认断线或国内网络持续不可用后尝试重连，并可将网卡的 IPv4 发给 [RDP 客户端](../RDP/RDP.py)。

[检测频率](#检测频率) · [窗口示例](#对照控制台看状态) · [故障排查](#故障排查) · [本地日志](#查看本地日志) · [流程图](#整体运行流程图) · [测试](#代码与测试)

## 启动与配置

1. 先在 Windows 中手动连接一次目标 WiFi。在仓库根目录打开 PowerShell，用启动器将要使用的 Python 安装[依赖](requirements.txt)，检查 `curl.exe` 和网卡名称。

   ```powershell
   python -m pip install -r WiFi/requirements.txt
   Get-Command curl.exe
   netsh wlan show interfaces
   ```

2. 在[主程序](ZJUWLAN-Secure.py)中核对 `WIFI_INTERFACE` 和 `WIFI_NAME`。默认启用 IPv4 邮件通知。只需本机守护时，可将 `MONITOR_IPV4` 设为 `False`，跳过下一步。
3. 首次配置邮件时，将 [settings.example.json](settings.example.json) 复制为同目录下的 `settings.local.json`。在本地副本中填好空值，核对发件账号、SMTP 授权码、收件地址、服务器、端口和主题，确保收发两端的[邮件设置匹配](../README.md#核对邮件设置)。本地文件以明文保存凭据，请勿将凭据写入示例文件或脚本。
4. 在仓库根目录运行 `python WiFi/ZJUWLAN-Secure.py`。若缺少 `WiFi/ZJUWLAN-Secure.xml`，程序会尝试导出 Windows 已保存的目标网络配置。若导出失败，请确认 Windows 能手动连上该网络。导出的配置可能包含敏感信息，请妥善保管。
5. 程序会在缺少启动器时生成 `WiFi/ZJUWLAN-Secure.bat`，以后可双击启动。如需登录后自动运行，按 `Win + R` 打开 `shell:startup`，将启动器复制进去。移动脚本或更换 Python 后，请同步更新启动器及副本中的 `PYTHON_PATH` 和 `SCRIPT_PATH` 两个绝对路径。

在窗口中按 `Ctrl + C` 可停止守护。更新代码后，先关闭旧实例，再启动新版。

## 检测频率

| 检查项目 | 默认周期 | 首次运行与跳过条件 | 配置项 |
| --- | --- | --- | --- |
| WiFi 状态、网卡地址、国内连通性 | 10 秒 | 启动即查。每轮先读无线状态和地址，已连目标且有可用地址才测国内 | `CHECK_INTERVAL` |
| 国外连通性 | 60 秒 | 首次具备探测条件时执行。到期后与国内并行，断网期间跳过，恢复后补测到期项 | `FOREIGN_CHECK_INTERVAL` |
| MSI 动态 UDP 端口 | 60 秒 | 首轮即采样，WiFi 断开、状态未知或无地址时仍检查 | `MSI_UDP_CHECK_INTERVAL` |

以上周期由[主程序](ZJUWLAN-Secure.py)控制。常规检测按每轮开始时间计时，只等待余下的时间，超时则直接进入下一轮。每分钟的任务在到期后的首个适用轮次执行。Clash 自身的节点测速由 [Clash 配置](../Clash/auto-select.js)单独控制。

### 估算请求量

全天双栈在线时，国内每天约检测 8,640 轮，国外约 1,440 轮。若每个协议只请求一次首选站点，分别约为 **17,280 次** 和 **2,880 次**请求。仅有一种可用协议时，请求数减半。备用请求和故障复测会增加请求数。

估算某条线路的月用量时，可用每天经过这条线路的请求数乘以单次平均收发字节数，再乘以天数。实际计费取决于分流、代理开销和服务商的统计方式。查询无线状态、读取网卡地址和统计本机端口都不发起 HTTP 请求。Clash 节点测速需[单独估算](../README.md#clash-自动选择)。

## 对照控制台看状态

**有新记录或事件才刷新。** 通常每 10 秒增加一条记录。重连、地址变化、端口告警等事件会及时显示。建议窗口使用 **120 列、30 行**，可查看最近 25 条记录。至少 83 列、6 行时显示浅灰色虚线外框。窗口变窄时会依次简化布局，优先保留数据。

以下是 120 列、10 行窗口中的模拟记录，已省略颜色。抬头中的实际 IP 地址显示为绿色，缺失时显示 `-`。`>` 标记最新记录，底部显示最近一次事件。

```text
+-- ZJUWLAN-Secure · WiFi 守护 -- -- -- -- -- -- -- -- -- -- -- 正常 -- -- -- -- -- -- -- -- -- -- -- 运行 02:13:25 --+
| 网卡 WLAN                    IPv4 192.0.2.35                    IPv6 2001:db8::35                    UDP 容量 16384 |
| 时间         状态    信号    地址族  |  国内v4   国内v6  |  国外v4   国外v6  |  总耗时   未连  |  MSI UDP      占比 |
+-- -- -- -- -- -- -- -- -- -- -- -- --+-- -- -- -- -- -- -+-- -- -- -- -- -- -+-- -- -- -- -- --+-- -- -- -- -- -- --+
|  13:07:54    断开       -         -  |       -        -  |       -        -  |      51    1/2  |        -         - |
|  13:08:04    异常     87%         -  |       -        -  |       -        -  |      56    0/2  |        -         - |
|  13:08:14    异常     88%      双栈  |      24        ×  |     191      210  |     621    0/2  |        -         - |
|  13:08:24    正常     89%      双栈  |      22       27  |       -        -  |      84    0/2  |        -         - |
| >13:08:34    正常     88%      双栈  |      23       26  |       -        -  |      82    0/2  |       32     0.20% |
+-- 最近 5 条  延迟单位 ms  × 失败  - 未测 -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- - 13:08:24 国内 IPv6 已恢复 --+
```

- **断开**（红色）表示明确断开或连接了其他 WiFi。只有这种状态增加「未连」计数。示例中 `13:08:04` 已连回目标，但还没拿到可用地址，因此计数归零，状态为「异常」。
- **异常**（黄色）也可能是无线状态未知或部分探测失败。`13:08:14` 国内 IPv6 显示 `×`，IPv4 已通过，因此无需重连。`13:08:24` 实测 IPv6 通过后才提示恢复。
- **正常**（绿色）表示至少测了一项且本轮已测项目全部通过。`-` 表示未测，不沿用上次结果。示例中只有 `13:08:34` 采样 MSI，占用 32 个端口。抬头显示最近 25 条记录中最新的端口池容量。

探测列和总耗时的单位为毫秒。总耗时从查询 WLAN 算到本轮联网探测结束，包含并行等待时间。探测结果按整数毫秒着色，100 以内为绿色，101–250 为青色，251–500 为黄色，超过 500 为红色。**红色数字表示成功但较慢，红色 `×` 表示失败。**

## 故障排查

### 没有地址或探测失败

- **无线状态未知**时，先用 `netsh wlan show interfaces` 核对网卡名称、SSID 和连接状态。查询超时、切换网络或信息不足都会导致状态未知。
- **缺少某种地址**时，程序只测可用的协议。IPv4 接受校园网私有地址，排除 `169.254.*` 等链路本地地址。IPv6 优先选择稳定的全局单播地址。Windows 接口查询出错时，程序改用 `psutil` 查同名网卡，网关和 DNS 标为未确认。
- **探测失败**时，查看日志中的 DNS、超时、HTTP 状态码或正文错误。到期的国内外 IPv4、IPv6 探测并行执行，共用 **3 秒**。每项以首个返回 HTTP `204` 且正文为空的站点为准。首选站点明确失败或 500 毫秒内未通过时，启动备用请求。

| 探测 | 首选 | 备用 | 代理 |
| --- | --- | --- | --- |
| 国内 | 华为 | IPv4 同时尝试小米和 vivo，IPv6 尝试 vivo | 跳过显式 HTTP 代理 |
| 国外 | [YouTube](https://www.youtube.com/generate_204) | [Google](https://www.google.com/generate_204) | 沿用 `curl.exe` 环境代理设置 |

两组请求都可能经过 Clash TUN。通过只说明相应站点可访问。使用代理时，实际出口协议可能与探测列标注的协议不同。

### 何时自动重连

两类故障独立计数，默认阈值为连续两轮（`FAIL_THRESHOLD = 2`）。「未连」显示在表格中，国内失败次数显示在事件栏和日志中。

| 触发条件 | 第二轮后立即复查 | 确认后的处理 |
| --- | --- | --- |
| 连续两轮明确断开或连到其他 WiFi | 再查 WLAN，仍未连目标 | 尝试导入配置，请求连接目标网络 |
| 同一接入点和同一组地址下，连续两轮国内可测协议全部失败 | 核对 BSSID、IPv4、IPv6，复测国内，仍全部失败 | 导入配置成功且再次确认连接未变，才断开指定网卡并请求重连 |

> 主动断开 WLAN 可能中断当前远程桌面会话。国内任一协议通过、无可用地址、缺少结果或某个可用协议的请求均未启动时，均不判定为国内全失败。国外结果不参与重连判断。

持续故障发生后，第二轮检查通常在 10–20 秒内开始，另需加上检查与复查耗时。无线状态未知会清零未连计数，接入点或地址变化会让国内失败重新计数。发出连接命令后，即使命令报错，也从命令结束起等待 10 秒（`RECONNECT_DELAY`），再检查实际连接状态。

### 没收到 IPv4 通知

启用 `MONITOR_IPV4` 后，只有本轮至少一项国内或国外探测通过，且 WLAN 有有效 IPv4 时，才会尝试通知。仅 IPv6 探测通过也可以触发通知，邮件中仍只发送 IPv4。

首次满足条件或 IPv4 与上次成功通知的地址不同时发信。断网期间多次变更只通知恢复时的地址。发送失败会在后续满足条件时重试，重连后地址未变则不重复发信。普通重启后会重新通知，原地换版时可通过一次性环境变量 `WIFI_GUARDIAN_NOTIFIED_IPV4` 传入已通知的地址。

检查当天日志里的 `[邮件]` 记录。若提示发送失败，核对 `WiFi/settings.local.json` 中的 `SMTP_SERVER`、`SMTP_PORT` 和 `SENDER_AUTH_CODE`。若提示已发送，先检查收件箱和垃圾邮件，再核对 `RDP/settings.local.json` 中的 POP3 账号、发件人和主题筛选条件。

### MSI 端口超限与管理员权限

[端口监测模块](msi_udp.py)按进程统计 `MSI.CentralServer.exe` 占用的不同 IPv4 动态 UDP 本地端口，只看占用最高的单个实例。端口池容量从 Windows 读取，正常每 5 分钟刷新。默认阈值 `MSI_UDP_THRESHOLD = 80` 表示 **80%**，例如端口池有 16,384 个端口时，达到 13,108 个就会触发处理。

1. 本轮先显示采样结果，再后台复核安装路径、PID、创建时间和占用率。采样失败时跳过清理。只有确认同一实例仍超限，才尝试结束该进程。
2. 先使用当前权限。若 Windows 拒绝访问，仅清理辅助程序通过 `runas` 请求管理员权限，可能弹出 UAC 提示。取消授权、清理失败或确认原进程退出的结果可在日志中查看。
3. 同一实例持续超限期间只请求一次。若曾取消授权，不会每分钟重复弹窗。采样降到阈值以下后再次超限，或新实例超限，可重新触发。

清理可能暂时影响 MSI 设备管理功能。程序不会重启 MSI 主服务或改动网络设置。端口占用不影响 WiFi 重连和邮件判断。

## 查看本地日志

在仓库根目录打开 PowerShell，查看今天最近 20 行记录。

```powershell
$day = Get-Date -Format 'yyyy-MM-dd'
Get-Content -LiteralPath ".\WiFi\logs\wifi-$day.log" -Encoding utf8 -Tail 20
```

程序按本地日期向 `WiFi/logs/wifi-YYYY-MM-DD.log` 追加 UTF-8 纯文本。首次写入和跨日后首次写入时，只清理同目录中符合该命名规则的过期日志，保留**当天和前 6 个自然日**。写入失败时守护仍会继续运行。重定向控制台输出也会得到纯文本，不影响独立日志。

按每 10 秒一条、每条约 150–200 字节估算，每天约 8,640 条，七天常规记录约占 **9–12 MB** 磁盘空间。异常和事件会增加日志量。日志含本机地址等信息，[根目录的 Git 忽略规则](../.gitignore)已排除日志目录，对外分享前请脱敏。

## 整体运行流程图

同一颜色表示同一阶段。虚线表示后台清理，主循环无需等待清理结束。

```mermaid
flowchart TD
    Start([启动并检查运行环境与配置])
    Start -->|立即检查| Wifi["<b>第一阶段 · 无线状态</b><br/>SSID、BSSID、信号强度"]
    Wifi --> Address["<b>第二阶段 · 地址检测</b><br/>IPv4、IPv6、网关和 DNS"]
    Address --> Target{"WLAN 状态？"}
    Target -->|断开或连到其他 WiFi| Miss["未连计数加一"]
    Target -->|状态未知| Unknown["未连计数清零"]
    Target -->|已连目标，计数清零| Available{"有可用地址？"}
    Miss --> Skip["跳过外网探测"]
    Unknown --> Skip
    Available -->|无| Skip
    Available -->|有| Due["按可用协议族并行探测<br/>共用 3 秒"]
    Due -->|每轮| Domestic["<b>第三阶段 · 国内连通性</b><br/>IPv4 / IPv6 耗时与异常"]
    Due -->|首次或已满 60 秒| Abroad["<b>第四阶段 · 国外连通性</b><br/>IPv4 / IPv6 耗时与异常"]
    Domestic --> UdpDue{"首轮或距上次端口采样<br/>已满 60 秒？"}
    Abroad --> UdpDue
    Skip --> UdpDue
    UdpDue -->|是| Ports["<b>第五阶段 · UDP 占用</b><br/>端口容量、占用量和比例"]
    UdpDue -->|否| Output
    Ports --> Output["有联网探测、端口采样、异常或状态变化时<br/>刷新最近 25 条记录并写入日志"]
    Output -.->|本轮 MSI 采样达到 80%| Cleanup["后台复核进程与占用<br/>仍超限时按需清理"]
    Output --> Mail["本轮任一联网探测通过时<br/>按需发送 IPv4 邮件"]
    Mail --> Action{"是否需要复查？"}
    Action -->|连续两轮未连目标 WiFi| Verify{"复查仍明确<br/>未连目标？"}
    Action -->|连续两次国内探测全失败| Confirm{"连接未变且<br/>国内复测全失败？"}
    Verify -->|是| Import["导入 WiFi 配置"]
    Confirm -->|是| Safe{"导入配置成功且<br/>连接仍未变？"}
    Safe -->|是| Drop["断开指定 WLAN"]
    Import --> Reconnect["请求连接目标 WiFi"]
    Drop --> Reconnect
    Reconnect --> Delay["等待 10 秒"]
    Verify -->|否或未知| Reset["清零故障计数"]
    Confirm -->|否或未知| Reset
    Safe -->|否| Reset
    Reset --> Wait([等到本轮开始满 10 秒])
    Delay --> Wifi
    Action -->|否| Wait
    Wait --> Wifi

    classDef general fill:#f1f5f9,stroke:#64748b,color:#0f172a
    classDef wireless fill:#dbeafe,stroke:#2563eb,color:#1e3a8a,stroke-width:2px
    classDef ip fill:#cffafe,stroke:#0891b2,color:#164e63,stroke-width:2px
    classDef domestic fill:#dcfce7,stroke:#16a34a,color:#14532d,stroke-width:2px
    classDef abroad fill:#ede9fe,stroke:#7c3aed,color:#4c1d95,stroke-width:2px
    classDef udp fill:#ffedd5,stroke:#ea580c,color:#7c2d12,stroke-width:2px
    class Start,Output,Action,Wait,Skip,Due,Reset,Delay general
    class Wifi,Target,Miss,Unknown,Verify,Import,Drop,Reconnect wireless
    class Address,Available,Mail ip
    class Domestic,Confirm,Safe domestic
    class Abroad abroad
    class UdpDue,Ports,Cleanup udp
```

## 代码与测试

| 用途 | 文件 |
| --- | --- |
| 启动、调度、重连与邮件通知 | [ZJUWLAN-Secure.py](ZJUWLAN-Secure.py) |
| 网卡配置与联网探测 | [wlan_addresses.py](wlan_addresses.py)、[connectivity.py](connectivity.py) |
| MSI 端口采样、复核与清理 | [msi_udp.py](msi_udp.py) |
| 终端布局、刷新和日志 | [console_view.py](console_view.py)、[guardian_console.py](guardian_console.py)、[guardian_log.py](guardian_log.py) |

在仓库根目录运行[离线测试](tests/)。测试使用模拟数据，不会断开本机 WiFi、发送真实邮件或结束 MSI 进程。

```powershell
python -B -m unittest discover -s WiFi -v
```
