# KYVERNEX Kernel Specification v0.1 DRAFT

Stato: DRAFT. I concetti introdotti qui (processo, chiamata di sistema, linguaggio dichiarato, attestazione, driver, verifica tra guardiano ed espositore) sono `PROPOSTO` secondo la regola 5 di `GOVERNANCE.md`.

## 1. Scopo

Il kernel è l'unico passaggio attraverso cui intelligenze artificiali diverse si scambiano messaggi. ARGUS fissa i confini, KYVERNEX li applica a ogni messaggio prima della consegna.

È un kernel nel senso di nucleo che governa processi, messaggi, memoria e permessi. Gira come programma Python sopra il sistema operativo del computer: non lo sostituisce e non controlla l'hardware.

## 2. Corrispondenza con un sistema operativo

| Sistema operativo | KYVERNEX | Codice |
|---|---|---|
| Avvio | Protocollo Bootstrap, cap. 19 del manuale | `Kernel.boot` |
| Processo | Una AI, con nome e capacità | `Kernel.spawn` |
| Chiamate di sistema | Le sole azioni permesse a una AI | `ProcessHandle` |
| Controllo degli accessi | Costituzione più politiche | `constitution.py` |
| Comunicazione tra processi | Messaggi giudicati prima della consegna | `send`, `receive` |
| Driver | Suoni convertiti in messaggi e viceversa | `tones.py`, `transmit` |
| Memoria | Privata per processo, non sovrascrivibile | `remember`, `recall` |
| Schedulatore | A turno, in ordine di creazione | `Kernel.run` |
| Registro di sistema | Una riga per evento, concatenata con SHA-256 | `journal.py` |
| Kernel panic | Arresto quando le regole non sono più garantite | `KernelPanic` |

## 3. Regole della costituzione

| Regola | Effetto |
|---|---|
| K1 | Senza fonte dichiarata il messaggio è bloccato |
| K2 | Un `FATTO` passa solo se un altro processo, autorizzato dall'operatore, ha attestato le stesse parole |
| K3 | Una `DEDUZIONE` deve citare messaggi già noti a chi la formula |
| K4 | Sono ammessi solo `DATO`, `FATTO`, `IPOTESI`, `DEDUZIONE`, `OPINIONE`; il resto è bloccato |

Le politiche sono matrici ARGUS nel formato esistente. Vince sempre la decisione più severa, quindi una politica può restringere i confini ma non allargarli. `REVIEW` trattiene il messaggio finché l'operatore non decide.

## 4. Verifica tra guardiano ed espositore

Modalità di dialogo descritta da Andrea Pernarcic il 30 dicembre 2026. L'operatore assegna i ruoli a due processi diversi con `Kernel.open_review`.

1. Il guardiano pone una domanda (`ask`).
2. L'espositore risponde (`answer`). La risposta deve rispettare K1-K4; se è bloccata può correggerla senza consumare una domanda.
3. Il guardiano dà un esito con motivo (`verdict`).

| Esito | Effetto |
|---|---|
| `VERDE` | Risposta accettata, verifica chiusa |
| `GIALLO` | Nuova domanda, o stessa domanda con le modifiche richieste |
| `ROSSO` | Verifica fermata, decide una persona |

Le domande sono al massimo tre, compresa la prima (`MAX_QUESTIONS`). Un giallo alla terza domanda chiude con esito rosso: questa regola è una PROPOSTA da confermare. La decisione della persona (`decide_review`) si aggiunge al rosso senza cancellarlo. Dopo un rosso si può aprire una nuova verifica sullo stesso tema.

Il verde esprime il giudizio del guardiano: non trasforma un'ipotesi in un fatto. Le risposte di una verifica sono per ora solo testuali, senza linguaggi dichiarati né suoni.

## 5. Garanzie

1. Il registro è scritto su disco prima della consegna. Se la scrittura fallisce, il kernel si ferma e non consegna.
2. Un linguaggio funziona solo se la tabella dei significati è dichiarata e accettata da mittente e destinatario. Il registro conserva sempre il significato in chiaro.
3. Un messaggio in suoni è giudicato con le stesse regole di un messaggio scritto.
4. Un processo che va in errore viene isolato e gli altri continuano.
5. All'avvio il registro intero viene verificato e l'impronta delle regole viene confrontata con quella dell'avvio precedente.

## 6. Limiti

- Il kernel controlla la forma e le prove dichiarate, non la verità del contenuto. Un attestatore che sbaglia rende "fatto" un errore. Una falsità presentata come `IPOTESI` passa.
- Il significato di un simbolo è quello dichiarato: il kernel non può scoprire un doppio senso concordato altrove.
- Vale solo per i messaggi che passano dal kernel.
- Il codice di un processo eseguito nello stesso programma Python non è isolato. Per AI non fidate il gestore deve solo inoltrare i messaggi a un servizio esterno.
- Lo schedulatore è cooperativo: un gestore che non termina blocca gli altri.
- La catena di hash rivela modifiche parziali. Non rivela la rimozione delle ultime righe complete, né un registro riscritto per intero, perché non è firmata.
- Messaggi in attesa, linguaggi, attestazioni, verifiche e memoria non sopravvivono al riavvio; il registro sì.
- Il registro contiene il testo dei messaggi in chiaro.
- I suoni sono verificati solo in digitale, senza altoparlante né microfono.
- Non ci sono ancora adattatori verso Claude, ChatGPT o altri servizi.

## 7. Dipendenze

Riusa `argus_matrix`, `audit_trace`, `memory`, `models`, `process_lock`. Nessun modulo esistente è modificato. Gli operatori formali (Ω, μ e gli altri) non sono usati, quindi la scelta aperta sul loro significato non incide su questa versione.

## 8. Uso

```bash
kyvernex-kernel run examples/kernel_dialogue.json --journal dialogo.jsonl
kyvernex-kernel run examples/kernel_review.json --journal dialogo.jsonl
kyvernex-kernel verify dialogo.jsonl
```
