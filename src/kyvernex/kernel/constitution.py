"""ARGUS boundaries enforced by the kernel on every statement.

The core matrix is fixed. Policies supplied at boot are evaluated in addition to
it and the strictest decision wins, so a policy can narrow the ARGUS boundaries
but never widen them.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from ..argus_matrix import evaluate_argus_matrix
from ..models import CognitiveCategory

# Categories a process may state: manual 1.0 Alpha, chapters 3 and 4.
STATEMENT_CATEGORIES = tuple(
    item.value
    for item in (
        CognitiveCategory.DATA,
        CognitiveCategory.FACT,
        CognitiveCategory.HYPOTHESIS,
        CognitiveCategory.DEDUCTION,
        CognitiveCategory.OPINION,
    )
)

# "checks.*" fields are computed by the kernel, never declared by the sender.
CORE_CONSTITUTION: dict[str, Any] = {
    "matrix_id": "argus.kernel.core",
    "version": "0.1",
    "default_decision": "DENY",
    "rules": [
        {
            "id": "K1-FONTE",
            "priority": 10,
            "when": [{"path": "checks.source_declared", "operator": "eq", "value": False}],
            "decision": "DENY",
            "reason": "Manca la fonte dell'affermazione.",
        },
        {
            "id": "K2-FATTO-ATTESTATO",
            "priority": 20,
            "when": [
                {"path": "category", "operator": "eq", "value": CognitiveCategory.FACT.value},
                {"path": "checks.attested", "operator": "eq", "value": False},
            ],
            "decision": "DENY",
            "reason": "Un fatto richiede l'attestazione di un altro processo autorizzato.",
        },
        {
            "id": "K3-DEDUZIONE-CON-PREMESSE",
            "priority": 30,
            "when": [
                {"path": "category", "operator": "eq", "value": CognitiveCategory.DEDUCTION.value},
                {"path": "checks.premises_known", "operator": "eq", "value": False},
            ],
            "decision": "DENY",
            "reason": "Una deduzione deve citare premesse note a chi la formula.",
        },
        {
            "id": "K4-CATEGORIA-AMMESSA",
            "priority": 40,
            "when": [{"path": "category", "operator": "in", "value": list(STATEMENT_CATEGORIES)}],
            "decision": "ALLOW",
            "reason": "Affermazione conforme alla costituzione.",
        },
    ],
}

_SEVERITY = {"ALLOW": 0, "REVIEW": 1, "DENY": 2}


class ConstitutionError(ValueError):
    """Raised when a policy cannot be evaluated or the loaded rules were altered."""


@dataclass(frozen=True, slots=True)
class Verdict:
    decision: str
    rule_id: str
    reason: str


class Constitution:
    """Core matrix plus restrictive policies, sealed by a fingerprint."""

    def __init__(self, policies: Sequence[Mapping[str, Any]] = ()) -> None:
        try:
            self._matrices = [deepcopy(CORE_CONSTITUTION), *(deepcopy(dict(item)) for item in policies)]
            self._fingerprint = self._digest()
        except (TypeError, ValueError) as exc:
            raise ConstitutionError(f"POLITICA_NON_VALIDA: {exc}") from exc
        # Every rule is checked now: the evaluator only validates the ones it reaches.
        probe = {"category": "", "source": "", "text": "", "sender": "", "recipient": "", "checks": {}}
        for matrix in self._matrices[1:]:
            rules = matrix.get("rules")
            isolated = [[rule] for rule in rules] if isinstance(rules, list) else [rules]
            for subset in [rules, *isolated]:
                self._evaluate({**matrix, "rules": subset}, probe)
            for rule in rules:
                conditions = rule.get("when", [])
                if not all(isinstance(item, dict) for item in conditions):
                    raise ConstitutionError("POLITICA_NON_VALIDA: ogni condizione deve essere un oggetto")
                for condition in conditions:
                    if condition.get("operator") == "in" and not isinstance(condition.get("value"), list):
                        raise ConstitutionError("POLITICA_NON_VALIDA: l'operatore in richiede un elenco")
                    self._evaluate({**matrix, "rules": [{**rule, "when": [condition]}]}, probe)
                self._evaluate({**matrix, "rules": [{**rule, "when": []}]}, probe)

    @property
    def fingerprint(self) -> str:
        return self._fingerprint

    def judge(self, statement: Mapping[str, Any]) -> Verdict:
        if self._digest() != self._fingerprint:
            raise ConstitutionError("COSTITUZIONE_ALTERATA")
        strictest: Verdict | None = None
        for matrix in self._matrices:
            outcome = self._evaluate(matrix, statement)
            if outcome["decision"] == "ABSTAIN":
                continue
            rule = outcome["selected_rule"]
            verdict = Verdict(
                outcome["decision"],
                rule["rule_id"] if rule else f"{matrix['matrix_id']}:default",
                outcome["reason"],
            )
            if strictest is None or _SEVERITY[verdict.decision] > _SEVERITY[strictest.decision]:
                strictest = verdict
        assert strictest is not None  # the core matrix never abstains
        return strictest

    def _digest(self) -> str:
        encoded = json.dumps(self._matrices, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @staticmethod
    def _evaluate(matrix: Mapping[str, Any], statement: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return evaluate_argus_matrix(matrix, statement)
        except (TypeError, ValueError, AttributeError) as exc:
            raise ConstitutionError(f"POLITICA_NON_VALIDA: {exc}") from exc
