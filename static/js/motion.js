/* Portal motion (Dec 2026). Styles are in css/motion.css. Each part follows a rule from the UI UX Pro Max skill:
   - "loading states": a thin loading bar while the next page or a saved form is on its way (pages here are
     server-rendered, so without it a slow page like SMS records just sits there after a click).
   - "submit feedback" / "submit button not pre-disabled": Save/Submit shows a spinner and aria-busy only while
     the form is sending, and a second click is ignored, so forms aren't sent twice.
   - "toasts auto-dismiss after 3 to 5s" / "persistent errors": "Saved" messages leave after 5 seconds;
     problem messages stay until clicked.
   - "focus management": after a form comes back with mistakes, the cursor goes to the first one.
   - "clear errors after correction": a field's error goes away as soon as it is edited.
   - "navigation direction": Back navigations are marked so the page comes in from the other side (base.html).
   Exports and downloads are left alone. */
(function(){
  const reduce=matchMedia('(prefers-reduced-motion: reduce)').matches;

  // Loading bar.
  const bar=document.createElement('div');bar.className='loadbar';bar.setAttribute('aria-hidden','true');
  document.body.appendChild(bar);
  let safety=null;
  const start=()=>{bar.classList.remove('done');void bar.offsetWidth;bar.classList.add('go');
    clearTimeout(safety);safety=setTimeout(stop,12000)};  // a download never "arrives": give up quietly
  const stop=()=>{clearTimeout(safety);if(!bar.classList.contains('go'))return;bar.classList.remove('go');bar.classList.add('done');
    document.querySelectorAll('.btn.is-busy').forEach(b=>{b.classList.remove('is-busy');b.removeAttribute('aria-busy')});
    document.querySelectorAll('form[data-busy]').forEach(f=>delete f.dataset.busy)};
  const isDownload=u=>/[?&](export|format)=/.test(u.search)||/\.(csv|pdf|xlsx|zip|pcap)$/i.test(u.pathname);

  document.addEventListener('click',e=>{
    if(e.defaultPrevented||e.button!==0||e.metaKey||e.ctrlKey||e.shiftKey||e.altKey)return;
    const a=e.target.closest('a[href]');if(!a||a.target&&a.target!=='_self'||a.hasAttribute('download'))return;
    const u=new URL(a.href,location.href);
    if(u.origin!==location.origin||isDownload(u))return;
    if(u.pathname===location.pathname&&u.search===location.search&&u.hash)return;  // same-page jump
    start();
  });

  document.addEventListener('submit',e=>{
    const f=e.target;
    if(f.dataset.busy){e.preventDefault();return}  // second click while the first is still sending
    if(e.defaultPrevented)return;                     // e.g. "click again to delete" asked for a second click
    const s=e.submitter;
    if((f.target&&f.target!=='_self')||(s&&/export|download/i.test((s.name||'')+(s.value||'')+(s.getAttribute('formaction')||''))))return;
    try{if(isDownload(new URL(f.action||location.href,location.href)))return}catch(_){}
    f.dataset.busy='1';
    if(s&&s.classList.contains('btn')){s.classList.add('is-busy');s.setAttribute('aria-busy','true')}
    start();
  });

  // Coming back with the browser's Back button restores the old page as it was: clear any busy state.
  addEventListener('pageshow',e=>{if(e.persisted)stop()});
  addEventListener('pagehide',()=>{clearTimeout(safety)});

  // Flash messages: click to hide; good news also leaves by itself (not while the pointer is on it).
  document.querySelectorAll('.flash').forEach(m=>{
    const hide=()=>{m.classList.add('leaving');setTimeout(()=>m.remove(),reduce?0:240)};
    m.title='Click to hide this message';m.style.cursor='pointer';m.addEventListener('click',hide);
    if(!m.classList.contains('error')){let t;const arm=()=>{clearTimeout(t);t=setTimeout(hide,5000)};
      m.addEventListener('mouseenter',()=>clearTimeout(t));m.addEventListener('mouseleave',arm);arm()}
  });

  // A form that came back with mistakes: bring the first one into view and put the cursor in it.
  const bad=document.querySelector('.page [aria-invalid="true"], .page .field:has(.err) :is(input,select,textarea)');
  if(bad&&!document.querySelector('[autofocus]:not([aria-invalid])')){
    bad.scrollIntoView({block:'center',behavior:reduce?'auto':'smooth'});bad.focus({preventScroll:true})}

  // Editing a field that had a mistake clears its red edge and fades its message out.
  document.addEventListener('input',e=>{const el=e.target;if(!el.matches||!el.matches('input,select,textarea'))return;
    const field=el.closest('.field');
    if(el.getAttribute('aria-invalid')==='true')el.removeAttribute('aria-invalid');
    if(field)field.querySelectorAll('.err:not(.fixed)').forEach(x=>x.classList.add('fixed'))});

})();
