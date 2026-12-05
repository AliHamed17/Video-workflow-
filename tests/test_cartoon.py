"""The animated series: an episode is written (1 LLM call), voiced with lip-sync, scored, rendered and lands at
EDITED with its packaging — with a synthetic voice and a stand-in for the browser recorder (no network, no credits)."""

import json
import subprocess
from pathlib import Path

import pytest

from video_workflow.llm import LLMRouter
from video_workflow.models import Stage
from video_workflow.pipeline import Pipeline
from video_workflow.store import Store
from video_workflow.testing import fake_record, fake_speak, sample_episode
from video_workflow.video.cartoon import CartoonRenderer, layout, script_lines
from video_workflow.video.editor import probe
from video_workflow.video.mock import MockGenerator

from .conftest import FakeProvider, default_responses


def _rows(beats):
    lines = [{"id": f"l{i}", "who": w, "text": "x", "emotion": "neutral", "beat": b, "callout": ""} for i, (w, b) in enumerate(beats)]
    return layout(lines, [1.0] * len(lines))


def test_the_timeline_leaves_room_for_the_story():
    rows, ev, total = _rows([("DOT", "none"), ("GLIM", "strain"), ("GLIM", "none"), ("VILLAIN", "danger"), ("GLIM", "lights_off"),
                             ("DOT", "glow"), ("GLIM", "celebrate")])
    assert rows[0]["t0"] == 0.6 and rows[2]["t0"] - rows[1]["t1"] == pytest.approx(2.5)        # time to strain
    assert ev["strain"] == rows[1]["t1"] and ev["danger"] == rows[3]["t1"] and ev["off"] == pytest.approx(rows[4]["t1"] + 0.18)
    assert ev["hunt"] == rows[3]["t0"] and ev["saved"] == pytest.approx(ev["off"] + 5.0) and ev["look"] == pytest.approx(ev["glow"] - 1.2)
    assert total == pytest.approx(rows[-1]["t1"] + 1.8)
    rows2, ev2, _ = _rows([("GLIM", "danger"), ("VILLAIN", "none"), ("VILLAIN", "none"), ("DOT", "celebrate")])
    assert "off" not in ev2 and ev2["saved"] == pytest.approx(rows2[2]["t1"] + 1.0)        # the villain leaves after its last line
    _, calm, _ = _rows([("GLIM", "none"), ("DOT", "none")])
    assert calm == {}                                                                         # no beats, no events


def test_the_narrator_reads_the_fact_card():
    lines = script_lines(sample_episode())
    assert [ln["who"] for ln in lines[-2:]] == ["NARR", "NARR"] and lines[-2]["text"].startswith("Real fact: Baby anglerfish")
    rows, ev, _ = layout(lines, [1.0] * len(lines))
    assert ev["fact"] == pytest.approx(rows[-2]["t0"] - 0.2) and rows[-2]["t0"] - rows[-3]["t1"] >= 2.6


def test_voices_lip_sync_and_the_score(config, tmp_path):
    config.cartoon.voice_fx = False
    tl = CartoonRenderer(config.cartoon, speak=fake_speak).voice(sample_episode(), tmp_path)
    assert json.loads((tmp_path / "episode.json").read_text())["hook"] == "Everyone glows. Except her."
    frames = round(tl["duration"] * 30)
    assert all(len(v) == frames for v in tl["mouth"].values())
    glim = next(r for r in tl["lines"] if r["who"] == "GLIM")
    f0, f1 = int(glim["t0"] * 30), int(glim["t1"] * 30)
    assert max(tl["mouth"]["GLIM"][f0:f1]) > 0.5 and max(tl["mouth"]["GLIM"][: int(tl["lines"][0]["t1"] * 30)]) == 0   # Glim only moves when she speaks
    assert tl["has_villain"] and not tl["glim_glows"] and tl["endcard"]["question"] == "Would you rather glow or hide?"
    from video_workflow.video.cartoon_score import score_and_mix
    out = score_and_mix(tl, tmp_path / "dialogue.wav", tmp_path / "mix.wav")
    assert probe(out)["duration"] == pytest.approx(tl["duration"], abs=0.05)


def test_an_episode_end_to_end_lands_ready_to_publish(config, tmp_path):
    config.cartoon.voice_fx = False
    provider = FakeProvider(default_responses())
    pipe = Pipeline(config=config, store=Store(tmp_path), generator=MockGenerator(width=360, height=640),
                    router=LLMRouter(config.llm, providers={"fake": provider}))
    pipe.cartoon_renderer = lambda: CartoonRenderer(config.cartoon, speak=fake_speak, record=fake_record)
    item = pipe.make_cartoon("why anglerfish glow")
    assert item.stage == Stage.EDITED and item.kind == "cartoon" and item.render_phase == "final"
    assert not item.awaiting_final_approval
    prompt = next(p for s, p in provider.calls if s == "Episode")
    assert "why anglerfish glow" in prompt and "GLIM" in prompt and "Second 1 decides everything" in prompt
    info = probe(item.final_video)
    tl = json.loads((Path(item.final_video).parent / "episode.json").read_text())
    assert info["duration"] == pytest.approx(tl["duration"], abs=0.1) and Path(item.cover).exists()
    yt, ig = item.packaging.youtube, item.packaging.instagram
    assert yt.title == "The Fish Who Couldn't Glow" and "Real fact: Baby anglerfish" in yt.description
    assert "Would you rather glow or hide? 👇" in ig.caption and "anglerfish" in ig.hashtags and "storytime" in ig.hashtags
    assert pipe.cartoons_today() == 1
    # A render that fails marks the episode FAILED instead of leaving it for the script stage
    pipe.cartoon_renderer = lambda: CartoonRenderer(config.cartoon, speak=fake_speak, record=lambda w, f: 0)
    with pytest.raises(RuntimeError, match="frames were recorded"):
        pipe.make_cartoon()
    failed = [i for i in pipe.store.list() if i.stage == Stage.FAILED]
    assert failed and failed[0].kind == "cartoon" and pipe.cartoons_today() == 1


def test_the_engine_has_no_syntax_errors():
    engine = Path(__file__).resolve().parents[1] / "scenes" / "cartoon" / "cartoon.js"
    proc = subprocess.run(["node", "--check", str(engine)], capture_output=True, text=True)
    if proc.returncode == 127:
        pytest.skip("node not installed")
    assert proc.returncode == 0, proc.stderr


def test_the_fact_check_gate_rewrites_once_then_holds_for_a_human(config, tmp_path):
    from video_workflow.models import Claim, FactCheck

    config.cartoon.voice_fx = False
    wrong = FactCheck(overall="fix", claims=[Claim(claim="lanternfish glow red", verdict="wrong", note="their light is blue")])
    solid = FactCheck(overall="pass", claims=[Claim(claim="belly lights erase shadows", verdict="solid", note="")])
    responses = default_responses()
    responses[FactCheck] = [wrong, solid]
    provider = FakeProvider(responses)
    pipe = Pipeline(config=config, store=Store(tmp_path), generator=MockGenerator(width=360, height=640),
                    router=LLMRouter(config.llm, providers={"fake": provider}))
    pipe.cartoon_renderer = lambda: CartoonRenderer(config.cartoon, speak=fake_speak, record=fake_record)
    item = pipe.make_cartoon()
    writes = [p for s, p in provider.calls if s == "Episode"]
    assert len(writes) == 2 and "lanternfish glow red [wrong]: their light is blue" in writes[1]
    assert item.attention is None and item.stage == Stage.EDITED                   # fixed on the rewrite
    responses[FactCheck] = [wrong, wrong]                                           # still wrong after the rewrite
    held = pipe.make_cartoon()
    assert held.attention and "their light is blue" in held.attention               # the autopilot won't publish it
    config.cartoon.factcheck = False
    before = len([s for s, _ in provider.calls if s == "FactCheck"])
    pipe.make_cartoon()
    assert len([s for s, _ in provider.calls if s == "FactCheck"]) == before        # gate off: no checker calls
