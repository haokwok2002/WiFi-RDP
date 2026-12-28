# WiFi-RDP

在被控电脑上保持 `ZJUWLAN-Secure` 连接。WLAN 的 IPv4 变化后，守护程序通过邮件发送新地址。另一台 Windows 电脑从邮件中读取地址，用本机全部显示器全屏连接远程桌面。

[WiFi 启动与排障](WiFi/README.md) · [窗口示例](WiFi/README.md#对照控制台看状态) · [Clash 自动选择](#clash-自动选择) · [变更日志](CHANGELOG.md)

## 默认检测频率

| 项目 | 周期 | 何时执行 |
| --- | --- | --- |
| WiFi 状态、IPv4 和 IPv6、国内连通性 | 10 秒 | 启动即查。已连目标且有可用地址时才探测网络 |
| 国外连通性 | 60 秒 | 首次可测时立即执行，之后到期时与国内探测并行 |
| MSI 动态 UDP 端口占用 | 60 秒 | 首轮即采样，断网时照常检查 |
| Clash「自动选择」节点测速（可选） | 60 秒 | 组近期有使用时按需测速，连接失败可能提前复查 |

守护窗口只在有新记录或事件时刷新，通常每 10 秒增加一条记录。建议使用 **120 列、30 行**，可查看最近 25 条记录。绿色 IP 是当前网卡地址，`-` 表示缺失或本轮未测。运行日志保存在 `WiFi/logs/`，保留最近 7 个自然日。

## 在两台电脑上使用

两端均需安装 Python。下列命令在仓库根目录的 PowerShell 中执行。

### 核对邮件设置

[WiFi 主程序](WiFi/ZJUWLAN-Secure.py)通过 SMTP 发送通知，[RDP 客户端](RDP/RDP.py)通过 POP3 读取。首次配置时，在各自电脑上复制对应的示例文件，然后在本地副本中填好所有空值。已有本地配置时，直接核对内容，避免覆盖。

- 被控电脑将 [WiFi/settings.example.json](WiFi/settings.example.json) 复制为 `WiFi/settings.local.json`。只需本机守护时，可在 WiFi 主程序中设置 `MONITOR_IPV4 = False`，跳过邮件配置。
- 发起连接的电脑将 [RDP/settings.example.json](RDP/settings.example.json) 复制为 `RDP/settings.local.json`。

| 用途 | 被控电脑（WiFi） | 发起连接的电脑（RDP） |
| --- | --- | --- |
| 发件人 | `SENDER_EMAIL` | `SENDER_EMAIL` |
| 收件箱 | `RECEIVER_EMAIL` | `EMAIL_ACCOUNT` |
| 邮件主题 | `EMAIL_SUBJECT` | `TARGET_SUBJECT` 应包含在通知主题中 |
| 邮箱登录 | `SMTP_SERVER`、`SMTP_PORT`、`SENDER_AUTH_CODE` | `POP3_SERVER`、`POP3_PORT`、`PASSWORD` |

> **本地配置以明文保存凭据。** 只在 `settings.local.json` 中填写账号、授权码和密码，切勿写入示例文件或脚本。[根目录的 Git 忽略规则](.gitignore)已排除本地配置，但无法清除历史提交。分享前也请检查日志、邮件和 WLAN 导出文件中的个人信息。

### 被控电脑

1. 在 Windows 中启用远程桌面并允许目标账号登录。先手动连接一次 `ZJUWLAN-Secure`，确认无线网卡名称与 `WIFI_INTERFACE` 一致。
2. 保留整个 [WiFi 目录](WiFi/)，检查 `curl.exe` 可用，并运行 `python -m pip install -r WiFi/requirements.txt`。
3. 首次运行 `python WiFi/ZJUWLAN-Secure.py`。程序会在 `WiFi/` 下按需导出 `ZJUWLAN-Secure.xml` 并生成 `ZJUWLAN-Secure.bat`。以后可双击该启动器。启用通知后，首次联网且有 IPv4 时会发送邮件。
4. 如需登录后自动启动，按 `Win + R` 打开 `shell:startup`，将启动器复制进去。启动器使用绝对路径，移动脚本或更换 Python 后，请同步更新启动器及其副本。更新代码后先退出旧实例，再启动新版。

连续两轮未连目标 WiFi，或同一连接连续两轮国内探测全部失败，守护程序会立即复查。确认国内网络持续故障后，程序可能主动断开 WLAN 再重连，**正在使用的远程桌面可能中断**。国外探测失败不会触发[重连](WiFi/README.md#何时自动重连)。

单个 MSI 实例占用动态 UDP 端口达到 80% 时，程序会在后台复核并按需请求[清理权限](WiFi/README.md#msi-端口超限与管理员权限)。

### 发起连接的电脑

1. 运行 `python -m pip install colorama`。在 `RDP/settings.local.json` 中填写被控电脑的登录账号 `LOCAL_USERNAME`、密码 `LOCAL_PASSWORD` 和远程桌面端口 `port`。客户端需能访问邮件中的 IPv4 和该端口。
2. 收到通知后，运行 `python RDP/RDP.py`，或双击 [RDP/RDP.example.bat](RDP/RDP.example.bat)。启动器通过相对路径定位脚本，需要 `PATH` 中有 `pythonw.exe`。如需自定义路径，可将它复制为 `RDP/RDP.bat` 后再编辑。
3. 脚本从新到旧筛选发件人和主题，从匹配邮件的纯文本正文提取 IPv4。若未取得地址，脚本会停止。取得地址后，通过 `cmdkey` 保存登录凭据，再用 `mstsc /v:IP:端口 /multimon /f` 请求全屏连接。更换显示器布局后，断开并重新运行启动器即可。

连接前，脚本会在当前用户的 `Documents/Default.rdp` 中启用麦克风、智能卡、WebAuthn、剪贴板和打印机重定向，同时保留原有显示设置。**重定向设置也会影响该用户以后的其他连接。** 脚本不再读写旧版 `RDP/RDP.rdp`。

## Clash 自动选择

[订阅扩展脚本](Clash/auto-select.js)可单独用于 Clash Verge Rev。WiFi 守护和 RDP 均可独立于 Clash 运行。

1. 在订阅页打开目标订阅的扩展脚本编辑器，先备份原脚本。
2. 默认空脚本可直接替换为仓库版本。已有自定义逻辑时，把处理步骤合并到同一个 `main` 函数中。保存并重新应用订阅。
3. 在代理页检查「自动选择」的候选列表。需要让「节点选择」跟随它时，在「节点选择」中选中「自动选择」。如需撤销，恢复备份并重新应用。

脚本只更新首个名为「自动选择」的 `url-test` 组，保留测速网址、其他分组和分流规则。候选来自执行时的 `proxies`，按名称去重并过滤常见流量和到期提示。要排除线路，需在脚本执行前将它从 `proxies` 中移除。脚本不展开 `proxy-providers`，没有目标组或有效候选时保留原配置。

启用按需测速（`lazy: true`），超时 5 秒，切换容差 10,000 毫秒，`max-failed-times` 为 2。空闲时跳过定时测速。

若整组持续使用，每 60 秒测一次，30 天的计划测速次数约为 **候选数 × 43,200**。用次数乘以单个节点每次测速的平均收发字节数，可估算流量。失败复查、代理封装和计费方式都会影响结果。此项与 [WiFi 守护的探测请求](WiFi/README.md#估算请求量)分开计算。

## 离线测试

安装上述依赖后，在仓库根目录运行。测试会模拟网络、邮件、进程清理和远程桌面操作。

```powershell
python -B -m unittest discover -s WiFi -v
python -B -m unittest discover -s RDP -v
```
