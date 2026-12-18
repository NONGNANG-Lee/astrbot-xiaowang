"""Attach evidence to the native chunk, without including it in search text."""

from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256

from astrbot.core.knowledge_base.kb_helper import KBHelper

from .speakers import Source, valid_sender_id


def fact_hash(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


class _SourceIndex:
    """One upload's view of the existing index. Other writers are unaffected."""

    def __init__(self, index, sources: tuple[Source, ...]):
        self._index = index
        self._sources = sources

    def __getattr__(self, attr):
        return getattr(self._index, attr)

    async def insert_batch(self, *, contents, metadatas, **kwargs):
        if len(contents) != 1 or len(metadatas) != 1:
            raise ValueError("Expected one chunk per learned fact")
        metadata = {
            **metadatas[0],
            "xiaowang_sources": [asdict(s) for s in self._sources],
            "xiaowang_fact_sha256": fact_hash(contents[0]),
        }
        return await self._index.insert_batch(contents=contents, metadatas=[metadata], **kwargs)


class _NoteUpload(KBHelper):
    """Use AstrBot's upload, rollback, stats and deletion logic unmodified.

    AstrBot 4.30 does not expose a metadata option on upload_document. Supply
    a request-local index adapter at its normal insertion boundary. The source
    list is committed with the text in the very same document-storage row.
    """

    def __init__(self, owner: KBHelper, sources: tuple[Source, ...]):
        self._owner = owner
        self._sources = sources

    def __getattr__(self, attr):
        return getattr(self._owner, attr)

    async def _ensure_vec_db(self):
        self.vec_db = _SourceIndex(await self._owner._ensure_vec_db(), self._sources)
        return self.vec_db

    async def refresh_kb(self):
        await self._owner.refresh_kb()


async def upload_note(helper: KBHelper, topic: str, fact: str, sources: tuple[Source, ...]):
    if not 1 <= len(sources) <= 3 or any(
        not valid_sender_id(s.sender_id) or type(s.history_id) is not int or s.history_id <= 0
        for s in sources
    ):
        raise ValueError("Missing verified source")
    return await _NoteUpload(helper, sources).upload_document(
        file_name=topic + ".txt",
        file_type="txt",
        file_content=None,
        pre_chunked_text=[fact],
        batch_size=1,
        tasks_limit=1,
        max_retries=1,
    )
