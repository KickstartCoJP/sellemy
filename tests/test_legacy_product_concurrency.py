"""Recovery batch contracts; all processes and state are isolated test fixtures."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import threading
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pipeline'))

import growth_runtime as runtime
import product_candidate_registry as registry
import role_stage_client as client
import role_stage_exec as owner


def test_batch_actual_overlap_bounded_unique_and_failure_isolated(monkeypatch):
    # A serial launch would time out at the barrier. This also tests the
    # real coordinator's receipt/error parsing without any production I/O.
    collected = threading.Barrier(3, timeout=5)
    started = []
    expected = {'a': {}, 'b': {'parallel_recovery_revision': 'r2'},
                'c': {'parallel_recovery_revision': 'r3'}}

    def start(role, slug, cache_only):
        assert role == 'product' and not cache_only
        started.append(slug)
        reply = {'ok': slug != 'b', 'result': {'slug': slug}, 'error': 'existing QA rejection'}
        return subprocess.Popen([sys.executable, '-c',
            'import sys,json,re; req=json.load(sys.stdin); expected=json.loads(sys.argv[1]); token=req.pop("parallel_attempt_id",None); assert req==expected; assert (token is None if not expected else bool(re.fullmatch("[0-9a-f]{32}",token or ""))); print(sys.argv[2])',
            json.dumps(expected[slug]), json.dumps(reply)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True)

    original = client._collect
    def collect(proc, role, request):
        collected.wait()
        return original(proc, role, request)

    monkeypatch.setattr(client, '_start', start)
    monkeypatch.setattr(client, '_collect', collect)
    result = client.execute_product_batch('a', [('a','r1'), ('b','r2'), ('b','r2'), ('c','r3'), ('d','r4')])
    assert started == ['a','b','c']
    assert result['a'] == {'slug':'a'} and result['c'] == {'slug':'c'}
    assert isinstance(result['b'], client.RoleStageFailure)


def test_runtime_keeps_normal_review_and_does_not_retry_parallel_batch(monkeypatch):
    calls = []
    roles = iter(['product','product','coo_review'])
    def role(name, slug, **_):
        calls.append((name,slug))
        return {'action': next(roles)} if name == 'inspect' else {}

    def batch(slug, others, **_):
        assert slug == 'main' and others == [('peer','r2')]
        calls.append(('batch',slug))
        return {slug:{}, 'peer':client.RoleStageFailure('existing failure')}

    monkeypatch.setattr(runtime,'load_job',lambda slug:{'slug':slug})
    monkeypatch.setattr(runtime,'execute_role',role)
    monkeypatch.setattr(runtime,'execute_product_batch',batch)
    result = {}
    assert runtime._execute_job('main',result,lane='production',
        parallel_product_recovery=[{'slug':'main','updated_at':'r1'},{'slug':'peer','updated_at':'r2'}]) is None
    assert result['status']=='awaiting_coo_final_review'
    assert result['parallel_product_recovery']==[{'slug':'peer','error':'existing failure'}]
    assert calls==[('inspect','main'),('batch','main'),('inspect','main'),('product','main'),('inspect','main')]


def test_exact_eligibility_and_existing_retry_contract(monkeypatch):
    now = datetime.now(timezone.utc)
    base = {'source':'legacy_repair','status':'ACTIVE','current_stage':'WRITER_PENDING',
            'slug':'a','published_commit':'old','updated_at':now.isoformat(),
            'next_retry_at':now.isoformat()}
    def read(slug, name, default=None):
        return {'legacy-repair.json': {'phase':'regular_repair'},
                'product-blocker.json': {'needs_product_reselection': True}}.get(name,default)
    monkeypatch.setattr('growth_recovery.read_artifact',read)
    assert owner._parallel_product_ready(base,now)
    for change in ({'source':'runtime'},{'status':'FAILED'},{'published_commit':None},
                   {'current_stage':'PUBLISH_PENDING'},{'provider_retry':{'role':'writer'}},
                   {'next_retry_at': (now+timedelta(minutes=1)).isoformat()}):
        assert not owner._parallel_product_ready({**base,**change},now)


def test_real_role_entry_skips_stale_secondary_without_writing(tmp_path):
    revision = datetime.now(timezone.utc).isoformat()
    job = tmp_path/'jobs'/'isolated'
    job.mkdir(parents=True)
    state = {'source':'legacy_repair','status':'ACTIVE','current_stage':'WRITER_PENDING',
             'slug':'isolated','published_commit':'old','updated_at':revision}
    path = job/'state.json'
    path.write_text(json.dumps(state))
    before = path.read_bytes()
    result = subprocess.run([sys.executable, str(ROOT/'pipeline'/'role_stage_exec.py'),
        '--role','product','--slug','isolated'],input=json.dumps({'parallel_recovery_revision':'stale'}),
        capture_output=True, text=True, timeout=20, check=True,
        env={**os.environ,'SELLEMY_GROWTH_RECOVERY_ROOT':str(tmp_path)})
    assert json.loads(result.stdout)['result']['action']=='skipped'
    assert path.read_bytes()==before
    assert sorted(p.name for p in job.iterdir())==['state.json']


def test_shared_ng_registry_does_not_lose_parallel_adds(tmp_path):
    path = tmp_path/'registry.json'
    with patch.object(registry,'REGISTRY',path), ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda i: registry.set_ng(f'B{i:09d}','verified existing QA rejection'), range(30)))
        assert set(registry.read_registry()) == {f'B{i:09d}' for i in range(30)}


def test_real_scheduler_pins_three_distinct_eligible_legacy_jobs_only(tmp_path):
    now = datetime.now(timezone.utc)
    for i, slug in enumerate(('a','b','c','d','later','new','writer')):
        root = tmp_path/'jobs'/slug
        root.mkdir(parents=True)
        updated = (now - timedelta(minutes=10-i)).isoformat()
        state = {'source':'runtime' if slug=='new' else 'legacy_repair',
                 'status':'ACTIVE','current_stage':'WRITER_PENDING',
                 'slug':slug,'published_commit':'old','updated_at':updated,
                 'schema_version':1,'created_at':updated,
                 'next_retry_at':(now + timedelta(minutes=20)).isoformat() if slug=='later' else updated}
        (root/'state.json').write_text(json.dumps(state))
        (root/'legacy-repair.json').write_text(json.dumps({'phase':'regular_repair'}))
        (root/'product-blocker.json').write_text(json.dumps({'needs_product_reselection':slug!='writer'}))
    def queue(lane, include):
        result = subprocess.run([sys.executable,str(ROOT/'pipeline'/'role_stage_exec.py'),'--role','state_queue'],
            input=json.dumps({'lane':lane,'include_legacy_product_batch':include}),
            capture_output=True,text=True,timeout=20,check=True,
            env={**os.environ,'SELLEMY_GROWTH_RECOVERY_ROOT':str(tmp_path)})
        return json.loads(result.stdout)['result']
    production=queue('production',True)
    assert production['eligible']['slug']=='a'
    assert [p['slug'] for p in production['legacy_product_batch']]==['a','b','c']
    assert all(p['updated_at'] for p in production['legacy_product_batch'])
    assert 'legacy_product_batch' not in queue('publication',True)
    assert 'legacy_product_batch' not in queue('production',False)


def test_timeout_kills_descendants_even_when_leader_has_exited():
    from unittest.mock import MagicMock
    import signal
    import pytest
    process=MagicMock()
    process.pid=123456
    process.poll.return_value=1
    process.communicate.side_effect=[subprocess.TimeoutExpired('product',900), ('','')]
    with patch.object(client.os,'killpg') as kill:
        with pytest.raises(client.RoleStageFailure,match='15-minute limit'):
            client._collect(process,'product',{})
    kill.assert_called_once_with(123456,signal.SIGKILL)
