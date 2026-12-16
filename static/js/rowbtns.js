/* Row buttons (Dec 2026): every small button in a table row gets the same look (structure.css) and an icon
   that says what it does, picked from its words, so new tables need nothing extra. One line icon set,
   15px, 1.8 stroke (Unslop: one icon family). The words stay, so nobody has to guess (UI UX Pro Max). */
(function(){
  const P={
    plus:'<path d="M12 5v14M5 12h14"/>',
    edit:'<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/>',
    open:'<path d="M5 12h14"/><path d="M13 6l6 6-6 6"/>',
    capture:'<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3" fill="currentColor"/>',
    test:'<path d="M21 3L10 14"/><path d="M21 3l-7 18-4-7-7-4z"/>',
    remove:'<path d="M4 7h16"/><path d="M9 7V4h6v3"/><path d="M6 7l1 13h10l1-13"/>',
    download:'<path d="M12 4v11"/><path d="M7 10l5 5 5-5"/><path d="M5 20h14"/>',
    mail:'<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 6 9-6"/>',
    check:'<path d="M5 12l5 5 9-10"/>',
  };
  const pick=t=>{
    if(t.startsWith('+'))return'plus';
    if(/^(edit|change)/.test(t))return'edit';
    if(/^(open|view|details|see)/.test(t))return'open';
    if(/^capture/.test(t))return'capture';
    if(/test/.test(t))return'test';
    if(/^(remove|delete)/.test(t))return'remove';
    if(/^(csv|download|export)/.test(t))return'download';
    if(/^(email|send|resend)/.test(t))return'mail';
    if(/^(review|approve)/.test(t))return'check';
    return null;
  };
  function dress(root){
    root.querySelectorAll('td.rowacts a,td.rowacts .btn,td .btn.sm:not(.primary),.dhead .btn.sm,.panelhead .btn.sm').forEach(el=>{
      if(el.dataset.rb)return;el.dataset.rb='1';
      if(el.querySelector('svg'))return;
      const raw=el.textContent.trim(),k=pick(raw.toLowerCase());if(!k)return;
      if(k==='plus')el.textContent=raw.replace(/^\+\s*/,'');
      el.insertAdjacentHTML('afterbegin','<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+P[k]+'</svg>');
    });
  }
  dress(document);
  new MutationObserver(ms=>ms.forEach(m=>m.addedNodes.forEach(n=>n.nodeType===1&&dress(n)))).observe(document.body,{childList:true,subtree:true});
})();
