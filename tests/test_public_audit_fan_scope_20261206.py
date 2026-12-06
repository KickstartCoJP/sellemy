from pathlib import Path
import re
ROOT=Path(__file__).resolve().parents[1]
def test_fan_and_circulator_scope():
    slug='summer-comfort-fan-selection'
    doc=(ROOT/f'article/gadget/{slug}.html').read_text()
    title='扇風機・サーキュレーターなど6選｜涼む風と空気を回す風'
    assert title in doc and title in (ROOT/'json/articles.json').read_text()
    ids=re.findall(r'data-asin="([A-Z0-9]{10})"',doc)
    assert ids==['B0CW2X9CTJ','B088H9DQ9L','B0F12N4HBX','B09XQ9C3N7','B0CY5BSG3B','B0CZ9GTDH1']
    assert '細かな温度調整が可能' not in doc
