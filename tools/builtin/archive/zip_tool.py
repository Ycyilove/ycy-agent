import zipfile
import os
from typing import List
from tools import tool

@tool(
    name="create_archive",
    description=(
        "将指定文件打包成 ZIP 压缩包。"
        "用于备份多个文件或准备下载集合。"
    ),
    parameters={
        "files": {"type": "list", "description": "要打包的文件路径列表"},
        "output_path": {"type": "str", "description": "输出压缩包的路径（以 .zip 结尾）"}
    },
    required=["files", "output_path"],
    examples=["create_archive(files=['a.txt', 'b.jpg'], output_path='backup.zip')"],
    category="file",
    danger_level="safe",
    essential_when=("archive", "zip", "compress", "backup", "打包", "压缩"),
    capability_tags=("archive", "zip", "compress", "backup", "打包"),
)
def create_archive(files: List[str], output_path: str, format: str = "zip") -> str:
    """将指定文件打包成压缩包。"""
    if format != "zip":
        return "❌ 目前仅支持 zip 格式。"
    try:
        with zipfile.ZipFile(output_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for file in files:
                if os.path.exists(file):
                    zipf.write(file, os.path.basename(file))
                else:
                    return f"❌ 文件不存在: {file}"
        return f"✅ 已成功创建压缩包: {output_path}"
    except Exception as e:
        return f"❌ 打包失败: {str(e)}"

@tool(
    name="extract_archive",
    description=(
        "解压 ZIP 压缩包到指定目录。"
        "用于处理下载到的压缩包或释放备份文件。"
    ),
    parameters={
        "archive_path": {"type": "str", "description": "压缩包路径"},
        "dest_dir": {"type": "str", "description": "解压目标目录"}
    },
    required=["archive_path", "dest_dir"],
    examples=["extract_archive(archive_path='data.zip', dest_dir='./output')"],
    category="file",
    danger_level="safe",
    essential_when=("extract", "unzip", "decompress", "解压", "释放"),
    capability_tags=("extract", "unzip", "decompress", "解压"),
)
def extract_archive(archive_path: str, dest_dir: str) -> str:
    """解压压缩包到指定目录。"""
    try:
        if not os.path.exists(archive_path):
            return f"❌ 压缩包不存在: {archive_path}"
        os.makedirs(dest_dir, exist_ok=True)
        with zipfile.ZipFile(archive_path, 'r') as zipf:
            for member in zipf.namelist():
                if ".." in member or member.startswith("/"):
                    return f"❌ 检测到不安全的路径: {member}"
            zipf.extractall(dest_dir)
        return f"✅ 已成功解压到: {dest_dir}"
    except zipfile.BadZipFile:
        return "❌ 文件格式错误或损坏，不是有效的 ZIP 文件。"
    except Exception as e:
        return f"❌ 解压失败: {str(e)}"