const $ = id => document.getElementById(id);
let token = '', call = null, turn = 0, aloud = false, demo = false;

function add(kind, text) {
  const p = document.createElement('p');
  p.className = kind; p.textContent = text;
  $('talk').append(p); p.scrollIntoView({block: 'nearest'});
}
function speak(text) {
  if (!aloud || !window.speechSynthesis) return;
  speechSynthesis.cancel(); speechSynthesis.speak(new SpeechSynthesisUtterance(text));
}
async function post(url, body) {
  const r = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + token}, body: JSON.stringify(body || {})});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Something went wrong. Try again.');
  return data;
}
function showDraft(answer) {
  if (!demo || !answer.draft) return;
  const box = document.createElement('div'); box.className = 'check';
  const p = document.createElement('p');
  let rest = answer.draft;
  for (const b of answer.blocked) {
    const at = rest.indexOf(b.text); if (at < 0) continue;
    const del = document.createElement('del'); del.textContent = b.text;
    p.append(rest.slice(0, at), del); rest = rest.slice(at + b.text.length);
  }
  p.append(rest);
  const why = document.createElement('p');
  why.className = answer.blocked.length ? 'why' : 'pass';
  why.textContent = answer.blocked.length ? 'Stopped: ' + [...new Set(answer.blocked.map(b => b.why))].join(', ') : 'Passed';
  box.append(p, why); $('drafts').prepend(box);
}
$('voice').onclick = () => {
  aloud = !aloud; $('voice').setAttribute('aria-pressed', aloud);
  $('voice').textContent = aloud ? 'Stop reading aloud' : 'Read replies aloud';
  if (!aloud) window.speechSynthesis?.cancel();
};
$('call').onclick = async () => {
  $('call').disabled = true;
  try {
    if (call) {
      const r = await post(`/calls/${call}/end`); call = null;
      $('form').hidden = true; $('call').textContent = 'Call again';
      add('note', r.summary ? 'Text to the owner: ' + r.summary : 'Call ended.');
    } else {
      $('talk').replaceChildren(); $('drafts').replaceChildren(); turn = 0;
      const r = await post('/calls', {business: $('business').value, brain: demo ? $('brain').value : 'default'});
      call = r.id; $('form').hidden = false; $('call').textContent = 'Hang up';
      add('them', r.reply); speak(r.reply); $('text').focus();
    }
  } catch (e) { add('note', e.message); }
  $('call').disabled = false;
};
$('form').onsubmit = async e => {
  e.preventDefault();
  const text = $('text').value.trim(), button = $('form').querySelector('button');
  if (!text || !call || button.disabled) return;
  button.disabled = true; $('text').value = ''; add('me', text);
  for (let attempt = 0; ; attempt++) {
    try {
      // The same turn number makes a resend safe if the first answer was lost.
      const r = await post(`/calls/${call}/say`, {turn, text});
      turn++; add('them', r.reply); speak(r.reply); showDraft(r); break;
    } catch (x) {
      if (x instanceof TypeError && attempt < 2) { await new Promise(r => setTimeout(r, 600)); continue; }
      add('note', x instanceof TypeError ? 'No connection. Try again.' : x.message); $('text').value = text; break;
    }
  }
  button.disabled = false; $('text').focus();
};
async function load() {
  const r = await fetch('/businesses', {headers: {Authorization: 'Bearer ' + token}}), d = await r.json();
  $('login').hidden = r.ok; $('call').disabled = !r.ok;
  if (!r.ok) { if (token) add('note', d.detail); return; }
  demo = d.demo; $('brainBox').hidden = $('checks').hidden = !demo;
  $('business').replaceChildren(...Object.entries(d.businesses).map(([key, name]) => new Option(name, key)));
}
const begin = () => load().catch(() => add('note', 'The server is not answering.'));
$('login').addEventListener('submit', e => { e.preventDefault(); token = $('token').value.trim(); begin(); });
begin();
