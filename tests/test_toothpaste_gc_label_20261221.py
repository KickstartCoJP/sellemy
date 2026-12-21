import json
import re
import html
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
SLUG='toothpastes-for-daily-use'
def test_approved_candidate_exact():
    import hashlib
    p=ROOT/'data/payloads'/f'{SLUG}.json'
    assert hashlib.sha256(p.read_bytes()).hexdigest()=='557308e11e6ce2ec28ce9a0af354c3aea9c8e00ff0e0abb947cd3e6015b4b17a'
    payload=json.loads(p.read_text())
    evidence=json.loads((ROOT/'data/evidence'/f'{SLUG}.json').read_text())
    body=(ROOT/'article/dailygoods'/f'{SLUG}.html').read_text()
    cards={x['ref']:x for x in payload['products']}
    assert len(cards)==6
    for product in cards.values():
        assert html.escape(product['description']) in body
    for ref in ('p1','p4','p5','p6'):
        assert '6歳未満' in cards[ref]['description']
    assert '950ppmF' in cards['p4']['description']
    assert 'メーカーの現行製品情報' in cards['p4']['description']
    assert 'プレミアム' not in cards['p4']['h3']
    assert next(x for x in evidence['products'] if x['ref']=='p4')['asin']=='B0CN43SQXL'
    assert html.escape(payload['conclusion']) in body
    assert len(re.findall(r'data-asin="[^"]+"',body))==6
