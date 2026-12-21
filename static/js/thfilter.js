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
    const f=d.querySelector('select,input');if(f)f.focus({preventScroll:true});
  }));
  document.addEventListener('change',e=>{
    const s=e.target.closest('select[data-autosubmit]');if(!s||!s.form)return;
    s.form.requestSubmit?s.form.requestSubmit():s.form.submit()});
  document.addEventListener('click',e=>{all().forEach(d=>{if(d.open&&!e.composedPath().includes(d))d.open=false})});
  document.addEventListener('keydown',e=>{if(e.key!=='Escape')return;
    all().forEach(d=>{if(d.open){d.open=false;d.querySelector('summary').focus({preventScroll:true})}})});
  // Leave empty filters out of the link, so it stays short and readable.
  const form=document.getElementById('recf');
  if(form){form.addEventListener('submit',()=>{[...form.elements].forEach(el=>{if(el.name&&!el.disabled&&el.value===''&&el.type!=='checkbox'){el.disabled=true;el.dataset.reenable='1'}})});
    addEventListener('pageshow',()=>form.querySelectorAll('[data-reenable]').forEach(el=>{el.disabled=false;delete el.dataset.reenable}))}
  const re=()=>all().forEach(d=>{if(d.open)place(d)});
  addEventListener('resize',re);addEventListener('scroll',e=>{if(!(e.target.closest&&e.target.closest('.thf-pop')))re()},true);
})();
