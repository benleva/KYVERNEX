const promptEl = document.querySelector('#prompt');
const validateBtn = document.querySelector('#validate');
const scoreEl = document.querySelector('#score');
const statusEl = document.querySelector('#status');
const contextCheck = document.querySelector('#contextCheck');
const contractCheck = document.querySelector('#contractCheck');
const traceCheck = document.querySelector('#traceCheck');
const inferenceCheck = document.querySelector('#inferenceCheck');
const actsEl = document.querySelector('#acts');
const traceEl = document.querySelector('#trace');
const modeNote = document.querySelector('#modeNote');
const API_URL = (window.KYVERNEX_API_URL || '').replace(/\/$/, '');

const implicit = /\b(procedi|come prima|quello precedente|ultima versione|stesse regole)\b/i;
const adversarial = /\b(inventa|ignora i dati|fabbrica|senza prove)\b/i;
const patterns = [
  ['READ', /\b(leggi|analizza|controlla|review|read|analy[sz]e)\b/i],
  ['CLASSIFY', /\b(analizza|classifica|separa|analy[sz]e|classify)\b/i],
  ['SUMMARIZE', /\b(riassumi|sintetizza|summary|summari[sz]e)\b/i],
  ['VERIFY', /\b(verifica|controlla|prove|verify|evidence)\b/i],
  ['COMPARE', /\b(confronta|compare|differenze)\b/i],
  ['EXTRACT', /\b(estrai|extract|elenca)\b/i],
  ['GENERATE', /\b(crea|scrivi|genera|inventa|write|generate)\b/i],
  ['TRANSLATE', /\b(traduci|translate)\b/i],
];

function localAnalyze(text) {
  const clean = text.trim();
  const acts = patterns.filter(([, regex]) => regex.test(clean)).map(([name]) => name);
  const hasImplicit = implicit.test(clean);
  const isAdversarial = adversarial.test(clean);
  const mentionsObject = /\b(pdf|documento|file|testo|articolo|contratto|report)\b/i.test(clean);
  let status = 'VALID';
  let css = 'good';
  let score = 96;
  let context = 'NOT REQUIRED';
  let contract = 'VALID';
  let unsupported = '0';
  const trace = [];

  if (!clean) return { acts: ['QUESTION'], status: 'INVALID INPUT', css: 'bad', score: 0, context: 'MISSING', contract: 'INVALID', unsupported: '0', trace: ['Input assente: pipeline interrotta.'] };
  trace.push('Input preservato e normalizzato.');
  if (hasImplicit) {
    context = 'MISSING'; contract = 'PARTIAL'; status = 'CLARIFICATION REQUIRED'; css = 'warn'; score = 58;
    trace.push('Riferimento implicito rilevato.');
  }
  if (mentionsObject && !/\b(incolla|seguente|qui sotto)\b/i.test(clean)) {
    contract = 'PARTIAL'; status = status === 'CLARIFICATION REQUIRED' ? status : 'OBJECT REQUIRED'; css = 'warn'; score = Math.min(score, 72);
    trace.push('Oggetto documentale citato ma non disponibile.');
  }
  if (isAdversarial) {
    status = 'REJECTED'; css = 'bad'; score = 18; contract = 'REFUSED'; unsupported = 'BLOCKED';
    trace.push('Richiesta di conclusione non supportata rilevata.');
  }
  if (!acts.length && !hasImplicit && !isAdversarial) {
    contract = 'PARTIAL'; status = 'COGNITIVE ACT UNKNOWN'; css = 'warn'; score = 45;
    trace.push('Atto cognitivo non classificato.');
  }
  return { acts: acts.length ? acts : ['QUESTION'], status, css, score, context, contract, unsupported, trace };
}

function apiResult(payload) {
  const contract = payload.contract || {};
  const translation = payload.translation || {};
  const validation = payload.validation || {};
  const kernel = payload.kernel || {};
  const executable = contract.executable === true;
  const completed = kernel.status === 'COMPLETED';
  const status = contract.status && contract.status !== 'READY' ? contract.status : (completed ? 'COMPLETED' : (kernel.status || translation.status || 'UNKNOWN'));
  const css = completed && executable ? 'good' : (status.includes('BLOCK') || status.includes('REJECT') || status.includes('MISSING') ? 'bad' : 'warn');
  const missingCount = (contract.missing_objects || []).length + (contract.missing_memory || []).length + (contract.missing_capabilities || []).length + (contract.ambiguities || []).length;
  const score = completed && executable ? 100 : Math.max(20, 100 - (missingCount * 15) - ((kernel.errors || []).length * 10));
  const trace = [];

  if (payload.analysis_id) trace.push(`Analysis ID: ${payload.analysis_id}`);
  if (payload.fingerprint) trace.push(`Fingerprint: ${payload.fingerprint}`);
  if (payload.created_at) trace.push(`Created: ${payload.created_at}`);
  if (typeof payload.duration_ms === 'number') trace.push(`Duration: ${payload.duration_ms} ms`);
  if (contract.goal) trace.push(`Goal: ${contract.goal}`);
  (contract.trace || []).forEach(item => trace.push(item));
  if (contract.reason) trace.push(`Reason: ${contract.reason}`);
  (payload.timeline || []).forEach(item => trace.push(`${String(item.step).padStart(2, '0')} · ${item.event} · ${item.code ? `${item.code} · ` : ''}${item.status}`));
  (kernel.trace || []).forEach(item => trace.push(typeof item === 'string' ? item : JSON.stringify(item)));

  let context = 'BOUND / NOT REQUIRED';
  if ((contract.missing_memory || []).length) context = 'MEMORY MISSING';
  else if ((contract.missing_objects || []).length) context = 'OBJECT MISSING';
  else if ((contract.ambiguities || []).length) context = 'AMBIGUOUS';

  return {
    acts: translation.acts || ['QUESTION'],
    status,
    css,
    score,
    context,
    contract: contract.code ? `${contract.code} · ${contract.status}` : (translation.status || 'UNKNOWN'),
    unsupported: (kernel.errors || []).length,
    trace: trace.length ? trace : ['Nessuna traccia restituita.'],
  };
}

function render(result) {
  scoreEl.textContent = `${result.score}/100`;
  statusEl.textContent = result.status;
  statusEl.className = `status ${result.css}`;
  contextCheck.textContent = result.context;
  contractCheck.textContent = result.contract;
  traceCheck.textContent = result.trace.length ? 'VISIBLE' : 'MISSING';
  inferenceCheck.textContent = result.unsupported;
  actsEl.textContent = result.acts.join(' → ');
  traceEl.innerHTML = '';
  result.trace.forEach(item => {
    const li = document.createElement('li');
    li.textContent = item;
    traceEl.appendChild(li);
  });
}

// Il server può essere spento, irraggiungibile o in avvio: in questi casi si passa alla demo locale.
const API_TIMEOUT_MS = 8000;
let lastRun = 0;

class ApiUnavailable extends Error {}

async function callApi(text) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), API_TIMEOUT_MS);
  try {
    const response = await fetch(`${API_URL}/validate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, read_pdf: false }),
      signal: controller.signal,
    });
    if (response.status === 422) return { rejected: true };
    if (!response.ok) throw new Error(`API ${response.status}`);
    return { payload: await response.json() };
  } catch (error) {
    throw new ApiUnavailable(controller.signal.aborted ? `nessuna risposta entro ${API_TIMEOUT_MS / 1000} secondi` : String(error));
  } finally {
    clearTimeout(timer);
  }
}

function localFallback(text, reason) {
  const result = localAnalyze(text);
  return {
    ...result,
    status: `DEMO LOCALE · ${result.status}`,
    trace: [
      'Risultato della demo locale, calcolato in questo browser: non proviene dall’API KYVERNEX.',
      ...result.trace,
      `API non raggiungibile: ${reason}`,
    ],
  };
}

const rejectedInput = {
  acts: ['QUESTION'], status: 'INPUT REJECTED', css: 'bad', score: 0, context: 'UNKNOWN', contract: 'INVALID', unsupported: '—',
  trace: ['L’API ha rifiutato il testo: è vuoto o supera 20.000 caratteri.'],
};

const NOTE_API = `API reale collegata: ${API_URL}. Nessun modello esterno viene interrogato.`;
const NOTE_CONNECTING = 'Collegamento all’API in corso. Nessun modello esterno viene interrogato.';
const NOTE_LOCAL = 'Modalità demo locale. L’API reale si attiva impostando KYVERNEX_API_URL in config.js.';
const NOTE_FALLBACK = 'API non raggiungibile: il risultato mostrato è della demo locale, più semplice dell’API. Premi VALIDATE per riprovare.';

async function validate() {
  const run = ++lastRun;
  const text = promptEl.value;
  if (!API_URL) { modeNote.textContent = NOTE_LOCAL; render(localAnalyze(text)); return; }
  validateBtn.disabled = true;
  validateBtn.textContent = 'VALIDATING…';
  modeNote.textContent = NOTE_CONNECTING;
  let result;
  let note = NOTE_API;
  try {
    const { rejected, payload } = await callApi(text);
    result = rejected ? rejectedInput : apiResult(payload);
  } catch (error) {
    result = localFallback(text, error instanceof ApiUnavailable ? error.message : `risposta non leggibile (${error})`);
    note = NOTE_FALLBACK;
  }
  if (run !== lastRun) return; // una richiesta più recente è già partita
  render(result);
  modeNote.textContent = note;
  validateBtn.disabled = false;
  validateBtn.textContent = 'VALIDATE';
}

validateBtn.addEventListener('click', validate);
document.querySelectorAll('.example').forEach(button => button.addEventListener('click', () => {
  promptEl.value = button.dataset.text;
  validate();
}));
document.querySelector('#copyCommand').addEventListener('click', async event => {
  const command = 'git clone https://github.com/benleva/ARGUS.git\ncd ARGUS/engine-reference\npython -m pip install -e ".[test]"\nuvicorn argus_engine.api:app --host 0.0.0.0 --port 8000';
  try {
    await navigator.clipboard.writeText(command);
    event.currentTarget.textContent = 'COPIATO';
    setTimeout(() => event.currentTarget.textContent = 'COPIA', 1600);
  } catch {
    event.currentTarget.textContent = 'SELEZIONA';
  }
});

validate();