"""Replay verified duplicate and distinct shopping decisions at Planning entry."""
import json
import itertools
import pytest
import growth_recovery as gr
import planning_runtime as pr
import role_stage_exec as rs
from test_planner_admission_refill_20261208 import setup, topic
from test_production_independent_acceptance_20261207 import isolated

@pytest.mark.parametrize("exclude", [[], ["verified-shortage"]])
def test_shared_entry_blocks_verified_duplicates_but_keeps_fitted_covers(setup, monkeypatch, exclude):
    existing=[
        ("electric-fruit-vegetable-juicers", "ジューサー"),
        ("nail-tip-adhesives", "ネイルチップ用接着剤"),
        ("kitchen-cleaning-cloths", "キッチン用ふきん"),
        ("pc-game-controllers", "PC用ゲームコントローラー"),
        ("emergency-toilets-for-home", "簡易トイレ"),
        ("furniture-leg-felt-pads", "家具脚用傷防止フェルト"),
    ]
    incoming=[
        ("home-juicer-selection", "家庭用ジューサー"),
        ("nail-glue-selection", "ネイル用接着剤"),
        ("kitchen-cloths-selection", "キッチンクロス"),
        ("pc-gamepad-selection", "PC用ゲームパッド"),
        ("emergency-portable-toilets", "防災用簡易トイレ"),
        ("furniture-leg-covers", "家具脚カバー"),
        ("nail-tip-stands", "ネイルチップスタンド"),
    ]
    pr.ARTICLES.write_text(json.dumps([topic(*x) for x in existing] + [
        topic(f"older-control-{n}", f"比較外商品{n}") for n in range(30)
    ], ensure_ascii=False))
    drafts=[topic(*x) for x in incoming]
    drafts[1]["query"]="ネイル用接着剤を購入するなら、どんな製品がある？"
    drafts[1]["discovery_queries"]=["ネイル用接着剤","ネイルグルー"]
    monkeypatch.setattr(pr,"discover_candidates",lambda **_:pr.CandidateBatch(drafts,{}))
    assert set(rs._plan(provided=None,exclude=exclude)["candidate_slugs"])=={
        "furniture-leg-covers","nail-tip-stands",
    }

@pytest.mark.parametrize("order", list(itertools.permutations(("pc","mobile"))))
def test_batch_and_refill_keep_host_specific_usb_mics(setup, monkeypatch, order):
    choices={
        "pc": {**topic("pc-usb-mic", "USBマイク"),"query":"PC配信用のUSBマイクを選ぶ"},
        "mobile": {**topic("phone-usb-mic", "USBマイク"),"query":"スマホで収録するUSBマイクを選ぶ"},
    }
    pair=[choices[o] for o in order]
    assert set(rs._plan(provided=pair,exclude=[])["candidate_slugs"])=={"phone-usb-mic","pc-usb-mic"}
    batches=iter([[pair[0]],[pair[1]],[topic("new-next-article","新製品")]])
    monkeypatch.setattr(pr,"discover_candidates",lambda **_:pr.CandidateBatch(next(batches),{}))
    assert rs._plan(provided=None,exclude=[x["slug"] for x in pair])["candidate_slugs"]==["new-next-article"]

def test_nail_glue_without_explicit_tip_context_is_not_merged(setup):
    pr.ARTICLES.write_text(json.dumps([topic("nail-tip-adhesives","ネイルチップ用接着剤")],ensure_ascii=False))
    decorations={**topic("nail-charm-glue","ネイル用接着剤"),"query":"立体ネイルパーツだけを固定する接着剤"}
    assert rs._plan(provided=[decorations],exclude=[])["candidate_slugs"]==["nail-charm-glue"]
