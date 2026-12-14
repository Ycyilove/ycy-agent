import sqlite3
import json
from typing import List, Dict, Any
from tools import tool

@tool(
    name="query_sqlite",
    description=(
        "执行 SQLite 数据库查询。"
        "仅允许 SELECT 语句，用于读取本地应用数据（如浏览器历史、聊天记录等）。"
        "返回结果会自动转换为 JSON 格式以便模型理解。"
    ),
    parameters={
        "db_path": {"type": "str", "description": "SQLite 数据库文件路径 (.db 或 .sqlite)"},
        "query": {"type": "str", "description": "SQL 查询语句 (必须以 SELECT 开头)"}
    },
    required=["db_path", "query"],
    examples=["query_sqlite(db_path='history.db', query='SELECT url FROM visits LIMIT 5')"],
    category="database",
    danger_level="safe",
    essential_when=("database", "sqlite", "query", "select", "数据查询"),
    capability_tags=("database", "sqlite", "query", "sql", "数据库"),
)
def query_sqlite(db_path: str, query: str) -> str:
    """执行 SQLite 查询并返回结果。"""
    if not query.strip().upper().startswith("SELECT"):
        return "❌ 安全限制：仅允许执行 SELECT 查询。"
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute(query)
        columns = [description[0] for description in cursor.description] if cursor.description else []
        rows = cursor.fetchall()
        result = [dict(zip(columns, row)) for row in rows]
        conn.close()
        if not result:
            return "✅ 查询执行成功，但未返回任何数据。"
        return json.dumps(result[:100], ensure_ascii=False, default=str)
    except sqlite3.Error as e:
        return f"❌ 数据库查询错误: {str(e)}"
    except Exception as e:
        return f"❌ 执行失败: {str(e)}"