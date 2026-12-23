"""Regression for the seven COO-confirmed 2026-12-24 duplicate pickups.

Use the current planner entry, its full published catalog and in-flight
artifacts (not the partial review database). Do not modify any live job.
"""
import json
import pytest
import planning_runtime as pr
import role_stage_exec as rs
from test_planning_theme_aliases_20261209 import planning_sources, topic, FEEDBACK

PAIRS = [
    ("aluminum-foil-selection", "アルミホイル", "food-aluminum-foils", "食品用アルミホイル", "断熱用アルミホイル"),
    ("wall-clocks-selection", "壁掛け時計", "wall-clocks", "掛け時計", "置き時計"),
    ("electric-pepper-mills", "電動ペッパーミル", "electric-salt-pepper-mills", "電動ソルト＆ペッパーミル", "手動ペッパーミル"),
    ("kitchen-peelers", "ピーラー", "handheld-vegetable-peelers-6-picks", "手動ピーラー", "電動ピーラー"),
    ("kitchen-tongs", "調理用トング", "kitchen-cooking-tongs", "料理用トング", "氷用トング"),
    ("makeup-brush-cleansing-liquids", "メイクブラシ用洗浄液", "makeup-brush-cleaner", "メイクブラシ用洗浄剤", "メイクブラシ用洗浄マット"),
    ("towel-hangers", "タオルハンガー", "bathroom-towel-bars", "タオル掛け", "タオル用物干しラック"),
]

@pytest.mark.parametrize("new_slug,new_theme,old_slug,old_theme,distinct", PAIRS)
def test_older_published_and_active_keys(monkeypatch, planning_sources, new_slug, new_theme, old_slug, old_theme, distinct):
    incumbent = topic(old_slug, old_theme)
    replacement = topic(new_slug, new_theme)
    later = [topic(f"unrelated-{i}", f"別の商品分類{i}") for i in range(30)]
    planning_sources.write_text(json.dumps([incumbent, *later], ensure_ascii=False))
    before = planning_sources.read_bytes()
    rejected = []
    assert pr.rank_candidates([replacement], FEEDBACK, rejections=rejected) == []
    assert rejected[0]["reasons"] == ["published_product_theme"]
    assert planning_sources.read_bytes() == before
    assert pr.rank_candidates([topic("distinct-use", distinct)], FEEDBACK)
    planning_sources.write_text(json.dumps(later, ensure_ascii=False))
    monkeypatch.setattr(pr, "_active_topic_intents", lambda: [incumbent])
    rejected.clear()
    assert pr.rank_candidates([replacement], FEEDBACK, rejections=rejected) == []
    assert rejected[0]["reasons"] == ["existing_job_purchase_intent"]
    assert pr.rank_candidates([topic("distinct-use", distinct)], FEEDBACK)

@pytest.mark.parametrize("new_slug,new_theme,old_slug,old_theme,distinct", PAIRS)
@pytest.mark.parametrize("exclude", [[], ["verified-shortage"]])
def test_admission_and_same_slot_refill(monkeypatch, planning_sources, new_slug, new_theme, old_slug, old_theme, distinct, exclude):
    planning_sources.write_text(json.dumps([topic(old_slug, old_theme)], ensure_ascii=False))
    batches = iter([[topic(new_slug, new_theme)], [topic("distinct-use", distinct)]])
    calls = []
    def discovery(**kwargs):
        calls.append(kwargs)
        return pr.CandidateBatch(next(batches), {})
    monkeypatch.setattr(pr, "discover_candidates", discovery)
    assert rs._plan(provided=None, exclude=exclude)["candidate_slugs"] == ["distinct-use"]
    assert len(calls) == 2 and calls[1]["replenish"]
    assert new_slug in calls[1]["excluded_slugs"]
    assert not list(planning_sources.parent.glob("*/state.json"))

