"""Fresh planning dedupe: verified classes, no changes to existing jobs."""
import json

import pytest

import analytics_feedback
import growth_recovery as gr
import planning_runtime as pr
import role_stage_exec as rs


CASES = [
    ("manual-potato-mashers", "手動ポテトマッシャー", "potato-mashers-for-home-cooking", "ポテトマッシャー"),
    ("vegetable-peelers", "野菜用ピーラー", "handheld-vegetable-peelers-6-picks", "手動ピーラー"),
    ("kitchen-mittens", "キッチンミトン", "kitchen-oven-mitts", "オーブンミトン"),
    ("stovetop-steamer-pots-comparison", "鍋型蒸し器", "stovetop-steaming-pots", "蒸し鍋"),
    ("shower-drain-hair-catchers", "浴室用排水口ヘアキャッチャー", "bathroom-drain-hair-catchers", "浴室排水口用ヘアキャッチャー"),
    ("window-gap-sealing-tapes", "窓用すき間テープ", "window-draft-sealing-tape", "窓用すきまテープ"),
    ("manual-foot-files-for-callus-care", "手動フットファイル", "foot-callus-files-6-picks", "足裏用角質やすり"),
    ("desktop-pc-speakers", "PC用スピーカー", "pc-speakers", "パソコン用スピーカー"),
]
FEEDBACK = {"topic_metrics": [], "product_metrics": []}


def topic(slug, theme):
    return {
        "slug": slug,
        "category": "dailygoods",
        "query": theme,
        "product_theme": theme,
        "intent_key": slug,
        "reader_persona": None,
        "candidate_first": True,
        "discovery_queries": [theme],
        "comparison_axes": [dict(pr.POPULAR_AXIS)],
        "signals": {k: .6 for k in (
            "search_demand", "purchase_intent", "product_viability",
            "seasonality", "profitability", "evidence_availability",
        )},
    }


@pytest.fixture
def planning_sources(monkeypatch, tmp_path):
    articles = tmp_path / "articles.json"
    articles.write_text("[]")
    monkeypatch.setattr(pr, "ARTICLES", articles)
    monkeypatch.setattr(pr, "_active_topic_intents", lambda: [])
    monkeypatch.setattr(analytics_feedback, "load_feedback", lambda: FEEDBACK)
    monkeypatch.setattr(gr, "STATE_ROOT", tmp_path)
    monkeypatch.setattr(gr, "state_path", lambda slug: tmp_path / slug / "state.json")
    return articles


@pytest.mark.parametrize("new_slug,new_theme,old_slug,old_theme", CASES)
def test_existing_published_class_rejects_actual_candidate(planning_sources, new_slug, new_theme, old_slug, old_theme):
    planning_sources.write_text(json.dumps([topic(old_slug, old_theme)], ensure_ascii=False))
    raw = planning_sources.read_bytes()
    rejected = []
    assert pr.rank_candidates([topic(new_slug, new_theme)], FEEDBACK, rejections=rejected) == []
    assert rejected[0]["reasons"] == ["published_product_theme"]
    assert planning_sources.read_bytes() == raw


@pytest.mark.parametrize("new_slug,new_theme,old_slug,old_theme", CASES)
def test_existing_job_class_is_same_even_with_different_intent(monkeypatch, planning_sources, new_slug, new_theme, old_slug, old_theme):
    old = topic(old_slug, old_theme)
    monkeypatch.setattr(pr, "_active_topic_intents", lambda: [old])
    rejected = []
    assert pr.rank_candidates([topic(new_slug, new_theme)], FEEDBACK, rejections=rejected) == []
    assert rejected[0]["reasons"] == ["existing_job_purchase_intent"]


def test_one_class_per_input_batch_and_fullwidth(planning_sources):
    candidates = [
        topic("veggie-peeler", "野菜用ピーラー"),
        topic("manual-peeler", "手動ピーラー"),
        topic("peeler-kitchen-tool", "野菜の皮むき器"),
        topic("peeler-other-alias", "野菜用皮むき器"),
    ]
    assert len(pr.rank_candidates(candidates, FEEDBACK)) == 1
    assert pr.theme_dedupe_key("野菜用  ピーラー　６選") == pr.theme_dedupe_key("手動ピーラー")
    assert pr.theme_dedupe_key("ＰＣスピーカー ６選") == pr.theme_dedupe_key("パソコン用スピーカー")


@pytest.mark.parametrize(("different", "existing"), [
    ("電動皮むき器", "手動ピーラー"),
    ("さつまいも用つぶし器", "ポテトマッシャー"),
    ("電子レンジ用蒸し器", "蒸し鍋"),
    ("浴室用排水口カバー", "浴室排水口用ヘアキャッチャー"),
    ("窓用断熱フィルム", "窓用すきまテープ"),
    ("電動角質リムーバー", "足裏用角質やすり"),
    ("食品用の冷蔵保存袋", "食品用冷凍保存袋"),
    ("ワイヤレススピーカー", "パソコン用スピーカー"),
    ("テレビ用サウンドバー", "パソコン用スピーカー"),
])
def test_distinct_class_is_not_suppressed(planning_sources, different, existing):
    planning_sources.write_text(json.dumps([topic("existing-article", existing)], ensure_ascii=False))
    assert [x["slug"] for x in pr.rank_candidates([topic("fresh-article", different)], FEEDBACK)] == ["fresh-article"]


def test_real_entry_replenishes_same_slot_when_alias_rejected(monkeypatch, planning_sources):
    planning_sources.write_text(json.dumps([topic("existing-peeler", "手動ピーラー")], ensure_ascii=False))
    calls = []
    def discover(**kwargs):
        calls.append(kwargs)
        return ([topic("alias-peeler", "野菜用ピーラー")] if len(calls) == 1
                else [topic("electric-peeling-tool", "電動皮むき器")])
    monkeypatch.setattr(pr, "discover_candidates", discover)
    assert rs._plan(provided=None, exclude=[])["candidate_slugs"] == ["electric-peeling-tool"]
    assert calls[1]["replenish"] is True
    assert "alias-peeler" in calls[1]["excluded_slugs"]
    events = [json.loads(x) for x in (planning_sources.parent / "fresh-topic-attempts.jsonl").read_text().splitlines()]
    assert len(events) == 1
    assert events[0]["status"] == "PLANNING_REJECTED"
    assert events[0]["reasons"] == ["published_product_theme"]
    assert not list(planning_sources.parent.glob("*/state.json"))


def test_replenishment_recognizes_repeat_even_with_changed_slug(monkeypatch, planning_sources):
    planning_sources.write_text(json.dumps([topic("existing-peeler", "手動ピーラー")], ensure_ascii=False))
    candidates = iter(([topic("initial-peeler", "野菜用ピーラー")], [topic("renamed-peeler", "野菜の皮むき器")]))
    monkeypatch.setattr(pr, "discover_candidates", lambda **_: next(candidates))
    with pytest.raises(gr.NoFreshTheme, match="repeated excluded themes"):
        rs._plan(provided=None, exclude=[])

# Production recurrences observed 12/21-22. Check older published rows,
# in-flight jobs, and distinguish genuine neighboring purchase decisions.
CONFIRMED_DEC22 = [
    ("sink-drain-nets", "排水口用水切りネット", "kitchen-sink-drain-nets", "キッチン用排水口ネット"),
    ("sink-drain-nets", "排水口用水切りネット", "drain-filter-nets", "排水口ネット"),
    ("home-dehumidifiers", "家庭用除湿機", "home-dehumidifiers-6-picks", "除湿機"),
    ("smartphone-in-car-holders", "車載スマートフォンホルダー", "smartphone-car-mounts", "車載スマホホルダー"),
    ("electric-scalp-brushes", "電動頭皮ブラシ", "electric-scalp-massagers-for-home", "電動頭皮マッサージ器"),
]


@pytest.mark.parametrize("new_slug,new_theme,old_slug,old_theme", CONFIRMED_DEC22)
def test_dec22_confirmed_public_and_inflight_intents(monkeypatch, planning_sources, new_slug, new_theme, old_slug, old_theme):
    old = topic(old_slug, old_theme)
    candidate = topic(new_slug, new_theme)
    suffix = [topic(f"unrelated-{i}", f"別の商品分類{i}") for i in range(30)]
    planning_sources.write_text(json.dumps([old, *suffix], ensure_ascii=False))
    blocked = []
    assert pr.rank_candidates([candidate], FEEDBACK, rejections=blocked) == []
    assert blocked[0]["reasons"] == ["published_product_theme"]
    planning_sources.write_text(json.dumps(suffix, ensure_ascii=False))
    monkeypatch.setattr(pr, "_active_topic_intents", lambda: [old])
    blocked.clear()
    assert pr.rank_candidates([candidate], FEEDBACK, rejections=blocked) == []
    assert blocked[0]["reasons"] == ["existing_job_purchase_intent"]


@pytest.mark.parametrize("different,existing", [
    ("浴室用排水口ヘアキャッチャー", "排水口用水切りネット"),
    ("キッチン排水口のゴミ受け", "キッチン用排水口ネット"),
    ("車載スマートフォン充電器", "車載スマホホルダー"),
    ("手動シャンプーブラシ", "電動頭皮マッサージ器"),
    ("置き型除湿剤", "家庭用除湿機"),
])
def test_dec22_neighbors_not_suppressed(planning_sources, different, existing):
    planning_sources.write_text(json.dumps([topic("existing-topic", existing)], ensure_ascii=False))
    assert [x["slug"] for x in pr.rank_candidates([topic("separate-topic", different)], FEEDBACK)] == ["separate-topic"]


def test_dec22_normal_planner_refills_rejected_sink_net_without_creating_it(monkeypatch, planning_sources):
    planning_sources.write_text(json.dumps([topic("kitchen-sink-drain-nets", "キッチン用排水口ネット")], ensure_ascii=False))
    calls = []
    def discover(**kwargs):
        calls.append(kwargs)
        return ([topic("sink-drain-nets", "排水口用水切りネット")] if len(calls) == 1
                else [topic("bathroom-hair-catchers", "浴室用排水口ヘアキャッチャー")])
    monkeypatch.setattr(pr, "discover_candidates", discover)
    assert rs._plan(provided=None, exclude=[])["candidate_slugs"] == ["bathroom-hair-catchers"]
    assert calls[1]["replenish"] is True
    assert "sink-drain-nets" in calls[1]["excluded_slugs"]
    assert "排水口用水切りネット" in calls[1]["rejected_themes"]
    assert not list(planning_sources.parent.glob("*/state.json"))


@pytest.mark.parametrize('new_theme,old_theme,query', [
    ('化粧用スパチュラ','メイク用スパチュラ','化粧品を容器から取り分ける'),
    ('クレンジングシート','メイク落としシート','クレンジングシートを選びたい'),
    ('ポータブルUSB DACアンプ','USB-C接続のポータブルDACアンプ','有線イヤホンで聴く'),
    ('USBマイク','パソコン用USBマイク','パソコンで使うUSBマイクを選びたい'),
])
def test_recent_confirmed_intents_refill_before_product_search(planning_sources,monkeypatch,new_theme,old_theme,query):
    planning_sources.write_text(json.dumps([topic('existing-article',old_theme)],ensure_ascii=False))
    batches=iter([[{**topic('new-duplicate',new_theme),'query':query}],[topic('next-novel','異なる商品')]])
    monkeypatch.setattr(pr,'discover_candidates',lambda **kwargs:next(batches))
    assert rs._plan(provided=None,exclude=[])['candidate_slugs']==['next-novel']


@pytest.mark.parametrize('theme,query', [
    ('USBマイク','スマートフォンで使うUSBマイク'),
    ('USBマイク','PCとスマートフォンに使うUSBマイク'),
    ('洗濯用漂白剤','酸素系と塩素系の使い分け'),
    ('Lightning接続のポータブルDACアンプ','Lightningでつなぐ'),
    ('フェイスシートマスク','保湿用のシートマスク'),
    ('ネイル用スパチュラ','ネイルジェルを混ぜる'),
])
def test_recent_guard_does_not_block_other_purchase_use(planning_sources,theme,query):
    planning_sources.write_text(json.dumps([topic('existing-'+str(i),t) for i,t in enumerate(
        ['パソコン用USBマイク','洗濯用酸素系漂白剤','ポータブルUSB DACアンプ','メイク落としシート','メイク用スパチュラ'])],ensure_ascii=False))
    assert pr.rank_candidates([{**topic('distinct-topic',theme),'query':query}],FEEDBACK)
