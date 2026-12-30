"""Guardian and exposer dialogue: up to three questions, then green or a person decides.

A review is immutable. Each step returns a new one, so the kernel can journal the
step before it takes effect.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

MAX_QUESTIONS = 3


class Light(StrEnum):
    GREEN = "VERDE"
    YELLOW = "GIALLO"
    RED = "ROSSO"


class ReviewState(StrEnum):
    AWAITING_QUESTION = "ATTESA_DOMANDA"
    AWAITING_ANSWER = "ATTESA_RISPOSTA"
    AWAITING_VERDICT = "ATTESA_ESITO"
    APPROVED = "APPROVATA"
    NEEDS_PERSON = "DECIDE_UNA_PERSONA"
    DECIDED = "DECISA_DA_UNA_PERSONA"


@dataclass(frozen=True, slots=True)
class Turn:
    question_id: str
    question: str
    answer_id: str | None = None
    answer: str | None = None
    category: str | None = None
    source: str | None = None
    light: Light | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Review:
    review_id: str
    topic: str
    guardian: str
    exposer: str
    state: ReviewState = ReviewState.AWAITING_QUESTION
    turns: tuple[Turn, ...] = ()
    outcome: Light | None = None
    outcome_reason: str | None = None
    decided_by: str | None = None
    accepted_by_person: bool | None = None

    @property
    def open(self) -> bool:
        return self.outcome is None

    def ask(self, question_id: str, question: str) -> "Review":
        return replace(self, state=ReviewState.AWAITING_ANSWER, turns=(*self.turns, Turn(question_id, question)))

    def answer(self, answer_id: str, text: str, category: str, source: str) -> "Review":
        turn = replace(self.turns[-1], answer_id=answer_id, answer=text, category=category, source=source)
        return replace(self, state=ReviewState.AWAITING_VERDICT, turns=(*self.turns[:-1], turn))

    def judge(self, light: Light, reason: str) -> "Review":
        judged = replace(self, turns=(*self.turns[:-1], replace(self.turns[-1], light=light, reason=reason)))
        if light is Light.GREEN:
            return replace(judged, state=ReviewState.APPROVED, outcome=light, outcome_reason=reason)
        if light is Light.RED:
            return judged.stop(reason)
        if len(self.turns) >= MAX_QUESTIONS:
            return judged.stop(f"{MAX_QUESTIONS} domande senza verde. Ultimo motivo: {reason}")
        return replace(judged, state=ReviewState.AWAITING_QUESTION)

    def stop(self, reason: str) -> "Review":
        return replace(self, state=ReviewState.NEEDS_PERSON, outcome=Light.RED, outcome_reason=reason)

    def decide(self, person: str, accept: bool) -> "Review":
        """The red light stays on record beside the person's decision."""
        return replace(self, state=ReviewState.DECIDED, decided_by=person, accepted_by_person=accept)
