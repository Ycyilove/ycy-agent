"""
工具模块加载器
自动导入所有工具并注册到工具注册中心
"""

import logging

from tools import get_registry

_logger = logging.getLogger(__name__)


# ── 内置工具（通过 builtin 包触发注册） ──
from tools.builtin.data.csv import read_csv, analyze_csv, write_csv  # noqa: E402,F401
from tools.builtin.data.excel import read_excel  # noqa: E402,F401
from tools.builtin.fs.file import (  # noqa: E402,F401

    list_files,
    rename_file,
    convert_file_format,
    get_file_info,
    read_file,
    write_file,
    edit_file,
    create_directory,
    move_file,
    delete_file,
    restore_file,
)
from tools.builtin.fs.search import (  # noqa: E402,F401
    search_content,
    search_files,
    read_file_lines,
)
from tools.builtin.docs import pdf as _pdf, docx as _docx  # noqa: E402,F401
from tools.builtin.time import (  # noqa: E402,F401
    calculate_time_difference,
    add_time,
    get_current_time,
    format_timestamp,
    calculate_age,
)
from tools.builtin.net.http import (  # noqa: E402,F401
    http_get,
    http_post,
    http_put,
    http_delete,
    check_url_status,
    extract_html,
    read_json_url,
)
from tools.builtin.net.fetch import download  # noqa: E402,F401
from tools.builtin.data.mysql import (  # noqa: E402,F401
    mysql_connect,
    mysql_query,
    mysql_execute,
    mysql_show_tables,
    mysql_describe_table,
    mysql_show_databases,
    mysql_count,
)
from tools.builtin.knowledge import (  # noqa: E402,F401
    knowledge_stats,
    list_knowledge_sources,
    list_knowledge_resources,
    get_knowledge_resource,
    search_knowledge,
)
from tools.builtin.meta import read_tool_result  # noqa: E402,F401
from tools.builtin.exec.python import run_python_code  # noqa: E402,F401
from tools.builtin.exec.tests import run_tests  # noqa: E402,F401
from tools.discovery import mcp_discovery  # noqa: E402,F401
from tools.discovery.skills.loader import reload_skills as _reload_skills  # noqa: E402

# ── C 端通用工具集（系统 / 桌面，远程新增，路径已适配本地重构）──
from tools.builtin.fs.system import (  # noqa: E402,F401
    list_processes, find_process, kill_process, launch_app, get_system_info,
)
from tools.builtin.fs.desktop import (  # noqa: E402,F401
    get_clipboard, set_clipboard, send_notification,
)
from tools.builtin.fs.shell import run_command  # noqa: E402,F401  generic 兜底工具
from tools.builtin.fs.memory_tools import (  # noqa: E402,F401
    remember_preference, recall_preferences_tool, clear_preferences_tool,
)

# ✅ 新增：系统管理工具
from tools.builtin.sys_admin.process import list_processes as sys_list_processes, kill_process as sys_kill_process  # noqa: E402,F401
from tools.builtin.sys_admin.package_mgr import install_python_package  # noqa: E402,F401

# ✅ 新增：压缩解压工具
from tools.builtin.archive.zip_tool import create_archive, extract_archive  # noqa: E402,F401

# ✅ 新增：扩展数据库工具
from tools.builtin.db_extra.sqlite import query_sqlite  # noqa: E402,F401
# from tools.builtin.db_extra.redis_client import redis_get, redis_set  # noqa: E402,F401 (可选)

# ✅ 新增：调试辅助工具
from tools.builtin.debug.log_reader import read_log_tail  # noqa: E402,F401
from tools.builtin.debug.net_diag import check_port, ping_host  # noqa: E402,F401

def _register_sandbox_if_available() -> None:
    """沙箱后端不可用时撤销 run_python_code 注册（远程改进，路径已适配本地）。"""
    try:
        from tools.builtin.exec.python import is_backend_available
        from infra.sandbox import get_backend_status
    except Exception:
        _logger.exception("[loader] sandbox 状态检查失败，保留 run_python_code 注册")
        return
    status = get_backend_status()
    if is_backend_available():
        _logger.info("[loader] run_python_code 已注册（沙箱后端=%s）", status["backend"])
    else:
        get_registry().unregister("run_python_code")
        _logger.warning(
            "[loader] run_python_code 未注册：无可用沙箱后端（%s）。"
            "可配置 E2B_API_KEY 或安装 Docker 后重启。",
            status.get("reason") or "未配置",
        )


_register_sandbox_if_available()


def load_all_tools():
    registry = get_registry()
    try:
        _reload_skills()
    except Exception:
        _logger.exception("[skills] 加载失败")
    return registry


from tools.builtin.exec.shell import run_shell  # noqa: E402,F401

from tools.builtin.fs.patch import apply_patch  # noqa: E402,F401

from tools.builtin.media.image import read_image  # noqa: E402,F401

from tools.builtin.docs.pdf import read_pdf, write_pdf  # noqa: E402,F401

from tools.builtin.docs.pptx import read_pptx, write_pptx  # noqa: E402,F401

from tools.builtin.verify.git import git_status, git_diff, git_commit  # noqa: E402,F401

from tools.builtin.verify.lint import lint  # noqa: E402,F401

__all__ = [
    'get_registry',
    'read_csv',
    'analyze_csv',
    'read_excel',
    'write_csv',
    'list_files',
    'rename_file',
    'convert_file_format',
    'get_file_info',
    'create_directory',
    'move_file',
    'delete_file',
    'restore_file',
    'calculate_time_difference',
    'add_time',
    'get_current_time',
    'format_timestamp',
    'calculate_age',
    'http_get',
    'http_post',
    'http_put',
    'http_delete',
    'check_url_status',
    'extract_html',
    'read_json_url',
    'download',
    'read_tool_result',
    'mysql_connect',
    'mysql_query',
    'mysql_execute',
    'mysql_show_tables',
    'mysql_describe_table',
    'mysql_show_databases',
    'mysql_count',
    'run_python_code',
    'run_tests',
    # C 端系统 / 桌面工具
    'list_processes', 'find_process', 'kill_process', 'launch_app', 'get_system_info',
    'get_clipboard', 'set_clipboard', 'send_notification',
    'run_command',
    'remember_preference', 'recall_preferences_tool', 'clear_preferences_tool',

    # ✅ 新增工具导出
    'install_python_package',
    'create_archive', 'extract_archive',
    'query_sqlite',
    'read_log_tail', 'check_port', 'ping_host',
    
    'load_all_tools',
]