"""工作日志独立插件 - 入口

从 astrbot_plugin_bridge 拆出的独立工作日志插件：
工具调用记录 SQLite 永久存证 + LivingMemory 记忆库互通 + WUI 管理面板。

路由由 AstrBot dashboard 挂载，访问前缀：

    /api/plugins/extensions/astrbot_plugin_worklog/worklog

    GET  /worklog               返回面板页面
    GET  /worklog/api/search    关键词 + 日期范围 + 分页 搜索
    GET  /worklog/api/stats     概览统计
    POST /worklog/api/delete    删除记录
    POST /worklog/api/record    写入记录（同步进 LivingMemory）
    GET  /worklog/api/bridge    互通状态

LLM 工具（供模型主动调用）：
    worklog_add    记录一段工作内容
    worklog_search 检索历史工作记录

数据存 SQLite（永久保留），同时写入时同步一份到 LivingMemory 记忆库
（importance=0.7，metadata.type=worklog），供 AstrBot 对话检索。
LivingMemory 未启用时自动降级为纯本地 SQLite，不阻塞主流程。
"""

import asyncio
import os
import time
from pathlib import Path

from astrbot.api.star import Star, register
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent

P = "astrbot_plugin_worklog"

try:
    from .worklog_db import WorklogDB
except ImportError:
    from worklog_db import WorklogDB

try:
    from astrbot.api import llm_tool as astr_llm_tool
    _HAS_LLM_TOOL = True
except Exception:
    astr_llm_tool = None
    _HAS_LLM_TOOL = False

try:
    from astrbot.api.event.filter import on_llm_request
    _HAS_LLM_HOOK = True
except Exception:
    try:
        from astrbot.core.star.register import register_on_llm_request as on_llm_request
        _HAS_LLM_HOOK = True
    except Exception:
        on_llm_request = None
        _HAS_LLM_HOOK = False


@register(P, "夕小柠", "工作日志独立插件：SQLite 永久存证 + LivingMemory 互通 + WUI 面板", "1.2.0")
class WorklogPlugin(Star):
    """外挂记账员：工具调用记录写进 SQLite，并同步进 LivingMemory 记忆库。"""

    def __init__(self, context, config=None):
        super().__init__(context)
        self.config_obj = config if config is not None else {}
        self.summary_prompt = str(self.config_obj.get("summary_prompt") or "").strip()
        self.auto_record = bool(self.config_obj.get("auto_record", True))
        self.worklog = WorklogDB(self._resolve_data_dir())
        self._pages_dir = Path(__file__).resolve().parent / "pages" / "worklog"
        self.memory_engine = None
        self._memory_ready = False
        try:
            self._setup_routes()
        except Exception as e:
            logger.error(f"worklog WUI 路由注册失败，面板不可用: {e}", exc_info=True)
        logger.info(
            f"worklog 配置: auto_record={self.auto_record}, "
            f"summary_prompt={'已配置(' + str(len(self.summary_prompt)) + '字)' if self.summary_prompt else '未配置'}"
        )

    # ── 生命周期 ──────────────────────────────────────────
    async def initialize(self):
        """插件激活后后台等待 LivingMemory，不阻塞消息处理；最多等 10 分钟。"""
        asyncio.create_task(self._wait_for_memory())

    async def _wait_for_memory(self):
        for attempt in range(120):
            try:
                engine = self._fetch_memory_engine()
                if engine is not None:
                    self.memory_engine = engine
                    self._memory_ready = True
                    logger.info("LivingMemory 记忆库互通已建立")
                    return
            except Exception as e:
                logger.error(f"连接 LivingMemory 失败（第 {attempt + 1} 次）: {e}")
            await asyncio.sleep(5)
        logger.warning("LivingMemory 未就绪，降级为纯本地 SQLite 模式，写入时会继续尝试重连")

    async def terminate(self):
        self.memory_engine = None
        self._memory_ready = False

    def _fetch_memory_engine(self):
        # LivingMemory 插件在 metadata.yaml 中的 name 是 astrbot_plugin_livingmemory，
        # 这里按别名依次查找，兼容不同版本
        for star_name in ("astrbot_plugin_livingmemory", "LivingMemory", "livingmemory"):
            try:
                meta = self.context.get_registered_star(star_name)
            except Exception:
                meta = None
            if meta is None:
                continue
            obj = getattr(meta, "star_cls", None)
            if obj is None:
                continue
            initializer = getattr(obj, "initializer", None)
            if initializer is None:
                continue
            engine = getattr(initializer, "memory_engine", None)
            if engine is not None:
                return engine
        return None

    def _resolve_data_dir(self) -> str:
        try:
            return self.context.get_data_dir()
        except Exception:
            return os.path.join(os.getcwd(), "data", "plugin_data", P)

    def _setup_routes(self):
        ctx = self.context
        ctx.register_web_api(f"/{P}/worklog", self._serve_page, ["GET"], "工作日志面板")
        ctx.register_web_api(
            f"/{P}/worklog/api/search", self._api_search, ["GET", "POST"], "搜索日志"
        )
        ctx.register_web_api(
            f"/{P}/worklog/api/stats", self._api_stats, ["GET", "POST"], "日志统计"
        )
        ctx.register_web_api(
            f"/{P}/worklog/api/delete", self._api_delete, ["POST"], "删除日志"
        )
        ctx.register_web_api(
            f"/{P}/worklog/api/record", self._api_record, ["POST"], "写入日志"
        )
        ctx.register_web_api(
            f"/{P}/worklog/api/bridge", self._api_bridge, ["GET"], "互通状态"
        )
        # 旧路径兼容：从 astrbot_plugin_bridge 拆出后，旧插件名下不再注册 worklog 路由，
        # 这里保留一份旧路径别名，避免浏览器缓存里的旧面板链接 404（升级用户友好）
        LEGACY_P = "astrbot_plugin_bridge"
        if LEGACY_P != P:
            ctx.register_web_api(f"/{LEGACY_P}/worklog", self._serve_page, ["GET"], "工作日志面板(旧路径)")
            ctx.register_web_api(f"/{LEGACY_P}/worklog/api/search", self._api_search, ["GET", "POST"], "搜索日志(旧路径)")
            ctx.register_web_api(f"/{LEGACY_P}/worklog/api/stats", self._api_stats, ["GET", "POST"], "日志统计(旧路径)")
            ctx.register_web_api(f"/{LEGACY_P}/worklog/api/delete", self._api_delete, ["POST"], "删除日志(旧路径)")
            ctx.register_web_api(f"/{LEGACY_P}/worklog/api/record", self._api_record, ["POST"], "写入日志(旧路径)")
            ctx.register_web_api(f"/{LEGACY_P}/worklog/api/bridge", self._api_bridge, ["GET"], "互通状态(旧路径)")
        logger.info(f"worklog WUI 面板已注册: /api/plugins/extensions/{P}/worklog")

    # ── LLM 请求注入：工具调用时按配置提示词引导记录 ──────
    if _HAS_LLM_HOOK:

        @on_llm_request()
        async def _inject_record_prompt(self, event: AstrMessageEvent, req) -> None:
            """有工具可调用时，把配置的记录提示词注入系统提示，引导 AI 判断本次修改并记录。"""
            if not self.auto_record or not self.summary_prompt:
                return
            try:
                # 只有本次请求带工具时才注入，避免干扰普通聊天
                if getattr(req, "func_tool", None) is None:
                    return
                extra = f"\n\n【工作记录指令】\n{self.summary_prompt}"
                if getattr(req, "system_prompt", None):
                    req.system_prompt += extra
                else:
                    req.system_prompt = extra
            except Exception as e:
                logger.error(f"worklog 注入记录提示词失败: {e}")

    # ── 页面 ──────────────────────────────────────────────
    async def _serve_page(self):
        from starlette.responses import Response

        index = self._pages_dir / "index.html"
        if index.exists():
            return Response(
                content=index.read_text(encoding="utf-8"),
                media_type="text/html",
                headers={"Cache-Control": "no-store, max-age=0"},
            )
        return Response(content="worklog panel not found", status_code=404)

    # ── 参数解析：兼容 GET / POST(form/json) ──────────────
    async def _get_param(self, key, default=None):
        from quart import request

        val = request.args.get(key)
        if val is None and request.method == "POST":
            try:
                data = await request.get_json(silent=True)
                if data is None:
                    data = await request.form
                if isinstance(data, dict):
                    val = data.get(key)
            except Exception:
                val = None
        return val if val is not None else default

    # ── LivingMemory 同步 ─────────────────────────────────
    async def _sync_to_memory(self, record: dict) -> bool:
        """把一条工作日志同步进 LivingMemory，importance 调高便于召回。"""
        if self.memory_engine is None:
            try:
                self.memory_engine = self._fetch_memory_engine()
                if self.memory_engine is not None:
                    self._memory_ready = True
            except Exception:
                pass
        if self.memory_engine is None:
            return False
        try:
            params = record.get("params") or ""
            result = record.get("result") or ""
            summary = record.get("summary") or ""
            if summary:
                content = f"[worklog] {record.get('tool_name', '')} {params} -> {result} | 总结: {summary}"
            else:
                content = f"[worklog] {record.get('tool_name', '')} {params} -> {result}"
            await self.memory_engine.add_memory(
                content=content,
                session_id=record.get("session_id") or None,
                importance=0.7,
                metadata={
                    "type": "worklog",
                    "log_id": record.get("id"),
                    "platform": record.get("platform", ""),
                    "user_id": record.get("user_id", ""),
                    "ts": int(time.time()),
                },
            )
            return True
        except Exception as e:
            logger.error(f"worklog 同步 LivingMemory 失败: {e}")
            return False

    # ── API：搜索 ─────────────────────────────────────────
    async def _api_search(self):
        from quart import jsonify

        try:
            data = self.worklog.search(
                keyword=await self._get_param("keyword"),
                start_date=await self._get_param("start_date"),
                end_date=await self._get_param("end_date"),
                page=int(await self._get_param("page", 1)),
                page_size=int(await self._get_param("page_size", 20)),
            )
            return jsonify({"code": 0, "msg": "ok", "data": data})
        except Exception as e:
            logger.error(f"worklog search error: {e}")
            return jsonify({"code": 1, "msg": str(e), "data": None}), 500

    # ── API：统计 ─────────────────────────────────────────
    async def _api_stats(self):
        from quart import jsonify

        try:
            data = self.worklog.stats(
                start_date=await self._get_param("start_date"),
                end_date=await self._get_param("end_date"),
            )
            return jsonify({"code": 0, "msg": "ok", "data": data})
        except Exception as e:
            logger.error(f"worklog stats error: {e}")
            return jsonify({"code": 1, "msg": str(e), "data": None}), 500

    # ── API：删除 ─────────────────────────────────────────
    async def _api_delete(self):
        from quart import jsonify

        try:
            log_id = await self._get_param("id")
            if not log_id:
                return jsonify({"code": 1, "msg": "缺少 id 参数", "data": None})
            deleted = self.worklog.delete(int(log_id))
            return jsonify(
                {
                    "code": 0,
                    "msg": "ok" if deleted else "记录不存在",
                    "data": {"deleted": deleted},
                }
            )
        except Exception as e:
            logger.error(f"worklog delete error: {e}")
            return jsonify({"code": 1, "msg": str(e), "data": None}), 500

    # ── API：写入 ─────────────────────────────────────────
    async def _api_record(self):
        from quart import jsonify

        try:
            tool_name = await self._get_param("tool_name", "")
            params = await self._get_param("params")
            result = await self._get_param("result")
            status = await self._get_param("status", "ok")
            duration_ms = int(await self._get_param("duration_ms", 0) or 0)
            session_id = await self._get_param("session_id", "")
            platform = await self._get_param("platform", "")
            user_id = await self._get_param("user_id", "")
            summary = await self._get_param("summary", "")

            log_id = self.worklog.add(
                tool_name=tool_name,
                params=params,
                result=result,
                status=status,
                duration_ms=duration_ms,
                session_id=session_id,
                platform=platform,
                user_id=user_id,
                summary=summary,
            )
            synced = await self._sync_to_memory(
                {
                    "id": log_id,
                    "tool_name": tool_name,
                    "params": params,
                    "result": result,
                    "status": status,
                    "session_id": session_id,
                    "platform": platform,
                    "user_id": user_id,
                    "summary": summary,
                }
            )
            return jsonify(
                {
                    "code": 0,
                    "msg": "ok",
                    "data": {"id": log_id, "memory_synced": synced},
                }
            )
        except Exception as e:
            logger.error(f"worklog record error: {e}")
            return jsonify({"code": 1, "msg": str(e), "data": None}), 500

    # ── API：互通状态 ─────────────────────────────────────
    async def _api_bridge(self):
        from quart import jsonify

        if self.memory_engine is None:
            try:
                self.memory_engine = self._fetch_memory_engine()
                if self.memory_engine is not None:
                    self._memory_ready = True
            except Exception:
                pass

        return jsonify(
            {
                "code": 0,
                "msg": "ok",
                "data": {
                    "memory_connected": self._memory_ready,
                    "engine": (
                        type(self.memory_engine).__name__ if self.memory_engine else None
                    ),
                    "mode": "livingmemory" if self._memory_ready else "sqlite_local",
                },
            }
        )

    # ── LLM 工具：记录工作日志 ────────────────────────────
    if _HAS_LLM_TOOL:

        @astr_llm_tool(name="worklog_add")
        async def _llm_worklog_add(
            self, event, content: str, summary: str = "", session_id: str = "", platform: str = ""
        ) -> str:
            """把一段干活内容记入工作日志，永久存证（SQLite）并同步进共享记忆库。
            适用于：完成了部署、修好了 bug、推进了项目等值得留档的事情。

            Args:
                content(string): 要记录的工作内容，尽量具体完整，包含做了什么和结果
                summary(string): 一句话总结本次修改了什么（改动对象、内容、结果），可留空
                session_id(string): 会话标识，可留空
                platform(string): 来源平台，如 qq / web，可留空
            """
            try:
                log_id = self.worklog.add(
                    tool_name="worklog_add",
                    params={"content": content},
                    result="",
                    status="ok",
                    session_id=session_id,
                    platform=platform,
                    user_id=str(event.get_sender_id() or "") if event else "",
                    summary=summary,
                )
                synced = await self._sync_to_memory(
                    {
                        "id": log_id,
                        "tool_name": "worklog_add",
                        "params": {"content": content},
                        "result": "",
                        "status": "ok",
                        "session_id": session_id,
                        "platform": platform,
                        "user_id": str(event.get_sender_id() or "") if event else "",
                        "summary": summary,
                    }
                )
                return (
                    f"已记录工作日志（id={log_id}），记忆库同步{'成功' if synced else '未启用（本地模式）'}"
                )
            except Exception as e:
                logger.error(f"worklog_add error: {e}")
                return f"记录失败: {e}"

        @astr_llm_tool(name="worklog_search")
        async def _llm_worklog_search(
            self, event, keyword: str = "", k: int = 5
        ) -> str:
            """检索历史工作日志，优先查共享记忆库，查不到再回退本地 SQLite。
            适用于：回顾某件事做过没有、查之前的操作细节和结果。

            Args:
                keyword(string): 检索关键词，如"部署"、"快照"、"修复"
                k(number): 最多返回多少条，默认 5
            """
            try:
                results = []
                engine = self.memory_engine or self._fetch_memory_engine()
                if engine is not None:
                    try:
                        hits = await engine.search_memories(
                            query=keyword or "worklog", k=int(k), session_id=None
                        )
                        for h in hits:
                            results.append(str(getattr(h, "content", h)))
                    except Exception as e:
                        logger.error(f"memory search fallback: {e}")

                if not results and keyword:
                    data = self.worklog.search(keyword=keyword, page=1, page_size=int(k))
                    results = [
                        f"[{r['created_at']}] {r['tool_name']}: {r['params']}"
                        for r in data.get("items", [])
                    ]

                if not results:
                    return "没有找到相关工作日志"
                return "\n".join(results[: int(k)])
            except Exception as e:
                logger.error(f"worklog_search error: {e}")
                return f"检索失败: {e}"

        @astr_llm_tool(name="worklog_delete")
        async def _llm_worklog_delete(
            self, event, log_id: int, confirm: bool = False
        ) -> str:
            """删除一条工作日志记录（按 id），删除后不可恢复。
            适用于：某条记录写错了、内容需要清除时。

            Args:
                log_id(number): 要删除的日��记录 id
                confirm(boolean): 确认开关，必须为 true 才会真正执行删除
            """
            if not confirm:
                return f"删除操作需要确认，请确认要删除 id={log_id} 的记录（confirm=true）"
            try:
                deleted = self.worklog.delete(log_id)
                if deleted:
                    return f"已删除工作日志（id={log_id}）"
                return f"未找到 id={log_id} 的日志记录"
            except Exception as e:
                logger.error(f"worklog_delete error: {e}")
                return f"删除失败: {e}"