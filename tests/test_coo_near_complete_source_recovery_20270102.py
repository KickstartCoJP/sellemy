"""Source-recovery scheduling only, never count partial evidence as QA or approval."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import pytest
import growth_recovery as gr
import growth_runtime as rt

NOW=datetime(2027,1,1,19,30,tzinfo=timezone.utc)
def hold(slug, age=60, **extra):
    return dict(slug=slug,source='runtime',status='ACTIVE',
                current_stage='WRITER_PENDING',last_failure_code='PROVIDER_TEMPORARILY_UNAVAILABLE',
                provider_retry={'role':'product','failed_at':(NOW-timedelta(minutes=age)).isoformat()},
                updated_at=(NOW-timedelta(minutes=age)).isoformat(),next_retry_at=(NOW-timedelta(minutes=age-5)).isoformat(),**extra)
def candidate(i,**extra):
    asin=f'B00000000{i}'
    return dict(asin=asin,rating=4,review_count=20,provisional=False,
                sources=[{'url':f'https://www.amazon.co.jp/dp/{asin}','verified':True,'excerpt':'actual verified source'}]) | extra
def progress(n):
    return {'candidates':[candidate(i) for i in range(n)],'excluded_asins':[]}
def score(row, data):
    with patch.object(gr,'product_search_progress',return_value=data):
        return gr.near_complete_source_count(row,now=NOW)
def select(rows, data):
    with patch.object(gr,'recover_quality_transition'),patch.object(gr,'all_jobs',return_value=rows), \
         patch('unified_article_review.coo_returned_slugs',return_value=set()), \
         patch.object(gr,'provider_wait_roles',return_value=set()), \
         patch.object(gr,'_completed_writer_handoff',return_value=False), \
         patch.object(gr,'product_search_progress',side_effect=lambda slug:data.get(slug,{})):
        return gr.eligible_job(now=NOW,lane='production')

def test_only_exact_unique_verified_unexcluded_matching_amazon_items():
    rows=[candidate(0),candidate(0),candidate(1),candidate(2,provisional=True),
          candidate(3,sources=[{'url':'https://example.org/dp/B000000003','verified':True,'excerpt':'not Amazon'}]),
          candidate(4,sources=[{'url':'https://www.amazon.co.jp/dp/B000000003','verified':True,'excerpt':'different item'}]),
          candidate(5,sources=[{'url':'https://www.amazon.co.jp/dp/B000000005','verified':False,'excerpt':'not verified'}]),
          candidate(6,review_count=0),candidate(7,rating='nan'),candidate(8,sources=1),candidate(9)]
    assert score(hold('a'),{'candidates':rows,'excluded_asins':['B000000009']})==2
def test_cooldown_and_review_ownership_preserved():
    assert score(hold('recent',age=10),progress(6))==0
    assert score(hold('review',review_id='unified:old'),progress(6))==0
    assert score(hold('published',published_commit='exact'),progress(6))==0
    assert score(hold('old'),progress(6))==6
def test_prioritize_near_complete_only_among_ordinary_product_holds():
    oldest=hold('oldest',age=120);near=hold('near',age=60);partial=hold('partial',age=90)
    assert select([oldest,near,partial],{'oldest':progress(1),'near':progress(6),'partial':progress(4)})['slug']=='near'
    assert select([oldest,near,partial],{'oldest':progress(1),'near':progress(3),'partial':progress(2)})['slug']=='oldest'
def test_approved_image_and_healthy_writer_stay_ahead():
    old=hold('old',age=120);near=hold('near',age=90)
    image=dict(near,slug='approved',current_stage='EYECATCH_PENDING',provider_retry={})
    healthy=dict(old,slug='healthy',last_failure_code=None,provider_retry={},updated_at=(NOW-timedelta(minutes=180)).isoformat())
    assert select([old,near,image],{'near':progress(6)})['slug']=='approved'
    assert select([old,near,healthy],{'near':progress(6)})['slug']=='healthy'
def test_shared_wait_and_not_due_are_not_bypassed():
    old=hold('old',age=120);near=hold('near',age=90)
    near['next_retry_at']=(NOW+timedelta(minutes=1)).isoformat()
    assert select([old,near],{'old':progress(1),'near':progress(6)})['slug']=='old'
    with patch.object(gr,'recover_quality_transition'),patch.object(gr,'all_jobs',return_value=[old]), \
         patch('unified_article_review.coo_returned_slugs',return_value=set()), \
         patch.object(gr,'provider_wait_roles',return_value={'product'}), \
         patch.object(gr,'_completed_writer_handoff',return_value=False), \
         patch.object(gr,'product_search_progress',return_value=progress(6)):
        assert gr.eligible_job(now=NOW,lane='production') is None

def test_scheduled_recovery_not_counted_as_fresh_slot_or_approval():
    job=hold('near');calls=[]
    def role(name,slug='',**kw):
        calls.append((name,slug,kw.get('request')))
        if name=='recovery':return {}
        if name=='state_queue':return {'eligible':job,'unfinished':[job],'provider_wait_roles':[],
            'near_complete_source_recovery':{'slug':job['slug'],'verified_candidates':5}}
        if name=='inspect':return {'action':'coo_review'}
        raise AssertionError(f'unexpected role {name}')
    with patch.object(rt,'execute_role',side_effect=role),patch.object(rt,'load_job',return_value=job):
        out=rt.run(publish=True,scheduled=True,lane='production',report_path=None)
    assert out['near_complete_source_priority']['verified_candidates']==5
    assert out['status']=='awaiting_coo_final_review' and not out['published']
    assert not any(x[0] in {'scheduler','planning','fresh_create','publish'} for x in calls)

def test_only_first_interrupted_writer_with_exact_complete_product_receipts():
    import role_stage_exec as worker
    row=hold('writer')
    row.update(current_stage='QA_FAILED',last_failure_class='runtime_infrastructure',
               provider_retry={'role':'writer'},runtime_retries={'writer':1})
    with patch.object(gr,'read_artifact',side_effect=lambda slug,name,default: {'products':[{}]*6,'product_acceptance':{}} if name=='evidence.json' else {}), \
         patch('comparison_acceptance.verified_excerpt_issues',return_value=[]), \
         patch('comparison_acceptance.receipt_issues',return_value=[]), \
         patch('product_image_audit.valid_image_receipt',return_value=True):
        assert worker._interrupted_writer_ready(row)
        assert not worker._interrupted_writer_ready(dict(row,runtime_retries={'writer':2}))
        assert not worker._interrupted_writer_ready(dict(row,review_id='unified:prior'))
        assert not worker._interrupted_writer_ready(dict(row,last_failure_class='role_quality'))
        with patch('product_image_audit.valid_image_receipt',return_value=False):
            assert not worker._interrupted_writer_ready(row)

def test_scheduled_interrupted_writer_resumes_regular_review_without_admitting_fresh():
    job=hold('writer');job.update(current_stage='QA_FAILED')
    calls=[]
    def role(name,slug='',**kw):
        calls.append(name)
        if name=='recovery':return {}
        if name=='state_queue':return {'eligible':job,'unfinished':[job],'provider_wait_roles':[],
                                      'interrupted_writer_recovery':{'slug':job['slug']}}
        if name=='inspect':return {'action':'coo_review'}
        raise AssertionError(name)
    with patch.object(rt,'execute_role',side_effect=role),patch.object(rt,'load_job',return_value=job):
        out=rt.run(publish=True,scheduled=True,lane='production',report_path=None)
    assert out['interrupted_writer_priority']['slug']=='writer'
    assert out['status']=='awaiting_coo_final_review' and not out['published']
    assert 'scheduler' not in calls and 'planning' not in calls
