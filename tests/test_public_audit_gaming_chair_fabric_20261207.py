from pathlib import Path

def test_comparison_describes_wolf_fabric_without_changing_existing_products():
    page = (Path(__file__).resolve().parents[1] / 'article/gadget/gaming-chairs-6-picks.html').read_text()
    assert '布張りのAKRacing Wolfと、PUレザー張りでフットレスト付きのモデルを比較します。' in page
    assert '通気性の高い強化メッシュ素材のタイプと、高級感のあるPUレザー' not in page
    assert 'AKRacing Wolf｜布張りと着脱式の腰クッション' in page
    assert 'B01G8E2ETQ' in page
