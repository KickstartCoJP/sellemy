import json
import sys
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import purpose_relation_discovery as discovery


def test_production_cache_uses_existing_external_runtime_directory():
    cache = discovery.CANDIDATE_CACHE.resolve()
    assert cache.parent == discovery.DEFAULT_OUT.parent.resolve()
    assert cache.name == "purpose-candidate-ranking-cache.json"
    assert not cache.is_relative_to(discovery.ROOT.resolve())


def test_discovery_preserves_checkout_and_reuses_cached_ranking(monkeypatch, tmp_path):
    root = tmp_path / "checkout"
    data = root / "data"
    data.mkdir(parents=True)
    runtime = tmp_path / "runtime"
    cache = runtime / discovery.CANDIDATE_CACHE.name
    output = runtime / "latest.json"
    seed = root / "seed.json"
    seed.write_text("{}")
    article = {"slug": "demo", "title": "Demo"}
    model = Mock(return_value=({"articles": [{"slug": "demo", "candidates": [
        {"feature_id": "PH-DEMO", "score": 0.9, "proposed_relation_type": "core"}
    ]}]}, {}))
    monkeypatch.setitem(sys.modules, "purpose_model_adapter", Mock(candidate_ranking=model))
    monkeypatch.setattr(discovery, "CANDIDATE_CACHE", cache)
    monkeypatch.setattr(discovery, "SEED", seed)
    monkeypatch.setattr(discovery, "FEATURE_SEED", seed)
    monkeypatch.setattr(discovery, "load_articles", lambda: ([article], {}))
    monkeypatch.setattr(discovery, "load_reviewed_relations", lambda relations: [])
    monkeypatch.setattr(discovery, "load_negative_review_state", lambda: {})
    monkeypatch.setattr(discovery, "build_feature_profiles", lambda *args: {"PH-DEMO": {"title": "Demo"}})
    first = discovery.run(output=output)
    second = discovery.run(output=output)
    assert first["semantic_review_queue"] == second["semantic_review_queue"]
    assert model.call_count == 1
    assert json.loads(cache.read_text())["articles"]["demo"]["candidates"]
    assert list(data.iterdir()) == []
