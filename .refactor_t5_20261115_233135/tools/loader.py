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
    'load_all_tools',
]