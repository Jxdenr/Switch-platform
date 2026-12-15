/* Ask anything box (templates/assistant/_askbox.html).
   Sends a question to /help/send/, then polls /help/<id>/live/ until the answer is ready (the answer is
   written by the background AI help service, never inside the web request). The open chat and whether the
   box is open are kept per browser tab, so the chat follows you from page to page. */
(function () {
  const box = document.getElementById('askbox');
  if (!box) return;
  const panel = box.querySelector('.askbox-panel'), opener = box.querySelector('.askbox-open');
  const log = box.querySelector('.askbox-log'), hello = box.querySelector('.askbox-hello');
  const form = box.querySelector('.askbox-form'), input = form.querySelector('textarea');
  const sendBtn = form.querySelector('button'), full = box.querySelector('[data-ask="full"]');
  const csrf = box.dataset.csrf;
  const KEY_C = 'askbox:c', KEY_OPEN = 'askbox:open';
  let conv = null, timer = null, polls = 0, lastSig = '';

  const store = (k, v) => { try { v == null ? sessionStorage.removeItem(k) : sessionStorage.setItem(k, v); } catch (e) {} };
  const read = k => { try { return sessionStorage.getItem(k); } catch (e) { return null; } };
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };

  function post(url, data) {
    const body = new URLSearchParams(data);
    return fetch(url, { method: 'POST', body, credentials: 'same-origin',
      headers: { 'X-CSRFToken': csrf, Accept: 'application/json' } }).then(r => r.json());
  }

  function open(focus) {
    panel.hidden = false; box.classList.add('open'); opener.setAttribute('aria-expanded', 'true'); store(KEY_OPEN, '1');
    if (focus) input.focus();
    log.scrollTop = log.scrollHeight;
  }
  function close() {
    panel.hidden = true; box.classList.remove('open'); opener.setAttribute('aria-expanded', 'false'); store(KEY_OPEN, null);
    opener.focus();
  }

  function bubble(m) {
    const b = el('div', 'bubble ' + m.role);
    b.appendChild(el('small', null, m.who + ' · ' + m.at));
    const md = el('div', 'md'); md.innerHTML = m.html;   // escaped on the server (chat_text)
    b.appendChild(md);
    return b;
  }

  function draftCard(d) {
    const c = el('div', 'askbox-draft');
    c.appendChild(el('b', null, d.type === 'import' ? 'Ready to set up' : 'Ready to change'));
    c.appendChild(el('div', null, d.summary));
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

  function note(text) { log.appendChild(el('div', 'flash error', text)); log.scrollTop = log.scrollHeight; }

  function render(d) {
    const sig = JSON.stringify([d.status, d.messages.length, d.drafts]);
    if (sig === lastSig) return;
    lastSig = sig;
    log.replaceChildren();
    if (!d.messages.length) log.appendChild(hello);
    d.messages.forEach(m => log.appendChild(bubble(m)));
    d.drafts.forEach(x => log.appendChild(draftCard(x)));
    if (d.status === 'thinking') {
      const t = el('div', 'bubble assistant thinking');
      t.appendChild(el('small', null, 'AI help'));
      t.appendChild(el('div', null, 'Looking into it… this usually takes 10 to 40 seconds.'));
      log.appendChild(t);
    }
    full.href = d.full;
    const busy = d.status === 'thinking';
    sendBtn.disabled = busy || d.at_limit;
    input.placeholder = d.at_limit ? 'This chat is long enough: press New chat.' : 'Ask a follow-up…';
    log.scrollTop = log.scrollHeight;
  }

  function refresh() {
    if (!conv) return;
    clearTimeout(timer);
    fetch('/help/' + conv + '/live/', { credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(r => { if (r.status === 404) { reset(); return null; } return r.json(); })
      .then(d => {
        if (!d) return;
        render(d);
        if (d.status === 'thinking' && polls++ < 120) timer = setTimeout(refresh, polls < 10 ? 1500 : 3000);
      }).catch(() => { timer = setTimeout(refresh, 5000); });
  }

  function reset() {
    clearTimeout(timer); conv = null; lastSig = ''; store(KEY_C, null);
    log.replaceChildren(hello); full.href = '/help/'; sendBtn.disabled = false;
    input.placeholder = 'Ask anything, or paste a request from a client or supplier…';
  }

  form.addEventListener('submit', e => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text || sendBtn.disabled) return;
    sendBtn.disabled = true;
    const data = { text, from: box.dataset.from };
    if (conv) data.c = conv;
    post('/help/send/', data).then(r => {
      if (!r.ok) { note(r.error); sendBtn.disabled = false; return; }
      input.value = ''; conv = String(r.c); store(KEY_C, conv); polls = 0; refresh();
    }).catch(() => { note('Could not reach the switch. Try again.'); sendBtn.disabled = false; });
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
  if (read(KEY_OPEN)) { open(false); }
  if (conv) refresh();
})();
