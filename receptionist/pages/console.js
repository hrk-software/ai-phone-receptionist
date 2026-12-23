const $ = id => document.getElementById(id);
const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
let token = '', current = null, manager = false;
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; e.textContent = text ?? ''; return e; };
const when = t => new Date(t).toLocaleString([], {weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'});
const hour = h => h === 24 ? 'Midnight' : `${h % 12 || 12} ${h < 12 ? 'AM' : 'PM'}`;
const note = (text, bad) => { $('note').textContent = text; $('note').className = 'notice' + (bad ? ' bad' : ''); };

async function api(url, method = 'GET', body) {
  const r = await fetch(url, {method, headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'}, body: body && JSON.stringify(body)});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'That did not work. Try again.');
  return data;
}
const safely = work => async (...args) => { try { await work(...args); } catch (e) { note(e.message, true); } };
const base = () => '/owner/business/' + $('business').value;

async function showCalls() {
  const calls = (await api('/owner/calls')).filter(c => c.business === $('business').value);
  $('detail').hidden = true;
  $('list').replaceChildren(...(calls.length ? calls.map(c => {
    const li = document.createElement('li'), b = el('button', '', when(c.started)), tags = document.createElement('span');
    if (c.bookings) tags.append(el('span', 'tag ok', `${c.bookings} booked`), ' ');
    if (c.blocked) tags.append(el('span', 'tag stop', `${c.blocked} stopped`));
    b.append(tags); b.onclick = safely(() => openCall(c, b)); li.append(b); return li;
  }) : [el('li', 'dim', 'No calls yet. They show up here as soon as someone calls.')]));
}
async function openCall(call, button) {
  const d = await api('/owner/calls/' + call.id);
  document.querySelectorAll('#list button').forEach(b => b.setAttribute('aria-current', b === button));
  $('detail').hidden = false; $('title').textContent = 'Call on ' + when(call.started);
  $('booked').replaceChildren(...(d.bookings.length ? d.bookings.map(b => el('p', '', `Booked ${when(b.slot)}: ${b.name}, ${b.phone}, ${b.reason}`)) : [el('p', 'dim', 'Nothing booked.')]),
    ...d.texts.map(t => el('p', t.error ? 'why' : 'dim', `Text to ${t.who}: ${t.sent ? 'sent' : t.error ? 'not sent (' + t.error + ')' : 'waiting'}`)));
  $('events').replaceChildren(...d.events.map(e => {
    const box = el('div', 'check'), x = e.data;
    if (e.kind === 'said') {
      box.append(el('p', 'dim', 'Caller: ' + x.heard), el('p', '', 'Receptionist: ' + x.spoken));
      for (const b of x.blocked) { const p = el('p', 'why', `Stopped ${b.why}: `); p.append(el('del', '', b.text)); box.append(p); }
    } else if (e.kind === 'tool') box.append(el('p', 'dim', `Used ${x.name}: ${x.result}`));
    else if (e.kind === 'model_failed') box.append(el('p', 'why', `The AI failed to answer (${x.error})`));
    else if (e.kind === 'caller') box.append(el('p', 'dim', 'Calling from ' + x.phone));
    else box.append(el('p', 'pass', `Calendar: ${e.kind} ${when(x.slot || x.to)}`));
    return box;
  }));
  if (innerWidth <= 760) $('detail').scrollIntoView();
}
function item(text, label, action) {
  const row = el('div', 'item'), b = el('button', 'plain', label);
  b.onclick = safely(async () => { b.disabled = true; try { await action(); await refresh(); } finally { b.disabled = false; } });
  row.append(el('span', '', text), b); return row;
}
async function refresh() {
  current = await api(base());
  $('upcoming').replaceChildren(...(current.bookings.length ? current.bookings.map(b => item(`${when(b.slot)}: ${b.name}, ${b.phone}. ${b.reason}`, 'Cancel', async () => {
    if (!confirm(`Cancel ${b.name} on ${when(b.slot)}? They won't be told automatically.`)) return;
    await api(base() + '/cancel', 'POST', {slot: b.slot}); note(`Cancelled. Call ${b.name} at ${b.phone} to let them know.`);
  })) : [el('p', 'dim', 'No upcoming appointments.')]));
  $('closed').replaceChildren(...(current.closed.length ? current.closed.map(s => item(when(s), 'Open it again', () => api(base() + '/open', 'POST', {slot: s}))) : [el('p', 'dim', 'Nothing blocked.')]));
}
function serviceRow(s = {name: '', price: null, starts_at: false, note: ''}) {
  const row = el('div', 'service');
  const field = (label, cls, value, extra = {}) => { const l = el('label', '', label), i = el('input', cls); Object.assign(i, extra); i.value = value ?? ''; l.append(i); return l; };
  const tick = el('label', 'tick'), box = el('input', 's-from'); box.type = 'checkbox'; box.checked = s.starts_at; tick.append(box, 'Starting price');
  const remove = el('button', 'plain', 'Remove'); remove.type = 'button'; remove.onclick = () => row.remove();
  const end = el('div', 'end'); end.append(tick, remove);
  row.append(field('Service', 's-name', s.name, {required: true, maxLength: 60}), field('Price in dollars', 's-price', s.price, {type: 'number', min: 0, step: 1}));
  const noteField = field('Note, such as "per axle"', 's-note', s.note, {maxLength: 120}); noteField.style.gridColumn = '1/-1';
  row.append(noteField, end); return row;
}
function fill() {
  const f = $('form').elements, s = current.settings;
  for (const k of ['name', 'town', 'agent', 'owner_phone', 'voice', 'calls_a_day']) f[k].value = s[k];
  f.paused.checked = s.paused; f.calls_a_day.disabled = !manager;
  for (const k of ['facts', 'urgent']) f[k].value = s[k].join('\n');
  f.open.value = s.open; f.close.value = s.close; f.text_callers.checked = s.text_callers;
  document.querySelectorAll('#days input').forEach(i => { i.checked = s.days.includes(+i.value); });
  $('services').replaceChildren(...s.services.map(serviceRow));
}
$('form').onsubmit = safely(async () => {
  const f = $('form').elements, lines = t => t.split('\n').map(x => x.trim()).filter(Boolean);
  const body = {...current.settings, name: f.name.value, town: f.town.value, agent: f.agent.value, owner_phone: f.owner_phone.value,
    text_callers: f.text_callers.checked, paused: f.paused.checked, voice: f.voice.value, calls_a_day: +f.calls_a_day.value, open: +f.open.value, close: +f.close.value, facts: lines(f.facts.value), urgent: lines(f.urgent.value),
    days: [...document.querySelectorAll('#days input:checked')].map(i => +i.value),
    services: [...document.querySelectorAll('.service')].map(r => ({name: r.querySelector('.s-name').value, note: r.querySelector('.s-note').value,
      price: r.querySelector('.s-price').value === '' ? null : +r.querySelector('.s-price').value, starts_at: r.querySelector('.s-from').checked}))};
  await api(base(), 'PUT', body); await refresh(); fill(); note('Saved. The next call uses these settings.');
});
$('form').addEventListener('submit', e => e.preventDefault());
$('add').onclick = () => { const r = serviceRow(); $('services').append(r); r.querySelector('input').focus(); };
$('closeForm').addEventListener('submit', e => { e.preventDefault(); safely(async () => {
  await api(base() + '/close', 'POST', {slot: $('closeAt').value.slice(0, 13) + ':00:00'}); await refresh(); note('Blocked. No one can book that time.');
})(); });
function setup() {
  const s = current.settings;
  const checks = [[current.ai_ready, 'The AI is connected', 'Add ANTHROPIC_API_KEY on the server. Until then callers hear that you can't take their call.'],
    [current.phone_ready, 'Phone calls can be answered', 'Add TWILIO_AUTH_TOKEN and PUBLIC_URL on the server.'],
    [current.texts_ready, 'Texts can be sent', 'Add TWILIO_ACCOUNT_SID and TWILIO_NUMBER on the server.'],
    [!!s.owner_phone, 'The owner gets texts at ' + s.owner_phone, "Add the owner's phone in Settings, or urgent calls won't reach them."],
    [!s.paused, 'Turned on', 'Paused. Check the prices and hours, then turn it on in Settings.']];
  $('ready').replaceChildren(...checks.map(([ok, yes, no]) => el('p', ok ? 'pass' : 'why', (ok ? '✓ ' + yes : '✗ ' + no))),
    el('p', 'dim', `${current.calls_today} of ${s.calls_a_day} calls used today.`));
  $('hook').value = current.webhook || 'Set PUBLIC_URL first'; $('hook2').value = current.status_webhook || 'Set PUBLIC_URL first';
  $('connect').hidden = !manager; $('newLogin').textContent = '';
}
async function enter(open) {
  const me = await api('/owner/me'); manager = me.manager;
  document.querySelectorAll('.manager').forEach(e => { e.hidden = !manager; });
  $('business').replaceChildren(...Object.entries(me.businesses).map(([k, n]) => new Option(n, k)));
  $('addLike').replaceChildren(...Object.entries(me.templates).map(([k, n]) => new Option(n, k)));
  $('form').elements.voice.replaceChildren(...Object.entries(me.voices).map(([k, n]) => new Option(n, k)));
  $('login').hidden = true;
  const any = Object.keys(me.businesses).length > 0;
  $('nav').hidden = !any; if (open) $('business').value = open;
  if (any) return tab(open || !manager ? (open ? 'setup' : 'calls') : 'calls');
  // First run: only the "add a client" box makes sense.
  $('setup').hidden = false; for (const s of $('setup').children) s.hidden = !s.contains($('addForm')); note('Add your first client to begin.');
}
$('addForm').addEventListener('submit', e => { e.preventDefault(); safely(async () => {
  const r = await api('/owner/businesses', 'POST', {name: $('addName').value, like: $('addLike').value});
  $('addName').value = ''; for (const s of $('setup').children) s.hidden = false; await enter(r.key); note('Added. Next, open Settings and check every price.');
})(); });
$('login2').onclick = safely(async () => {
  if (!confirm('Make a new login? The old one stops working.')) return;
  const r = await api(base() + '/login', 'POST'); $('newLogin').textContent = 'Send this to the owner. It is shown only once: ' + r.token;
});
$('remove').onclick = safely(async () => {
  if (prompt(`This can't be undone. Type "${current.settings.name}" to remove it.`) !== current.settings.name) return;
  await api(base(), 'DELETE'); await enter(); note('Removed.');
});
async function tab(name) {
  note('');
  for (const t of ['setup', 'calls', 'calendar', 'settings']) $(t).hidden = t !== name;
  document.querySelectorAll('nav button').forEach(b => b.setAttribute('aria-current', b.dataset.tab === name));
  if (name === 'calls') await showCalls(); else { await refresh(); if (name === 'settings') fill(); if (name === 'setup') setup(); }
}
document.querySelectorAll('nav button').forEach(b => { b.onclick = safely(() => tab(b.dataset.tab)); });
$('business').onchange = safely(() => tab(document.querySelector('nav [aria-current=true]').dataset.tab));
$('login').addEventListener('submit', e => { e.preventDefault(); safely(async () => {
  token = $('token').value.trim();
  await enter();
})(); });
DAYS.forEach((d, i) => { const l = el('label'), b = el('input'); b.type = 'checkbox'; b.value = i; l.append(b, d); $('days').append(l); });
for (let h = 0; h <= 24; h++) { if (h < 24) $('form').elements.open.add(new Option(hour(h), h)); if (h) $('form').elements.close.add(new Option(hour(h), h)); }
