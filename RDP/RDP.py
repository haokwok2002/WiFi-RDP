# --- Python 标准库 ---
import json
import re
import poplib
import email
from email.header import decode_header
import subprocess
from pathlib import Path

# --- 第三方库 ---
from colorama import Fore, Style, init
init(autoreset=True)        # 初始化 Colorama（自动重置颜色）


def load_settings(path=Path(__file__).resolve().with_name("settings.local.json")):
    """从脚本目录读取配置，出错时不显示账号或密码。"""
    try:
        settings = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ValueError("请复制 RDP/settings.example.json 为 settings.local.json 并填写登录设置。") from None
    except (OSError, ValueError):
        raise ValueError("无法读取 RDP/settings.local.json，请检查权限和 JSON 格式。") from None
    if not isinstance(settings, dict):
        raise ValueError("RDP/settings.local.json 应为 JSON 对象。")
    for field in ("POP3_SERVER", "EMAIL_ACCOUNT", "PASSWORD", "SENDER_EMAIL",
                  "TARGET_SUBJECT", "LOCAL_USERNAME", "LOCAL_PASSWORD"):
        if not isinstance(settings.get(field), str) or not settings[field].strip():
            raise ValueError(f"请在 RDP/settings.local.json 中填写 {field}。")
    for field in ("POP3_PORT", "port"):
        port = str(settings.get(field))
        if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
            raise ValueError(f"请在 RDP/settings.local.json 中填写有效的 {field}。")
        settings[field] = int(port)
    return settings


# ================ 工具函数 ================
def print_step(step_name):
    """统一的步骤标题输出"""
    print(f"{Fore.LIGHTRED_EX}{Style.BRIGHT}▶ {step_name}{Style.RESET_ALL}")
    print(f"{Fore.YELLOW}{'─'*60}{Style.RESET_ALL}")

def decode_mime(s):
    """解码邮件 MIME 头"""
    parts = decode_header(s)
    decoded = []
    for part, enc in parts:
        if enc and enc.lower() == 'unknown-8bit':
            enc = 'utf-8'
        if isinstance(part, bytes):
            decoded.append(part.decode(enc or 'utf-8', errors='ignore'))
        else:
            decoded.append(part)
    return ''.join(decoded)


def extract_ip(text):
    match = re.search(r'\b(?:\d{1,3}\.){3}\d{1,3}\b', text)
    return match.group() if match else None

def get_latest_email_ip(settings):
    """获取最近一封指定发件人的邮件中的 IP，并美化输出"""
    server = poplib.POP3_SSL(settings["POP3_SERVER"], settings["POP3_PORT"])
    server.user(settings["EMAIL_ACCOUNT"])
    server.pass_(settings["PASSWORD"])
    num_msgs = len(server.list()[1])

    print(f"{Fore.CYAN}📬 扫描邮箱，共 {num_msgs} 封邮件{Style.RESET_ALL}")

    for i in range(num_msgs, 0, -1):
        resp, lines, _ = server.retr(i)
        msg = email.message_from_bytes(b'\r\n'.join(lines))

        from_ = decode_mime(msg.get("From", ""))
        subject = decode_mime(msg.get("Subject", ""))
        date_ = msg.get("Date", "")

        if settings["SENDER_EMAIL"].lower() not in from_.lower():
            continue
        if settings["TARGET_SUBJECT"] not in subject:
            continue

        for part in msg.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(part.get("Content-Disposition", "")):
                charset = part.get_content_charset() or 'utf-8'
                body = part.get_payload(decode=True).decode(charset, errors='ignore')
                ip = extract_ip(body)

                print(f"\n{Fore.GREEN}✅ 找到目标邮件{Style.RESET_ALL}")
                print(f"{Fore.YELLOW}{'═'*60}{Style.RESET_ALL}")
                print(f"{Fore.BLUE}发件人: {Style.RESET_ALL}{from_}")
                print(f"{Fore.BLUE}主题:   {Style.RESET_ALL}{subject}")
                print(f"{Fore.BLUE}日期:   {Style.RESET_ALL}{date_}")
                print(f"{Fore.YELLOW}{'─'*60}{Style.RESET_ALL}")
                print(f"{Fore.MAGENTA}正文内容:{Style.RESET_ALL}\n{body.strip()}")
                print(f"{Fore.YELLOW}{'─'*60}{Style.RESET_ALL}")
                print(f"{Fore.CYAN}🌐 IP 地址: {Fore.LIGHTGREEN_EX}{ip or '未找到'}{Style.RESET_ALL}")
                print(f"{Fore.YELLOW}{'═'*60}{Style.RESET_ALL}")

                server.quit()
                return ip
    server.quit()
    print(f"{Fore.RED}❌ 未找到符合条件的邮件{Style.RESET_ALL}")
    print(f"{Fore.YELLOW}{'═'*60}{Style.RESET_ALL}")
    return None


def enable_default_rdp_resources(path=None):
    """为直接连接保存麦克风和本地资源重定向设置，保留其他默认设置。"""
    path = Path(path) if path else Path.home() / "Documents" / "Default.rdp"
    raw = path.read_bytes() if path.exists() else b""
    if raw.startswith(b"\xff\xfe"):
        encoding = "utf-16"
    elif raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    else:
        try:
            raw.decode("utf-8")
            encoding = "utf-8"
        except UnicodeDecodeError:
            encoding = "mbcs"  # 兼容 Windows 保存的本地编码。

    settings = (
        "audiocapturemode:i:1",  # 将本机麦克风重定向到远程会话
        "redirectsmartcards:i:1",  # 智能卡和 Windows Hello 企业版
        "redirectwebauthn:i:1",   # WebAuthn
        "redirectclipboard:i:1",  # 剪贴板
        "redirectprinters:i:1",   # 打印机
    )
    names = {setting.split(":", 1)[0] for setting in settings}
    lines = [
        line for line in raw.decode(encoding).splitlines()
        if line.split(":", 1)[0].lower() not in names
    ]
    updated = ("\r\n".join(lines + list(settings)) + "\r\n").encode(encoding)
    if path.exists():
        # Windows 的 Default.rdp 通常是隐藏文件；直接用 wb 覆盖会被拒绝。
        with path.open("r+b") as file:
            file.write(updated)
            file.truncate()
    else:
        path.write_bytes(updated)
    return path


def save_credentials(ip, username, password):
    """保存 RDP 凭据"""
    # 将密码作为单个参数传递，避免命令解释器展开其中的特殊字符。
    result = subprocess.run(["cmdkey", f"/add:{ip}", f"/user:{username}", f"/pass:{password}"])
    if result.returncode:
        raise OSError("cmdkey 未能保存登录凭据。")
    print(f"{Fore.GREEN}✅ 已保存凭据{Style.RESET_ALL}")
    print(f"{Fore.BLUE}主机: {Style.RESET_ALL}{ip}")





# ================ 主流程 ================
def main():
    try:
        settings = load_settings()
    except ValueError as exc:
        print(f"{Fore.RED}❌ {exc}{Style.RESET_ALL}")
        return

    # Step 1: 查找 IP
    print_step("查找最新的目标 IP")
    try:
        ip = get_latest_email_ip(settings)
    except Exception as e:
        print(f"{Fore.RED}❌ 获取 IP 过程中出现错误：{e}{Style.RESET_ALL}")
        return

    if not ip:
        print(f"{Fore.RED}❌ 未获取到目标 IP，请确认 WiFi 守护脚本已发送新地址。{Style.RESET_ALL}")
        return

    print(f"{Fore.LIGHTGREEN_EX}✔ 成功获取 IP：{ip}{Style.RESET_ALL}\n")

    # Step 2: 保存凭据
    print_step("保存 RDP 登录凭据")
    try:
        save_credentials(ip, settings["LOCAL_USERNAME"], settings["LOCAL_PASSWORD"])
    except OSError:
        print(f"{Fore.RED}❌ 无法保存远程桌面凭据，请检查 cmdkey 和登录设置。{Style.RESET_ALL}")
        return
    print()

    # Step 3: 将本地资源选项保存到 Default.rdp，按 IP 连接。
    print_step("启动远程桌面")
    try:
        settings_path = enable_default_rdp_resources()
    except (OSError, UnicodeError) as e:
        print(f"{Fore.RED}❌ 无法保存远程桌面本地资源设置：{e}{Style.RESET_ALL}")
        return
    print(f"{Fore.GREEN}✅ 已保存麦克风、智能卡、WebAuthn、剪贴板和打印机设置：{settings_path}{Style.RESET_ALL}")
    # 本次连接使用本机所有显示器，无需改写 Default.rdp 的显示设置。
    subprocess.Popen(["mstsc", f"/v:{ip}:{settings['port']}", "/multimon", "/f"])
    print(f"{Fore.LIGHTGREEN_EX}🚀 已启动远程桌面，按本机显示器布局请求全屏连接{Style.RESET_ALL}")

if __name__ == "__main__":
    main()
