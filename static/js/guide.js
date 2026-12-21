/* Help panels remember open/closed, tooltips for .tip / [data-tip], the dashboard setup card's Hide, and
   explanations for everything else on the page from /help.js (core/help.py): an (i) on every column header,
   figure and unexplained field, a line under dropdowns and radio choices saying what the picked option means,
   and hover text on buttons and status pills. tests/test_explanations.py checks nothing is left out. */
(function(){
  const get=k=>{try{return localStorage.getItem(k)}catch(e){return null}};
  const set=(k,v)=>{try{localStorage.setItem(k,v)}catch(e){}};
  document.querySelectorAll('details.pagehelp').forEach(d=>{
    const k='help:'+d.dataset.help;
    if(get(k)==='open')d.open=true;
    d.addEventListener('toggle',()=>set(k,d.open?'open':'closed'));
  });

  const H=window.HELP;
  if(H){
    const page=document.body.dataset.page||'', client=!!document.body.dataset.client, has=(o,k)=>Object.prototype.hasOwnProperty.call(o,k);
    const norm=s=>(s||'').replace(/\s+/g,' ').trim().replace(/^[↑↓▲▼↕ ]+|[↑↓▲▼↕ ]+$/g,'').replace(/\s*\((?:(?!URL|TON|NPI|SMS)[A-Z]{3}|[£$€])\)$/,'');
    const look=(t,ct,key)=>{key=key.toLowerCase();
      for(const x of [...(client&&ct?[ct[page]||{},ct['*']||{}]:[]),t[page]||{},t['*']||{}])if(has(x,key))return x[key];return null};
    const term=label=>{label=norm(label);const n=label.replace(/\d[\d,.]*/g,'N');
      for(const k of [label,n,n.includes('N ')?n.slice(0,n.lastIndexOf(' ')):null]){if(k){const f=look(H.terms,H.clientTerms,k);if(f)return f}}return null};
    const btnText=s=>norm(s).replace(/^[+ ]+/,'').replace(/[ →›]+$/,'').replace(/^[‹ ]+/,'').replace(/\d[\d,.]*/g,'N');
    const base=n=>(n||'').split('-').pop();
    const opts=(name)=>{for(const p of [page,'*']){const d=(H.options[p]||{})[name];if(d)return d}return null};
    const text=el=>{const c=el.cloneNode(true);c.querySelectorAll('.tip,svg,script,input,select,.thf-pop').forEach(x=>x.remove());return c.textContent};
    const tipEl=t=>{const s=document.createElement('span');s.className='tip';s.tabIndex=0;s.setAttribute('role','img');
      s.setAttribute('aria-label',t);s.dataset.tip=t;s.textContent='i';return s};
    const addTip=(el,t)=>{if(!el||!t||el.dataset.tipped)return;el.dataset.tipped='1';
      const first=[...el.childNodes].find(n=>n.nodeType===3&&n.textContent.trim());
      const sel=el.querySelector('select,input,textarea');
      if(first&&sel&&sel.parentNode===el){
        // Keep the (i) on the same line as the label text, even where the label stacks its parts.
        const w=document.createElement('span');w.className='tiplabel';el.insertBefore(w,first);w.append(first,tipEl(t));
      }else if(sel&&sel.parentNode===el)el.insertBefore(tipEl(t),sel);else el.appendChild(tipEl(t))};
    // Column headers and figures.
    document.querySelectorAll('th,.kpi>b').forEach(el=>{
      if(el.querySelector('.tip')||[...el.querySelectorAll('input')].some(i=>!i.closest('.thf-pop')))return;const t=term(text(el));if(t)addTip(el,t)});
    // Fields, filters and their options.
    const seen=new Set();
    document.querySelectorAll('input,select,textarea').forEach(el=>{
      const type=(el.getAttribute('type')||'').toLowerCase();
      if(['hidden','submit','button','reset','image'].includes(type)||el.closest('.tipbox'))return;
      const name=base(el.name||el.id), field=el.closest('.field');
      const shown=field&&[...field.querySelectorAll('.help')].some(h=>h.textContent.trim()||h.id);
      const help=el.dataset.help||look(H.controls,H.clientControls,name);
      const o=(el.tagName==='SELECT'||type==='radio')?opts(name):null;
      const describe=v=>o&&has(o,String(v))?o[String(v)]:'';
      if(o&&el.tagName==='SELECT')[...el.options].forEach(op=>{const d=describe(op.value);if(d)op.title=d});
      const key=(type==='radio'||type==='checkbox')&&el.name?[...document.forms].indexOf(el.form)+'|'+el.name:null;
      if(key&&seen.has(key))return;if(key)seen.add(key);
      const group=type==='radio'?[...(el.form||document).querySelectorAll('input[type=radio][name="'+CSS.escape(el.name)+'"]')]:[el];
      const container=field||el.closest('fieldset')||null;
      const label=(el.id&&document.querySelector('label[for="'+CSS.escape(el.id)+'"]'))||
        (type!=='radio'&&el.closest('label'))||(container&&container.querySelector(':scope>label,:scope>.label,:scope>legend'));
      if(o&&container){
        // A live line under the choice: what the picked option means.
        const line=document.createElement('span');line.className='help opt-help';container.appendChild(line);
        const cur=()=>el.tagName==='SELECT'?el.value:((group.find(r=>r.checked)||{}).value);
        const upd=()=>{const d=describe(cur());line.textContent=d;line.hidden=!d};
        group.forEach(r=>r.addEventListener('change',upd));upd();
        group.forEach(r=>{const d=describe(r.value),l=r.closest('label');if(d&&l)l.title=d});
        if(!shown&&help&&label)addTip(label,help);
      }else if(!shown&&(help||o)){
        let t=help||'';
        if(o){const lines=(el.tagName==='SELECT'?[...el.options].map(op=>[op.textContent.trim(),describe(op.value)])
          :group.map(r=>[text(r.closest('label')||r).trim(),describe(r.value)])).filter(x=>x[1]).map(x=>'• '+x[0]+': '+x[1]);
          if(lines.length)t=(t?t+'\n':'')+lines.join('\n')}
        if(label&&!label.contains(el.closest('th')||null)&&!el.closest('td,th'))addTip(label,t);else el.title=t;
      }
    });
    // Buttons: hover text.
    document.querySelectorAll('button,a.btn,summary.btn').forEach(b=>{
      if(b.title||b.closest('.pagehelp'))return;const k=btnText(text(b));const t=k&&look(H.buttons,null,k);if(t)b.title=t});
    // Status pills: explained on hover (also pills added later, e.g. the live ticker).
    document.addEventListener('mouseover',e=>{const p=e.target.closest('.pill');if(!p||p.dataset.tip!==undefined)return;
      const t=term(text(p));const extra=p.getAttribute('title');
      if(t||extra){p.dataset.tip=[t,extra].filter(Boolean).join('\n');p.removeAttribute('title')}else p.dataset.tip=''},true);
  }
  let box=null;
  function show(el){
    const t=el.getAttribute('data-tip');if(!t)return;
    if(!box){box=document.createElement('div');box.className='tipbox';box.setAttribute('role','tooltip');document.body.appendChild(box)}
    box.textContent=t;box.hidden=false;
    const r=el.getBoundingClientRect(),b=box.getBoundingClientRect();
    let x=Math.min(Math.max(8,r.left+r.width/2-b.width/2),innerWidth-b.width-8);
    let y=r.bottom+8;if(y+b.height>innerHeight-8)y=r.top-b.height-8;
    box.style.left=x+'px';box.style.top=y+'px';
  }
  function hide(){if(box)box.hidden=true}
  document.addEventListener('mouseover',e=>{const el=e.target.closest('[data-tip]');if(el)show(el)});
  document.addEventListener('mouseout',e=>{if(e.target.closest('[data-tip]'))hide()});
  document.addEventListener('focusin',e=>{const el=e.target.closest('[data-tip]');if(el)show(el)});
  document.addEventListener('focusout',hide);
  document.addEventListener('click',e=>{const el=e.target.closest('.tip');if(el){e.preventDefault();e.stopPropagation();show(el)}},true);
  addEventListener('scroll',hide,true);
  const s=document.querySelector('[data-setup]');
  if(s){
    const show_=document.querySelector('[data-setup-show]');
    const apply=()=>{const h=get('setup:hidden')==='1';s.hidden=h;if(show_)show_.hidden=!h};
    s.querySelector('[data-setup-hide]').addEventListener('click',()=>{set('setup:hidden','1');apply()});
    if(show_)show_.addEventListener('click',()=>{set('setup:hidden','0');apply()});
    apply();
  }
})();
