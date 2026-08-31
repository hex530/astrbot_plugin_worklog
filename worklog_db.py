"""工作日志 SQLite 持久化存储。

核心原则：永久保存，不做任何自动清理/衰减。
所有工具调用记录写进这里，翻旧账一字不落。
"""

import json
import os
import sqlite3
from datetime import datetime
from typing import Any, Optional


class WorklogDB:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self.db_path = os.path.join(data_dir, "worklog.db")
        self._init_db()

    # ── 基础 ──────────────────────────────────────────────
    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        conn = self._get_conn()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS worklog (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    tool_name   TEXT NOT NULL,
                    params      TEXT DEFAULT '',
                    result      TEXT DEFAULT '',
                    status      TEXT DEFAULT 'ok',
                    duration_ms INTEGER DEFAULT 0,
                    session_id  TEXT DEFAULT '',
                    platform    TEXT DEFAULT '',
                    user_id     TEXT DEFAULT '',
                    created_at  TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_worklog_created ON worklog(created_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_worklog_tool ON worklog(tool_name)"
            )
            # 兼容旧库：补充 summary 列（AI 对本次操作修改内容的总结）
            cols = [r[1] for r in conn.execute("PRAGMA table_info(worklog)").fetchall()]
            if "summary" not in cols:
                conn.execute(
                    "ALTER TABLE worklog ADD COLUMN summary TEXT DEFAULT ''"
                )
            conn.commit()
        finally:
            conn.close()

    # ── 写入 ──────────────────────────────────────────────
    def add(
        self,
        tool_name: str,
        params: Any = None,
        result: Any = None,
        status: str = "ok",
        duration_ms: int = 0,
        session_id: str = "",
        platform: str = "",
        user_id: str = "",
        summary: str = "",
        created_at: Optional[str] = None,
    ) -> int:
        if not created_at:
            created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn = self._get_conn()
        try:
            cur = conn.execute(
                """
                INSERT INTO worklog
                    (tool_name, params, result, status, duration_ms,
                     session_id, platform, user_id, summary, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tool_name,
                    self._dump(params),
                    self._dump(result),
                    status,
                    int(duration_ms or 0),
                    session_id or "",
                    platform or "",
                    user_id or "",
                    summary or "",
                    created_at,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()

    @staticmethod
    def _dump(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            return str(value)

    @staticmethod
    def _load(value: str) -> Any:
        if not value:
            return ""
        try:
            return json.loads(value)
        except Exception:
            return value

    # ── 查询 ──────────────────────────────────────────────
    def search(
        self,
        keyword: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        """按日期范围 + 关键词检索，支持分页。返回 {total, page, page_size, items}"""
        where, args = [], []

        if start_date:
            where.append("created_at >= ?")
            args.append(f"{start_date} 00:00:00")
        if end_date:
            where.append("created_at <= ?")
            args.append(f"{end_date} 23:59:59")
        if keyword:
            kw = f"%{keyword}%"
            where.append(
                "(tool_name LIKE ? OR params LIKE ? OR result LIKE ? OR summary LIKE ? OR session_id LIKE ?)"
            )
            args.extend([kw, kw, kw, kw, kw])

        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        conn = self._get_conn()
        try:
            total = conn.execute(
                f"SELECT COUNT(*) FROM worklog{where_sql}", args
            ).fetchone()[0]

            page = max(int(page), 1)
            page_size = min(max(int(page_size), 1), 200)
            offset = (page - 1) * page_size

            rows = conn.execute(
                f"""
                SELECT * FROM worklog{where_sql}
                ORDER BY created_at DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                args + [page_size, offset],
            ).fetchall()

            items = []
            for r in rows:
                item = dict(r)
                item["params"] = self._load(item.get("params", ""))
                item["result"] = self._load(item.get("result", ""))
                items.append(item)

            return {"total": total, "page": page, "page_size": page_size, "items": items}
        finally:
            conn.close()

    def stats(self, start_date: Optional[str] = None, end_date: Optional[str] = None) -> dict:
        """概览统计：总条数、今日条数、工具使用排行"""
        today = datetime.now().strftime("%Y-%m-%d")
        conn = self._get_conn()
        try:
            total = conn.execute("SELECT COUNT(*) FROM worklog").fetchone()[0]
            today_count = conn.execute(
                "SELECT COUNT(*) FROM worklog WHERE created_at LIKE ?", [f"{today}%"]
            ).fetchone()[0]

            where, args = [], []
            if start_date:
                where.append("created_at >= ?")
                args.append(f"{start_date} 00:00:00")
            if end_date:
                where.append("created_at <= ?")
                args.append(f"{end_date} 23:59:59")
            where_sql = (" WHERE " + " AND ".join(where)) if where else ""

            top_tools = []
            rows = conn.execute(
                f"""
                SELECT tool_name, COUNT(*) AS cnt, AVG(duration_ms) AS avg_ms
                FROM worklog{where_sql}
                GROUP BY tool_name ORDER BY cnt DESC LIMIT 10
                """,
                args,
            ).fetchall()
            for r in rows:
                top_tools.append(
                    {
                        "tool_name": r["tool_name"],
                        "count": r["cnt"],
                        "avg_duration_ms": round(r["avg_ms"] or 0),
                    }
                )

            return {"total": total, "today": today_count, "top_tools": top_tools}
        finally:
            conn.close()

    def delete(self, log_id: int) -> bool:
        conn = self._get_conn()
        try:
            cur = conn.execute("DELETE FROM worklog WHERE id = ?", [int(log_id)])
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()
