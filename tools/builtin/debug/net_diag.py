import socket
import subprocess
from tools import tool

@tool(
    name="check_port",
    description=(
        "检查本地或远程主机的端口是否开放。"
        "用于诊断服务是否启动、防火墙是否拦截或网络连接问题。"
    ),
    parameters={
        "host": {"type": "str", "description": "主机地址，默认 localhost"},
        "port": {"type": "int", "description": "端口号"}
    },
    required=["port"],
    examples=["check_port(host='localhost', port=8080)"],
    category="debug",
    danger_level="safe",
    essential_when=("network", "port", "connectivity", "diagnose", "网络", "端口"),
    capability_tags=("network", "port", "check", "ping", "网络诊断"),
)
def check_port(host: str = "localhost", port: int = 80) -> str:
    """检查本地或远程主机的端口是否开放。"""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(3)
        result = sock.connect_ex((host, port))
        sock.close()
        if result == 0:
            return f"✅ 端口 {port} 在 {host} 上是开放的。"
        else:
            return f"❌ 端口 {port} 在 {host} 上是关闭的或被防火墙拦截。"
    except Exception as e:
        return f"❌ 检查失败: {str(e)}"

@tool(
    name="ping_host",
    description=(
        "Ping 一个主机以检查连通性。"
        "用于判断网络是否通畅或域名解析是否正常。"
    ),
    parameters={
        "hostname": {"type": "str", "description": "主机名或 IP 地址"}
    },
    required=["hostname"],
    examples=["ping_host(hostname='www.baidu.com')"],
    category="debug",
    danger_level="safe",
    essential_when=("network", "ping", "connectivity", "latency", "网络", "延迟"),
    capability_tags=("network", "ping", "connectivity", "网络连通性"),
)
def ping_host(hostname: str) -> str:
    """Ping 一个主机以检查连通性。"""
    try:
        result = subprocess.run(
            ["ping", "-c", "4", hostname], 
            capture_output=True, 
            text=True, 
            timeout=10
        )
        if result.returncode == 0:
            lines = result.stdout.split('\n')
            summary = lines[-2] if len(lines) > 1 else "Ping 成功"
            return f"✅ Ping 成功:\n{summary}"
        else:
            return f"❌ Ping 失败:\n{result.stderr[:200]}"
    except subprocess.TimeoutExpired:
        return f"❌ Ping 超时，主机 {hostname} 可能不可达。"
    except Exception as e:
        return f"❌ 执行失败: {str(e)}"