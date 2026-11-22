from concurrent.futures import ThreadPoolExecutor

from services import retrieval_registry as registry
from utils.config_handler import db_conf


def test_management_retrieval_and_deposition_share_stores_and_isolate_feedback(monkeypatch):
    for name in ("_knowledge_store", "_feedback_store", "_retriever", "_feedback_retriever", "_deposition_worker"):
        monkeypatch.setattr(registry, name, None)
    created = []

    def create(collection):
        store = object()
        created.append((collection, store))
        return store

    monkeypatch.setattr(registry, "_create_store", create)
    monkeypatch.setitem(registry.rag_conf, "knowledge_deposition", {"enabled": True})
    with ThreadPoolExecutor(max_workers=8) as pool:
        stores = list(pool.map(registry.get_store, ["environment", "task", "feedback"] * 8))
    standard, feedback = registry.get_store("expert"), registry.get_store("feedback")
    assert standard is not feedback
    assert all(store is (feedback if i % 3 == 2 else standard) for i, store in enumerate(stores))
    assert len(created) == 2
    assert {name for name, store in created} == {db_conf["data_collection_name"], db_conf["feedback_collection_name"]}
    assert registry.get_tiered_retriever().standard is standard
    assert registry.get_deposition_worker().promoter.store is standard
    assert registry.get_feedback_retriever().standard is feedback
    assert registry.get_feedback_retriever().unified_backend is None
