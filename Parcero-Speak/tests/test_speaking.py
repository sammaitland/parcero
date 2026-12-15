"""Regression checks for the caption-free client, assistance, and assessment."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from pipecat.frames.frames import BotStoppedSpeakingFrame, VADUserStartedSpeakingFrame
from pipecat.turns.user_turn_strategies import ExternalUserTurnStrategies
from pydantic import ValidationError
from rig import ScriptedUser, live_session, wait_for
from test_review import a_review, make_session

from parcero import review as rv
from parcero.controls import Controls
from parcero.learning import GoalResult, TargetCheck, planned_targets
from parcero.scenes import SCENES, Plan, make_brief, menu, next_plan
from parcero.store import Session, append_jsonl, write_json
from parcero.web import create_app

CAFE = [
    ("partner", "¿Qué le sirvo?"),
    ("user", "Un café con leche."),
    ("partner", "Listo, aquí tiene."),
    ("user", "¿Cuánto cuesta?"),
]


def setup_case(root, help_used=(), plan=None, day="2026-12-14"):
    plan = plan or Plan()
    folder = make_session(root, day + "_120012", CAFE)
    write_json(
        folder / "meta.json",
        {
            "status": "closed",
            "settings": {"plan": plan.model_dump()},
            "user_turns": 2,
            "duration_seconds": 56,
        },
    )
    (folder / "brief_used.md").write_text(plan.brief())
    turns = rv.load_transcript(folder)
    (folder / "transcript.jsonl").unlink()
    for turn in turns:
        if turn["n"] == 2:
            turn["support"] = list(help_used)
        append_jsonl(folder / "transcript.jsonl", turn)
    for action in help_used:
        append_jsonl(folder / "events.jsonl", {"event": "support", "action": action})
    goals = [
        GoalResult(number=i, status="achieved", line=2 * i, quote=CAFE[2 * i - 1][1])
        for i in (1, 2)
    ]
    checks = [
        TargetCheck(
            target=name,
            outcome="independent",
            cue_line=i * 2 - 1,
            answer_line=i * 2,
            quote=CAFE[2 * i - 1][1],
        )
        for i, name in enumerate(planned_targets(plan.brief()), 1)
    ]
    return folder, a_review(
        errors=[], checks=checks, goals=goals, next_session_brief="Let him ask for the price."
    )


def test_only_cues_and_optional_vocab_are_public(tmp_path):
    options = menu(tmp_path)
    for key, scene in SCENES.items():
        plan = Plan(scene=key)
        assert scene.opening in plan.brief()
        assert scene.opening not in json.dumps(options, ensure_ascii=False)
        assert scene.variation not in str(options)
        assert "words" not in plan.card()
        assert planned_targets(plan.brief()) == [t.target for t in scene.tasks]
        assert plan.switch().scene != key
    with pytest.raises(ValidationError):
        Plan(scene="../bad")
    with pytest.raises(ValidationError):
        Plan(support="abc")
    assert Plan(support="social", spanish="gentle").mode == "supported conversation"
    assert Plan(support="directed", spanish="stretch").mode == "directed practice"


@pytest.mark.parametrize(
    "actions,expected",
    [
        ([], "independent"),
        (["idea", "hold", "resume"], "independent"),
        (["auto_idea"], "independent"),
        (["repeat", "simplify"], "independent"),
        (["word"], "assisted"),
        (["example", "idea"], "assisted"),
    ],
)
def test_content_and_language_support_are_distinct(tmp_path, actions, expected):
    folder, review = setup_case(tmp_path, actions)
    stats = rv.session_stats(folder)
    clean = rv.save_review(folder, tmp_path, review, stats)
    assert clean.checks[0].outcome == expected
    assert clean.checks[1].outcome == "independent"
    assert all(g.status == "achieved" for g in clean.goals)
    report = (folder / "review.md").read_text()
    assert "Support used" in report and "reply gap" not in report
    prompt = rv.build_message(rv.load_transcript(folder), [], stats, {}, "Mateo")
    assert "Order a coffee with milk." in prompt
    if actions:
        assert "Help before this reply" in prompt
    assert next_plan(tmp_path).variation
    assert "ask for the price" in make_brief(next_plan(tmp_path), tmp_path)
    assert report.count("**achieved**") == 2


@pytest.mark.parametrize("problem", ["flag", "bad_quote", "other_scene", "duplicate", "missed"])
def test_no_advancement_without_reliable_goal_evidence(tmp_path, problem):
    folder, review = setup_case(tmp_path)
    flags = []
    if problem == "flag":
        flags = [dict(line=2, text="leche")]
    if problem == "bad_quote":
        review.goals[0].quote = "otra cosa"
    if problem == "other_scene":
        turns = rv.load_transcript(folder)
        turns[1]["scene"] = "shop"
        (folder / "transcript.jsonl").write_text("".join(json.dumps(t) + "\n" for t in turns))
    if problem == "duplicate":
        review.goals.append(review.goals[0])
    if problem == "missed":
        review.goals[0].status = "partial"
    rv.save_review(folder, tmp_path, review, rv.session_stats(folder), flags)
    assert not next_plan(tmp_path).variation


def test_progress_preserves_support_and_comparable_checks(tmp_path):
    plan = Plan(
        variation=True, support="goals", spanish="everyday", auto_idea=True, previewed_words=True
    )
    folder, review = setup_case(tmp_path, plan=plan)
    rv.save_review(folder, tmp_path, review, rv.session_stats(folder))
    assert next_plan(tmp_path) == Plan(
        scene="shop", support="goals", spanish="everyday", auto_idea=True
    )
    past = rv.history(tmp_path, "2026-12-15", mode=plan.mode)
    assert past["first_checks_by_prior_day"]["2026-12-14"]["Asking the price"] == "independent"
    assert not rv.history(tmp_path, "2026-12-15", mode="supported conversation")[
        "first_checks_by_prior_day"
    ]
    practice = (folder / "practice.html").read_text()
    assert practice.count("<article>") == 2
    assert practice.index("<details>") < practice.index(CAFE[0][1]) < practice.index("</details>")


def test_private_files_are_only_available_after_review(tmp_path, monkeypatch):
    monkeypatch.setenv("PARCERO_DATA_DIR", str(tmp_path))
    folder, review = setup_case(tmp_path)
    with TestClient(create_app(None), base_url="http://127.0.0.1") as client:
        assert client.get("/").status_code == 200
        assert client.get("/menu", headers={"host": "somewhere.example"}).status_code == 400
        assert client.post("/offer", json={}).status_code == 403
        assert (
            client.post(
                "/offer", headers={"x-parcero": "1", "origin": "https://elsewhere.example"}
            ).status_code
            == 403
        )
        base = f"/finished/{folder.name}/"
        assert client.get(base + "review.md").status_code == 404
        rv.save_review(folder, tmp_path, review, rv.session_stats(folder))
        assert client.get(base + "practice.html").status_code == 200
        assert client.get(base + "status").json() == {"status": "ready", "practice": True}
        for private in ["transcript.jsonl", "meta.json", "brief_used.md", "coach.log"]:
            assert client.get(base + private).status_code == 404
        write_json(folder / "meta.json", {"status": "open"})
        assert client.get(base + "review.md").status_code == 404


@pytest.mark.asyncio
async def test_auto_idea_once_and_cancelled_by_speech_or_hold(tmp_path, monkeypatch):
    monkeypatch.setattr("parcero.controls.AUTO_DELAY", 0.04)
    sent = []
    ctrl = Controls(Plan(auto_idea=True), Session(tmp_path, {}, ""), None, sent.append)
    ctrl.boundary(BotStoppedSpeakingFrame())
    ctrl.boundary(VADUserStartedSpeakingFrame())
    await asyncio.sleep(0.1)
    assert not ctrl.actions
    ctrl.voice = False
    ctrl.boundary(BotStoppedSpeakingFrame())
    await ctrl.handle("hold", None)
    await asyncio.sleep(0.1)
    assert ctrl.actions == ["hold"]
    await ctrl.handle("resume", None)
    ctrl.boundary(BotStoppedSpeakingFrame())
    await asyncio.sleep(0.13)
    assert ctrl.actions == ["hold", "resume", "auto_idea"]
    assert len([x for x in sent if "idea" in x]) == 1
    assert sent[-1]["idea"] == SCENES["cafe"].tasks[0].idea


@pytest.mark.asyncio
async def test_protected_turn_holds_response_across_multiple_fragments(tmp_path, monkeypatch):
    async with live_session(
        tmp_path,
        monkeypatch,
        stt=ScriptedUser,
        turn_strategies=lambda cfg: ExternalUserTurnStrategies(),
    ) as s:
        await s.transport.press("idea")
        await s.transport.press("hold")
        await wait_for(lambda: any(e.get("action") == "hold" for e in s.events()))
        await s.stt.say("Un café")
        await wait_for(lambda: s.count("user") == 1)
        await asyncio.sleep(0.8)
        await s.stt.say("con leche.")
        await wait_for(lambda: s.count("user") == 2)
        await asyncio.sleep(1.3)
        assert s.count("partner") == 1
        await s.transport.press("resume")
        await wait_for(lambda: s.count("partner") == 2)
        requests = s.llm.requests
        assert len(requests) == 2
        assert [m["content"] for m in requests[-1] if m["role"] == "user"] == [
            "Un café",
            "con leche.",
        ]
        assert s.turns()[1]["support"] == ["idea", "hold"]
        await s.transport.press("word")
        await wait_for(lambda: s.count("partner") == 3)
        await s.stt.say("Gracias.")
        await wait_for(lambda: s.count("partner") == 4)
        assert "word" in s.turns()[-2]["support"]
        assert s.count("user") == 3
