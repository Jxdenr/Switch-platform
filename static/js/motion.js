/* Motion, part 2 (Dec 2026): small touches that make the portal feel quicker. Styles are in css/motion.css.
   - A thin loading bar while the next page or a saved form is on its way (pages here are server-rendered,
     so without it a slow page like SMS records just sits there after a click).
   - Save/Submit buttons show a spinner once pressed and ignore a second click, so forms aren't sent twice.
   - Dashboard figures count up to their value when the page opens.
   - "Saved" style flash messages slide away after 5 seconds; problem messages stay until clicked.
   - After a form comes back with a mistake, the cursor goes to the first field that needs fixing.
   Exports and downloads are left alone, and counting is skipped for people who ask for reduced motion. */
(function(){
  const reduce=matchMedia('(prefers-reduced-motion: reduce)').matches;

  // Loading bar.
  const bar=document.createElement('div');bar.className='loadbar';bar.setAttribute('aria-hidden','true');
  document.body.appendChild(bar);
  let safety=null;
  const start=()=>{bar.classList.remove('done');void bar.offsetWidth;bar.classList.add('go');
    clearTimeout(safety);safety=setTimeout(stop,12000)};  // a download never "arrives": give up quietly
  const stop=()=>{clearTimeout(safety);if(!bar.classList.contains('go'))return;bar.classList.remove('go');bar.classList.add('done');
    document.querySelectorAll('.btn.is-busy').forEach(b=>b.classList.remove('is-busy'));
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
    if(s&&s.classList.contains('btn'))s.classList.add('is-busy');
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

  // Dashboard figures count up. Only the digits move; currency signs, commas and decimals stay as printed,
  // and the exact original text is put back at the end.
  if(!reduce){
    const nodes=[];
    document.querySelectorAll('.statrow .stat .v').forEach(v=>{
      const w=document.createTreeWalker(v,NodeFilter.SHOW_TEXT);let n;
      while((n=w.nextNode())){if(/\d/.test(n.textContent))nodes.push(n)}
    });
    const items=nodes.map(n=>{
      const m=n.textContent.match(/^(.*?)(-?)([\d,]*\d)(\.\d+)?(.*)$/s);if(!m)return null;
      const target=parseFloat((m[2]+m[3]).replace(/,/g,'')+(m[4]||''));
      if(!isFinite(target)||target===0)return null;
      return {n,orig:n.textContent,pre:m[1],sign:m[2],dp:m[4]?m[4].length-1:0,commas:m[3].includes(','),target:Math.abs(target)};
    }).filter(Boolean);
    if(items.length){
      const fmt=(x,it)=>{let s=x.toFixed(it.dp);if(it.commas){const [i,d]=s.split('.');s=i.replace(/\B(?=(\d{3})+(?!\d))/g,',')+(d?'.'+d:'')}return s};
      const tail=it=>{const m=it.orig.match(/^(.*?)(-?)([\d,]*\d)(\.\d+)?(.*)$/s);return m?m[5]:''};
      items.forEach(it=>{it.post=tail(it);it.n.textContent=it.pre+it.sign+fmt(0,it)+it.post});
      const dur=650,t0=performance.now();
      const step=t=>{const k=Math.min(1,(t-t0)/dur),e=1-Math.pow(1-k,3);
        items.forEach(it=>{it.n.textContent=k<1?it.pre+it.sign+fmt(it.target*e,it)+it.post:it.orig});
        if(k<1)requestAnimationFrame(step)};
      requestAnimationFrame(step);
    }
  }
})();
