import json
import sys
from pathlib import Path
from unittest.mock import Mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pipeline'))
import amazon_http_item_access as a

URL = 'https://www.amazon.co.jp/dp/B012345678'
OTHER = 'https://www.amazon.co.jp/dp/B098765432'
def reply(body, status=200, url=URL, headers=None):
    return Mock(status_code=status, url=url, text=body, headers=headers or {})

def test_challenge_pauses_distinct_item_requests_until_quiet_period(tmp_path):
    now = [1000]
    get = Mock(return_value=reply('<form action="/errors_page/validateCaptcha">'))
    original = a.get_item(URL, get, state_root=tmp_path, now=lambda: now[0])
    assert original.status_code == 200
    assert a.get_item(OTHER, get, state_root=tmp_path, now=lambda: now[0]) is None
    assert get.call_count == 1
    doc=json.loads((tmp_path/a.MARKER).read_text())
    assert doc['reason']=='manual_verification'
    assert doc['retry_not_before']==2800
    now[0]=2801
    get.return_value=reply('<span id="productTitle">Exact model</span><script>B098765432</script>',url=OTHER)
    assert a.get_item(OTHER,get,state_root=tmp_path,now=lambda:now[0]) is get.return_value
    assert not (tmp_path/a.MARKER).exists()
    assert get.call_count==2

def test_retry_after_respected(tmp_path):
    get=Mock(return_value=reply('',429,headers={'Retry-After':'7200'}))
    a.get_item(URL,get,state_root=tmp_path,now=lambda:1000)
    assert a.get_item(OTHER,get,state_root=tmp_path,now=lambda:5000) is None
    assert get.call_count==1
    assert json.loads((tmp_path/a.MARKER).read_text())['retry_not_before']==8200

def test_normal_product_is_not_challenge_even_if_script_mentions_captcha(tmp_path):
    get=Mock(return_value=reply('<div id="productTitle">Example</div><script>validateCaptcha</script>'))
    assert a.get_item(URL,get,state_root=tmp_path,now=lambda:1000) is get.return_value
    assert a.get_item(OTHER,get,state_root=tmp_path,now=lambda:1001) is get.return_value
    assert not (tmp_path/a.MARKER).exists()
    assert get.call_count==2

def test_unrelated_error_does_not_trigger_access_restriction(tmp_path):
    get=Mock(return_value=reply('generic error',503))
    a.get_item(URL,get,state_root=tmp_path,now=lambda:1000)
    assert not (tmp_path/a.MARKER).exists()

def test_persisted_challenge_renews_after_one_ordinary_attempt(tmp_path):
    get=Mock(return_value=reply('<title>Captcha</title>'))
    a.get_item(URL,get,state_root=tmp_path,now=lambda:1000)
    a.get_item(OTHER,get,state_root=tmp_path,now=lambda:2800)
    assert a.get_item(URL,get,state_root=tmp_path,now=lambda:2801) is None
    assert get.call_count==2
    assert json.loads((tmp_path/a.MARKER).read_text())['retry_not_before']==4600

def test_wrong_asin_cannot_clear_record(tmp_path):
    get=Mock(return_value=reply('<title>Captcha</title>'))
    a.get_item(URL,get,state_root=tmp_path,now=lambda:1000)
    get.return_value=reply('<span id="productTitle">Other model</span><script>B098765432</script>',url=OTHER)
    a.get_item(URL,get,state_root=tmp_path,now=lambda:2800)
    assert (tmp_path/a.MARKER).exists()

def test_item_specific_403_does_not_global_pause(tmp_path):
    get=Mock(return_value=reply('item unavailable',403))
    a.get_item(URL,get,state_root=tmp_path,now=lambda:1000)
    assert not (tmp_path/a.MARKER).exists()

def test_supervised_entry_preserves_missing_evidence(monkeypatch,tmp_path):
    from unittest.mock import patch
    import product_sources as ps
    monkeypatch.setenv('SELLEMY_GROWTH_LOCKED','1')
    monkeypatch.setenv('SELLEMY_GROWTH_RECOVERY_ROOT',str(tmp_path))
    with patch.object(ps.requests,'get',return_value=reply('<title>Captcha</title>')) as get,          patch.object(ps,'_fetch_item_via_browser',return_value=None):
        assert ps.fetch_amazon_item_source('B012345678','Fixture') is None
        assert ps.fetch_amazon_item_source('B098765432','Another') is None
        assert get.call_count==1
