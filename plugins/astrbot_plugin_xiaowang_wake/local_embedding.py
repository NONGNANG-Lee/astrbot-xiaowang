"""Local Chinese embeddings for the native AstrBot knowledge base."""

from __future__ import annotations

import asyncio
import hashlib
import sys
from pathlib import Path

from astrbot.core.provider.entities import ProviderType
from astrbot.core.provider.provider import EmbeddingProvider
from astrbot.core.provider.register import provider_cls_map, register_provider_adapter
from astrbot.core.star.star_tools import StarTools

PLUGIN_NAME = "astrbot_plugin_xiaowang_wake"
PROVIDER_TYPE = "xiaowang_bge_local"
EMBEDDING_ID = "xiaowang-bge-small-zh-v1.5"
MODEL = "bge-small-zh-v1.5"
DIMENSIONS = 512
HASHES = {
    "model_quantized.onnx": "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
}


def provider_config() -> dict:
    return {
        "id": EMBEDDING_ID,
        "type": PROVIDER_TYPE,
        "provider_type": ProviderType.EMBEDDING.value,
        "enable": True,
        "embedding_model": MODEL,
        "embedding_dimensions": DIMENSIONS,
    }


class LocalEmbedding(EmbeddingProvider):
    """Serve normalized CLS vectors on the CPU. Never send texts out for indexing."""

    def __init__(self, provider_config: dict, provider_settings: dict):
        super().__init__(provider_config, provider_settings)
        self.set_model(MODEL)
        self._lock = asyncio.Lock()
        self._encoder = None

    @staticmethod
    def _load():
        import onnxruntime as ort

        root = Path(StarTools.get_data_dir(PLUGIN_NAME))
        assets = root / MODEL
        for name, expected in HASHES.items():
            with (assets / name).open("rb") as file:
                if hashlib.file_digest(file, "sha256").hexdigest() != expected:
                    raise ValueError(f"Unexpected checksum for {name}")

        # The tokenizer wheel is bundled under plugin_data, outside global packages.
        vendor = str(root / "vendor")
        sys.path.append(vendor)
        try:
            from tokenizers import Tokenizer
        finally:
            sys.path.remove(vendor)
        tokenizer = Tokenizer.from_file(str(assets / "tokenizer.json"))
        tokenizer.enable_truncation(max_length=512)
        tokenizer.enable_padding(pad_id=tokenizer.token_to_id("[PAD]"), pad_token="[PAD]")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        session = ort.InferenceSession(
            str(assets / "model_quantized.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        return tokenizer, session

    @staticmethod
    def _encode(encoder, texts: list[str]) -> list[list[float]]:
        import numpy as np

        tokenizer, session = encoder
        vectors = []
        # Keep dynamic quantization independent of other documents in a batch.
        for text in texts:
            tokens = tokenizer.encode(text[:8192])
            inputs = {
                "input_ids": np.asarray([tokens.ids], dtype=np.int64),
                "attention_mask": np.asarray([tokens.attention_mask], dtype=np.int64),
                "token_type_ids": np.asarray([tokens.type_ids], dtype=np.int64),
            }
            hidden = session.run(["last_hidden_state"], inputs)[0][0, 0]
            norm = np.linalg.norm(hidden)
            if len(hidden) != DIMENSIONS or not np.isfinite(norm) or norm <= 0:
                raise ValueError("Invalid local embedding")
            vectors.append((hidden / norm).tolist())
        return vectors

    def get_dim(self) -> int:
        return DIMENSIONS

    async def get_embedding(self, text: str) -> list[float]:
        return (await self.get_embeddings([text]))[0]

    async def get_embeddings(self, text: list[str]) -> list[list[float]]:
        async with self._lock:
            if self._encoder is None:
                self._encoder = await asyncio.to_thread(self._load)
            return await asyncio.to_thread(self._encode, self._encoder, text)


def register_local_embedding() -> None:
    # Plugins load before providers at startup. Reloading this plugin should
    # not add duplicate types, reload chat providers or touch any other bot.
    registered = provider_cls_map.get(PROVIDER_TYPE)
    if registered is not None:
        if getattr(registered.cls_type, "__module__", None) != __name__:
            raise RuntimeError("Embedding adapter ID already in use")
        registered.cls_type = LocalEmbedding
        return
    register_provider_adapter(
        PROVIDER_TYPE,
        "小汪群知识库使用的本地中文向量模型",
        provider_type=ProviderType.EMBEDDING,
        provider_display_name="小汪 · 本地 BGE 中文检索",
    )(LocalEmbedding)


async def ensure_local_embedding(manager) -> None:
    config = manager.get_provider_config_by_id(EMBEDDING_ID)
    if config is None:
        await manager.create_provider(provider_config())
    elif config.get("type") != PROVIDER_TYPE or not config.get("enable"):
        raise RuntimeError("Local KB provider disabled or changed")
    provider = await manager.get_provider_by_id(EMBEDDING_ID)
    if not provider or provider.provider_config.get("type") != PROVIDER_TYPE:
        raise RuntimeError("Local KB provider unavailable")
    await provider.test()
