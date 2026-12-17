import hashlib
import json
import pytest

from designer_codex_environment import _reviewed_independent_source_matches as match

@pytest.fixture
def bundle(tmp_path):
    core = tmp_path/'core'
    purpose = tmp_path/'purpose'
    (core/'ops').mkdir(parents=True)
    (purpose/'pipeline').mkdir(parents=True)
    names = ('pipeline/purpose_auto_production.py', 'pipeline/purpose_regular_ops_tick.py')
    for name in names:
        (purpose/name).write_text(name)
    hashes = {n: hashlib.sha256((purpose/n).read_bytes()).hexdigest() for n in names}
    manifest = core/'ops/purpose-designer-reviewed-independent-source.json'
    manifest.write_text(json.dumps({'schema':'sellemy-purpose-designer-approved-source/v1','files':hashes}))
    return core, purpose, names, hashes, manifest

def test_exact_and_other_hash(bundle):
    core, purpose, names, hashes, _ = bundle
    assert match(core, purpose, hashes[names[0]])
    assert not match(core, purpose, '0'*64)

@pytest.mark.parametrize('index', [0,1])
def test_drift_in_either_file_fails(bundle,index):
    core, purpose, names, hashes, _ = bundle
    (purpose/names[index]).write_text('drifted')
    assert not match(core, purpose, hashes[names[0]])

def test_symlink_and_missing_manifest_refused(bundle):
    core, purpose, names, hashes, manifest = bundle
    target = purpose/names[1]
    moved = target.with_suffix('.bak')
    target.rename(moved)
    target.symlink_to(moved)
    assert not match(core, purpose, hashes[names[0]])
    manifest.unlink()
    assert not match(core, purpose, hashes[names[0]])

def test_bad_schema_and_extra_path_refused(bundle):
    core, purpose, names, hashes, manifest = bundle
    manifest.write_text(json.dumps({'schema':'wrong','files':hashes}))
    assert not match(core, purpose, hashes[names[0]])
    manifest.write_text(json.dumps({'schema':'sellemy-purpose-designer-approved-source/v1','files':{**hashes,'extra':'0'*64}}))
    assert not match(core, purpose, hashes[names[0]])
