from contextlib import nullcontext
from pathlib import Path
import json
import os
import sqlite3
from unittest.mock import Mock, patch
import uuid

import pytest
import designer_codex_environment as env
import codex_provider as provider
import codex_eyecatch

TID = str(uuid.UUID(int=1))
OTHER = str(uuid.UUID(int=2))

def fixture(source):
    source.mkdir()
    roll=source/'sessions'/'designer.jsonl'
    roll.parent.mkdir()
    roll.write_text(json.dumps({'type':'session_meta','payload':{'id':TID}})+'\n')
    with sqlite3.connect(source/'state_5.sqlite') as c:
        c.executescript("""
        CREATE TABLE _sqlx_migrations(version INTEGER);
        INSERT INTO _sqlx_migrations VALUES(1);
        CREATE TABLE threads(id TEXT PRIMARY KEY, rollout_path TEXT, history_mode TEXT, archived INTEGER, project_id TEXT, thread_section_id TEXT, attached_thread_parent_id TEXT, updated_at_ms INTEGER);
        CREATE TABLE thread_dynamic_tools(thread_id TEXT);
        CREATE TABLE thread_attachments(thread_id TEXT);
        CREATE TABLE thread_spawn_edges(parent_thread_id TEXT, child_thread_id TEXT);
        CREATE TABLE thread_read_receipts(thread_id TEXT, revision TEXT);
        """)
        for tid in (TID,OTHER):
            c.execute('INSERT INTO threads VALUES(?,?,?,?,?,?,?,?)',(tid,str(roll),'paginated',0,None,None,None,1))
    with sqlite3.connect(source/'thread_history_1.sqlite') as c:
        c.executescript("""
        CREATE TABLE _sqlx_migrations(version INTEGER);
        INSERT INTO _sqlx_migrations VALUES(1);
        CREATE TABLE thread_turns(thread_id TEXT, rollout_ordinal INTEGER, status TEXT);
        CREATE TABLE thread_items(thread_id TEXT, updated_at_ordinal INTEGER, item_json TEXT);
        CREATE TABLE thread_history_projection_state(thread_id TEXT, next_rollout_ordinal INTEGER);
        CREATE TABLE thread_realtime_items(thread_id TEXT, item_json TEXT);
        """)
        for tid in (TID,OTHER):
            c.execute('INSERT INTO thread_turns VALUES(?,?,?)',(tid,1,'completed'))
            c.execute('INSERT INTO thread_items VALUES(?,?,?)',(tid,2,'history'))
            c.execute('INSERT INTO thread_history_projection_state VALUES(?,?)',(tid,3))
    return roll

def test_exact_migration_copies_only_bound_thread(tmp_path):
    src=tmp_path/'desktop'
    roll=fixture(src)
    target=tmp_path/'role'
    target.mkdir()
    before=roll.read_bytes()
    env._import_thread(src,target,target,TID)
    with sqlite3.connect(target/'state_5.sqlite') as c:
        assert c.execute('SELECT id,rollout_path FROM threads').fetchall()==[(TID,str(target/'sessions/designer.jsonl'))]
    with sqlite3.connect(target/'thread_history_1.sqlite') as c:
        assert c.execute('SELECT thread_id,status FROM thread_turns').fetchall()==[(TID,'completed')]
        assert c.execute('SELECT thread_id,item_json FROM thread_items').fetchall()==[(TID,'history')]
    assert (target/'sessions/designer.jsonl').read_bytes()==before==roll.read_bytes()
    assert not env._thread_exists(target,OTHER)
    assert env._thread_exists(src,OTHER)

@pytest.mark.parametrize('defect',['active','unfinished','missing'])
def test_migration_refuses_unsafe_source(tmp_path,defect):
    source=tmp_path/'desktop'
    roll=fixture(source)
    target=tmp_path/'role'
    target.mkdir()
    if defect=='active':
        locks=source/'thread-writer-locks'
        locks.mkdir()
        (locks/(TID+'.lock')).touch()
    elif defect=='unfinished':
        with sqlite3.connect(source/'thread_history_1.sqlite') as c:
            c.execute("UPDATE thread_turns SET status='inProgress' WHERE thread_id=?",(TID,))
    else:
        roll.unlink()
    with pytest.raises(env.DesignerEnvironmentError):
        env._import_thread(source,target,target,TID)

def test_shared_role_home_and_policy_do_not_inherit_other_roles(tmp_path,monkeypatch):
    monkeypatch.setattr(Path,'home',lambda:tmp_path)
    home=env.designer_home()
    variables=env.designer_env(home,env={'CODEX_HOME':'/desktop','CODEX_SQLITE_HOME':'/other','OPENAI_API_KEY':'fixture-only','PATH':'/bin'})
    assert variables=={'PATH':'/bin','CODEX_HOME':str(home),'CODEX_SQLITE_HOME':str(home)}
    command=env.designer_command(['codex','exec','resume','--model','gpt-6-sol',TID,'-'])
    assert command[:3]==['codex','exec','resume']
    assert '--ignore-user-config' in command and '--ignore-rules' in command
    for feature in ('code_mode_host','image_generation'):
        assert ['--enable',feature] in [command[i:i+2] for i in range(len(command))]
    for feature in ('apps','plugins','shell_tool','remote_control'):
        assert ['--disable',feature] in [command[i:i+2] for i in range(len(command))]
    assert command[-4:]==['--model','gpt-6-sol',TID,'-']

def test_production_cutover_not_permitted_from_staging():
    with pytest.raises(env.DesignerEnvironmentError,match='shared production source'):
        env.require_shared_source()

def test_shared_designer_uses_isolation_for_both_callers(tmp_path):
    home=tmp_path/'designer-home'
    seen=[]
    def inner(*a,**kw):
        seen.append((provider._active_codex_home(),kw['root'],kw['surface_key'],kw['stage']))
        return {'status':'completed'},{}
    with patch.object(provider,'designer_lock',side_effect=nullcontext), \
         patch.object(provider,'_member_binding',return_value={'current_url':TID}), \
         patch.object(provider,'prepare_designer',return_value=home) as prep, \
         patch.object(provider,'_generate_persistent_inner',side_effect=inner):
        for name in ('core','purpose'):
            provider.generate_persistent(('codex',),'gpt-6-sol',{},'image',timeout=30,root=tmp_path/name,
                                         surface_key=env.DESIGNER,stage='eyecatch')
    assert [x[0] for x in seen]==[home,home]
    assert prep.call_count==2 and all(c.args==(TID,) for c in prep.call_args_list)
    assert provider._active_codex_home() is None

def test_designer_never_falls_back_to_desktop_queue(tmp_path):
    token=provider._DESIGNER_ISOLATION_HOME.set(tmp_path)
    try:
        with patch.object(provider,'designer_env',return_value={'CODEX_HOME':str(tmp_path)}), \
             patch.object(provider.subprocess,'run',return_value=Mock(returncode=1,stderr='already has an active writer',stdout='')) as run:
            with pytest.raises(provider.CodexProviderError,match='Isolated Designer resume failed'):
                provider._queue_turn(('codex',),'gpt-6-sol',TID,tmp_path,'image',timeout=10,effort='low')
        assert run.call_count==1
        assert 'queue' not in run.call_args.args[0]
    finally:
        provider._DESIGNER_ISOLATION_HOME.reset(token)

def test_new_image_attestation_only_uses_designer_role_home(tmp_path):
    with patch.object(codex_eyecatch,'designer_home',return_value=tmp_path):
        assert codex_eyecatch._generated_root()==tmp_path/'generated_images'
        session=tmp_path/'sessions'/f'rollout-{TID}.jsonl'
        session.parent.mkdir()
        events=[
            {'type':'response_item','payload':{'type':'message','role':'user','content':[{'text':'Goal: create the single production article eyecatch PNG\nSlug: topic'}]}},
            {'type':'event_msg','payload':{'type':'item_completed','item':{'type':'Extension','kind':'image_gen.generation','status':'completed'}}},
            {'type':'event_msg','payload':{'type':'turn_completed'}},
        ]
        session.write_text('\n'.join(map(json.dumps,events)))
        assert codex_eyecatch._rollout_has_imagegen(TID,'topic')
        assert not codex_eyecatch._rollout_has_imagegen(TID,'different')
