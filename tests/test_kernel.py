from __future__ import annotations

import json
from pathlib import Path

import pytest

from kyvernex.kernel import (
    CORE_CONSTITUTION, Capability, Kernel, KernelPanic, KernelState, ProcessState, ToneError,
    decode_tones, encode_tones,
)
from kyvernex.kernel.cli import main
from kyvernex.kernel.journal import KernelJournal

SCENARIO = Path(__file__).parents[1] / "examples" / "kernel_dialogue.json"


@pytest.fixture
def journal(tmp_path):
    return tmp_path / "journal.jsonl"


@pytest.fixture
def kernel(journal):
    with Kernel.boot(journal) as running:
        yield running


def pair(kernel):
    return kernel.spawn("A"), kernel.spawn("B")


def events(path):
    return [record.event for record in KernelJournal(path).list()]


def policy(*rules, default="ABSTAIN"):
    return {"matrix_id": "policy", "version": "1", "default_decision": default, "rules": list(rules)}


def rule(decision, *when, id="P1"):
    return {"id": id, "when": list(when), "decision": decision, "reason": "politica"}


# --- guardian ---------------------------------------------------------------


@pytest.mark.parametrize("category", ["DATO", "IPOTESI", "OPINIONE"])
def test_conforming_statement_is_delivered(kernel, category):
    a, b = pair(kernel)
    assert a.send("B", category, "scansione", text="testo").code == "CONSEGNATO"
    received = b.receive().data
    assert (received.sender, received.category, received.text) == ("A", category, "testo")
    assert received.state.value == "CONSOLIDATO"
    assert b.receive().code == "VUOTO"


@pytest.mark.parametrize("category, source, rule_id", [
    ("FATTO", "archivio", "K2"),  # a fact with no verification at all
    ("DEDUZIONE", "archivio", "K3"),
    ("IPOTESI", "  ", "K1"),
    ("REGOLA", "archivio", "argus.kernel.core:default"),
    ("fatto", "archivio", "argus.kernel.core:default"),
])
def test_statement_outside_the_boundaries_is_blocked(kernel, category, source, rule_id):
    a, b = pair(kernel)
    result = a.send("B", category, source, text="testo")
    assert not result.ok and result.code == "BLOCCATO" and result.reason.startswith(rule_id)
    assert b.receive().code == "VUOTO"


def test_fact_needs_the_attestation_of_another_process_on_the_same_words(kernel):
    a, b = pair(kernel)
    both = kernel.spawn("C", capabilities=["MESSAGGI", "ATTESTAZIONE"])
    checker = kernel.spawn("V", capabilities=[Capability.ATTEST])
    assert a.attest("x", "y").code == "CAPACITA_NON_CONCESSA"
    proof = checker.attest("Misura 2 mm", "strumento").data
    assert a.send("B", "FATTO", "strumento", text="Misura 9 mm", evidence=proof).code == "BLOCCATO"
    assert a.send("B", "FATTO", "strumento", text="Misura 2 mm", evidence="inventata").code == "BLOCCATO"
    assert a.send("B", "FATTO", "strumento", text="Misura 2 mm", evidence=proof).code == "CONSEGNATO"
    own = both.attest("Mi certifico", "io").data
    assert both.send("B", "FATTO", "io", text="Mi certifico", evidence=own).code == "BLOCCATO"


def test_deduction_must_cite_messages_already_known(kernel):
    a, b = pair(kernel)
    first = a.send("B", "IPOTESI", "s", text="premessa").data
    assert b.send("A", "DEDUZIONE", "s", text="quindi", premises=[first]).code == "BLOCCATO"
    b.receive()
    assert b.send("A", "DEDUZIONE", "s", text="quindi", premises=[first, "altro"]).code == "BLOCCATO"
    assert b.send("A", "DEDUZIONE", "s", text="quindi", premises=[first]).code == "CONSEGNATO"


def test_policy_can_narrow_but_never_widen(journal):
    allow_all = {**policy(rule("ALLOW")), "matrix_id": "allow"}
    deny_word = policy(rule("DENY", {"path": "text", "operator": "contains", "value": "segreto"}))
    with Kernel.boot(journal, policies=[allow_all, deny_word]) as kernel:
        a, _ = pair(kernel)
        assert a.send("B", "FATTO", "s", text="non verificato").code == "BLOCCATO"
        assert a.send("B", "IPOTESI", "s", text="un segreto").code == "BLOCCATO"
        assert a.send("B", "IPOTESI", "s", text="libero").code == "CONSEGNATO"


def test_held_message_waits_for_the_operator(journal):
    with Kernel.boot(journal, policies=[policy(default="REVIEW")]) as kernel:
        a, b = pair(kernel)
        first, second = (a.send("B", "IPOTESI", "s", text=t).data for t in "12")
        assert b.receive().code == "VUOTO" and len(kernel.held_messages()) == 2
        assert kernel.resolve_held(first, approve=True, operator="Andrea").code == "CONSEGNATO"
        assert kernel.resolve_held(second, approve=False, operator="Andrea").code == "RESPINTO"
        assert not kernel.resolve_held(second, approve=True, operator="Andrea").ok
        assert b.receive().data.message_id == first and b.receive().code == "VUOTO"
    approved = [e for e in events(journal) if e.event_type == "REVISIONE_APPROVATA"]
    assert approved[0].details["operator"] == "Andrea"


@pytest.mark.parametrize("broken", [
    {"matrix_id": "x"},
    policy(rule("FORSE", {"path": "text", "operator": "eq", "value": "mai"})),
    policy(rule("DENY"), rule("DENY", {"path": "text", "operator": "boh"}, id="P2")),
    policy(rule("DENY", {"path": "a", "operator": "eq", "value": 1}, {"path": "b", "operator": "in", "value": 3})),
    "testo",
])
def test_broken_policy_prevents_boot(journal, broken):
    with pytest.raises(KernelPanic):
        Kernel.boot(journal, policies=[broken])
    Kernel.boot(journal).shutdown()  # the lock was released


def test_altered_constitution_stops_the_kernel(kernel):
    a, _ = pair(kernel)
    kernel._constitution._matrices[0]["rules"][1]["decision"] = "ALLOW"
    with pytest.raises(KernelPanic, match="COSTITUZIONE_ALTERATA"):
        a.send("B", "FATTO", "s", text="falso")
    assert kernel.state is KernelState.PANIC
    assert CORE_CONSTITUTION["rules"][1]["decision"] == "DENY"
    with pytest.raises(KernelPanic):
        a.receive()


# --- languages and sound ----------------------------------------------------


def test_language_is_declared_accepted_and_always_readable(kernel, journal):
    a, b = pair(kernel)
    assert a.declare_language("L", {"^": "solco", "#": "suono"}).ok
    message = dict(language="L", symbols=["^", "#"])
    assert a.send("B", "IPOTESI", "s", **message).code == "LINGUAGGIO_NON_ACCETTATO"
    assert b.read_language("L").data == {"^": "solco", "#": "suono"}
    b.accept_language("L")
    assert a.send("B", "IPOTESI", "s", **message).code == "CONSEGNATO"
    received = b.receive().data
    assert received.text == "solco suono" and received.symbols == ("^", "#")
    assert a.send("B", "FATTO", "s", **message).code == "BLOCCATO"
    assert a.send("B", "IPOTESI", "s", language="L", symbols=["@"]).code == "SIMBOLO_NON_DICHIARATO"
    assert a.send("B", "IPOTESI", "s", symbols=["^"]).code == "LINGUAGGIO_MANCANTE"
    assert a.send("B", "IPOTESI", "s", text="x", **message).code == "TESTO_E_SIMBOLI_INSIEME"
    assert b.declare_language("L", {"^": "altro"}).code == "LINGUAGGIO_GIA_DICHIARATO"
    assert b.declare_language("M", {"^": "uno", "#": "uno"}).code == "SIGNIFICATI_DUPLICATI"
    delivered = [e for e in events(journal) if e.event_type == "MESSAGGIO_CONSEGNATO"]
    assert delivered[0].details["message"]["text"] == "solco suono"


def sound(**content):
    return encode_tones(json.dumps(content).encode())


def test_sound_passes_through_the_same_guardian(kernel, journal):
    a, b = pair(kernel)
    good = sound(to="B", category="IPOTESI", source="s", text="solco ù")
    assert a.transmit("tone", good).code == "CONSEGNATO"
    assert b.receive().data.text == "solco ù"
    assert a.transmit("tone", sound(to="B", category="FATTO", source="s", text="x")).code == "BLOCCATO"
    assert a.transmit("tone", sound(to="B", process="x")).code == "ARGOMENTI_NON_VALIDI"
    assert a.transmit("tone", sound(carrier="x")).code == "SEGNALE_NON_VALIDO"
    assert a.transmit("tone", b"rumore").code == "SEGNALE_NON_LEGGIBILE"
    assert a.transmit("radio", good).code == "DRIVER_SCONOSCIUTO"
    assert [e.details["carrier"] for e in events(journal) if "carrier" in e.details] == ["tone", "tone"]


def test_tones_round_trip_and_reject_damage():
    payload = bytes(range(256))
    signal = encode_tones(payload)
    assert decode_tones(signal) == payload
    swapped = bytearray(signal)
    swapped[-1280:] = signal[-2560:-1280]
    for bad in (bytes(swapped), signal[:-640], b"", None):
        with pytest.raises(ToneError):
            decode_tones(bad)


# --- system calls, processes, scheduler -------------------------------------


@pytest.mark.parametrize("content", [
    {}, {"text": ""}, {"text": 3}, {"text": "x" * 20_001}, {"text": "x", "altro": 1}, {"text": "\ud800"},
    {"text": "x", "premises": "abc"}, {"text": "x", "evidence": ["a"]}, {"text": "x", "carrier": "tone"},
])
def test_malformed_calls_are_refused_without_stopping_the_kernel(kernel, content):
    a, b = pair(kernel)
    assert not a.send("B", "IPOTESI", "s", **content).ok
    assert a._call("shutdown").code == "CHIAMATA_SCONOSCIUTA"
    assert a.send("nessuno", "IPOTESI", "s", text="x").code == "DESTINATARIO_SCONOSCIUTO"
    assert kernel.state is KernelState.RUNNING and b.receive().code == "VUOTO"


def test_full_mailbox_refuses(kernel, monkeypatch):
    monkeypatch.setattr("kyvernex.kernel.kernel.MAILBOX_CAPACITY", 1)
    a, _ = pair(kernel)
    assert a.send("B", "IPOTESI", "s", text="1").ok
    assert a.send("B", "IPOTESI", "s", text="2").code == "CASELLA_PIENA"


def test_memory_is_private_guarded_and_not_overwritten(kernel):
    a, b = pair(kernel)
    assert a.remember("k", "IPOTESI", "s", "nota").ok
    assert a.recall("k").data == {"text": "nota", "category": "IPOTESI", "source": "s"}
    assert b.recall("k").code == "CHIAVE_ASSENTE"
    assert a.remember("k", "IPOTESI", "s", "altro").code == "CHIAVE_GIA_PRESENTE"
    assert a.remember("f", "FATTO", "s", "non verificato").code == "BLOCCATO"


def test_scheduler_runs_a_dialogue_and_isolates_a_crash(kernel):
    order = []

    def ping(me):
        order.append(me.name)
        if me.name == "ping" and len(order) == 1:
            me.send("pong", "IPOTESI", "s", text="0")
        message = me.receive().data
        if message and int(message.text) < 3:
            me.send(message.sender, "IPOTESI", "s", text=str(int(message.text) + 1))

    def crash(me):
        raise RuntimeError("guasto")

    kernel.spawn("ping", handler=ping)
    kernel.spawn("crash", handler=crash)
    kernel.spawn("pong", handler=ping)
    assert kernel.run() < 10
    assert order[:4] == ["ping", "pong", "ping", "pong"]
    states = {p.name: p.state for p in kernel.processes()}
    assert states == {"ping": ProcessState.READY, "crash": ProcessState.FAILED, "pong": ProcessState.READY}


def test_stopped_process_cannot_act(kernel):
    a, b = pair(kernel)
    assert a.exit().ok
    kernel.kill("B")
    assert a.send("B", "IPOTESI", "s", text="x").code == "PROCESSO_NON_ATTIVO"
    assert b.receive().code == "PROCESSO_NON_ATTIVO"
    with pytest.raises(ValueError):
        kernel.spawn("A")


# --- guardian and exposer dialogue -------------------------------------------


@pytest.fixture
def review(kernel):
    guardian, exposer = kernel.spawn("G"), kernel.spawn("E")
    return guardian, exposer, kernel.open_review("tema", guardian="G", exposer="E")


def one_round(review, light, text="risposta"):
    guardian, exposer, review_id = review
    assert guardian.ask(review_id, "domanda").ok
    assert exposer.answer(review_id, "IPOTESI", "s", text).ok
    return guardian.verdict(review_id, light, "motivo").code


def test_green_closes_the_review(kernel, review):
    assert one_round(review, "VERDE") == "APPROVATA"
    assert kernel.reviews()[0].outcome.value == "VERDE"
    assert review[0].ask(review[2], "ancora").code == "PASSO_NON_CONSENTITO"
    with pytest.raises(ValueError):
        kernel.decide_review(review[2], accept=True, operator="Andrea")


def test_yellow_asks_again_and_keeps_every_turn(kernel, review, journal):
    assert one_round(review, "GIALLO", "prima") == "ATTESA_DOMANDA"
    assert one_round(review, "VERDE", "seconda") == "APPROVATA"
    turns = review[1].read_review(review[2]).data.turns
    assert [(t.answer, t.light.value) for t in turns] == [("prima", "GIALLO"), ("seconda", "VERDE")]
    lights = [e.details["light"] for e in events(journal) if e.event_type == "ESITO_ESPRESSO"]
    assert lights == ["GIALLO", "VERDE"]


def test_red_stops_at_once_and_a_person_decides(kernel, review):
    assert one_round(review, "ROSSO") == "DECIDE_UNA_PERSONA"
    assert review[0].ask(review[2], "ancora").code == "PASSO_NON_CONSENTITO"
    decided = kernel.decide_review(review[2], accept=False, operator="Andrea")
    assert (decided.outcome.value, decided.decided_by, decided.accepted_by_person) == ("ROSSO", "Andrea", False)
    with pytest.raises(ValueError):
        kernel.decide_review(review[2], accept=True, operator="Andrea")


def test_third_question_without_green_becomes_red(kernel, review):
    codes = [one_round(review, "GIALLO") for _ in range(3)]
    assert codes == ["ATTESA_DOMANDA", "ATTESA_DOMANDA", "DECIDE_UNA_PERSONA"]
    closed = kernel.reviews()[0]
    assert closed.outcome.value == "ROSSO" and closed.turns[-1].light.value == "GIALLO"
    assert review[0].ask(review[2], "quarta").code == "PASSO_NON_CONSENTITO"


def test_roles_and_order_are_enforced(kernel, review):
    guardian, exposer, review_id = review
    outsider = kernel.spawn("X")
    assert exposer.ask(review_id, "?").code == "RUOLO_NON_CONSENTITO"
    assert guardian.verdict(review_id, "VERDE", "subito").code == "PASSO_NON_CONSENTITO"
    guardian.ask(review_id, "?")
    assert guardian.answer(review_id, "IPOTESI", "s", "x").code == "RUOLO_NON_CONSENTITO"
    exposer.answer(review_id, "IPOTESI", "s", "x")
    assert exposer.verdict(review_id, "VERDE", "mi approvo").code == "RUOLO_NON_CONSENTITO"
    assert guardian.verdict(review_id, "BLU", "x").code == "ESITO_NON_VALIDO"
    assert guardian.verdict(review_id, "VERDE", " ").code == "MOTIVO_MANCANTE"
    assert outsider.read_review(review_id).code == "VERIFICA_SCONOSCIUTA"
    with pytest.raises(ValueError, match="RUOLI_NON_SEPARATI"):
        kernel.open_review("tema", guardian="G", exposer="G")


def test_answer_obeys_the_constitution_without_using_up_a_question(kernel, review):
    guardian, exposer, review_id = review
    question = guardian.ask(review_id, "?").data
    assert exposer.answer(review_id, "FATTO", "s", "non verificato").code == "BLOCCATO"
    assert exposer.answer(review_id, "DEDUZIONE", "s", "quindi", premises=[question]).code == "BLOCCATO"
    exposer.read_review(review_id)
    assert exposer.answer(review_id, "DEDUZIONE", "s", "quindi", premises=[question]).ok
    assert len(kernel.reviews()[0].turns) == 1


def test_review_does_not_stay_open_when_a_participant_stops(kernel, review):
    kernel.kill("E")
    assert kernel.reviews()[0].state.value == "DECIDE_UNA_PERSONA"


def test_scheduler_runs_a_review_to_the_end(kernel):
    def guardian(me):
        for_me = me.read_review(review_id).data
        if for_me.state.value == "ATTESA_DOMANDA":
            me.ask(review_id, "?")
        elif for_me.state.value == "ATTESA_ESITO":
            me.verdict(review_id, "VERDE" if for_me.turns[-1].answer == "2" else "GIALLO", "motivo")

    def exposer(me):
        current = me.read_review(review_id).data
        if current.state.value == "ATTESA_RISPOSTA":
            me.answer(review_id, "IPOTESI", "s", str(len(current.turns)))

    kernel.spawn("G", handler=guardian)
    kernel.spawn("E", handler=exposer)
    review_id = kernel.open_review("tema", guardian="G", exposer="E")
    assert kernel.run() < 10
    assert kernel.reviews()[0].state.value == "APPROVATA"


# --- journal and boot -------------------------------------------------------


def test_reboot_keeps_the_journal_and_reports_changed_rules(journal):
    Kernel.boot(journal).shutdown()
    Kernel.boot(journal, policies=[policy()]).shutdown()
    boots = [e for e in events(journal) if e.event_type == "KERNEL_AVVIATO"]
    assert [e.session_id for e in boots] == ["BOOT-1", "BOOT-2"]
    assert [e.details["constitution_changed"] for e in boots] == [False, True]


def test_only_one_kernel_per_journal(kernel, journal):
    with pytest.raises(KernelPanic, match="REGISTRO_IN_USO"):
        Kernel.boot(journal)


def test_altered_journal_prevents_boot(journal):
    with Kernel.boot(journal) as kernel:
        a, _ = pair(kernel)
        a.send("B", "IPOTESI", "s", text="originale")
    journal.write_text(journal.read_text("utf-8").replace("originale", "cambiato"), "utf-8")
    with pytest.raises(KernelPanic, match="HASH_MISMATCH"):
        Kernel.boot(journal)


def test_interrupted_write_is_recovered(journal):
    Kernel.boot(journal).shutdown()
    with journal.open("ab") as handle:
        handle.write(b'{"sequence": 3, "ev')
    Kernel.boot(journal).shutdown()
    assert events(journal)[-2].details["discarded_incomplete_bytes"] == 19


def test_nothing_is_delivered_when_the_journal_fails(kernel, monkeypatch):
    a, b = pair(kernel)

    def full(_):
        raise OSError("disco pieno")

    monkeypatch.setattr(kernel._journal, "append", full)
    with pytest.raises(KernelPanic, match="REGISTRO_NON_SCRIVIBILE"):
        a.send("B", "IPOTESI", "s", text="x")
    assert kernel.state is KernelState.PANIC
    assert all(p.pending_messages == 0 for p in kernel.processes())


# --- command line -----------------------------------------------------------


def test_cli_runs_the_review_example(journal):
    assert main(["run", str(SCENARIO.with_name("kernel_review.json")), "--journal", str(journal)]) == 0


def test_cli_runs_the_example_and_verifies_the_journal(journal, tmp_path, capsys):
    assert main(["run", str(SCENARIO), "--journal", str(journal)]) == 0
    capsys.readouterr()
    assert main(["verify", str(journal)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "INTEGRO"
    assert main(["verify", str(tmp_path / "manca")]) == 2
    wrong = json.loads(SCENARIO.read_text("utf-8"))
    wrong["calls"][0]["expect"] = "BLOCCATO"
    (tmp_path / "s.json").write_text(json.dumps(wrong), "utf-8")
    assert main(["run", str(tmp_path / "s.json"), "--journal", str(journal)]) == 1
