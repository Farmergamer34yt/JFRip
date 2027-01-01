const $ = (id) => document.getElementById(id);
let S = null;
let toastTimer;
function toast(text) { $('toast').textContent = text; clearTimeout(toastTimer); toastTimer = setTimeout(() => { $('toast').textContent = ''; }, 6000); }

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el[k] = v; else if (k in el && k !== 'list') el[k] = v; else el.setAttribute(k, v);
  }
  el.append(...kids.flat().filter((x) => x != null && x !== false));
  return el;
}
async function api(method, url, body) {
  let res;
  try { res = await fetch(url, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body && JSON.stringify(body) }); } catch { toast('JFRip could not be reached.'); return null; }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) { toast(data.error || 'Something went wrong.'); return null; }
  return data;
}
const ask = (question, fn) => () => { if (confirm(question)) fn(); };

const STATUS = { empty: 'No disc', open: 'Drive is open', busy: 'Getting ready', ready: 'Disc in the drive', blocked: 'No access' };
const WORK = { reading: 'Reading the disc', copying: 'Copying', waiting: 'Waiting to convert', converting: 'Converting', filing: 'Filing' };
const name = (j) => (j.match ? `${j.match.title}${j.match.year ? ` (${j.match.year})` : ''}` : j.title || j.label || 'Unnamed disc') + (j.kind === 'tv' && j.season != null ? `, season ${j.season}` : '');
const gb = (n) => `${(n / 1e9).toFixed(n < 1e11 ? 1 : 0)} GB`;
const time = (s) => (s > 5400 ? `about ${Math.round(s / 3600)} hours left` : s > 90 ? `about ${Math.round(s / 60)} minutes left` : 'about a minute left');

function progress(j) {
  const pct = Math.round((j.progress || 0) * 100);
  return h('div', { className: 'stack', style: 'gap:7px' }, h('progress', { max: 1, value: j.progress || 0, 'aria-label': `${WORK[j.state]} ${pct}%` }),
    h('p', { className: 'muted' }, j.state === 'copying' || j.state === 'converting' ? `${WORK[j.state]}, ${pct}%${j.eta ? `, ${time(j.eta)}` : ''}` : WORK[j.state]));
}

function drawAuto() {
  const on = S.settings.automatic;
  $('auto').setAttribute('aria-checked', String(on));
  $('autoText').textContent = on ? 'On. Put a disc in any drive. JFRip copies it, files it and opens the drive for the next one.' : 'Off. JFRip waits for you to choose Copy this disc.';
}
$('auto').onclick = () => api('POST', '/api/settings', { automatic: !S.settings.automatic });
$('findDrives').onclick = async () => { const d = await api('POST', '/api/drives'); if (d) toast(d.count ? `${d.count} ${d.count === 1 ? 'drive' : 'drives'} found` : 'No DVD drives found'); };

function drawDrives() {
  const cards = S.drives.map((d) => {
    const j = S.jobs.find((x) => x.id === d.job);
    const busy = j && (j.state === 'reading' || j.state === 'copying');
    const post = (what) => () => api('POST', `/api/drives/${d.name}/${what}`);
    const waiting = d.status === 'ready' && !j;
    const text = d.status === 'blocked' ? 'JFRip is not allowed to use this drive. Run the installer again on the server to fix it.' : d.note
      || (j && ({ done: 'Copied and filed.', review: 'Copied. It needs your help below.', failed: j.message, cancelled: 'Stopped.' }[j.state] || WORK[j.state]));
    return h('div', { className: 'card stack' }, h('div', { className: 'row' },
      h('div', { className: 'grow' }, h('h3', {}, j ? name(j) : waiting && d.label ? d.label : STATUS[d.status]), h('p', { className: 'muted' }, `${d.model} (${d.name})`)),
      busy ? h('button', { className: 'danger', onclick: ask('Stop copying this disc?', () => api('POST', `/api/jobs/${j.id}/stop`)) }, 'Stop')
        : [waiting && !S.settings.automatic && h('button', { className: 'main', onclick: post('copy') }, 'Copy this disc'), d.status === 'ready' && j && h('button', { onclick: post('copy') }, 'Copy again'),
          d.status !== 'blocked' && d.status !== 'open' && h('button', { onclick: post('eject') }, 'Open drive')]),
    busy ? progress(j) : text && h('p', { className: j?.state === 'failed' || d.status === 'blocked' ? 'bad' : 'muted' }, text));
  });
  for (const m of S.missing_driver) cards.push(h('div', { className: 'card' }, h('h3', {}, m), h('p', { className: 'bad' }, 'This drive is plugged in, but the server has not loaded its driver. Run the JFRip installer again, or restart the server.')));
  if (!cards.length) cards.push(h('div', { className: 'card' }, h('h3', {}, 'No DVD drive found'), h('p', { className: 'muted' }, 'Plug one in and it appears here by itself. If it does not, check that the drive has enough power and try another USB port.')));
  $('drives').replaceChildren(...cards);
}

// A review form is built once per disc, so live updates never wipe what someone is typing.
const forms = new Map();
function reviewForm(j) {
  let kind = j.kind || 'movie';
  let match = j.match || j.candidates?.[0] || null;
  let results = j.candidates || [];
  if (match && !results.some((r) => String(r.id) === String(match.id))) results = [match, ...results];
  const box = h('div', { className: 'card stack review' });
  const kindSel = h('select', { onchange: () => { kind = kindSel.value; results = []; match = null; draw(); find(); } }, h('option', { value: 'movie' }, 'Movie'), h('option', { value: 'tv' }, 'TV show'));
  kindSel.value = kind;
  const title = h('input', { value: match?.title || j.title || '' });
  const year = h('input', { type: 'number', min: 1880, max: 2100, value: match?.year || j.year || '' });
  const season = h('input', { type: 'number', min: 0, value: j.season ?? 1, oninput: () => look() });
  const library = h('select', { onchange: () => look() });
  const matches = h('div', { className: 'stack', style: 'gap:7px' });
  const extra = h('div', { className: 'stack' });
  const preview = h('p', { className: 'path', hidden: true });
  const picks = j.titles.map((t, i) => ({ ix: t.ix, episode: t.episode ?? i + 1, span: t.span || 1 }));
  let which = j.titles[0]?.ix;
  const length = (t) => `Title ${t.ix}, ${Math.round(t.minutes)} minutes`;

  function answer() {
    const same = match && match.title === title.value.trim();
    return { kind, library: library.value || null, season: +season.value || 0, title_ix: which, episodes: picks,
      match: { ...(same ? match : { source: 'manual' }), title: title.value.trim(), year: +year.value || null } };
  }
  let timer;
  function look() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (!title.value.trim()) { preview.hidden = true; return; }
      const res = await fetch(`/api/jobs/${j.id}/file`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...answer(), preview: true }) }).catch(() => null);
      const data = await res?.json().catch(() => null);
      if (!data) return;
      preview.hidden = false;
      preview.className = data.error ? 'bad' : 'path';
      preview.replaceChildren(...(data.files || [data.error]).map((f) => h('div', {}, f)));
    }, 350);
  }
  async function find() {
    const data = title.value.trim() && await api('POST', '/api/search', { kind, title: title.value });
    if (!data) return;
    results = data.results;
    if (!results.length) toast('Nothing found. You can type the title and year yourself.');
    else choose(results[0]);
    draw();
  }
  function choose(m) { match = m; title.value = m.title; year.value = m.year || ''; look(); }
  function draw() {
    matches.replaceChildren(...results.slice(0, 6).map((m) => h('label', { className: 'match' },
      h('input', { type: 'radio', name: `m-${j.id}`, checked: match?.id === m.id, onchange: () => choose(m) }),
      h('span', {}, `${m.title}${m.year ? ` (${m.year})` : ''}`, h('small', {}, [m.runtime ? `${Math.round(m.runtime)} minutes` : '', m.overview].filter(Boolean).join('. '))))));
    library.replaceChildren(h('option', { value: '' }, 'Automatic'), ...S.libraries.filter((l) => l.kind === kind).map((l) => h('option', { value: l.path }, l.path)));
    extra.replaceChildren(...(kind === 'tv'
      ? [h('div', { className: 'eps' }, h('div', { className: 'ep muted' }, h('span', {}, 'On the disc'), h('span', {}, 'Episode'), h('span', {}, 'Holds')), ...j.titles.map((t, i) => h('div', { className: 'ep' }, h('span', {}, length(t)),
        h('input', { type: 'number', min: 0, value: picks[i].episode, placeholder: 'Skip', 'aria-label': `Episode number for title ${t.ix}. Leave empty to skip.`, oninput: (e) => { picks[i].episode = e.target.value; look(); } }),
        h('select', { 'aria-label': `Episodes in title ${t.ix}`, onchange: (e) => { picks[i].span = +e.target.value; look(); } }, ...[1, 2, 3].map((n) => h('option', { value: n, selected: picks[i].span === n }, n === 1 ? '1 episode' : `${n} episodes`))))))]
      : j.titles.length > 1 ? [h('label', {}, 'Which title is the movie?', h('select', { onchange: (e) => { which = +e.target.value; look(); } }, ...j.titles.map((t) => h('option', { value: t.ix }, length(t)))))] : []));
    season.parentElement.hidden = kind !== 'tv';
    look();
  }
  const save = h('button', { className: 'main', onclick: async () => {
    save.disabled = true;
    const data = await api('POST', `/api/jobs/${j.id}/file`, answer());
    save.disabled = false;
    if (data) toast('Filed. JFRip will remember this.');
  } }, 'File it');
  title.oninput = year.oninput = () => look();
  title.onkeydown = (e) => { if (e.key === 'Enter') find(); };
  box.append(h('div', {}, h('h3', {}, j.label || 'Unnamed disc'), h('p', { className: 'muted' }, j.message)),
    h('div', { className: 'fields' }, h('label', {}, 'This is a', kindSel), h('label', {}, 'Title', title), h('label', {}, 'Year', year), h('label', {}, 'Season', season), h('label', {}, 'Library', library), h('button', { onclick: find }, 'Search')),
    matches, extra, h('div', { className: 'stack', style: 'gap:6px' }, h('p', { className: 'muted' }, 'It will be saved as'), preview),
    h('div', { className: 'row' }, save, h('button', { className: 'danger', onclick: ask('Delete this copy? You would need to copy the disc again.', () => api('DELETE', `/api/jobs/${j.id}`)) }, 'Delete the copy')));
  draw();
  return box;
}
function drawReviews() {
  const waiting = S.jobs.filter((j) => j.state === 'review');
  $('reviewSection').hidden = !waiting.length;
  for (const [id, el] of forms) if (!waiting.some((j) => j.id === id)) { el.remove(); forms.delete(id); }
  for (const j of waiting) if (!forms.has(j.id)) { const el = reviewForm(j); forms.set(j.id, el); $('reviews').append(el); }
}

function drawHistory() {
  const all = S.jobs.filter((j) => j.state !== 'review' && j.state !== 'reading' && j.state !== 'copying');
  const words = $('filter').value.trim().toLowerCase();
  const rows = all.filter((j) => `${name(j)} ${j.label} ${(j.files || []).join(' ')}`.toLowerCase().includes(words));
  const { discs, movies, episodes, bytes } = S.stats;
  $('historySection').hidden = !all.length;
  $('filter').hidden = all.length < 5 && !words;
  $('stats').textContent = discs ? [`${discs} ${discs === 1 ? 'disc' : 'discs'} filed`, movies && `${movies} ${movies === 1 ? 'movie' : 'movies'}`, episodes && `${episodes} ${episodes === 1 ? 'episode' : 'episodes'}`, gb(bytes)].filter(Boolean).join(' · ') : '';
  $('history').replaceChildren(...rows.slice(0, 40).map((j) => h('div', { className: 'row' }, h('div', { className: 'grow' }, h('h3', {}, name(j)),
    WORK[j.state] ? progress(j) : h('p', { className: j.state === 'failed' ? 'bad' : 'muted' }, j.state === 'done' ? `${j.files.length > 1 ? `${j.files.length} episodes in ` : ''}${j.files.length > 1 ? j.files[0].replace(/\/[^/]*$/, '') : j.files[0]}` : j.message),
    h('p', { className: 'muted' }, new Date(j.created * 1000).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }))),
  j.state === 'done' && j.undo && h('button', { 'aria-label': `Undo filing ${name(j)}`, onclick: ask('Take this back out of your library, so you can correct it and file it again?', () => api('POST', `/api/jobs/${j.id}/undo`)) }, 'Undo'),
  !WORK[j.state] && h('button', { 'aria-label': `Remove ${name(j)} from this list`, onclick: ask('Remove this from the list? Files in your library stay where they are.', () => api('DELETE', `/api/jobs/${j.id}`)) }, 'Remove'))));
}

function drawLibraries() {
  $('libraries').replaceChildren(...(S.libraries.length ? S.libraries.map((l) => h('div', {}, h('h3', {}, l.path === '.' ? 'Top of your media folder' : l.path),
    h('p', { className: 'muted' }, `${l.count} ${l.kind === 'tv' ? (l.count === 1 ? 'show' : 'shows') : (l.count === 1 ? 'movie' : 'movies')}. New files will look like this:`), h('p', { className: 'path', style: 'margin-top:8px' }, l.example)))
    : [h('p', { className: 'muted' }, S.scanning ? 'Reading your folders.' : 'No movies or shows found yet. JFRip will create Movies and TV Shows folders in the layout Jellyfin recommends.')]));
  $('rescan').disabled = S.scanning;
}

let filled = false;
function fillSettings() {
  $('learned').textContent = S.learned ? `${S.learned} ${S.learned === 1 ? 'correction' : 'corrections'} remembered` : '';
  $('forget').hidden = !S.learned;
  $('testNotify').hidden = !S.settings.notify_url;
  if (filled) return;
  filled = true;
  const f = $('settings').elements;
  for (const [k, v] of Object.entries(S.settings)) {
    if (!f[k]) continue;
    if (f[k].type === 'checkbox') f[k].checked = v;
    else if (f[k].type === 'password') f[k].placeholder = v ? 'Saved. Type a new one to replace it, or - to remove it' : '';
    else f[k].value = k === 'guess' ? (v ? '1' : '') : v;
  }
}
$('settings').onsubmit = async (e) => {
  e.preventDefault();
  const body = {};
  for (const el of e.target.elements) {
    if (!el.name) continue;
    if (el.type === 'checkbox') body[el.name] = el.checked;
    else if (el.type === 'password' && el.value.trim() === '-') body[`clear_${el.name}`] = true;
    else body[el.name] = el.value;
  }
  if (await api('POST', '/api/settings', body)) { filled = false; document.querySelectorAll('#settings [type=password]').forEach((x) => { x.value = ''; }); toast('Saved'); }
};
$('filter').oninput = () => drawHistory();
$('testNotify').onclick = async () => { if (await api('POST', '/api/notify')) toast('Test message sent.'); };
$('rescan').onclick = async () => { if (await api('POST', '/api/rescan')) toast('Your folders have been read again.'); };
$('forget').onclick = ask('Forget every correction?', () => api('POST', '/api/forget'));

let picking = null, here = '';
async function open(path) {
  const data = await api('GET', `/api/folders?path=${encodeURIComponent(path)}`);
  if (!data) return;
  here = data.path;
  $('here').textContent = here || 'Your media folder';
  $('folders').replaceChildren(...(here ? [h('button', { type: 'button', onclick: () => open(here.split('/').slice(0, -1).join('/')) }, 'Back')] : []), ...data.folders.map((f) => h('button', { type: 'button', onclick: () => open(here ? `${here}/${f}` : f) }, f)));
}
document.querySelectorAll('[data-pick]').forEach((b) => { b.onclick = () => { picking = $('settings').elements[b.dataset.pick]; open(picking.value); $('picker').showModal(); }; });
$('useFolder').onclick = () => { if (!here) return toast('Open a folder first.'); picking.value = here; $('picker').close(); };
$('autoFolder').onclick = () => { picking.value = ''; $('picker').close(); };
$('closePicker').onclick = () => $('picker').close();

let wait = 500;
function connect() {
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/events`);
  ws.onopen = () => { wait = 500; $('lost').style.display = 'none'; };
  ws.onmessage = (e) => {
    S = JSON.parse(e.data);
    $('space').textContent = `${gb(S.free)} free of ${gb(S.total)}`;
    drawAuto(); drawDrives(); drawReviews(); drawHistory(); drawLibraries(); fillSettings();
  };
  ws.onclose = () => { $('lost').style.display = 'block'; setTimeout(connect, wait); wait = Math.min(8000, wait * 2); };
}
connect();
