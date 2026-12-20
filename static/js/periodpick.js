/* Calendar date-range picker, used two ways:
   1. Period controls ({% period_picker %}): the "Custom" button opens a calendar that fills the From/To
      date boxes of a small GET form (?period=custom&from=…&to=…), so the range stays in the link.
   2. Every "Date range" text box on records/stats pages (name="date_range", format
      "YYYY-MM-DD HH:MM - YYYY-MM-DD HH:MM"): a calendar button next to it fills the box for you.
   Days are in the portal's time zone: "today" comes from the server (data-today / <meta name=portal-today>),
   never from the browser's clock. Without JavaScript the plain date boxes still work. */
(function(){
  const MONTHS=['January','February','March','April','May','June','July','August','September','October','November','December'];
  const SHORT=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
  const pad=n=>String(n).padStart(2,'0');
  const iso=d=>d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());
  const parse=s=>{const m=/^(\d{4})-(\d{2})-(\d{2})/.exec(s||'');return m?new Date(+m[1],+m[2]-1,+m[3]):null};
  const addDays=(d,n)=>new Date(d.getFullYear(),d.getMonth(),d.getDate()+n);
  const same=(a,b)=>a&&b&&a.getTime()===b.getTime();
  const span=(a,b)=>Math.round((b-a)/864e5)+1;
  const nice=d=>d.getDate()+' '+SHORT[d.getMonth()]+' '+d.getFullYear();
  const portalToday=()=>parse((document.querySelector('meta[name="portal-today"]')||{}).content)||new Date(new Date().toDateString());

  /* A two-month calendar (one month on narrow screens). opts: today, max, start, end, onChange(start,end). */
  function Calendar(host,opts){
    const today=opts.today, max=opts.max||366;
    let start=opts.start, end=opts.end, hover=null;
    let view=new Date((end||start||today).getFullYear(),(end||start||today).getMonth(),1);
    const two=()=>window.matchMedia('(min-width: 640px)').matches;
    if(two()&&!(start&&end&&start.getMonth()!==end.getMonth()))view=new Date(view.getFullYear(),view.getMonth()-1,1);
    host.hidden=false;host.classList.add('pp-cal');
    function inRange(d){const e=end||(start&&hover);if(!start||!e)return false;const a=start<e?start:e,b=start<e?e:start;return d>=a&&d<=b}
    function disabled(d){
      if(d>today)return true;
      if(start&&!end){return span(d<start?d:start,d<start?start:d)>max}
      return false}
    function month(first){
      const wrap=document.createElement('div');wrap.className='pp-month';
      wrap.innerHTML='<div class="pp-mhead">'+MONTHS[first.getMonth()]+' '+first.getFullYear()+'</div>';
      const g=document.createElement('div');g.className='pp-grid';g.setAttribute('role','grid');
      g.setAttribute('aria-label',MONTHS[first.getMonth()]+' '+first.getFullYear());
      ['Mo','Tu','We','Th','Fr','Sa','Su'].forEach(w=>{const s=document.createElement('span');s.className='pp-dow';s.textContent=w;s.setAttribute('aria-hidden','true');g.appendChild(s)});
      const lead=(first.getDay()+6)%7;for(let i=0;i<lead;i++)g.appendChild(document.createElement('span'));
      const days=new Date(first.getFullYear(),first.getMonth()+1,0).getDate();
      for(let i=1;i<=days;i++){
        const d=new Date(first.getFullYear(),first.getMonth(),i),b=document.createElement('button');
        b.type='button';b.textContent=i;b.dataset.d=iso(d);b.tabIndex=-1;
        b.setAttribute('aria-label',nice(d)+(same(d,today)?', today':''));
        g.appendChild(b)}
      wrap.appendChild(g);return wrap}
    // Keep the day elements alive while selection or hover changes.
    function paint(){
      host.querySelectorAll('.pp-grid button').forEach(b=>{
        const d=parse(b.dataset.d),isS=same(d,start),isE=same(d,end)||(!end&&isS);
        b.classList.toggle('s',!!isS);b.classList.toggle('e',!!isE);
        b.classList.toggle('in',!!inRange(d));b.classList.toggle('today',!!same(d,today));
        if(isS||(end&&same(d,end)))b.setAttribute('aria-pressed','true');else b.removeAttribute('aria-pressed');
        b.disabled=!!disabled(d);
        if(b.disabled)b.title=d>today?'In the future':'More than '+max+' days from the start';else b.removeAttribute('title');
      });
    }
    function focusDay(day,focus){
      const buttons=[...host.querySelectorAll('.pp-grid button')],pick=buttons.find(b=>b.dataset.d===day&&!b.disabled);
      if(!pick)return false;
      buttons.forEach(b=>b.tabIndex=b===pick?0:-1);
      if(focus)pick.focus({preventScroll:true});
      return true;
    }
    function draw(focusIso,direction=0,navFocus=null){
      host.innerHTML='';
      const nav=document.createElement('div');nav.className='pp-nav';
      const prev=document.createElement('button'),next=document.createElement('button');
      prev.type=next.type='button';prev.className=next.className='btn sm pp-arrow';
      prev.innerHTML='<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M10 3 5 8l5 5"/></svg>';
      next.innerHTML='<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="m6 3 5 5-5 5"/></svg>';
      prev.setAttribute('aria-label','Earlier month');next.setAttribute('aria-label','Later month');
      const n=two()?2:1,last=new Date(view.getFullYear(),view.getMonth()+n-1,1);
      next.disabled=last.getFullYear()>today.getFullYear()||(last.getFullYear()===today.getFullYear()&&last.getMonth()>=today.getMonth());
      prev.onclick=()=>{view=new Date(view.getFullYear(),view.getMonth()-1,1);draw(null,-1,'prev')};
      next.onclick=()=>{view=new Date(view.getFullYear(),view.getMonth()+1,1);draw(null,1,'next')};
      nav.append(prev,next);host.appendChild(nav);
      const months=document.createElement('div');months.className='pp-months';
      if(direction)months.classList.add(direction>0?'pp-slide-next':'pp-slide-prev');
      for(let i=0;i<n;i++)months.appendChild(month(new Date(view.getFullYear(),view.getMonth()+i,1)));
      host.appendChild(months);
      paint();
      if(navFocus){const target=navFocus==='prev'?prev:next;(target.disabled?prev:target).focus({preventScroll:true})}
      /* One day button is in the Tab order; arrow keys move between days (roving focus). */
      const btns=[...host.querySelectorAll('.pp-grid button')];
      const pick=btns.find(b=>b.dataset.d===focusIso&&!b.disabled)||btns.find(b=>b.classList.contains('e')&&!b.disabled)||btns.find(b=>b.classList.contains('today'))||btns.filter(b=>!b.disabled).pop()||btns[0];
      if(pick){pick.tabIndex=0;if(focusIso)pick.focus({preventScroll:true})}
    }
    host.addEventListener('click',e=>{const b=e.target.closest('.pp-grid button');if(!b||b.disabled)return;
      const d=parse(b.dataset.d);
      if(!start||end){start=d;end=null}else if(d<start){end=start;start=d}else end=d;
      hover=null;paint();focusDay(b.dataset.d,false);opts.onChange(start,end)});
    host.addEventListener('mouseover',e=>{const b=e.target.closest('.pp-grid button');if(!start||end)return;
      if(!b||b.disabled){if(hover){hover=null;paint()}return}
      hover=parse(b.dataset.d);paint()});
    host.addEventListener('mouseleave',()=>{if(hover){hover=null;paint()}});
    host.addEventListener('keydown',e=>{const b=e.target.closest('.pp-grid button');if(!b)return;
      const step={ArrowLeft:-1,ArrowRight:1,ArrowUp:-7,ArrowDown:7}[e.key];if(!step)return;e.preventDefault();
      let d=addDays(parse(b.dataset.d),step);if(d>today)d=today;
      const n=two()?2:1,first=view,last=new Date(view.getFullYear(),view.getMonth()+n,0);
      if(d<first){view=new Date(d.getFullYear(),d.getMonth(),1);draw(iso(d),-1)}
      else if(d>last){view=new Date(d.getFullYear(),d.getMonth()-n+1,1);draw(iso(d),1)}
      else focusDay(iso(d),true)});
    draw();
    function ensureTabStop(){
      const buttons=[...host.querySelectorAll('.pp-grid button')];
      const current=buttons.find(b=>b.tabIndex===0&&!b.disabled);
      if(current)return;
      buttons.forEach(b=>b.tabIndex=-1);
      const pick=buttons.find(b=>!b.disabled&&b.classList.contains('s'))||
        buttons.find(b=>!b.disabled&&b.classList.contains('today'))||buttons.filter(b=>!b.disabled).pop();
      if(pick)pick.tabIndex=0;
    }
    return {set(a,b){start=a;end=b;hover=null;const old=view.getTime();if(a)view=new Date((b||a).getFullYear(),(b||a).getMonth()-(two()&&!(a&&b&&a.getMonth()!==b.getMonth())?1:0),1);if(old!==view.getTime())draw();else{paint();ensureTabStop()}},
            redraw:()=>draw()};
  }

  function countText(a,b){return a&&b?span(a,b)+' day'+(span(a,b)===1?'':'s')+': '+nice(a)+(same(a,b)?'':' to '+nice(b)):a?'Now pick the last day.':'Pick the first day.'}

  /* Only one popover open at a time; a click elsewhere or Escape closes it. */
  function closeOthers(keep){document.querySelectorAll('.periodpick details[open],.dr-wrap.open').forEach(d=>{if(d!==keep){if(d.tagName==='DETAILS')d.open=false;else d.classList.remove('open')}})}
  document.addEventListener('click',e=>{document.querySelectorAll('.periodpick details[open],.dr-wrap.open').forEach(d=>{if(!e.composedPath().includes(d)){if(d.tagName==='DETAILS')d.open=false;else{d.classList.remove('open');d.querySelector('.dr-btn').setAttribute('aria-expanded','false')}}})});
  document.addEventListener('keydown',e=>{if(e.key!=='Escape')return;
    document.querySelectorAll('.periodpick details[open]').forEach(d=>{d.open=false;d.querySelector('summary').focus({preventScroll:true})});
    document.querySelectorAll('.dr-wrap.open').forEach(w=>{w.classList.remove('open');const b=w.querySelector('.dr-btn');b.setAttribute('aria-expanded','false');b.focus({preventScroll:true})})});

  /* 1. Period controls */
  document.querySelectorAll('[data-periodpick]').forEach(det=>{
    const form=det.querySelector('form'),host=det.querySelector('[data-cal]');
    const from=form.querySelector('[name=from]'),to=form.querySelector('[name=to]'),count=form.querySelector('.pp-count');
    const today=parse(host.dataset.today)||portalToday(),max=+host.dataset.max||366;
    let cal=null;
    const sync=(a,b)=>{from.value=a?iso(a):'';to.value=b?iso(b):'';count.textContent=countText(a,b)};
    det.addEventListener('toggle',()=>{if(!det.open)return;closeOthers(det);
      if(!cal)cal=Calendar(host,{today,max,start:parse(from.value),end:parse(to.value),onChange:sync});
      count.textContent=countText(parse(from.value),parse(to.value));
      const f=host.querySelector('.pp-grid button[tabindex="0"]');if(f)f.focus({preventScroll:true})});
    det.closest('.periodpick').querySelectorAll('details.menu').forEach(m=>m.addEventListener('toggle',()=>{if(m.open)closeOthers(m)}));
    [from,to].forEach(i=>i.addEventListener('change',()=>{const a=parse(from.value),b=parse(to.value);count.textContent=countText(a,b);if(cal)cal.set(a,b)}));
    form.addEventListener('submit',e=>{let a=parse(from.value),b=parse(to.value);
      if(!a&&!b){e.preventDefault();count.textContent='Pick a first and last day.';return}
      if(a&&!b)to.value=from.value;if(b&&!a)from.value=to.value});
  });

  /* A filter form's period dropdown with a "Custom dates…" option shows its From/To boxes only when picked. */
  document.querySelectorAll('[data-custom-dates]').forEach(box=>{
    const sel=box.closest('form')&&box.closest('form').querySelector('select[name=days]');if(!sel)return;
    const show=()=>{box.hidden=sel.value!=='custom';if(!box.hidden&&!box.querySelector('input').value){const t=iso(portalToday());box.querySelectorAll('input').forEach(i=>{i.value=t;i.max=t})}};
    sel.addEventListener('change',show)});

  // Fit a date-range popover inside the viewport, below the sticky navigation.
  function popupBounds(anchor,width,height,vw,vh,topInset){
    const gap=12, top=topInset+gap, bottom=vh-gap;
    const below=anchor.bottom+6, above=anchor.top-6-height;
    const preferred=below+height<=bottom&&below>=top?below:above>=top?above:top;
    const y=Math.max(top,Math.min(preferred,bottom-height));
    return {left:Math.max(gap,Math.min(anchor.left,vw-width-gap)),top:y,maxHeight:Math.max(0,bottom-y)};
  }

  /* 2. "Date range" text boxes on records and stats pages */
  const QUICK=[['Today',0,0],['Yesterday',1,1],['Last 7 days',6,0],['Last 30 days',29,0],['This month','m',0],['Last month','lm',0]];
  document.querySelectorAll('input[name="date_range"]').forEach(box=>{
    if(box.type==='hidden'||box.closest('.dr-wrap'))return;
    const today=portalToday();
    const wrap=document.createElement('span');wrap.className='dr-wrap';box.parentNode.insertBefore(wrap,box);wrap.appendChild(box);
    const btn=document.createElement('button');btn.type='button';btn.className='btn sm dr-btn';
    btn.setAttribute('aria-label','Pick dates on a calendar');btn.title='Pick dates on a calendar';btn.setAttribute('aria-expanded','false');
    btn.innerHTML='<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="2" y="3" width="12" height="11" rx="2"/><path d="M2 6.5h12M5.5 1.5v3M10.5 1.5v3"/></svg>';
    wrap.appendChild(btn);
    const pop=document.createElement('div');pop.className='pp-pop dr-pop';pop.setAttribute('role','dialog');pop.setAttribute('aria-label','Pick a date range');
    pop.innerHTML='<div class="pp-quick" role="group" aria-label="Quick choices"></div><div class="pp-cal"></div>'+
      '<div class="pp-fields"><label>From<input type="date" class="f-d" max="'+iso(today)+'"></label><label>at<input type="time" class="f-t" value="00:00"></label>'+
      '<label>To<input type="date" class="t-d" max="'+iso(today)+'"></label><label>at<input type="time" class="t-t" value="23:59"></label></div>'+
      '<p class="pp-help">Times are in your portal\'s time zone. Leave them at 00:00 and 23:59 for whole days.</p>'+
      '<div class="pp-actions"><span class="pp-count" aria-live="polite"></span><button type="button" class="btn primary">Use these dates</button></div>';
    wrap.appendChild(pop);
    const fd=pop.querySelector('.f-d'),ft=pop.querySelector('.f-t'),td=pop.querySelector('.t-d'),tt=pop.querySelector('.t-t'),count=pop.querySelector('.pp-count');
    let cal=null;
    const sync=(a,b)=>{fd.value=a?iso(a):'';td.value=b?iso(b):'';count.textContent=countText(a,b)};
    const q=pop.querySelector('.pp-quick');
    QUICK.forEach(([label,back,fwd])=>{const c=document.createElement('button');c.type='button';c.className='chip';c.textContent=label;
      c.onclick=()=>{let a,b;
        if(back==='m'){a=new Date(today.getFullYear(),today.getMonth(),1);b=today}
        else if(back==='lm'){a=new Date(today.getFullYear(),today.getMonth()-1,1);b=new Date(today.getFullYear(),today.getMonth(),0)}
        else{a=addDays(today,-back);b=addDays(today,-fwd)}
        ft.value='00:00';tt.value='23:59';sync(a,b);if(cal)cal.set(a,b)};q.appendChild(c)});
    function place(){
      if(!wrap.classList.contains('open'))return;
      const nav=document.querySelector('.shell .nav'), nr=nav&&nav.getBoundingClientRect();
      const sticky=nav&&getComputedStyle(nav).position==='sticky'&&nr.top<=0&&nr.width>window.innerWidth*.7;
      const inset=sticky?Math.max(0,nr.bottom):0;
      const p=popupBounds(btn.getBoundingClientRect(),pop.offsetWidth,pop.scrollHeight+2,
                          window.innerWidth,window.innerHeight,inset);
      pop.style.left=p.left+'px';pop.style.top=p.top+'px';pop.style.maxHeight=p.maxHeight+'px';
    }
    window.addEventListener('resize',place);
    window.addEventListener('scroll',e=>{if(!pop.contains(e.target))place()},true);
    function open(){
      closeOthers(wrap);
      const m=/^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})\s+-\s+(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})/.exec(box.value.trim());
      let a=null,b=null;if(m){a=parse(m[1]);b=parse(m[3]);ft.value=m[2];tt.value=m[4]}
      sync(a,b);
      if(!cal)cal=Calendar(pop.querySelector('.pp-cal'),{today,max:3660,start:a,end:b,onChange:sync});else cal.set(a,b);
      wrap.classList.add('open');btn.setAttribute('aria-expanded','true');place();
      const f=pop.querySelector('.pp-grid button[tabindex="0"]');if(f)f.focus({preventScroll:true})}
    btn.addEventListener('click',e=>{e.stopPropagation();if(wrap.classList.contains('open')){wrap.classList.remove('open');btn.setAttribute('aria-expanded','false')}else open()});
    [fd,td].forEach(i=>i.addEventListener('change',()=>{const a=parse(fd.value),b=parse(td.value);count.textContent=countText(a,b);if(cal)cal.set(a,b)}));
    pop.querySelector('.pp-actions .btn').addEventListener('click',()=>{
      let a=fd.value||td.value,b=td.value||fd.value;if(!a){count.textContent='Pick a first and last day.';return}
      if(a>b){const x=a;a=b;b=x}
      box.value=a+' '+(ft.value||'00:00')+' - '+b+' '+(tt.value||'23:59');
      wrap.classList.remove('open');btn.setAttribute('aria-expanded','false');
      box.dispatchEvent(new Event('change',{bubbles:true}));
      if(box.form){box.form.requestSubmit?box.form.requestSubmit():box.form.submit()}});
  });
})();
