# UPDATE 0046 — KYVERNEX Kernel

Data: 2026-12-30
Stato: DRAFT, in attesa di approvazione

## Motivo

Richiesta di Andrea Pernarcic: riscrivere il codice perché diventi una sorta di sistema operativo, un kernel. Prima di questo aggiornamento le parti (matrice, memoria, registro, blocco tra processi) esistevano separate e nessuna governava un dialogo tra più AI.

## Contenuto

- `src/kyvernex/kernel/`: avvio, processi, chiamate di sistema, guardiano, linguaggi, suoni, schedulatore e registro.
- `src/kyvernex/kernel/cli.py`: comando `kyvernex-kernel`.
- `src/kyvernex/kernel/review.py`: verifica tra guardiano ed espositore, con esiti verde, giallo e rosso.
- `examples/kernel_dialogue.json`, `examples/kernel_review.json`: dialoghi dimostrativi.
- `tests/test_kernel.py`.
- `repository/specifications/KYVERNEX_KERNEL_SPEC_v0.1_DRAFT.md`.
- `pyproject.toml`, `README.md`, `CHANGELOG.md`.

## Compatibilità

Solo aggiunte: i moduli e i comandi esistenti non cambiano.

## Non coinvolti

CCU, AIL, traduttore, plugin e adattatori AI. Il caricatore proposto nel ramo `feature/argus-executable-bootstrap` avvia lo stato del progetto (KPM, KGO), non il dialogo tra AI, e resta separato.

## Parti mancanti

Adattatori verso AI reali, stato persistente dopo il riavvio, firma del registro, registrazione dei nuovi concetti nel Meta-Modello dopo l'approvazione.
