from pathlib import Path
import json,re
ROOT=Path(__file__).resolve().parents[1]
cases=[('fitness-smartwatches-6-picks', '運動用スマートウォッチ・スマートバンド6選｜散歩と室内運動を記録', 'HUAWEI Band 9'), ('smartphone-photography-tripods', 'スマホ用の三脚・自撮りスタンド6選｜卓上・持ち歩き・ライト付き', 'MACOO 超ミニ四脚モデル')]
def test_display_scope_and_product_count():
    index=(ROOT/'json/articles.json').read_text()
    for slug, title, item in cases:
        text=(ROOT/f'article/gadget/{slug}.html').read_text()
        assert title in text and title in index and item in text
        assert len(set(re.findall(r'/dp/([A-Z0-9]{10})',text)))==6
