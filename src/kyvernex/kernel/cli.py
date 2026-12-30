"""Command line for the KYVERNEX kernel: run a scripted dialogue, verify a journal."""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from ..audit_trace import AuditTraceError
from .journal import KernelJournal
from .kernel import Kernel
from .process import DEFAULT_CAPABILITIES, KernelPanic
from .tones import encode_tones


def _resolve(value: Any, saved: dict[str, Any]) -> Any:
    """Replace "$name" with the data saved by an earlier call, at any depth."""
    if isinstance(value, str) and value.startswith("$"):
        if value[1:] not in saved:
            raise ValueError(f"riferimento sconosciuto: {value}")
        return saved[value[1:]]
    if isinstance(value, list):
        return [_resolve(item, saved) for item in value]
    if isinstance(value, dict):
        return {key: _resolve(item, saved) for key, item in value.items()}
    return value


def run_scenario(scenario: dict[str, Any], journal: Path) -> tuple[list[dict[str, Any]], bool]:
    """Execute the calls in order. The flag is False when an "expect" does not match."""
    lines: list[dict[str, Any]] = []
    matched = True
    saved: dict[str, Any] = {}
    with Kernel.boot(journal, policies=scenario.get("policies", ())) as kernel:
        handles = {
            item["name"]: kernel.spawn(item["name"], capabilities=item.get("capabilities", DEFAULT_CAPABILITIES))
            for item in scenario["processes"]
        }
        for item in scenario.get("reviews", ()):
            saved[item["save"]] = kernel.open_review(
                item["topic"], guardian=item["guardian"], exposer=item["exposer"])
        for number, step in enumerate(scenario["calls"], start=1):
            arguments = _resolve(step.get("args", {}), saved)
            call = step["call"]
            if call == "send_as_sound":
                call = "transmit"
                payload = json.dumps(arguments, ensure_ascii=False).encode("utf-8")
                arguments = {"driver": "tone", "signal": encode_tones(payload)}
            result = handles[step["process"]]._call(call, **arguments)
            data = asdict(result.data) if is_dataclass(result.data) else result.data
            if "save" in step:
                saved[step["save"]] = data
            line = {"step": number, "process": step["process"], "call": step["call"],
                    "code": result.code, "reason": result.reason, "data": data}
            if "expect" in step:
                line["as_expected"] = result.code == step["expect"]
                matched = matched and line["as_expected"]
            lines.append(line)
    return lines, matched


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kyvernex-kernel", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="execute a JSON scenario through the kernel")
    run.add_argument("scenario", type=Path)
    run.add_argument("--journal", type=Path, default=Path(".kyvernex/kernel-journal.jsonl"))
    verify = commands.add_parser("verify", help="check the integrity of a journal")
    verify.add_argument("journal", type=Path)
    options = parser.parse_args(argv)
    try:
        if options.command == "verify":
            if not options.journal.is_file():
                raise ValueError(f"registro non trovato: {options.journal}")
            journal = KernelJournal(options.journal)
            print(json.dumps({"status": "INTEGRO", "records": journal.count(),
                              "incomplete_bytes": journal.incomplete_tail}))
            return 0
        scenario = json.loads(options.scenario.read_text(encoding="utf-8"))
        lines, matched = run_scenario(scenario, options.journal)
    except KeyError as exc:
        print(f"kyvernex-kernel: campo o processo mancante: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, AttributeError, KernelPanic, AuditTraceError) as exc:
        print(f"kyvernex-kernel: {exc}", file=sys.stderr)
        return 2
    for line in lines:
        print(json.dumps(line, ensure_ascii=False))
    return 0 if matched else 1


if __name__ == "__main__":
    raise SystemExit(main())
