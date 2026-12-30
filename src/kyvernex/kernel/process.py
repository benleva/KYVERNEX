"""Processes, messages and the system-call surface visible to an AI."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Callable

from ..models import CognitiveState

if TYPE_CHECKING:
    from .kernel import Kernel


class KernelPanic(RuntimeError):
    """The kernel can no longer guarantee its rules and refuses all further work."""


class Capability(StrEnum):
    MESSAGE = "MESSAGGI"
    LANGUAGE = "LINGUAGGI"
    MEMORY = "MEMORIA"
    ATTEST = "ATTESTAZIONE"


# ATTEST must be granted explicitly: whoever holds it can turn statements into facts.
DEFAULT_CAPABILITIES = frozenset({Capability.MESSAGE, Capability.LANGUAGE, Capability.MEMORY})


class ProcessState(StrEnum):
    READY = "PRONTO"
    TERMINATED = "TERMINATO"
    FAILED = "GUASTO"


@dataclass(frozen=True, slots=True)
class SyscallResult:
    ok: bool
    code: str
    data: Any = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class Message:
    message_id: str
    sender: str
    recipient: str
    category: str
    source: str
    text: str
    state: CognitiveState
    language: str | None = None
    symbols: tuple[str, ...] = ()
    evidence: str | None = None
    premises: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProcessInfo:
    pid: int
    name: str
    state: ProcessState
    capabilities: frozenset[Capability]
    pending_messages: int


Handler = Callable[["ProcessHandle"], None]


@dataclass(slots=True)
class Process:
    """Kernel-side process record. Never handed to the process itself."""

    pid: int
    name: str
    capabilities: frozenset[Capability]
    handler: Handler | None
    state: ProcessState = ProcessState.READY
    mailbox: deque[Message] = field(default_factory=deque)
    known_messages: set[str] = field(default_factory=set)
    languages: set[str] = field(default_factory=set)


class ProcessHandle:
    """The system calls. This is the whole interface an AI process receives."""

    __slots__ = ("_kernel", "_pid", "name")

    def __init__(self, kernel: "Kernel", pid: int, name: str) -> None:
        self._kernel = kernel
        self._pid = pid
        self.name = name

    def send(self, to: str, category: str, source: str, **content: Any) -> SyscallResult:
        """Send ``text``, or ``language`` plus ``symbols``; optional ``evidence`` and ``premises``."""
        return self._call("send", to=to, category=category, source=source, **content)

    def transmit(self, driver: str, signal: bytes) -> SyscallResult:
        """Send a message carried by a signal, such as sound, through a kernel driver."""
        return self._call("transmit", driver=driver, signal=signal)

    def receive(self) -> SyscallResult:
        return self._call("receive")

    def declare_language(self, language: str, table: dict[str, str]) -> SyscallResult:
        return self._call("declare_language", language=language, table=table)

    def read_language(self, language: str) -> SyscallResult:
        return self._call("read_language", language=language)

    def accept_language(self, language: str) -> SyscallResult:
        return self._call("accept_language", language=language)

    def attest(self, statement: str, source: str) -> SyscallResult:
        return self._call("attest", statement=statement, source=source)

    def remember(self, key: str, category: str, source: str, text: str, **support: Any) -> SyscallResult:
        return self._call("remember", key=key, category=category, source=source, text=text, **support)

    def recall(self, key: str) -> SyscallResult:
        return self._call("recall", key=key)

    def ask(self, review: str, question: str) -> SyscallResult:
        """Guardian only: ask, or ask again requesting changes."""
        return self._call("ask", review=review, question=question)

    def answer(self, review: str, category: str, source: str, text: str, **support: Any) -> SyscallResult:
        """Exposer only: the answer is checked like any other statement."""
        return self._call("answer", review=review, category=category, source=source, text=text, **support)

    def verdict(self, review: str, light: str, reason: str) -> SyscallResult:
        """Guardian only: VERDE, GIALLO or ROSSO, always with a reason."""
        return self._call("verdict", review=review, light=light, reason=reason)

    def read_review(self, review: str) -> SyscallResult:
        return self._call("read_review", review=review)

    def exit(self) -> SyscallResult:
        return self._call("exit")

    def _call(self, name: str, **arguments: Any) -> SyscallResult:
        return self._kernel.syscall(self._pid, name, arguments)
