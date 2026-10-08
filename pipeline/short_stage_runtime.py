"""Short unit stage boundary: creative -> externally rendered exact asset -> independent QA.
Never publishes and never claims a visual QA without verified asset input.
"""
from __future__ import annotations
import argparse, hashlib, json, os, tempfile
from pathlib import Path
from short_model_adapter import creative_authoring, independent_creative_qa

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data' / 'short-jobs'

def _video_asset(path):
    asset=Path(path).resolve(strict=True)
    if not asset.is_file() or asset.stat().st_size < 64 or asset.suffix.lower() not in {'.mp4','.mov','.m4v'}:
        raise ValueError('nonempty video file required')
    with asset.open('rb') as source:
        header=source.read(32)
    if b'ftyp' not in header[:16]:
        raise ValueError('invalid ISO media container signature')
    return asset

def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.short-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush(); os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def run_stage(stage, job_id, payload, *, data_root=DATA, author=creative_authoring, reviewer=independent_creative_qa):
    if not job_id or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in job_id):
        raise ValueError('unsafe Short job ID')
    path = Path(data_root) / (job_id + '.json')
    state = json.loads(path.read_text()) if path.exists() else {'job_id':job_id, 'stage':'creative_authoring', 'revision':0}
    if stage != state['stage']:
        raise ValueError('stage transition mismatch')
    if stage == 'creative_authoring':
        if not payload.get('source_evidence') or not payload.get('featured_product'):
            raise ValueError('product and source evidence required')
        result, meta = author({**payload, 'job_id':job_id, 'feedback':state.get('qa_feedback'), 'quality_failures':state['revision']})
        state.update({'creative_spec':result, 'creative_meta':meta, 'stage':'render_required'})
    elif stage == 'independent_creative_qa':
        asset = _video_asset(payload.get('asset_path',''))
        digest = hashlib.sha256(asset.read_bytes()).hexdigest()
        expected = payload.get('asset_sha256')
        if expected != digest or state.get('rendered_asset') != {'path':str(asset),'sha256':digest}:
            raise ValueError('exact asset SHA mismatch')
        if not payload.get('perceptual_review_evidence'):
            raise ValueError('actual perceptual review evidence required')
        result, meta = reviewer({'job_id':job_id, 'creative_spec':state['creative_spec'],
                                 'asset_path':str(asset), 'exact_asset_sha256':digest,
                                 'perceptual_review_evidence':payload['perceptual_review_evidence'], 'quality_failures':state['revision']})
        required = ('hook_pass','pacing_pass','audio_pass','visual_editorial_pass','rights_pass','publish_suitability_pass')
        passed = result.get('pass') is True and result.get('exact_asset_sha256') == digest and all(result.get(k) is True for k in required)
        state.update({'qa':result,'qa_meta':meta,'asset_sha256':digest,
                      'stage':'ceo_review' if passed else 'creative_authoring'})
        if not passed:
            state['revision'] += 1
            state['qa_feedback'] = result.get('feedback','QA gate failed')
    else:
        raise ValueError('unsupported stage')
    _write(path,state)
    return state

def mark_render(job_id, asset_path, *,data_root=DATA):
    path=Path(data_root)/(job_id+'.json')
    state=json.loads(path.read_text())
    if state['stage']!='render_required':raise ValueError('not render-ready')
    asset=_video_asset(asset_path)
    state['rendered_asset']={'path':str(asset),'sha256':hashlib.sha256(asset.read_bytes()).hexdigest()}
    state['stage']='independent_creative_qa'
    _write(path,state)
    return state

def main():
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=['author','render-complete','qa','status'])
    p.add_argument('--job-id',required=True)
    p.add_argument('--input',type=Path)
    p.add_argument('--asset-path',type=Path)
    a=p.parse_args();path=DATA/(a.job_id+'.json')
    if a.action=='status':state=json.loads(path.read_text())
    elif a.action=='render-complete':
        if not a.asset_path:raise ValueError('--asset-path required')
        state=mark_render(a.job_id,a.asset_path)
    else:
        if not a.input or not a.input.is_file():raise ValueError('--input existing JSON required')
        state=run_stage('creative_authoring' if a.action=='author' else 'independent_creative_qa',a.job_id,json.loads(a.input.read_text()))
    print(json.dumps({'job_id':a.job_id,'stage':state['stage'],'revision':state['revision']},ensure_ascii=False))
if __name__=='__main__':main()
