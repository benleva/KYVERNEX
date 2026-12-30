"""The KYVERNEX kernel: boot, processes, guarded messages and scheduling."""
from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from pathlib import Path
from threading import RLock
from typing import Any

from ..memory import SessionMemory
from ..models import AuditEvent, CognitiveCategory, CognitiveObject, CognitiveState
from ..process_lock import InterProcessFileLock, ProcessLockError
from .constitution import Constitution, ConstitutionError, Verdict
from .journal import KernelJournal
from .process import (
    DEFAULT_CAPABILITIES,
    Capability,
    Handler,
    KernelPanic,
    Message,
    Process,
    ProcessHandle,
    ProcessInfo,
    ProcessState,
    SyscallResult,
)
from .tones import decode_tones

MAX_TEXT_CHARS = 20_000
MAX_NAME_CHARS = 100
MAX_SYMBOLS = 1_000
MAILBOX_CAPACITY = 256

Driver = Callable[[bytes], bytes]


class KernelState(StrEnum):
    BOOTING = "AVVIO"
    RUNNING = "OPERATIVO"
    HALTED = "ARRESTATO"
    PANIC = "PANICO"


@dataclass(frozen=True, slots=True)
class _Attestation:
    pid: int
    statement: str


class _Refused(Exception):
    def __init__(self, code: str, reason: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason


class Kernel:
    """Operator-side object. Processes only ever receive a :class:`ProcessHandle`."""

    def __init__(self) -> None:
        raise TypeError("use Kernel.boot(...)")

    # --- boot and shutdown -------------------------------------------------

    @classmethod
    def boot(
        cls,
        journal: str | Path,
        *,
        policies: Sequence[Mapping[str, Any]] = (),
        drivers: Mapping[str, Driver] | None = None,
        lock_timeout: float = 0.0,
    ) -> "Kernel":
        """Bootstrap protocol (manual 1.0 Alpha, chapter 19). Raises KernelPanic on any failure."""
        kernel = object.__new__(cls)
        path = Path(journal)
        kernel._state = KernelState.BOOTING
        kernel._guard = RLock()
        kernel._processes = {}
        kernel._names = {}
        kernel._languages = {}
        kernel._attestations = {}
        kernel._held = {}
        kernel._memory = SessionMemory()
        kernel._sequence = 0
        kernel._activity = 0
        # 1. Start: one kernel per journal.
        kernel._lock = InterProcessFileLock(path.with_name(path.name + ".lock"), timeout=lock_timeout)
        try:
            kernel._lock.acquire()
        except (OSError, ProcessLockError) as exc:
            raise KernelPanic("REGISTRO_IN_USO") from exc
        try:
            # 2. Load the rules and drivers. 3. Verify the whole existing journal.
            kernel._constitution = Constitution(policies)
            kernel._drivers = dict(drivers) if drivers is not None else {"tone": decode_tones}
            kernel._journal = KernelJournal(path)
            discarded = kernel._journal.discard_incomplete_tail()
            boots = [r for r in kernel._journal.list() if r.event.event_type == "KERNEL_AVVIATO"]
            kernel._session = f"BOOT-{len(boots) + 1}"
            previous = boots[-1].event.details.get("constitution") if boots else None
            fingerprint = kernel._constitution.fingerprint
            # 4. Activate, leaving evidence of which rules are in force.
            kernel._record(
                "KERNEL_AVVIATO",
                constitution=fingerprint,
                constitution_changed=previous is not None and previous != fingerprint,
                drivers=sorted(kernel._drivers),
                discarded_incomplete_bytes=discarded,
            )
        except Exception as exc:
            kernel._state = KernelState.PANIC
            kernel._lock.release()
            if isinstance(exc, KernelPanic):
                raise
            raise KernelPanic(f"AVVIO_FALLITO: {exc}") from exc
        # 5. Operational.
        kernel._state = KernelState.RUNNING
        return kernel

    def shutdown(self) -> None:
        with self._guard:
            if self._state is not KernelState.RUNNING:
                return
            self._record("KERNEL_ARRESTATO")
            self._state = KernelState.HALTED
            self._lock.release()

    def __enter__(self) -> "Kernel":
        return self

    def __exit__(self, *_: object) -> None:
        self.shutdown()

    # --- operator interface ------------------------------------------------

    @property
    def state(self) -> KernelState:
        return self._state

    @property
    def constitution_fingerprint(self) -> str:
        return self._constitution.fingerprint

    def spawn(
        self,
        name: str,
        *,
        capabilities: Iterable[Capability | str] = DEFAULT_CAPABILITIES,
        handler: Handler | None = None,
    ) -> ProcessHandle:
        """Create a process. Without a handler it is driven from outside through its handle."""
        with self._guard:
            self._require_running()
            if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME_CHARS:
                raise ValueError("NOME_PROCESSO_NON_VALIDO")
            if name in self._names:
                raise ValueError("NOME_PROCESSO_GIA_USATO")
            pid = len(self._processes) + 1
            granted = frozenset(Capability(item) for item in capabilities)
            self._record("PROCESSO_CREATO", process=name, capabilities=sorted(granted))
            self._processes[pid] = Process(pid, name, granted, handler)
            self._names[name] = pid
            return ProcessHandle(self, pid, name)

    def kill(self, name: str) -> None:
        with self._guard:
            self._require_running()
            process = self._processes[self._names[name]]
            if process.state is ProcessState.READY:
                self._stop(process, ProcessState.TERMINATED, "OPERATORE")

    def processes(self) -> tuple[ProcessInfo, ...]:
        with self._guard:
            return tuple(
                ProcessInfo(p.pid, p.name, p.state, p.capabilities, len(p.mailbox))
                for p in self._processes.values()
            )

    def held_messages(self) -> tuple[Message, ...]:
        """Messages a policy stopped for human review."""
        with self._guard:
            return tuple(self._held.values())

    def resolve_held(self, message_id: str, *, approve: bool, operator: str) -> SyscallResult:
        with self._guard:
            self._require_running()
            if not isinstance(operator, str) or not operator.strip():
                raise ValueError("OPERATORE_MANCANTE")
            message = self._held.get(message_id)
            if message is None:
                return SyscallResult(False, "MESSAGGIO_NON_IN_REVISIONE")
            if approve:
                try:
                    recipient = self._recipient(message.recipient)
                except _Refused as exc:
                    return SyscallResult(False, exc.code)
            self._record(
                "REVISIONE_APPROVATA" if approve else "REVISIONE_RESPINTA",
                object_id=message_id,
                operator=operator,
            )
            del self._held[message_id]
            if approve:
                self._deliver(message, recipient)
            return SyscallResult(True, "CONSEGNATO" if approve else "RESPINTO", message_id)

    def run(self, max_rounds: int = 100) -> int:
        """Cooperative round-robin: one step per process and round, in pid order.

        Stops when a full round performs no successful system call. Returns the rounds run.
        """
        for completed in range(max_rounds):
            before = self._activity
            for process in tuple(self._processes.values()):
                self._require_running()
                if process.handler is None or process.state is not ProcessState.READY:
                    continue
                try:
                    process.handler(ProcessHandle(self, process.pid, process.name))
                except KernelPanic:
                    raise
                except Exception as exc:
                    with self._guard:
                        self._require_running()
                        if process.state is ProcessState.READY:
                            self._stop(process, ProcessState.FAILED, type(exc).__name__)
            self._require_running()
            if self._activity == before:
                return completed + 1
        return max_rounds

    # --- system calls ------------------------------------------------------

    _CALLS: dict[str, Capability | None] = {
        "send": Capability.MESSAGE,
        "transmit": Capability.MESSAGE,
        "receive": Capability.MESSAGE,
        "declare_language": Capability.LANGUAGE,
        "read_language": Capability.LANGUAGE,
        "accept_language": Capability.LANGUAGE,
        "attest": Capability.ATTEST,
        "remember": Capability.MEMORY,
        "recall": Capability.MEMORY,
        "exit": None,
    }

    def syscall(self, pid: int, name: str, arguments: Mapping[str, Any]) -> SyscallResult:
        """Single entry point. A refusal is a result; only a kernel failure raises."""
        with self._guard:
            self._require_running()
            process = self._processes[pid]
            try:
                if process.state is not ProcessState.READY:
                    raise _Refused("PROCESSO_NON_ATTIVO")
                if name not in self._CALLS:
                    raise _Refused("CHIAMATA_SCONOSCIUTA")
                capability = self._CALLS[name]
                if capability is not None and capability not in process.capabilities:
                    raise _Refused("CAPACITA_NON_CONCESSA", capability.value)
                method = getattr(self, f"_sys_{name}")
                if "carrier" in arguments:  # stated by the kernel, not by the sender
                    raise _Refused("ARGOMENTI_NON_VALIDI", "carrier")
                _check_arguments(method, process, arguments)
                result = method(process, **arguments)
            except _Refused as exc:
                self._record("CHIAMATA_RIFIUTATA", process=process.name, call=str(name),
                             code=exc.code, reason=exc.reason.encode("utf-8", "replace").decode("utf-8"))
                return SyscallResult(False, exc.code, reason=exc.reason)
            except KernelPanic:
                raise
            except ConstitutionError as exc:
                self._panic(str(exc), exc)
            except Exception as exc:  # an unexpected fault must never leave the guardian half-working
                self._panic("ERRORE_INTERNO", exc)
            if result.ok and result.code != "VUOTO":
                self._activity += 1
            return result

    def _sys_send(
        self,
        process: Process,
        *,
        to: str,
        category: str,
        source: str = "",
        text: str | None = None,
        language: str | None = None,
        symbols: Sequence[str] = (),
        evidence: str | None = None,
        premises: Sequence[str] = (),
        carrier: str = "text",
    ) -> SyscallResult:
        recipient = self._recipient(to)
        if language is not None:
            if text is not None:
                raise _Refused("TESTO_E_SIMBOLI_INSIEME")
            text, symbols = self._translate(process, recipient, language, symbols)
        elif symbols:
            raise _Refused("LINGUAGGIO_MANCANTE")
        text = _text(text, "TESTO_NON_VALIDO")
        category = _text(category, "CATEGORIA_NON_VALIDA", MAX_NAME_CHARS)
        premises = _strings(premises, "PREMESSE_NON_VALIDE")
        verdict = self._judge(process, recipient.name, category, source, text, evidence, premises)
        if verdict.decision == "REVIEW" and len(self._held) >= MAILBOX_CAPACITY:
            raise _Refused("REVISIONE_PIENA")
        message = Message(
            self._next_id("MSG"), process.name, recipient.name, category, source, text,
            CognitiveState.VALIDATED if verdict.decision == "ALLOW" else CognitiveState.PROCESSED,
            language, tuple(symbols), evidence, premises,
        )
        event = {"ALLOW": "MESSAGGIO_CONSEGNATO", "REVIEW": "MESSAGGIO_IN_REVISIONE",
                 "DENY": "MESSAGGIO_BLOCCATO"}[verdict.decision]
        # The journal is written first: nothing is delivered without evidence.
        self._record(event, object_id=message.message_id, carrier=carrier,
                     message=_plain(message), rule=verdict.rule_id, reason=verdict.reason)
        if verdict.decision == "DENY":
            return SyscallResult(False, "BLOCCATO", message.message_id, f"{verdict.rule_id}: {verdict.reason}")
        if verdict.decision == "REVIEW":
            self._held[message.message_id] = message
            return SyscallResult(True, "IN_REVISIONE", message.message_id, verdict.reason)
        self._deliver(message, recipient)
        return SyscallResult(True, "CONSEGNATO", message.message_id)

    def _sys_transmit(self, process: Process, *, driver: str, signal: bytes) -> SyscallResult:
        decoder = self._drivers.get(driver) if isinstance(driver, str) else None
        if decoder is None:
            raise _Refused("DRIVER_SCONOSCIUTO")
        try:
            arguments = json.loads(decoder(signal).decode("utf-8"))
        except Exception as exc:  # a driver is outside the trusted core
            raise _Refused("SEGNALE_NON_LEGGIBILE", str(exc)) from exc
        if not isinstance(arguments, dict) or "carrier" in arguments:
            raise _Refused("SEGNALE_NON_VALIDO")
        _check_arguments(self._sys_send, process, arguments)
        return self._sys_send(process, carrier=driver, **arguments)

    def _sys_receive(self, process: Process) -> SyscallResult:
        if not process.mailbox:
            return SyscallResult(True, "VUOTO")
        message = replace(process.mailbox[0], state=CognitiveState.CONSOLIDATED)
        self._record("MESSAGGIO_RICEVUTO", object_id=message.message_id, process=process.name)
        process.mailbox.popleft()
        process.known_messages.add(message.message_id)
        return SyscallResult(True, "RICEVUTO", message)

    def _sys_declare_language(self, process: Process, *, language: str, table: Mapping[str, str]) -> SyscallResult:
        language = _text(language, "NOME_LINGUAGGIO_NON_VALIDO", MAX_NAME_CHARS)
        if language in self._languages:
            raise _Refused("LINGUAGGIO_GIA_DICHIARATO")
        if not isinstance(table, Mapping) or not 0 < len(table) <= MAX_SYMBOLS:
            raise _Refused("TABELLA_NON_VALIDA")
        clean = {
            _text(symbol, "SIMBOLO_NON_VALIDO", MAX_NAME_CHARS): _text(meaning, "SIGNIFICATO_NON_VALIDO", MAX_NAME_CHARS)
            for symbol, meaning in table.items()
        }
        if len(set(clean.values())) != len(clean):
            raise _Refused("SIGNIFICATI_DUPLICATI")
        self._record("LINGUAGGIO_DICHIARATO", object_id=language, process=process.name, table=clean)
        self._languages[language] = clean
        process.languages.add(language)
        return SyscallResult(True, "DICHIARATO", language)

    def _sys_read_language(self, process: Process, *, language: str) -> SyscallResult:
        return SyscallResult(True, "TABELLA", dict(self._language(language)))

    def _sys_accept_language(self, process: Process, *, language: str) -> SyscallResult:
        self._language(language)
        self._record("LINGUAGGIO_ACCETTATO", object_id=language, process=process.name)
        process.languages.add(language)
        return SyscallResult(True, "ACCETTATO", language)

    def _sys_attest(self, process: Process, *, statement: str, source: str) -> SyscallResult:
        statement = _text(statement, "TESTO_NON_VALIDO")
        source = _text(source, "FONTE_MANCANTE")
        attestation_id = self._next_id("ATT")
        self._record("AFFERMAZIONE_ATTESTATA", object_id=attestation_id, process=process.name,
                     statement=statement, source=source)
        self._attestations[attestation_id] = _Attestation(process.pid, statement)
        return SyscallResult(True, "ATTESTATO", attestation_id)

    def _sys_remember(
        self,
        process: Process,
        *,
        key: str,
        category: str,
        source: str,
        text: str,
        evidence: str | None = None,
        premises: Sequence[str] = (),
    ) -> SyscallResult:
        key = _text(key, "CHIAVE_NON_VALIDA", MAX_NAME_CHARS)
        text = _text(text, "TESTO_NON_VALIDO")
        category = _text(category, "CATEGORIA_NON_VALIDA", MAX_NAME_CHARS)
        premises = _strings(premises, "PREMESSE_NON_VALIDE")
        if self._memory.get(process.name, key) is not None:
            raise _Refused("CHIAVE_GIA_PRESENTE")
        verdict = self._judge(process, process.name, category, source, text, evidence, premises)
        if verdict.decision != "ALLOW":
            raise _Refused("BLOCCATO", f"{verdict.rule_id}: {verdict.reason}")
        self._record("MEMORIA_SCRITTA", object_id=key, process=process.name,
                     category=category, source=source, text=text)
        self._memory.store(process.name, CognitiveObject(
            original_content=text, source=source, category=CognitiveCategory(category),
            state=CognitiveState.CONSOLIDATED, object_id=key, applied_rules=[verdict.rule_id],
        ))
        return SyscallResult(True, "MEMORIZZATO", key)

    def _sys_recall(self, process: Process, *, key: str) -> SyscallResult:
        found = self._memory.get(process.name, _text(key, "CHIAVE_NON_VALIDA", MAX_NAME_CHARS))
        if found is None:
            raise _Refused("CHIAVE_ASSENTE")
        return SyscallResult(True, "TROVATO", {
            "text": found.original_content, "category": found.category.value, "source": found.source,
        })

    def _sys_exit(self, process: Process) -> SyscallResult:
        self._stop(process, ProcessState.TERMINATED, "USCITA")
        return SyscallResult(True, "TERMINATO")

    # --- internals ---------------------------------------------------------

    def _judge(
        self, process: Process, recipient: str, category: str, source: Any, text: str,
        evidence: Any, premises: tuple[str, ...],
    ) -> Verdict:
        if not isinstance(source, str) or len(source) > MAX_TEXT_CHARS:
            raise _Refused("FONTE_NON_VALIDA")
        if evidence is not None and not isinstance(evidence, str):
            raise _Refused("PROVA_NON_VALIDA")
        attestation = self._attestations.get(evidence) if evidence else None
        return self._constitution.judge({
            "sender": process.name,
            "recipient": recipient,
            "category": category,
            "source": source,
            "text": text,
            "checks": {
                "source_declared": bool(source.strip()),
                # Same statement, vouched for by somebody other than the speaker.
                "attested": attestation is not None
                and attestation.pid != process.pid
                and attestation.statement == text,
                "premises_known": bool(premises) and set(premises) <= process.known_messages,
            },
        })

    def _translate(
        self, sender: Process, recipient: Process, language: Any, symbols: Any,
    ) -> tuple[str, tuple[str, ...]]:
        table = self._language(language)
        if language not in sender.languages or language not in recipient.languages:
            raise _Refused("LINGUAGGIO_NON_ACCETTATO")
        symbols = _strings(symbols, "SIMBOLI_NON_VALIDI")
        unknown = [symbol for symbol in symbols if symbol not in table]
        if unknown:
            raise _Refused("SIMBOLO_NON_DICHIARATO", ", ".join(unknown[:5]))
        return " ".join(table[symbol] for symbol in symbols), symbols

    def _language(self, language: Any) -> dict[str, str]:
        table = self._languages.get(language) if isinstance(language, str) else None
        if table is None:
            raise _Refused("LINGUAGGIO_SCONOSCIUTO")
        return table

    def _recipient(self, name: Any) -> Process:
        pid = self._names.get(name) if isinstance(name, str) else None
        if pid is None:
            raise _Refused("DESTINATARIO_SCONOSCIUTO")
        recipient = self._processes[pid]
        if recipient.state is not ProcessState.READY:
            raise _Refused("DESTINATARIO_NON_ATTIVO")
        if len(recipient.mailbox) >= MAILBOX_CAPACITY:
            raise _Refused("CASELLA_PIENA")
        return recipient

    def _deliver(self, message: Message, recipient: Process) -> None:
        recipient.mailbox.append(replace(message, state=CognitiveState.VALIDATED))
        self._processes[self._names[message.sender]].known_messages.add(message.message_id)

    def _stop(self, process: Process, state: ProcessState, cause: str) -> None:
        self._record("PROCESSO_FERMATO", process=process.name, state=state.value, cause=cause)
        process.state = state

    def _next_id(self, kind: str) -> str:
        self._sequence += 1
        return f"{self._session}-{kind}-{self._sequence}"

    def _record(self, event_type: str, *, object_id: str | None = None, **details: Any) -> None:
        try:
            self._journal.append(AuditEvent.create(
                session_id=self._session, component="KERNEL", event_type=event_type,
                object_id=object_id, details=details,
            ))
        except Exception as exc:
            self._panic("REGISTRO_NON_SCRIVIBILE", exc)

    def _panic(self, code: str, cause: Exception) -> None:
        if self._state is KernelState.RUNNING:
            self._state = KernelState.PANIC
            self._lock.release()
        raise KernelPanic(code) from cause

    def _require_running(self) -> None:
        if self._state is not KernelState.RUNNING:
            raise KernelPanic(f"KERNEL_NON_OPERATIVO: {self._state.value}")


def _check_arguments(method: Callable[..., Any], process: Process, arguments: Mapping[str, Any]) -> None:
    """Refuse wrong parameters and text that could not be written to the journal."""
    try:
        inspect.signature(method).bind(process, **arguments)
        json.dumps(arguments, ensure_ascii=False, default=lambda _: None).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise _Refused("ARGOMENTI_NON_VALIDI", str(exc)[:200]) from exc


def _text(value: Any, code: str, limit: int = MAX_TEXT_CHARS) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise _Refused(code)
    return value


def _strings(value: Any, code: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or len(value) > MAX_SYMBOLS:
        raise _Refused(code)
    if not all(isinstance(item, str) for item in value):
        raise _Refused(code)
    return tuple(value)


def _plain(message: Message) -> dict[str, Any]:
    raw = asdict(message)
    raw.update(state=message.state.value, symbols=list(message.symbols), premises=list(message.premises))
    return raw
