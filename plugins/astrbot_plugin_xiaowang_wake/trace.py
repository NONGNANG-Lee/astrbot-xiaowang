"""Read-only, signed-in AstrBot dashboard view of Xiao Wang's group sources."""

from __future__ import annotations

import json
import re
from datetime import UTC

from sqlalchemy import func, select

from astrbot.api import logger
from astrbot.api.web import error_response, json_response, request
from astrbot.core.db.vec_db.faiss_impl.document_storage import Document
from astrbot.core.workspace import API_KEY_USERNAME_PREFIX

from .knowledge import _MARKER
from .local_embedding import EMBEDDING_ID, PLUGIN_NAME
from .provenance import fact_hash
from .speakers import valid_sender_id

ROUTE = f"/{PLUGIN_NAME}/page/sources"
PAGE_SIZE = 12
HEADERS = {"Cache-Control": "private, no-store"}


def _read_sources(meta: dict, text: str) -> tuple[str, list]:
    sources = meta.get("xiaowang_sources")
    if not sources:
        return "missing", []
    if meta.get("xiaowang_fact_sha256") != fact_hash(text):
        return "changed", []
    if not isinstance(sources, list) or len(sources) > 3:
        return "invalid", []
    result = []
    for row in sources:
        if (
            not isinstance(row, dict)
            or not valid_sender_id(row.get("sender_id"))
            or type(row.get("history_id")) is not int
            or row["history_id"] <= 0
        ):
            return "invalid", []
        result.append(
            {
                "sender_id": row["sender_id"],
                "history_id": row["history_id"],
                "recorded_at": str(row.get("recorded_at") or "")[:35],
            }
        )
    return "ok", result


async def _entries(helper, docs):
    # Only display chunks whose parent document still exists in the selected KB.
    # Read local storage directly, without running an embedding or a chat model.
    store = helper.vec_db.document_storage
    query = select(Document.text, Document.metadata_).where(
        func.json_extract(Document.metadata_, "$.kb_doc_id").in_([d.doc_id for d in docs]),
        func.json_extract(Document.metadata_, "$.kb_id") == helper.kb.kb_id,
        func.json_extract(Document.metadata_, "$.chunk_index") == 0,
    )
    async with store.get_session() as session:
        rows = (await session.execute(query)).all()
    chunks = {}
    for text, raw in rows:
        meta = json.loads(raw)
        chunks[meta["kb_doc_id"]] = (text, meta)
    for doc in docs:
        if doc.doc_id not in chunks:
            continue
        text, meta = chunks[doc.doc_id]
        status, sources = _read_sources(meta, text)
        created = doc.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        yield {
            "title": doc.doc_name.removesuffix(".txt"),
            "text": text[:400],
            "doc_id": doc.doc_id,
            "created_at": created.isoformat(timespec="seconds"),
            "status": status,
            "sources": sources,
        }


async def lookup(knowledge, group: str, query: str, offset: int) -> dict:
    kbs = await knowledge.context.kb_manager.list_kbs()
    groups = [
        {"name": kb.kb_name, "count": kb.doc_count}
        for kb in kbs
        if kb.embedding_provider_id == EMBEDDING_ID
        and (kb.description or "").startswith(_MARKER)
        and re.fullmatch(r"小汪群知识-[0-9a-f]{16}", kb.kb_name)
    ]
    groups.sort(key=lambda item: (-item["count"], item["name"]))
    if not group and groups:
        group = groups[0]["name"]
    result = {"groups": groups, "group": group, "items": [], "more": False}
    if not groups:
        return result
    if group not in {g["name"] for g in groups}:
        raise ValueError("Unknown group")
    helper = await knowledge._helper(group.rsplit("-", 1)[1])
    if helper is None or not helper.kb.doc_count:
        return result
    query = query.strip().casefold()
    cursor = 0
    while True:
        docs = await helper.list_documents(offset=cursor, limit=64)
        if not docs:
            break
        async for item in _entries(helper, docs):
            fields = [item["title"], item["text"], item["doc_id"]]
            for source in item["sources"]:
                fields.extend([source["sender_id"], f"#{source['history_id']}"])
            if query and not any(query in field.casefold() for field in fields):
                continue
            if offset:
                offset -= 1
                continue
            if len(result["items"]) == PAGE_SIZE:
                result["more"] = True
                return result
            result["items"].append(item)
        cursor += len(docs)
        if len(docs) < 64:
            break
    return result


class TracePage:
    def __init__(self, knowledge):
        self.knowledge = knowledge

    def register(self):
        self.knowledge.context.register_web_api(
            ROUTE, self.view, ["POST"], "小汪知识溯源（仅限已登录的管理后台）"
        )

    def close(self):
        routes = self.knowledge.context.registered_web_apis
        routes[:] = [r for r in routes if r[0] != ROUTE or r[1] != self.view]

    async def view(self):
        # AstrBot authenticates the route. Refuse general plugin API keys too.
        if (
            not request.username
            or request.username.startswith(API_KEY_USERNAME_PREFIX)
            or request.plugin_name != PLUGIN_NAME
            or self.knowledge._closed
        ):
            return error_response("仅限已登录的管理后台", status_code=403, headers=HEADERS)
        data = await request.json()
        if not isinstance(data, dict):
            return error_response("参数无效", status_code=400, headers=HEADERS)
        group, query, page = data.get("group", ""), data.get("query", ""), data.get("page", 1)
        if (
            not isinstance(group, str)
            or len(group) > 64
            or not isinstance(query, str)
            or len(query) > 200
            or type(page) is not int
            or not 1 <= page <= 100000
        ):
            return error_response("查询条件无效", status_code=400, headers=HEADERS)
        try:
            result = await lookup(self.knowledge, group, query, (page - 1) * PAGE_SIZE)
        except ValueError:
            return error_response("未找到对应的群知识库", status_code=404, headers=HEADERS)
        except Exception as exc:
            logger.warning("[xiaowang_kb] Source lookup failed: %s", type(exc).__name__)
            return error_response("读取来源失败，请刷新重试", status_code=503, headers=HEADERS)
        return json_response({"status": "ok", "data": result}, headers=HEADERS)
