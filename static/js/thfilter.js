/* Column-header filters (SMS records, Dec 2026). A header like "Supplier ▾" is a <details class="thf">; its
   panel is fixed-positioned under the header so the table's scroll box never clips it. Picking from a
   dropdown applies straight away; text boxes apply on Enter or the Filter button. One panel open at a time;
   Escape or a click elsewhere closes it. */
(function(){
  const all=()=>document.querySelectorAll('details.thf');
  function place(d){
    const pop=d.querySelector('.thf-pop'),r=d.querySelector('summary').getBoundingClientRect();
    if(!pop)return;
    const w=pop.offsetWidth,h=pop.offsetHeight;
    let x=Math.min(Math.max(8,r.left),innerWidth-w-8),y=r.bottom+6;
    if(y+h>innerHeight-8&&r.top-h-6>8)y=r.top-h-6;
    pop.style.left=x+'px';pop.style.top=y+'px';
  }
  all().forEach(d=>d.addEventListener('toggle',()=>{
    if(!d.open)return;
    all().forEach(o=>{if(o!==d)o.open=false});
    place(d);
    const f=d.querySelector('.thf-num input')||d.querySelector('select,input');if(f)f.focus({preventScroll:true});
  }));
  // "list" filters (Supplier, Client): typing narrows the list; Enter opens the first match.
  document.addEventListener('input',e=>{
    const box=e.target.closest('[data-thf-list] .thf-search');if(!box)return;
    const w=box.closest('[data-thf-list]'),t=box.value.trim().toLowerCase();let n=0;
    w.querySelectorAll('li').forEach(li=>{const a=li.querySelector('a');if(!a)return;
      const hit=!t||a.textContent.toLowerCase().includes(t);li.hidden=!hit;if(hit)n++});
    w.querySelector('.thf-none').hidden=n>0||!w.querySelector('li a')});
  document.addEventListener('keydown',e=>{
    const box=e.target.closest&&e.target.closest('[data-thf-list] .thf-search');if(!box||e.key!=='Enter')return;
    e.preventDefault();const a=[...box.closest('[data-thf-list]').querySelectorAll('li:not([hidden]) a')][0];if(a)a.click()});
  document.addEventListener('change',e=>{
    const s=e.target.closest('select[data-autosubmit]');if(!s||!s.form)return;
    s.form.requestSubmit?s.form.requestSubmit():s.form.submit()});
  document.addEventListener('click',e=>{all().forEach(d=>{if(d.open&&!e.composedPath().includes(d))d.open=false})});
  document.addEventListener('keydown',e=>{if(e.key!=='Escape')return;
    all().forEach(d=>{if(d.open){d.open=false;d.querySelector('summary').focus({preventScroll:true})}})});
  // Leave empty filters out of the link, so it stays short and readable.
  const form=document.getElementById('recf');
  if(form){form.addEventListener('submit',()=>{[...form.elements].forEach(el=>{const box=el.name&&el.name.endsWith('_match')&&form.elements[el.name.slice(0,-6)];
      if(el.name&&!el.disabled&&(el.value===''||(box&&!box.value.trim()))&&el.type!=='checkbox'){el.disabled=true;el.dataset.reenable='1'}})});
    // form.elements, not querySelectorAll: the header controls sit outside the form (form="recf"), and a Back
    // restore from the page cache would otherwise leave them switched off.
    addEventListener('pageshow',()=>[...form.elements].forEach(el=>{
      if(el.dataset.reenable){el.disabled=false;delete el.dataset.reenable}
      // The browser can bring back what was picked before leaving; show the filters this page really used.
      if(el.tagName==='SELECT')[...el.options].forEach(o=>{o.selected=o.defaultSelected});
      else if(el.type==='checkbox'||el.type==='radio')el.checked=el.defaultChecked;
      else if('defaultValue' in el&&el.type!=='hidden')el.value=el.defaultValue}))}
  const re=()=>all().forEach(d=>{if(d.open)place(d)});
  addEventListener('resize',re);addEventListener('scroll',e=>{if(!(e.target.closest&&e.target.closest('.thf-pop')))re()},true);
})();
