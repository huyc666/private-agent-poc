"""示例 MCP Server（stdio 传输，PLAN 7.1）：只读数据库查询连接器。

演示「MCP/API 框架交付连接器」的第二类形态：连接器注册表（connectors/
db-query.json）只声明启动参数，工具实现留在独立进程里，可单独部署/升级，
Agent 端零改动。

安全边界（连接器进程一旦跑起来就是数据库的直接客户端，必须自带防线）：
- 只读：sqlite 用 URI 的 mode=ro 打开，即使 SQL 绕过校验也写不进去；
- 单条只读语句：拒绝分号多语句、拒绝写/DDL/PRAGMA/ATTACH 关键字；
- 行数上限：limit 参数夹在 [1, 100]，并强制 SQL 外层再包一层 LIMIT。

连接器注册表可用环境变量 DB_QUERY_PATH 指定库文件（默认项目 data/state.db），
把连接器指向业务库即可做真实查询；此处默认值仅保证开箱可跑。
"""
import os
import re
import sqlite3
from pathlib import Path

from fastmcp import FastMCP

PROJECT_ROOT = Path(__file__).resolve().parent.parent

mcp = FastMCP("pap-db-query")

_MAX_LIMIT = 100
_DEFAULT_LIMIT = 20
_MAX_CELL_CHARS = 200
_MAX_OUTPUT_CHARS = 4000

# 只允许单条 SELECT / WITH 查询；写操作、DDL、PRAGMA、ATTACH 一律拒绝
_WRITE_KEYWORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|truncate|attach|detach"
    r"|pragma|vacuum|reindex|begin|commit|rollback|savepoint)\b", re.IGNORECASE)
_READ_START = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)


def _db_path() -> str:
    raw = os.environ.get("DB_QUERY_PATH", "").strip()
    path = Path(raw) if raw else PROJECT_ROOT / "data" / "state.db"
    return str(path)


def _check_sql(sql: str) -> str | None:
    """返回拒绝原因；None 表示通过。"""
    text = (sql or "").strip()
    if not text:
        return "SQL 不能为空"
    if len(text) > 4000:
        return "SQL 过长（上限 4000 字符）"
    # 去掉结尾单个分号后仍出现分号 = 多语句
    body = text[:-1] if text.endswith(";") else text
    if ";" in body:
        return "只允许单条语句（检测到分号分隔的多语句）"
    if not _READ_START.match(body):
        return "只允许 SELECT / WITH 查询"
    if _WRITE_KEYWORDS.search(body):
        return "查询包含被禁止的写操作或管理关键字"
    if "--" in body or "/*" in body:
        return "不允许 SQL 注释（防注释截断绕过校验）"
    return None


@mcp.tool
def query_database(sql: str, limit: int = _DEFAULT_LIMIT) -> str:
    """在只读业务库上执行一条 SELECT/WITH 查询并返回结果表格。

    sql 必须是单条只读查询（不允许写操作、DDL、PRAGMA、多语句或注释）；
    limit 为返回行数上限，取值 1-100，默认 20。
    """
    err = _check_sql(sql)
    if err:
        return f"查询被拒绝：{err}"
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        return "查询被拒绝：limit 必须是整数"
    limit = max(1, min(_MAX_LIMIT, limit))
    path = _db_path()
    if not Path(path).is_file():
        return f"查询失败：数据库文件不存在（{path}）"
    conn = None
    try:
        # mode=ro：即使上面的校验被绕过，SQLite 层面也无法写入
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        wrapped = f"SELECT * FROM (\n{sql.strip().rstrip(';')}\n) LIMIT {limit}"
        cur = conn.execute(wrapped)
        rows = cur.fetchall()
        cols = [d[0] for d in (cur.description or [])]
        if not cols:
            return "查询完成：无返回列"
        lines = [" | ".join(cols), "-" * 40]
        for row in rows:
            cells = []
            for value in row:
                text = "" if value is None else str(value)
                if len(text) > _MAX_CELL_CHARS:
                    text = text[:_MAX_CELL_CHARS] + "…"
                cells.append(text)
            lines.append(" | ".join(cells))
        if len(rows) >= limit:
            lines.append(f"（已达行数上限 {limit}，结果可能被截断）")
        return "\n".join(lines)[:_MAX_OUTPUT_CHARS]
    except sqlite3.Error as e:
        return f"查询失败：{e}"
    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    mcp.run()
