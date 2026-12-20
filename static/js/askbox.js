/* Ask anything box (templates/assistant/_askbox.html).
   Sends a question to /help/send/, then polls /help/<id>/live/ until the answer is ready (the answer is
   written by the background AI help service, never inside the web request). The open chat and whether the
   box is open are kept per browser tab, so the chat follows you from page to page. Minimize tucks the box into
   the small button at the bottom right; it stays minimized from page to page until it is opened again. */
(function () {
  const box = document.getElementById('askbox');
  if (!box) return;
  const panel = box.querySelector('.askbox-panel'), opener = box.querySelector('.askbox-open');
  const log = box.querySelector('.askbox-log'), hello = box.querySelector('.askbox-hello');
  const form = box.querySelector('.askbox-form'), input = form.querySelector('textarea');
  const sendBtn = form.querySelector('button'), full = box.querySelector('[data-ask="full"]');
  const csrf = box.dataset.csrf;
  const KEY_C = 'askbox:c', KEY_OPEN = 'askbox:open';
  const name = box.dataset.name || 'Ruta';
  const fresh = box.querySelector('.askbox-new');
  let conv = null, timer = null, polls = 0, lastSig = '', lastStatus = null, hideTimer = null;
  let thinkStart = 0, ticker = null, generation = 0;
  const POLL_WINDOW_MS = 15 * 60 * 1000;
  const openLabel = opener.querySelector('.askbox-open-label');
  const still = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  const store = (k, v) => { try { v == null ? sessionStorage.removeItem(k) : sessionStorage.setItem(k, v); } catch (e) {} };
  const read = k => { try { return sessionStorage.getItem(k); } catch (e) { return null; } };
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };

  function post(url, data) {
    const body = new URLSearchParams(data);
    return fetch(url, { method: 'POST', body, credentials: 'same-origin',
      headers: { 'X-CSRFToken': csrf, Accept: 'application/json' } }).then(r => r.json());
  }

  /* Open and minimize glide (opacity and a short rise, from the bottom right corner): the panel is
     unhidden first, then .open is added after a reflow so the change animates. */
  function open(focus, instant) {
    clearTimeout(hideTimer);
    panel.hidden = false; fresh.hidden = true;
    if (instant || still()) box.classList.add('open', 'instant');
    else { box.classList.remove('instant'); void panel.offsetWidth; box.classList.add('open'); }
    opener.setAttribute('aria-expanded', 'true'); store(KEY_OPEN, '1');
    if (focus) input.focus({ preventScroll: true });
    log.scrollTop = log.scrollHeight;
  }
  function close() {
    box.classList.remove('open', 'instant'); opener.setAttribute('aria-expanded', 'false'); store(KEY_OPEN, null);
    hideTimer = setTimeout(() => { panel.hidden = true; }, still() ? 0 : 160);
    opener.focus({ preventScroll: true });
  }

  /* One chat message as a bubble. Ruta's answers sit on the left next to its avatar; your own words
     sit on the right in the accent colour. The name and time go in a small line under the bubble. */
  const avatarTpl = document.getElementById('rb-avatar-tpl');
  function avatar(show) {
    const slot = el('span', 'rb-avatar-slot');
    if (show && avatarTpl) slot.appendChild(avatarTpl.content.cloneNode(true));
    return slot;
  }
  function row(mine, inner, meta, firstOfRun) {
    const r = el('div', 'rb-row ' + (mine ? 'me' : 'bot'));
    if (!mine) r.appendChild(avatar(firstOfRun));
    const col = el('div', 'rb-col');
    col.appendChild(inner);
    if (meta) col.appendChild(el('small', 'rb-meta', meta));
    r.appendChild(col);
    return r;
  }
  function ratingControls(m) {
    const controls = el('div', 'row rb-rating');
    const buttons = [];
    [['good', 1, 'Helpful', '👍'], ['bad', -1, 'Not helpful', '👎']].forEach(([value, score, label, icon]) => {
      const button = el('button', 'btn sm', icon);
      button.type = 'button'; button.title = label; button.setAttribute('aria-label', label);
      button.setAttribute('aria-pressed', m.rating === score ? 'true' : 'false');
      button.addEventListener('click', () => {
        buttons.forEach(b => { b.disabled = true; });
        post('/help/' + conv + '/messages/' + m.id + '/rate/', { rating: value })
          .then(r => {
            if (!r.ok) { note(r.message || 'Could not save the rating.'); return; }
            lastSig = ''; refresh();
          }).catch(() => note('Could not save the rating. Try again.'))
          .finally(() => buttons.forEach(b => { b.disabled = false; }));
      });
      buttons.push(button); controls.appendChild(button);
    });
    return controls;
  }

  function bubble(m, firstOfRun, rateable) {
    const mine = m.role !== 'assistant';
    const md = el('div', 'rb-bubble md'); md.innerHTML = m.html;   // escaped on the server (chat_text)
    const r = row(mine, md, (mine ? m.who : name) + ' · ' + m.at, firstOfRun);
    if (!mine && m.id && rateable) r.querySelector('.rb-col').appendChild(ratingControls(m));
    return r;
  }

  function draftCard(d) {
    const c = el('div', 'askbox-draft');
    c.appendChild(el('b', null, d.type === 'import' ? 'Ready to set up' : 'Ready to change'));
    c.appendChild(el('div', null, d.summary));
    (d.money || []).forEach(line => c.appendChild(el('div', 'muted small', line)));
    if (d.problems) c.appendChild(el('div', 'muted small', d.problems + ' rows have problems and would be left out.'));
    const row = el('div', 'row');
    if (d.pending && d.may) {
      const yes = el('button', 'btn sm primary', 'Confirm');
      yes.type = 'button'; yes.title = 'Make this change now. It is logged with your name.';
      const no = el('button', 'btn sm', 'Cancel');
      no.type = 'button'; no.title = 'Drop it. Nothing changes.';
      const url = d.type === 'import' ? '/help/imports/' + d.id + '/' : d.url;
      const act = d.type === 'import' ? ['confirm', 'cancel'] : ['approve', 'decline'];
      yes.onclick = () => decide(url, act[0], [yes, no]);
      no.onclick = () => decide(url, act[1], [yes, no]);
      row.append(yes, no);
    } else {
      row.appendChild(el('span', 'muted small', d.pending ? 'Waiting for the portal owner (or a team member allowed to change it) to approve.' : d.status + (d.result ? ': ' + d.result : '')));
    }
    const see = el('a', 'small', 'See details'); see.href = d.url; see.title = 'Open the full before-and-after on its own page.';
    row.appendChild(see);
    c.appendChild(row);
    return c;
  }

  function decide(url, action, buttons) {
    buttons.forEach(b => b.disabled = true);
    post(url, { action }).then(r => { if (!r.ok) note(r.message || 'That did not work.'); refresh(); })
      .catch(() => { note('Could not reach the switch. Try again.'); buttons.forEach(b => b.disabled = false); });
  }

  function note(text) { log.appendChild(el('div', 'flash error rb-note', text)); log.scrollTop = log.scrollHeight; }

  function render(d) {
    const sig = JSON.stringify([d.status, d.step, d.messages.map(m => [m.id, m.role, m.html, m.rating]), d.drafts]);
    if (sig === lastSig) return;
    lastSig = sig;
    log.replaceChildren();
    if (!d.messages.length) log.appendChild(hello);
    let prev = null;
    d.messages.forEach(m => { log.appendChild(bubble(m, m.role !== prev, d.status === 'ready')); prev = m.role; });
    d.drafts.forEach(x => { log.appendChild(row(false, draftCard(x), null, prev !== 'assistant')); prev = 'assistant'; });
    const writing = d.messages.length && d.messages[d.messages.length - 1].role === 'assistant';
    if (d.status === 'thinking' && !writing) {
      /* The loading card: a spinner, what it's doing right now (from the server) and how long it's been. */
      const t = el('div', 'rb-bubble askbox-working'); t.setAttribute('role', 'status');
      t.title = 'It is reading your live data. Each step it takes shows here; the answer usually takes 10 to 40 seconds.';
      const dots = el('span', 'rb-typing'); dots.setAttribute('aria-hidden', 'true');
      dots.append(el('i'), el('i'), el('i'));
      const words = el('div');
      words.append(el('b', 'askbox-step', (d.step || 'Looking into it') + '…'), el('small', 'askbox-elapsed', elapsed()));
      t.append(dots, words);
      log.appendChild(row(false, t, null, prev !== 'assistant'));
    }
    /* An answer that lands while the box is minimized shows "New answer" on the small button. */
    if (lastStatus === 'thinking' && d.status !== 'thinking' && !box.classList.contains('open')) fresh.hidden = false;
    lastStatus = d.status;
    full.href = d.full;
    const busy = d.status === 'thinking';
    setBusy(busy);
    sendBtn.disabled = busy || d.at_limit;
    input.placeholder = d.at_limit ? 'This chat is long enough: press New chat.' : 'Reply to ' + name + '…';
    log.scrollTop = log.scrollHeight;
  }

  function elapsed() {
    const s = thinkStart ? Math.max(0, Math.round((Date.now() - thinkStart) / 1000)) : 0;
    return s + 's · usually 10 to 40 seconds';
  }
  /* While it's answering: a thin moving line under the header, a spinner in the send button, the elapsed
     seconds counting up, and "Thinking…" on the small button if the box is minimized. */
  function setBusy(on) {
    box.classList.toggle('busy', on);
    sendBtn.setAttribute('aria-busy', on ? 'true' : 'false');
    openLabel.textContent = on ? name + ' is thinking…' : name;
    clearInterval(ticker);
    if (!on) { thinkStart = 0; return; }
    if (!thinkStart) thinkStart = Date.now();
    ticker = setInterval(() => { const e = log.querySelector('.askbox-elapsed'); if (e) e.textContent = elapsed(); }, 1000);
  }

  function pollTimeout() {
    const row = el('div', 'flash error rb-note');
    row.setAttribute('role', 'status');
    row.append(el('span', null, 'This answer is taking longer than expected. '));
    const retry = el('button', 'btn sm', 'Check again');
    retry.type = 'button';
    retry.addEventListener('click', () => {
      thinkStart = Date.now(); polls = 0; lastSig = ''; refresh();
    });
    row.append(retry); log.appendChild(row); log.scrollTop = log.scrollHeight;
  }

  function schedulePoll(delay) {
    if (Date.now() - thinkStart >= POLL_WINDOW_MS) { pollTimeout(); return; }
    const id = conv, gen = generation;
    timer = setTimeout(() => { if (conv === id && generation === gen) refresh(); }, delay);
  }

  function refresh() {
    if (!conv) return;
    clearTimeout(timer);
    if (!thinkStart) thinkStart = Date.now();
    const id = conv, gen = generation;
    const current = () => conv === id && generation === gen;
    fetch('/help/' + id + '/live/', { credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(r => {
        if (!current()) return null;
        if (r.status === 404) { reset(); return null; }
        if (r.ok === false) throw new Error('Could not load chat');
        return r.json();
      })
      .then(d => {
        if (!d || !current()) return;
        render(d);
        if (d.status === 'thinking') {
          polls++;
          schedulePoll(polls < 20 ? 750 : polls < 60 ? 1500 : 3000);
        }
      }).catch(() => { if (current()) schedulePoll(5000); });
  }

  function reset() {
    generation++; clearTimeout(timer); conv = null; polls = 0; lastStatus = null; lastSig = ''; store(KEY_C, null); setBusy(false);
    log.replaceChildren(hello); full.href = '/help/'; sendBtn.disabled = false;
    input.placeholder = 'Message ' + name + '…';
  }

  form.addEventListener('submit', e => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text || sendBtn.disabled) return;
    sendBtn.disabled = true;
    const data = { text, from: box.dataset.from };
    if (conv) data.c = conv;
    const gen = generation;
    post('/help/send/', data).then(r => {
      if (generation !== gen) return;
      if (!r.ok) { note(r.error); sendBtn.disabled = false; return; }
      input.value = ''; input.style.height = 'auto'; conv = String(r.c); store(KEY_C, conv); polls = 0;
      thinkStart = Date.now(); setBusy(true); refresh();
    }).catch(() => { if (generation === gen) { note('Could not reach the switch. Try again.'); sendBtn.disabled = false; } });
  });
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
  });
  input.addEventListener('input', () => { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 140) + 'px'; });
  opener.addEventListener('click', () => { open(true); refresh(); });
  box.querySelector('[data-ask="close"]').addEventListener('click', close);
  box.querySelector('[data-ask="new"]').addEventListener('click', () => { reset(); input.focus(); });
  box.querySelectorAll('[data-starter]').forEach(b => b.addEventListener('click', () => {
    input.value = b.dataset.starter; input.focus(); input.setSelectionRange(input.value.length, input.value.length);
  }));
  panel.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
  if (box.dataset.off) { input.disabled = true; sendBtn.disabled = true; }

  /* The open box on the dashboard: a question typed there goes into this chat. */
  const inline = document.getElementById('askinline');
  if (inline) inline.addEventListener('submit', e => {
    e.preventDefault();
    const f = inline.querySelector('input'), text = f.value.trim();
    if (!text) return;
    if (box.dataset.off) { open(false); return; }
    reset(); open(false);   // a question from the dashboard starts a fresh chat
    input.value = text; f.value = ''; form.requestSubmit();
  });

  conv = read(KEY_C);
  if (read(KEY_OPEN)) { open(false, true); }
  if (conv) refresh();
})();
