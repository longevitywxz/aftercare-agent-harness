from dataclasses import replace
import pytest
from sqlalchemy import insert, select, update
from backend.config import Settings
from backend.db import Database, knowledge, now
from backend.infra.retrieval import KnowledgeSearch, demo_embedding
from backend.infra.providers import Provider
from backend.contracts import Problem


@pytest.fixture
def indexed(tmp_path):
    settings = Settings(
        database_url="sqlite:///" + str(tmp_path / "vectors.sqlite"),
        retrieval_mode="milvus",
    )
    db = Database(settings.database_url)
    db.init(settings)
    return db, settings


class FakeMilvus:
    def __init__(self, hits):
        self.hits = hits
        self.queries = []

    def search(self, **kwargs):
        self.queries.append(kwargs)
        return [self.hits]


class FakeProvider:
    def __init__(self, dimensions):
        self.calls = []
        self.dimensions = dimensions

    def post(self, url, payload, **kwargs):
        self.calls.append((url, payload))
        if url.endswith("/embeddings"):
            return {"data": [{"embedding": [0.0] * self.dimensions}]}
        return {
            "output": {
                "results": [
                    {"index": 1, "relevance_score": 0.9},
                    {"index": 0, "relevance_score": 0.8},
                ]
            }
        }


def test_milvus_filters_unapproved_and_stale_sql_versions(indexed):
    db, settings = indexed
    with db.engine.begin() as conn:
        pending = conn.execute(
            insert(knowledge).values(
                title="未审核",
                content="不能进入模型",
                status="PENDING",
                version=1,
                index_status="NOT_APPROVED",
                created_at=now(),
            )
        ).inserted_primary_key[0]
    client = FakeMilvus(
        [
            {"id": pending, "entity": {"knowledge_id": pending, "version": 1}},
            {"id": 1, "entity": {"knowledge_id": 1, "version": 99}},
            {"id": 2, "entity": {"knowledge_id": 2, "version": 1}},
        ]
    )
    search = KnowledgeSearch(db, settings, milvus=client)
    result = search.search("联网问题")
    assert [r["id"] for r in result] == [2]
    assert len(client.queries[0]["data"][0]) == settings.embedding_dimensions
    assert (
        settings.embedding_mode == "demo"
    )  # Infrastructure exercise; no real embedding-quality claim.


def test_live_embedding_and_reranker_contract_with_fake_provider_only(indexed):
    db, settings = indexed
    settings.embedding_mode = "live"
    provider = FakeProvider(settings.embedding_dimensions)
    client = FakeMilvus(
        [
            {"id": 1, "entity": {"knowledge_id": 1, "version": 1}},
            {"id": 2, "entity": {"knowledge_id": 2, "version": 1}},
        ]
    )
    result = KnowledgeSearch(db, settings, provider, client).search("学习机问题")
    assert [r["id"] for r in result] == [2, 1]
    assert len(provider.calls) == 2 and provider.calls[0][1]["dimensions"] == 128
    assert provider.calls[1][1]["model"] == settings.rerank_name


def test_supplier_guard_runs_before_any_http(monkeypatch, indexed):
    db, settings = indexed
    called = []
    monkeypatch.setattr("httpx.post", lambda *a, **kw: called.append(True))
    with pytest.raises(Problem, match="未授权"):
        Provider(settings).post("https://vendor.invalid", {})
    assert called == []


def test_demo_embedding_is_explicit_and_deterministic():
    assert demo_embedding("同一问题", 128) == demo_embedding("同一问题", 128)
    assert len(demo_embedding("同一问题", 128)) == 128


def test_new_collection_rebuilds_already_indexed_approved_rows(indexed):
    db, settings = indexed

    class Fields:
        def add_field(self, *args, **kwargs):
            pass

        def add_index(self, *args, **kwargs):
            pass

    class Client:
        def __init__(self):
            self.collections = {}

        def has_collection(self, name):
            return name in self.collections

        def create_schema(self, **kwargs):
            return Fields()

        def prepare_index_params(self):
            return Fields()

        def create_collection(self, collection_name, **kwargs):
            self.collections[collection_name] = []

        def upsert(self, collection_name, data):
            ids = {row["id"] for row in data}
            self.collections[collection_name] = [
                row for row in self.collections[collection_name] if row["id"] not in ids
            ] + data

        def flush(self, **kwargs):
            pass

        def query(self, collection_name, **kwargs):
            return list(self.collections[collection_name])

    client = Client()
    a = KnowledgeSearch(db, settings, milvus=client)
    assert a.sync_pending() == 3 and a.sync_pending() == 0
    b = KnowledgeSearch(
        db, replace(settings, milvus_collection="new_approved_namespace"), milvus=client
    )
    assert a.signature == b.signature and a.collection_name != b.collection_name
    assert b.sync_pending() == 3 and len(client.collections[b.collection_name]) == 3
    client.collections[b.collection_name][0]["knowledge_id"] = 2
    assert b.sync_pending() == 1
    assert all(
        row["id"] == row["knowledge_id"]
        for row in client.collections[b.collection_name]
    )
    # SQL INDEXED does not excuse a missing row in an existing target collection.
    client.collections[b.collection_name].pop()
    assert b.sync_pending() == 1 and len(client.collections[b.collection_name]) == 3
    client.collections[b.collection_name].clear()
    assert b.sync_pending() == 3 and len(client.collections[b.collection_name]) == 3
    # Even SQL state for the same collection is not proof a deleted collection still exists.
    del client.collections[b.collection_name]
    assert b.sync_pending() == 3
