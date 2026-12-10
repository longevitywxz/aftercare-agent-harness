import hashlib
import math
import re
from sqlalchemy import select, update, or_
from ..db import knowledge
from ..contracts import Problem
from .providers import Provider


def demo_embedding(text, dimensions):
    tokens = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", text.lower())
    vector = [0.0] * dimensions
    for token in tokens:
        digest = hashlib.sha256(token.encode()).digest()
        vector[int.from_bytes(digest[:4], "big") % dimensions] += 1.0
    length = math.sqrt(sum(x * x for x in vector)) or 1
    return [v / length for v in vector]


def evidence_excerpt(row):
    resolution = row.get("resolution_text")
    if resolution is not None:
        background = row.get("problem_context") or ""
        suffix = (
            "\n[问题背景已截断；已审核处置结果完整保留]"
            if len(background) > 600
            else ""
        )
        return (
            "人工审核的处置结果："
            + resolution
            + "\n问题背景："
            + background[:600]
            + suffix
        )
    content = row["content"]
    return content[:1200] + (
        "\n[以上为部分资料；内容已截断]" if len(content) > 1200 else ""
    )


class KnowledgeSearch:
    def __init__(self, db, settings, provider=None, milvus=None):
        self.db, self.settings = db, settings
        self.provider = provider or Provider(settings)
        self._milvus = milvus
        source = (
            "demo-hash-v1"
            if settings.embedding_mode == "demo"
            else settings.embedding_name
        )
        self.signature = hashlib.sha256(
            f"schema2:preprocess-v1:{settings.model_base_url}:{settings.embedding_mode}:{source}:{settings.embedding_dimensions}".encode()
        ).hexdigest()
        self.collection_name = settings.milvus_collection + "_" + self.signature[:10]

    def embedding(self, text, budget=None):
        if self.settings.embedding_mode == "demo":
            return demo_embedding(text, self.settings.embedding_dimensions)
        result = self.provider.post(
            self.settings.model_base_url.rstrip("/") + "/embeddings",
            {
                "model": self.settings.embedding_name,
                "input": text,
                "dimensions": self.settings.embedding_dimensions,
            },
            budget=budget,
            service="embedding",
        )
        vector = result["data"][0]["embedding"]
        if len(vector) != self.settings.embedding_dimensions:
            raise Problem("EmbeddingShape", "Embedding维度与索引不一致。", 503)
        return vector

    def client(self):
        if self._milvus is None:
            from pymilvus import MilvusClient

            self._milvus = MilvusClient(uri=self.settings.milvus_uri, timeout=5)
        return self._milvus

    def _approved(self, owner=None):
        with self.db.engine.connect() as conn:
            return {
                r["id"]: dict(r)
                for r in conn.execute(
                    select(knowledge).where(
                        knowledge.c.status == "APPROVED",
                        or_(
                            knowledge.c.owner_id.is_(None),
                            knowledge.c.owner_id == owner,
                        )
                        if owner is not None
                        else knowledge.c.owner_id.is_(None),
                    )
                ).mappings()
            }

    def search(self, query, limit=4, *, owner=None, budget=None, allowed_ids=None):
        rows = self._approved(owner)
        if allowed_ids is not None:
            permitted = set(allowed_ids)
            rows = {key: value for key, value in rows.items() if key in permitted}
            if not rows:
                return []
        if self.settings.retrieval_mode == "demo":
            query_vector = demo_embedding(query, self.settings.embedding_dimensions)
            scores = []
            for row in rows.values():
                vector = demo_embedding(
                    row["title"] + row["content"], self.settings.embedding_dimensions
                )
                scores.append((sum(a * b for a, b in zip(query_vector, vector)), row))
            selected = [
                row
                for score, row in sorted(
                    scores, key=lambda item: item[0], reverse=True
                )[:limit]
            ]
        elif self.settings.retrieval_mode == "milvus":
            owner_filter = "owner_id == 0" if owner is None else f"owner_id in [0, {int(owner)}]"
            if allowed_ids is not None:
                owner_filter += " and knowledge_id in [" + ",".join(map(str, sorted(rows))) + "]"
            try:
                raw = self.client().search(
                    collection_name=self.collection_name,
                    data=[self.embedding(query, budget)],
                    filter=owner_filter,
                    limit=limit * 3,
                    output_fields=["knowledge_id", "version"],
                    search_params={"metric_type": "COSINE"},
                    consistency_level="Strong",
                )
            except Problem:
                raise
            except Exception as exc:
                raise Problem(
                    "RetrievalUnavailable",
                    "向量检索暂时不可用，后台将按预算有限重试。",
                    503,
                    True,
                ) from exc
            selected = []
            for hit in raw[0]:
                entity = hit.get("entity", {})
                identifier = entity.get("knowledge_id", hit["id"])
                row = rows.get(int(identifier))
                # SQL approval and source version are authoritative, even if an index has stale entries.
                if (
                    row
                    and row["version"] == entity.get("version")
                    and row not in selected
                ):
                    selected.append(row)
            if selected and self.settings.embedding_mode == "live":
                reranked = self.provider.post(
                    self.settings.rerank_url,
                    {
                        "model": self.settings.rerank_name,
                        "input": {
                            "query": query,
                            "documents": [evidence_excerpt(r) for r in selected],
                        },
                        "parameters": {"top_n": limit, "return_documents": False},
                    },
                    budget=budget,
                    service="rerank",
                )
                selected = [selected[r["index"]] for r in reranked["output"]["results"]]
            else:
                selected = selected[:limit]
        else:
            raise ValueError("No implicit retrieval fallback")
        return [
            {
                "id": row["id"],
                "title": row["title"],
                "version": row["version"],
                "excerpt": evidence_excerpt(row),
            }
            for row in selected
        ]

    def sync_pending(self):
        if self.settings.retrieval_mode != "milvus":
            return 0
        if self.settings.embedding_mode == "live":
            raise Problem(
                "LiveBulkIndexDisabled",
                "本轮禁止真实Embedding批量索引；需独立授权与持久账本，不能复用在线请求预算。",
                503,
                False,
            )
        client = self.client()
        name = self.collection_name
        created = not client.has_collection(name)
        index_signature = hashlib.sha256(
            (self.signature + "|" + name).encode()
        ).hexdigest()
        if created:
            from pymilvus import DataType

            schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
            schema.add_field("id", DataType.INT64, is_primary=True)
            schema.add_field("knowledge_id", DataType.INT64)
            schema.add_field("version", DataType.INT64)
            schema.add_field("owner_id", DataType.INT64)
            schema.add_field(
                "vector", DataType.FLOAT_VECTOR, dim=self.settings.embedding_dimensions
            )
            index = client.prepare_index_params()
            index.add_index("vector", index_type="FLAT", metric_type="COSINE")
            client.create_collection(
                collection_name=name, schema=schema, index_params=index
            )
        with self.db.engine.connect() as conn:
            approved = [
                dict(r)
                for r in conn.execute(
                    select(knowledge).where(knowledge.c.status == "APPROVED")
                ).mappings()
            ]
        # SQL 'INDEXED' is intent, not proof that the target collection still has a
        # row after a new namespace, partial write, external deletion or restart.
        # Query only approved IDs in bounded batches. Live bulk remains blocked above.
        present = {}
        if not created:
            for start in range(0, len(approved), 128):
                batch = approved[start : start + 128]
                found = client.query(
                    collection_name=name,
                    filter="id in [" + ",".join(str(r["id"]) for r in batch) + "]",
                    output_fields=["id", "knowledge_id", "version", "owner_id"],
                    consistency_level="Strong",
                )
                batch_ids = {row["id"] for row in batch}
                present.update(
                    {
                        int(row["id"]): row
                        for row in found
                        if row.get("id") == row.get("knowledge_id")
                        and row.get("id") in batch_ids
                    }
                )
        rows = []
        for row in approved:
            indexed = present.get(row["id"], {})
            if (
                row["index_status"] != "INDEXED"
                or row["index_signature"] != index_signature
                or indexed.get("version") != row["version"]
                or indexed.get("owner_id") != (row["owner_id"] or 0)
            ):
                rows.append(row)
        count = 0
        for row in rows:
            try:
                vector = self.embedding(row["title"] + "\n" + row["content"])
                client.upsert(
                    collection_name=name,
                    data=[
                        {
                            "id": row["id"],
                            "knowledge_id": row["id"],
                            "version": row["version"],
                            "owner_id": row["owner_id"] or 0,
                            "vector": vector,
                        }
                    ],
                )
                with self.db.engine.begin() as conn:
                    conn.execute(
                        update(knowledge)
                        .where(
                            knowledge.c.id == row["id"],
                            knowledge.c.status == "APPROVED",
                            knowledge.c.version == row["version"],
                        )
                        .values(
                            index_status="INDEXED",
                            index_signature=index_signature,
                            index_error=None,
                        )
                    )
                count += 1
            except Problem as exc:
                with self.db.engine.begin() as conn:
                    conn.execute(
                        update(knowledge)
                        .where(knowledge.c.id == row["id"])
                        .values(
                            index_status="ERROR",
                            index_signature=index_signature,
                            index_error=exc.message,
                        )
                    )
                raise
        if count:
            client.flush(collection_name=name)
        return count
