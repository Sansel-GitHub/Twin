import logging
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, cast

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from twin.gateway import GatewayClient

logger = logging.getLogger("twin.knowledge")

EMBEDDING_DIMS = 1024

# 四类知识永不混检索（PRD 4.3）
NAMESPACES: Dict[str, str] = {
    "me": "twin_me",
    "books": "twin_books",
    "method": "twin_method",
    "benchmark": "twin_benchmark",
}


class KnowledgeStore:
    def __init__(self, path: Path, enabled: bool = True) -> None:
        self._path = path
        self._enabled = enabled
        self._client: Optional[QdrantClient] = None

    @property
    def client(self) -> QdrantClient:
        if self._client is None:
            self._client = QdrantClient(path=str(self._path))
        return self._client

    def ensure_namespaces(self) -> None:
        if not self._enabled:
            return
        existing = {c.name for c in self.client.get_collections().collections}
        for collection in NAMESPACES.values():
            if collection not in existing:
                self.client.create_collection(
                    collection_name=collection,
                    vectors_config=VectorParams(
                        size=EMBEDDING_DIMS, distance=Distance.COSINE
                    ),
                )
                logger.info("created qdrant collection %s", collection)

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    async def add_text(
        self,
        gateway: GatewayClient,
        namespace: str,
        text: str,
        payload: Optional[Dict[str, Any]] = None,
        embed_model: str = "",
    ) -> str:
        if namespace not in NAMESPACES:
            raise ValueError("unknown namespace: %s" % namespace)
        if not self._enabled:
            raise RuntimeError("knowledge store is disabled")
        vector = (await gateway.embed(embed_model, [text]))[0]
        point_id = uuid.uuid4().hex
        body = {"text": text}
        body.update(payload or {})
        self.client.upsert(
            collection_name=NAMESPACES[namespace],
            points=[PointStruct(id=point_id, vector=vector, payload=body)],
        )
        return point_id

    async def search(
        self,
        gateway: GatewayClient,
        namespace: str,
        query: str,
        limit: int = 5,
        embed_model: str = "",
    ) -> List[Dict[str, Any]]:
        if namespace not in NAMESPACES:
            raise ValueError("unknown namespace: %s" % namespace)
        if not self._enabled:
            raise RuntimeError("knowledge store is disabled")
        vector = (await gateway.embed(embed_model, [query]))[0]
        collection = NAMESPACES[namespace]
        if hasattr(self.client, "query_points"):
            points = self.client.query_points(
                collection_name=collection, query=vector, limit=limit
            ).points
        else:  # 旧版 qdrant-client
            points = cast(Any, self.client).search(
                collection_name=collection, query_vector=vector, limit=limit
            )
        return [
            {"id": str(p.id), "score": p.score, "payload": p.payload}
            for p in points
        ]
