import pytest
@pytest.fixture(autouse=True)
def isolated_common_review_registry(tmp_path,monkeypatch):
    monkeypatch.setenv('SELLEMY_AI_OS_CANONICAL_ROOT',str(tmp_path/'review-registry'))
