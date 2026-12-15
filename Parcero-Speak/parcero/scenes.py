"""Shared scene definitions. Only the learner's side goes to the call screen."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, field_validator

from parcero.learning import TARGET_HEADING
from parcero.store import session_dirs


# Each task has an English objective, a cue for an idea, a stable target and a
# private instruction for the other speaker. No generated text on the live page.
@dataclass(frozen=True)
class Task:
    goal: str
    idea: str
    target: str
    elicit: str


@dataclass(frozen=True)
class Scene:
    title: str
    role: str
    setup: str
    opening: str
    tasks: tuple[Task, ...]
    variation: str
    words: tuple[str, ...]


SCENES = {
    "cafe": Scene(
        "Breakfast in Medellín",
        "You’re at a neighbourhood café. Mateo is behind the counter.",
        "You work in a café in Laureles. Wait for the order. If asked, the coffee is 4,000 pesos.",
        "Buenos días, Sam. ¿Qué le sirvo?",
        (
            Task(
                "Order a coffee with milk.",
                "You’d like a small one, with no sugar.",
                "Ordering a drink",
                "Invite an order. Leave the drink and details to Sam.",
            ),
            Task(
                "Find out how much it costs.",
                "You have a 10,000 peso note. Check the price before paying.",
                "Asking the price",
                "Hand it over without stating the price. Give him space to ask.",
            ),
        ),
        "After a familiar order, offer a choice of two sizes before handing it over.",
        ("milk · leche", "small · pequeño", "sugar · azúcar"),
    ),
    "shop": Scene(
        "At the supermarket",
        "You’re picking up a few things for breakfast. Mateo works in the shop.",
        "You are a shop assistant. The bread is by the door. The bananas are next to the apples.",
        "Buenos días. ¿Qué busca?",
        (
            Task(
                "Find the bread.",
                "You’re looking for a loaf for breakfast tomorrow.",
                "Finding an item",
                "Wait for him to name the item, then give one clear direction.",
            ),
            Task(
                "Buy two bananas.",
                "You want one for today and one for tomorrow.",
                "Asking for a quantity",
                "Offer fruit and let Sam tell you how many he needs.",
            ),
        ),
        "After he asks for bread, ask if he wants white or wholemeal.",
        ("bread · pan", "banana · banano", "two · dos"),
    ),
    "hotel": Scene(
        "Checking in",
        "You’re travelling with a friend. Mateo is on reception at a small hotel.",
        "You are on reception. A double room is available. Breakfast is included. Bags may stay until six.",
        "Buenas tardes. ¿Necesita una habitación?",
        (
            Task(
                "Book a double room for three nights.",
                "There are two guests. Start with the number of nights.",
                "Booking a room",
                "Ask for one missing detail at a time. Accept a short answer.",
            ),
            Task(
                "Check whether breakfast is included.",
                "You want to eat at the hotel before going out.",
                "Checking what is included",
                "Mention the room price and pause. Leave meals for Sam to ask about.",
            ),
            Task(
                "Ask to leave your bags after checkout.",
                "Your flight is late. You want to collect the bags at five.",
                "Making a request",
                "Mention checkout at noon. Allow a request about later that day.",
            ),
        ),
        "Once the stay is agreed, confirm a single room by mistake. Accept a simple correction.",
        ("room · habitación", "night · noche", "bags · maletas"),
    ),
    "plans": Scene(
        "Coffee with Mateo",
        "Mateo is a friend in Medellín. You’re both free on Saturday.",
        "You know the café in Laureles. You like sitting outside and usually go in the morning. "
        "Share one of these details as a conversational opening.",
        "Sam, ¿tomamos un café el sábado?",
        (
            Task(
                "Suggest meeting at ten.",
                "You’re busy after lunch, so the morning works well.",
                "Suggesting a time",
                "Let him suggest a time. Avoid supplying the hour first.",
            ),
            Task(
                "Agree where to meet.",
                "You could meet outside the café or at the park.",
                "Agreeing a place",
                "Mention you know a café. Give him the chance to suggest or check a place.",
            ),
        ),
        "You are busy at ten. Ask for a different time on the same day.",
        ("Saturday · sábado", "morning · mañana", "outside · afuera"),
    ),
    "flat": Scene(
        "A flat in Laureles",
        "Mateo is showing you a flat. Your monthly limit is 2 million pesos.",
        "You are a letting agent. The flat costs 1,900,000 pesos a month, has two bedrooms "
        "and a small balcony. Only disclose details when relevant. Allow a viewing on Saturday.",
        "Hola, Sam. ¿Qué tipo de apartamento busca?",
        (
            Task(
                "Ask for a two-bedroom flat.",
                "You work from home and need a second room as an office.",
                "Describing a requirement",
                "Ask about one requirement without suggesting an answer.",
            ),
            Task(
                "Check the rent against your budget.",
                "You like the flat, but the monthly cost matters most.",
                "Asking the price",
                "Mention the balcony. Wait for a question about rent.",
            ),
            Task(
                "Arrange a Saturday viewing.",
                "You can visit in the morning, around eleven.",
                "Suggesting a time",
                "Offer a visit and leave the date and time open.",
            ),
        ),
        "The first flat costs 2,200,000 pesos. Offer the cheaper flat only if Sam objects.",
        ("bedroom · habitación", "rent · arriendo", "balcony · balcón"),
    ),
    "chat": Scene(
        "A new neighbourhood",
        "You’ve just moved to Laureles. You bump into Mateo outside the café.",
        "You're a friend who lives near the park. You love the café but the buses outside your flat "
        "wake you early. Share one detail, then invite a reaction.",
        "Me gusta este barrio. ¿Y a usted?",
        (
            Task(
                "Mention one thing you like or dislike.",
                "You like having a park nearby, but the traffic is loud.",
                "Giving an opinion",
                "Offer one concrete observation. Accept agreement or disagreement.",
            ),
            Task(
                "Find out something about Mateo’s day.",
                "Ask where he goes for breakfast or when he gets up.",
                "Asking a follow-up",
                "Mention your morning routine and leave room for a question.",
            ),
        ),
        "You have started working from home. Bring up one concrete change to your morning.",
        ("park · parque", "noise · ruido", "near · cerca"),
    ),
}
SPANISH = {
    "gentle": (
        "Gentle",
        "Use familiar words and present tense. About 4–9 words at a time. "
        "A single word can be a complete reply. Simplify immediately on request.",
    ),
    "everyday": (
        "Everyday",
        "Use short natural phrases, about 6–12 words. Occasionally invite a reason or "
        "a simple past event if relevant. Introduce only one unfamiliar expression at a time.",
    ),
    "stretch": (
        "A little stretch",
        "Use a natural short sentence or two. Mix time frames where relevant. "
        "Allow an occasional common Colombian expression with clear context.",
    ),
}
SUPPORT = {
    "choice": (
        "Offer choices",
        "Give two easy spoken options, one decision at a time. Supply a choice if needed, never a quiz.",
    ),
    "directed": (
        "Guide me",
        "Offer a clear, narrow opening for each goal in order. Let him supply the detail. "
        "If he asks for help, offer two choices.",
    ),
    "goals": (
        "Let me lead",
        "You have details he needs. Let him decide the order and ask for them. "
        "If he gets stuck, give one concrete lead.",
    ),
    "problem": (
        "Add a problem",
        "After a comfortable start, introduce the single change specified below. "
        "Let him propose a solution. Accept simple repairs.",
    ),
    "social": (
        "Chat with support",
        "Build a short conversation around the scene. Volunteer a personal detail or opinion, "
        "then invite one concrete response. Don't ask broad questions. Keep his goals possible.",
    ),
}


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scene: str = "cafe"
    spanish: str = "gentle"
    support: str = "directed"
    variation: bool = False
    auto_idea: bool = False
    previewed_words: bool = False

    @field_validator("scene", "spanish", "support")
    @classmethod
    def known_option(cls, value, info):
        if value not in {"scene": SCENES, "spanish": SPANISH, "support": SUPPORT}[info.field_name]:
            raise ValueError("Unknown practice option")
        return value

    @property
    def mode(self):
        if self.support == "social":
            return "supported conversation"
        if self.support in ("goals", "problem"):
            return "goal-directed interaction"
        return "directed practice"

    def card(self):
        scene = SCENES[self.scene]
        return dict(title=scene.title, role=scene.role, goals=[t.goal for t in scene.tasks])

    def brief(self, focus=""):
        scene = SCENES[self.scene]
        change = (
            scene.variation
            if self.variation or self.support == "problem"
            else "Do the straightforward version first. No deliberate surprises."
        )
        lines = [
            f"Scene — {scene.title}. {scene.setup}",
            f'Open with exactly "{scene.opening}" Then wait.',
            f"Spanish — {SPANISH[self.spanish][1]}",
            f"Interaction — {SUPPORT[self.support][1]}",
            f"Variation — {change}",
            "The learner sees the following goals in English. Do not say them aloud, "
            "supply his details or insist he completes them. Follow what he actually says.",
            *[f"{i}. {t.goal}" for i, t in enumerate(scene.tasks, 1)],
        ]
        if focus:
            lines.append(
                "Previous coach's suggestion, only where compatible with this scene and level. "
                + focus
            )
        return "\n".join(
            [*lines, "", TARGET_HEADING, *[f"- {t.target}: {t.elicit}" for t in scene.tasks]]
        )

    def switch(self):
        names = list(SCENES)
        return self.model_copy(
            update={"scene": names[(names.index(self.scene) + 1) % len(names)], "variation": False}
        )


def recommendation(plan: Plan, review) -> Plan:
    """Vary one thing at a time. Never remove content support automatically."""
    plan = plan.model_copy(update={"previewed_words": False})
    achieved = {g.number for g in review.goals if g.status == "achieved"}
    independent = {c.target for c in review.checks if c.outcome == "independent"}
    tasks = SCENES[plan.scene].tasks
    if not all(i in achieved for i in range(1, len(tasks) + 1)) or not independent:
        return plan
    if not plan.variation and plan.support != "problem":
        return plan.model_copy(update={"variation": True})
    return plan.switch()


def next_plan(data: Path):
    for folder in reversed(session_dirs(data)):
        path = folder / "next.json"
        if path.exists():
            return Plan.model_validate_json(path.read_text(encoding="utf-8"))
    return Plan()


def make_brief(plan: Plan, data: Path):
    for folder in reversed(session_dirs(data)):
        path = folder / "next.json"
        if not path.exists():
            continue
        if Plan.model_validate_json(path.read_text(encoding="utf-8")).scene == plan.scene:
            review = json.loads((folder / "review.json").read_text(encoding="utf-8"))
            return plan.brief(review.get("next_session_brief", "")[:650])
        break
    return plan.brief()


def menu(data: Path):
    return dict(
        scenes={
            key: {**Plan(scene=key).card(), "words": item.words} for key, item in SCENES.items()
        },
        spanish={k: v[0] for k, v in SPANISH.items()},
        support={k: v[0] for k, v in SUPPORT.items()},
        plan=next_plan(data).model_dump(),
    )
