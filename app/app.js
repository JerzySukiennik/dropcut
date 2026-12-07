// Dropcut web app: compose a film, follow the studio queue, watch and recut finished films. Three switchable layouts.
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const root = $('#root');
const picker = $('#files');

const STAGE = {
  queued: 'W kolejce', start: 'Startuję', research: 'Szukam informacji w sieci', concept: 'Wymyślam film',
  search: 'Szukam materiałów', download: 'Pobieram materiały', scan: 'Oglądam ujęcia', song: 'Dobieram piosenkę',
  cut: 'Montuję', review: 'Oglądam i poprawiam', render: 'Renderuję', '': 'Pracuję',
};
const VARIANTS = {A: 'Konsola', B: 'Ciemnia', C: 'Klasyczna'};
const ACCENTS = {amber: '#ffb224', lime: '#b8f04a', blue: '#6cb6ff', mono: '#f5f5f7'};
const MODES = {edit: ['Edit', 'pod drop, cięcia w bit'], film: ['Film', 'spokojny montaż, muzyka w tle']};
const PART = 24 * 1024 * 1024;
const SHARE = matchMedia('(pointer: coarse)').matches && !!navigator.canShare && (() => {
  try {
    return navigator.canShare({files: [new File([''], 'a.mp4', {type: 'video/mp4'})]});
  } catch (e) {
    return false;
  }
})();

const svg = d => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const I = {
  plus: svg('<path d="M12 5v14M5 12h14"/>'),
  send: svg('<path d="M12 19V5M6 11l6-6 6 6"/>'),
  close: svg('<path d="M6 6l12 12M18 6L6 18"/>'),
  back: svg('<path d="M15 5l-7 7 7 7"/>'),
  edit: svg('<path d="M13 3L5 13h6l-1 8 8-10h-6z"/>'),
  film: svg('<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M4 9h16M4 15h16M9 4v5M15 4v5M9 15v5M15 15v5"/>'),
  media: svg('<rect x="3" y="5" width="18" height="14" rx="3"/><circle cx="9" cy="10" r="1.6"/><path d="M4 17l5-4 4 3 3-2 4 3"/>'),
  music: svg('<path d="M9 18V6l10-2v12"/><circle cx="7" cy="18" r="2.2"/><circle cx="17" cy="16" r="2.2"/>'),
  save: svg('<path d="M12 4v11M7 11l5 5 5-5M5 20h14"/>'),
  trash: svg('<path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13"/>'),
  look: svg('<circle cx="12" cy="12" r="8"/><path d="M12 4a8 8 0 010 16z" fill="currentColor"/>'),
  clip: svg('<path d="M8 5v14l11-7z"/>'),
  retry: svg('<path d="M4 12a8 8 0 1 1 2.6 5.9M4 19v-5h5"/>'),
  bell: svg('<path d="M6 16.5V11a6 6 0 0 1 12 0v5.5l1.6 2H4.4z"/><path d="M10 20.5a2.1 2.1 0 0 0 4 0"/>'),
};
const PUSH = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
const IOS_TAB = /iPhone|iPad|iPod/.test(navigator.userAgent) && !navigator.standalone;

const S = {
  jobs: [], busy: null, online: true, paired: null,
  v: VARIANTS[localStorage.dcVariant] ? localStorage.dcVariant : 'A',
  accent: ACCENTS[localStorage.dcAccent] ? localStorage.dcAccent : 'amber',
  sel: null, ver: null, look: false, armed: null, sending: null, saving: null, device: '', sig: '', push: 'none', pushKey: null,
  draft: {prompt: '', mode: 'edit', song: '', files: []},
  feedback: {},
};

const active = j => j.state === 'queued' || j.state === 'running';
const latest = j => j.versions[j.versions.length - 1];
const name = j => j.title || j.prompt || 'Film z Twoich materiałów';
const pct = j => Math.round((j.progress || 0) * 100);
const stageText = j => (j.versions.length ? 'Przemontowuję: ' : '') + (STAGE[j.stage] ?? STAGE['']);
const poster = (j, v) => `/media/${j.id}/${v.file.replace('.mp4', '.jpg')}`;
const secs = v => v && v.seconds ? `${Math.round(v.seconds)} s` : '';

async function api(path, opts = {}) {
  const res = await fetch(path, {credentials: 'same-origin', ...opts,
    headers: opts.body && typeof opts.body === 'string' ? {'Content-Type': 'application/json'} : undefined});
  if (res.status === 401) {
    S.paired = false;
    render();
    throw new Error('pair');
  }
  if (!res.ok) throw new Error(res.status >= 500 ? 'offline' : `bad ${res.status}`);
  return res.json();
}

async function pair(k) {
  try {
    const res = await fetch('/api/pair', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({k})});
    const wait = res.status === 429 ? (await res.json().catch(() => ({}))).minutes || 15 : 0;
    return {st: res.status, wait};
  } catch (e) {
    return {st: 0, wait: 0};
  }
}

let timer = 0;
async function tick() {
  clearTimeout(timer);
  try {
    const st = await api('/api/state');
    const first = S.paired !== true;
    if (S.pushKey !== (st.push || '')) {
      S.pushKey = st.push || '';
      pushInit();
    }
    S.jobs = st.jobs;
    S.busy = st.busy;
    S.online = true;
    S.paired = true;
    if (first) render(); else paint();
  } catch (e) {
    if (e.message !== 'pair') {
      S.online = false;
      if (S.paired === null) {
        S.paired = true;
        render();
      } else paintStatus();
    }
  }
  if (S.paired !== false && !document.hidden) timer = setTimeout(tick, !S.online ? 6000 : S.jobs.some(active) ? 2000 : 15000);
}

function statusHTML() {
  const j = S.jobs.find(x => x.state === 'running') || S.jobs.find(x => x.state === 'queued');
  if (!S.online) return `<span class="dot err"></span><span>Studio nie odpowiada</span>`;
  if (!j) return `<span class="dot"></span><span>Studio wolne</span>`;
  const more = S.jobs.filter(active).length - 1;
  return `<span class="dot on"></span><span class="st-name">${esc(name(j))}</span><span class="st-stage">${esc(stageText(j))} · ${pct(j)}%</span>${more > 0 ? `<span class="st-more">+${more}</span>` : ''}`;
}

function bellHTML() {
  if (!S.pushKey || (!PUSH && !IOS_TAB)) return '';
  const on = S.push === 'on';
  return `<button class="icon bell ${on ? 'on' : ''}" data-act="push" title="${on ? 'Powiadomienia włączone' : 'Powiadom, gdy film będzie gotowy'}">${I.bell}</button>`;
}

function paintBell() {
  const el = $('#bell');
  if (el) el.innerHTML = bellHTML();
}

let toastTimer = 0;
function toast(text) {
  let el = $('#toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'toast';
    document.body.append(el);
  }
  el.textContent = text;
  void el.offsetWidth;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 4600);
}

const keyBytes = k => Uint8Array.from(atob(k.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));

async function pushInit() {
  if (!PUSH || !S.pushKey) {
    paintBell();
    return;
  }
  try {
    const reg = await navigator.serviceWorker.register('sw.js');
    const sub = await reg.pushManager.getSubscription();
    const mine = sub && sub.options && sub.options.applicationServerKey;
    const stale = mine && btoa(String.fromCharCode(...new Uint8Array(mine))) !== btoa(String.fromCharCode(...keyBytes(S.pushKey)));
    if (sub && stale) await sub.unsubscribe();
    if (Notification.permission === 'denied') S.push = 'denied';
    else if (sub && !stale && Notification.permission === 'granted') {
      S.push = 'on';
      api('/api/push', {method: 'POST', body: JSON.stringify({sub: sub.toJSON()})}).catch(() => {});
    } else S.push = 'off';
  } catch (e) {
    S.push = 'none';
  }
  paintBell();
}

function lookHTML() {
  return `<div class="look ${S.look ? 'open' : ''}">
    <button class="icon" data-act="look" title="Wygląd">${I.look}</button>
    <div class="pop">
      <div class="seg">${Object.entries(VARIANTS).map(([k, n]) => `<button data-act="variant" data-v="${k}" class="${S.v === k ? 'on' : ''}"><b>${k}</b>${n}</button>`).join('')}</div>
      <div class="sw">${Object.entries(ACCENTS).map(([k, c]) => `<button data-act="accent" data-c="${k}" class="${S.accent === k ? 'on' : ''}" style="--c:${c}" title="${k}"></button>`).join('')}</div>
      <div class="dev" id="dev">${deviceHTML()}</div>
    </div>
  </div>`;
}

function deviceHTML() {
  if (!S.device) return `<button class="btn ghost" data-act="device">${I.plus}<span>Dodaj urządzenie</span></button>`;
  return `<b class="code">${esc(S.device.slice(0, 3))} ${esc(S.device.slice(3))}</b><p>Wpisz ten kod w Dropcut na nowym urządzeniu. Działa 10 minut.</p>`;
}

function saveLabel(key) {
  if (!S.saving || S.saving.key !== key) return 'Zapisz';
  return S.saving.file ? 'Zapisz w Zdjęciach' : `Pobieram ${S.saving.pct}%`;
}

function topHTML() {
  return `<header class="top"><div class="word">dropcut</div><div class="status" id="status">${statusHTML()}</div><span id="bell">${bellHTML()}</span>${lookHTML()}</header>`;
}

function modeHTML(kind) {
  return `<div class="mode ${kind}">${Object.entries(MODES).map(([k, [t, d]]) =>
    `<button data-act="mode" data-mode="${k}" class="${S.draft.mode === k ? 'on' : ''}">${I[k]}<b>${t}</b><span>${d}</span></button>`).join('')}</div>`;
}

function filesHTML() {
  return S.draft.files.map((f, i) => `<div class="thumb" title="${esc(f.file.name)}">${f.url ? `<img src="${f.url}" alt="">` : I.clip}
    <button data-act="unfile" data-i="${i}" title="Usuń">${I.close}</button></div>`).join('');
}

function sendLabel() {
  if (!S.sending) return 'Wyślij';
  if (S.sending.total) return `Wysyłam ${Math.min(S.sending.done + 1, S.sending.total)}/${S.sending.total} · ${S.sending.pct}%`;
  return 'Wysyłam';
}

function composerA() {
  return `<section class="desk">
    <div class="tile t-prompt in" style="--i:0"><label for="prompt">Pomysł</label>
      <textarea id="prompt" placeholder="O czym ma być film? Napisz albo podyktuj jedno zdanie.">${esc(S.draft.prompt)}</textarea></div>
    <div class="tile t-mode in" style="--i:1"><label>Tryb</label>${modeHTML('big')}</div>
    <div class="tile t-media in" style="--i:2" data-drop><label>Twoje zdjęcia i filmy</label>
      <p class="hint">Opcjonalnie. Bez nich AI samo znajdzie materiał w sieci.</p>
      <div class="files" id="filelist">${filesHTML()}</div>
      <button class="btn ghost" data-act="pick">${I.plus}<span>Dodaj</span></button></div>
    <div class="tile t-song in" style="--i:3"><label for="song">Piosenka</label>
      <input id="song" placeholder="AI wybierze samo" value="${esc(S.draft.song)}" autocomplete="off"></div>
    <button class="tile t-send in" style="--i:4" data-act="send" id="send"><span id="sendlabel">${sendLabel()}</span>${I.send}</button>
  </section>`;
}

function composerB() {
  return `<section class="bar" data-drop>
    <div class="bar-extra">
      <div class="files" id="filelist">${filesHTML()}</div>
      <div class="bar-row">${I.music}<input id="song" placeholder="Piosenka: AI wybierze samo" value="${esc(S.draft.song)}" autocomplete="off"></div>
    </div>
    <div class="bar-main">
      <button class="icon round" data-act="pick" title="Dodaj zdjęcia i filmy">${I.plus}</button>
      <textarea id="prompt" rows="1" placeholder="O czym ma być film?">${esc(S.draft.prompt)}</textarea>
      ${modeHTML('pill')}
      <button class="icon round go" data-act="send" id="send" title="Wyślij">${I.send}</button>
    </div>
    <div class="bar-note" id="sendlabel">${S.sending ? sendLabel() : ''}</div>
  </section>`;
}

function composerC() {
  return `<section class="form in" data-drop>
    <h1>Nowy film</h1>
    <label for="prompt">Pomysł</label>
    <textarea id="prompt" placeholder="O czym ma być film? Napisz albo podyktuj jedno zdanie.">${esc(S.draft.prompt)}</textarea>
    <label>Tryb</label>${modeHTML('seg2')}
    <label>Twoje zdjęcia i filmy <i>opcjonalnie</i></label>
    <div class="files" id="filelist">${filesHTML()}</div>
    <button class="btn ghost" data-act="pick">${I.plus}<span>Dodaj pliki</span></button>
    <label for="song">Piosenka <i>opcjonalnie</i></label>
    <input id="song" placeholder="AI wybierze samo" value="${esc(S.draft.song)}" autocomplete="off">
    <button class="btn primary" data-act="send" id="send"><span id="sendlabel">${sendLabel()}</span>${I.send}</button>
  </section>`;
}

function tileHTML(j, i) {
  const v = latest(j);
  const body = v ? `<img loading="lazy" src="${poster(j, v)}" alt="">` : `<div class="blank">${I[j.mode] || I.edit}</div>`;
  const prog = active(j) ? `<div class="prog"><span class="stage">${esc(stageText(j))}</span><div class="line"><i style="width:${pct(j)}%"></i></div></div>` : '';
  const fail = j.state === 'failed' && !v ? `<div class="prog fail"><span class="stage">Nie wyszło</span></div>` : '';
  return `<button class="film in ${active(j) ? 'busy' : ''} ${S.sel === j.id ? 'sel' : ''}" style="--i:${Math.min(i, 14)}" data-act="open" data-id="${j.id}">
    <div class="frame">${body}${prog}${fail}</div>
    <div class="cap"><b>${esc(name(j))}</b><span>${MODES[j.mode][0]}${v && v.seconds ? ' · ' + secs(v) : ''}</span></div>
  </button>`;
}

function libraryHTML() {
  if (!S.jobs.length) return `<p class="empty">Tu pojawią się Twoje filmy.</p>`;
  return S.jobs.map(tileHTML).join('');
}

function chips(j, v) {
  const out = [MODES[j.mode][0]];
  if (v && v.seconds) out.push(secs(v));
  if (v && v.shots) out.push(`${v.shots} ujęć`);
  if (j.media) out.push(`${j.media} Twoich plików`);
  if (j.cost) out.push(`${j.cost.toFixed(2)} USD`);
  return out.map(c => `<span class="chip">${esc(c)}</span>`).join('');
}

function playerHTML(j) {
  const v = j.versions.find(x => x.tag === S.ver) || latest(j);
  if (!v) {
    return `<div class="player wait"><div class="blank">${I[j.mode] || I.edit}</div>
      ${j.state === 'failed' ? `<p class="fail">Nie wyszło</p>` : `<p class="stage" id="vstage">${esc(stageText(j))}</p><div class="line"><i id="vline" style="width:${pct(j)}%"></i></div>`}</div>`;
  }
  return `<div class="player"><video src="/media/${j.id}/${v.file}" poster="${poster(j, v)}" controls playsinline loop preload="metadata"></video></div>`;
}

function detailsHTML(j) {
  const v = j.versions.find(x => x.tag === S.ver) || latest(j);
  const busy = active(j);
  const vers = j.versions.length > 1 ? `<div class="vers">${j.versions.map(x =>
    `<button data-act="ver" data-tag="${x.tag}" class="${v && x.tag === v.tag ? 'on' : ''}">${x.tag}</button>`).join('')}</div>` : '';
  const status = busy && v ? `<div class="recut-status"><span class="stage" id="vstage">${esc(stageText(j))}</span><div class="line"><i id="vline" style="width:${pct(j)}%"></i></div></div>` : '';
  const failed = j.state === 'failed' ? `<div class="error"><b>Nie wyszło</b><span>${esc(j.error || 'Studio przerwało pracę.')}</span>
    <button class="btn ghost" data-act="retry" data-id="${j.id}">${I.retry}<span>Spróbuj ponownie</span></button></div>` : '';
  const fb = v && !busy && j.recut ? `<div class="fb"><label for="feedback">Co zmienić?</label>
    <textarea id="feedback" placeholder="Napisz, co poprawić. Studio przemontuje film z tego samego materiału.">${esc(S.feedback[j.id] || '')}</textarea>
    <button class="btn ghost" data-act="recut" data-id="${j.id}">${I.retry}<span>Przemontuj</span></button></div>` : '';
  const note = v && v.feedback ? `<p class="note">Poprawka ${v.tag}: „${esc(v.feedback)}”</p>` : '';
  return `<div class="details">
    <h2>${esc(name(j))}</h2>
    ${j.prompt ? `<p class="prompt">${esc(j.prompt)}</p>` : ''}
    <div class="chips">${chips(j, v)}</div>
    ${j.song ? `<p class="song">${I.music}<span>${esc(j.song)}</span></p>` : ''}
    ${vers}${note}${status}${failed}${fb}
    <div class="acts">
      ${!v ? '' : SHARE ? `<button class="btn primary" data-act="save" data-key="${j.id}/${v.file}">${I.save}<span id="savelabel">${saveLabel(`${j.id}/${v.file}`)}</span></button>`
        : `<a class="btn primary" href="/media/${j.id}/${v.file}?dl=1" download>${I.save}<span>Zapisz</span></a>`}
      <button class="btn ghost danger" data-act="del" data-id="${j.id}">${I.trash}<span>${S.armed === j.id ? 'Na pewno usunąć?' : 'Usuń'}</span></button>
    </div>
  </div>`;
}

function viewerHTML() {
  const j = S.jobs.find(x => x.id === S.sel);
  if (!j) return '';
  return `<div class="viewer open" id="viewer"><div class="scrim" data-act="close"></div>
    <div class="panel"><button class="icon close" data-act="close" title="Zamknij">${S.v === 'C' ? I.back : I.close}</button>
    ${playerHTML(j)}${detailsHTML(j)}</div></div>`;
}

function rowHTML(j, i) {
  const v = latest(j);
  return `<button class="row in ${S.sel === j.id ? 'sel' : ''}" style="--i:${Math.min(i, 14)}" data-act="open" data-id="${j.id}">
    <div class="mini">${v ? `<img loading="lazy" src="${poster(j, v)}" alt="">` : I[j.mode] || I.edit}</div>
    <div class="txt"><b>${esc(name(j))}</b>
    ${active(j) ? `<span class="stage">${esc(stageText(j))} · ${pct(j)}%</span><div class="line"><i style="width:${pct(j)}%"></i></div>`
      : `<span>${j.state === 'failed' && !v ? 'Nie wyszło' : MODES[j.mode][0] + (v && v.seconds ? ' · ' + secs(v) : '')}</span>`}</div>
  </button>`;
}

function layoutA() {
  return `${topHTML()}<main class="page">${composerA()}<h3 class="sect">Filmy</h3><section class="films" id="library">${libraryHTML()}</section></main><div id="vwrap">${viewerHTML()}</div>`;
}

function layoutB() {
  return `${topHTML()}<main class="wall" id="library">${libraryHTML()}</main>${composerB()}<div id="vwrap">${viewerHTML()}</div>`;
}

function layoutC() {
  const j = S.jobs.find(x => x.id === S.sel);
  return `${topHTML()}<div class="cols ${S.sel ? 'has-sel' : ''}">
    <aside class="side"><button class="btn primary new ${S.sel ? '' : 'on'}" data-act="close">${I.plus}<span>Nowy film</span></button>
      <div class="rows" id="library">${S.jobs.map(rowHTML).join('') || '<p class="empty">Tu pojawią się Twoje filmy.</p>'}</div></aside>
    <main class="stage-c" id="vwrap">${j ? `<button class="icon close" data-act="close" title="Wróć">${I.back}</button>${playerHTML(j)}` : composerC()}</main>
    <aside class="insp" id="insp">${j ? detailsHTML(j) : `<div class="tips"><h2>Jak to działa</h2><p>Opisz film jednym zdaniem albo wrzuć swoje zdjęcia i nagrania. Studio samo wybierze ujęcia, piosenkę i zmontuje całość.</p><p>Po wysłaniu możesz zamknąć apkę. Gotowy film pojawi się na liście.</p></div>`}</aside>
  </div>`;
}

function pairHTML() {
  return `<main class="pair in"><div class="word">dropcut</div><h1>Połącz ze studiem</h1>
    <p>Wpisz swój kod. To urządzenie zostanie zapamiętane.</p>
    <input id="code" placeholder="Kod" inputmode="numeric" autocomplete="off" autocapitalize="off" spellcheck="false">
    <button class="btn primary" data-act="pair"><span>Połącz</span></button><p class="fail" id="pairmsg"></p></main>`;
}

function signature() {
  return S.jobs.map(j => `${j.id}:${j.state}:${j.versions.length}:${j.title}:${j.error}`).join('|') + `#${S.sel}#${S.ver}#${S.armed}`;
}

function render() {
  document.body.dataset.v = S.v;
  document.documentElement.style.setProperty('--acc', ACCENTS[S.accent]);
  if (S.paired === false) {
    root.innerHTML = pairHTML();
    return;
  }
  if (S.paired === null) {
    root.innerHTML = '';
    return;
  }
  const vid = $('video');
  const keep = vid && !vid.paused ? {src: vid.getAttribute('src'), t: vid.currentTime} : null;
  root.innerHTML = {A: layoutA, B: layoutB, C: layoutC}[S.v]();
  S.sig = signature();
  grow();
  const nv = $('video');
  if (keep && nv && nv.getAttribute('src') === keep.src) {
    nv.currentTime = keep.t;
    nv.play().catch(() => {});
  }
}

function paintStatus() {
  const el = $('#status');
  if (el) el.innerHTML = statusHTML();
}

function paint() {
  if (signature() !== S.sig) {
    const typing = document.activeElement && ['TEXTAREA', 'INPUT'].includes(document.activeElement.tagName);
    if (typing) {
      const lib = $('#library');
      if (lib) lib.innerHTML = S.v === 'C' ? S.jobs.map(rowHTML).join('') : libraryHTML();
      S.sig = '';
      paintStatus();
      return;
    }
    render();
    return;
  }
  paintStatus();
  for (const j of S.jobs.filter(active)) {
    const el = $(`[data-act="open"][data-id="${j.id}"]`);
    if (el) {
      const line = $('.line i', el);
      const st = $('.stage', el);
      if (line) line.style.width = `${pct(j)}%`;
      if (st) st.textContent = S.v === 'C' ? `${stageText(j)} · ${pct(j)}%` : stageText(j);
    }
    if (j.id === S.sel) {
      if ($('#vline')) $('#vline').style.width = `${pct(j)}%`;
      if ($('#vstage')) $('#vstage').textContent = stageText(j);
    }
  }
}

function grow() {
  const ta = $('.bar #prompt');
  if (ta) {
    ta.style.height = 'auto';
    ta.style.height = `${Math.min(ta.scrollHeight, 140)}px`;
  }
}

function addFiles(list) {
  for (const file of list) {
    if (!/^(image|video)\//.test(file.type) && !/\.(heic|mov|mp4|m4v|jpe?g|png|webp)$/i.test(file.name)) continue;
    S.draft.files.push({file, url: file.type.startsWith('image/') && !/heic/i.test(file.type) ? URL.createObjectURL(file) : null});
  }
  const el = $('#filelist');
  if (el) el.innerHTML = filesHTML();
  document.body.classList.toggle('has-files', S.draft.files.length > 0);
}

function putPart(url, blob, onbytes) {
  return new Promise((ok, bad) => {
    const x = new XMLHttpRequest();
    x.open('PUT', url);
    x.upload.onprogress = e => onbytes(e.loaded);
    x.onload = () => ok({status: x.status, text: x.responseText});
    x.onerror = () => bad(new Error('upload'));
    x.send(blob);
  });
}

async function put(url, file, onpct) {
  let o = 0;
  let tries = 0;
  do {
    const part = file.slice(o, o + PART);
    let res = null;
    try {
      res = await putPart(`${url}?o=${o}`, part, n => onpct(Math.min(100, Math.round((o + n) / Math.max(1, file.size) * 100))));
    } catch (e) {
      res = null;
    }
    if (res && res.status < 300) {
      o += part.size;
      tries = 0;
    } else if (res && res.status === 409) {
      o = JSON.parse(res.text).size || 0;
    } else if (res && res.status < 500 || ++tries > 4) {
      throw new Error('upload');
    } else await new Promise(r => setTimeout(r, 1500 * tries));
  } while (o < file.size);
}

function label() {
  const el = $('#sendlabel');
  if (el) el.textContent = S.v === 'B' ? (S.sending ? sendLabel() : '') : sendLabel();
  const b = $('#send');
  if (b) b.classList.toggle('busy', !!S.sending);
}

async function send() {
  if (S.sending) return;
  const d = S.draft;
  if (!d.prompt.trim() && !d.files.length) {
    const el = $('#prompt');
    el.classList.remove('shake');
    void el.offsetWidth;
    el.classList.add('shake');
    el.focus();
    return;
  }
  S.sending = {done: 0, total: d.files.length, pct: 0};
  label();
  try {
    let upload = '';
    if (d.files.length) {
      upload = [...crypto.getRandomValues(new Uint8Array(8))].map(b => b.toString(16).padStart(2, '0')).join('');
      for (const [i, f] of d.files.entries()) {
        S.sending.done = i;
        S.sending.pct = 0;
        label();
        const safe = `${String(i + 1).padStart(3, '0')}_${f.file.name}`;
        await put(`/api/uploads/${upload}/${encodeURIComponent(safe)}`, f.file, p => {
          S.sending.pct = p;
          label();
        });
      }
    }
    const job = await api('/api/jobs', {method: 'POST', body: JSON.stringify({prompt: d.prompt, mode: d.mode, song: d.song, upload})});
    d.files.forEach(f => f.url && URL.revokeObjectURL(f.url));
    S.draft = {prompt: '', mode: d.mode, song: '', files: []};
    document.body.classList.remove('has-files');
    S.sending = null;
    if (S.v === 'C') S.sel = job.id;
    S.sig = '';
    await tick();
    render();
    if (S.v !== 'C') $(`[data-id="${job.id}"]`)?.scrollIntoView({behavior: 'smooth', block: 'center'});
  } catch (e) {
    S.sending = null;
    label();
    const el = $('#sendlabel');
    if (el) el.textContent = 'Nie udało się wysłać';
  }
}

const acts = {
  look() {
    S.look = !S.look;
    $('.look').classList.toggle('open', S.look);
  },
  variant(el) {
    S.v = el.dataset.v;
    localStorage.dcVariant = S.v;
    S.look = true;
    render();
  },
  accent(el) {
    S.accent = el.dataset.c;
    localStorage.dcAccent = S.accent;
    document.documentElement.style.setProperty('--acc', ACCENTS[S.accent]);
    $$('.sw button').forEach(b => b.classList.toggle('on', b.dataset.c === S.accent));
  },
  mode(el) {
    S.draft.mode = el.dataset.mode;
    $$('[data-act="mode"]').forEach(b => b.classList.toggle('on', b.dataset.mode === S.draft.mode));
  },
  pick() {
    picker.click();
  },
  unfile(el) {
    const [f] = S.draft.files.splice(+el.dataset.i, 1);
    if (f && f.url) URL.revokeObjectURL(f.url);
    addFiles([]);
  },
  send,
  open(el) {
    S.sel = el.dataset.id;
    S.ver = null;
    S.armed = null;
    render();
  },
  close() {
    S.sel = null;
    S.ver = null;
    S.armed = null;
    render();
  },
  ver(el) {
    S.ver = el.dataset.tag;
    render();
  },
  async recut(el) {
    const text = (S.feedback[el.dataset.id] || '').trim();
    if (!text) {
      $('#feedback')?.focus();
      return;
    }
    await api(`/api/jobs/${el.dataset.id}/recut`, {method: 'POST', body: JSON.stringify({feedback: text})});
    delete S.feedback[el.dataset.id];
    S.ver = null;
    document.activeElement?.blur();
    await tick();
    render();
  },
  async retry(el) {
    await api(`/api/jobs/${el.dataset.id}/retry`, {method: 'POST'});
    await tick();
    render();
  },
  async del(el) {
    const id = el.dataset.id;
    if (S.armed !== id) {
      S.armed = id;
      $('span', el).textContent = 'Na pewno usunąć?';
      setTimeout(() => {
        if (S.armed === id) {
          S.armed = null;
          const b = $(`[data-act="del"][data-id="${id}"] span`);
          if (b) b.textContent = 'Usuń';
        }
      }, 4000);
      return;
    }
    await api(`/api/jobs/${id}`, {method: 'DELETE'});
    S.sel = null;
    S.armed = null;
    await tick();
    render();
  },
  async pair() {
    const {st, wait} = await pair($('#code').value.replace(/\s+/g, ''));
    if (st === 200) {
      S.paired = null;
      tick();
    } else $('#pairmsg').textContent = st === 429 ? `Za dużo prób. Spróbuj za ${wait > 90 ? `${Math.round(wait / 60)} godz.` : `${wait} min.`}` : st === 401 ? 'Ten kod nie pasuje.' : 'Studio nie odpowiada.';
  },
  async push() {
    if (!PUSH) {
      toast(IOS_TAB ? 'Dodaj Dropcut do ekranu początkowego: Udostępnij, potem „Do ekranu początkowego”. W tej apce włączysz powiadomienia.' : 'Ta przeglądarka nie obsługuje powiadomień.');
      return;
    }
    if (S.push === 'on') {
      const reg = await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.getSubscription();
      if (sub) {
        api('/api/push', {method: 'DELETE', body: JSON.stringify({endpoint: sub.endpoint})}).catch(() => {});
        await sub.unsubscribe().catch(() => {});
      }
      S.push = 'off';
      paintBell();
      toast('Powiadomienia wyłączone.');
      return;
    }
    const perm = Notification.permission === 'granted' ? 'granted' : await Notification.requestPermission();
    if (perm !== 'granted') {
      S.push = perm === 'denied' ? 'denied' : 'off';
      paintBell();
      if (perm === 'denied') toast('Powiadomienia są zablokowane w ustawieniach przeglądarki.');
      return;
    }
    try {
      const reg = await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: keyBytes(S.pushKey)});
      await api('/api/push', {method: 'POST', body: JSON.stringify({sub: sub.toJSON()})});
      S.push = 'on';
      toast('Dam znać, gdy film będzie gotowy.');
    } catch (e) {
      toast('Nie udało się włączyć powiadomień.');
    }
    paintBell();
  },
  async device() {
    try {
      S.device = (await api('/api/code', {method: 'POST'})).code;
    } catch (e) {
      return;
    }
    $('#dev').innerHTML = deviceHTML();
    setTimeout(() => {
      S.device = '';
      if ($('#dev')) $('#dev').innerHTML = deviceHTML();
    }, 600000);
  },
  async save(el) {
    const key = el.dataset.key;
    const show = () => {
      const s = $('#savelabel');
      if (s) s.textContent = saveLabel(key);
    };
    if (S.saving && S.saving.key === key) {
      if (S.saving.file) navigator.share({files: [S.saving.file]}).catch(() => {});
      return;
    }
    const mine = S.saving = {key, pct: 0, file: null};
    show();
    try {
      const res = await fetch(`/media/${key}`, {credentials: 'same-origin'});
      if (!res.ok) throw new Error('media');
      const total = +res.headers.get('Content-Length') || 0;
      const reader = res.body.getReader();
      const parts = [];
      let got = 0;
      for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        parts.push(value);
        got += value.length;
        mine.pct = total ? Math.round(got / total * 100) : 0;
        if (S.saving === mine) show();
      }
      mine.file = new File(parts, key.split('/')[1], {type: 'video/mp4'});
    } catch (e) {
      if (S.saving === mine) S.saving = null;
    }
    show();
  },
};

document.addEventListener('click', e => {
  const el = e.target.closest('[data-act]');
  if (!el) {
    if (S.look && !e.target.closest('.look')) acts.look();
    return;
  }
  if (el.tagName !== 'A') e.preventDefault();
  acts[el.dataset.act]?.(el);
});

document.addEventListener('input', e => {
  const t = e.target;
  if (t.id === 'prompt') {
    S.draft.prompt = t.value;
    grow();
  } else if (t.id === 'song') S.draft.song = t.value;
  else if (t.id === 'feedback' && S.sel) S.feedback[S.sel] = t.value;
});

document.addEventListener('keydown', e => {
  if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && e.target.id === 'prompt') send();
  if (e.key === 'Enter' && e.target.id === 'code') acts.pair();
  if (e.key === 'Escape' && S.sel) acts.close();
});

picker.addEventListener('change', () => {
  addFiles(picker.files);
  picker.value = '';
});

let depth = 0;
addEventListener('dragenter', e => {
  if (![...(e.dataTransfer?.types || [])].includes('Files')) return;
  depth++;
  document.body.classList.add('dragging');
});
addEventListener('dragleave', () => {
  depth = Math.max(0, depth - 1);
  if (!depth) document.body.classList.remove('dragging');
});
addEventListener('dragover', e => e.preventDefault());
addEventListener('drop', e => {
  e.preventDefault();
  depth = 0;
  document.body.classList.remove('dragging');
  if (S.v === 'C' && S.sel) acts.close();
  addFiles(e.dataTransfer.files);
});

document.addEventListener('visibilitychange', () => {
  if (!document.hidden) tick();
});

function showJob(id) {
  S.sel = id;
  S.ver = null;
  S.sig = '';
  tick().then(render);
}

if (PUSH) navigator.serviceWorker.addEventListener('message', e => {
  if (e.data && e.data.open) showJob(e.data.open);
});

async function fromLink() {
  const j = location.hash.match(/j=([a-z0-9-]+)/);
  if (j) {
    S.sel = j[1];
    history.replaceState(null, '', location.pathname);
  }
  const m = location.hash.match(/k=([\w-]+)/);
  if (!m) return false;
  history.replaceState(null, '', location.pathname);
  await pair(m[1]);
  return true;
}

addEventListener('hashchange', async () => {
  if (await fromLink()) {
    S.paired = null;
    tick();
  }
});

(async () => {
  await fromLink();
  render();
  tick();
})();
