import subprocess
import sys
from tools import tool

@tool(
    name="install_python_package",
    description=(
        "在当前沙箱环境中安装指定的 Python 包。"
        "仅在确认包不存在或导入失败时使用。"
        "安装过程可能需要几十秒，请耐心等待。"
    ),
    parameters={
        "name": {"type": "str", "description": "包名，例如 'pandas' 或 'matplotlib==3.7.0'"}
    },
    required=["name"],
    examples=["install_python_package(name='requests')"],
    category="system",
    danger_level="medium",
    essential_when=("install", "package", "dependency", "library"),
    capability_tags=("install", "pip", "package", "library", "依赖", "安装"),
)
def install_python_package(name: str) -> str:
    """在沙箱环境中安装 Python 包。"""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--user", name],
            capture_output=True,
            text=True,
            timeout=120
        )
        if result.returncode == 0:
            return f"✅ 包 '{name}' 安装成功。"
        else:
            error_msg = result.stderr.strip().split('\n')[-1] if result.stderr else "未知错误"
            return f"❌ 安装失败: {error_msg}"
    except subprocess.TimeoutExpired:
        return f"❌ 安装超时，请检查网络连接或包名是否正确。"
    except Exception as e:
        return f"❌ 安装异常: {str(e)}"