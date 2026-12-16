/* Clickable table rows (Dec 2026). A row marked <tr class="rowlink" data-href="..."> opens that page when
   clicked anywhere, not just on the name. Rules followed (UI UX Pro Max):
   - "keep real links": the name stays a normal link, so Tab/Enter, screen readers and right-click > Open in
     new tab still work. The row click is only a bigger target on top of it.
   - "don't swallow nested controls": clicks on another link, button, form field or Capture go to that
     control, never to the row.
   - "respect selection": dragging to copy an IP, username or host does not open the page.
   - Cmd/Ctrl-click or middle-click opens the account in a new tab, same as a link. */
(function(){
  const skip='a,button,input,select,textarea,label,summary,details,[role=button],[data-norow]';
  const target=e=>{
    const tr=e.target.closest('tr.rowlink[data-href]');
    if(!tr||e.target.closest(skip))return null;
    const sel=getSelection&&getSelection();
    if(sel&&!sel.isCollapsed&&tr.contains(sel.anchorNode))return null;
    return tr;
  };
  document.addEventListener('click',e=>{
    if(e.defaultPrevented||e.button!==0)return;
    const tr=target(e);if(!tr)return;
    if(e.metaKey||e.ctrlKey||e.shiftKey){window.open(tr.dataset.href,'_blank','noopener');return}
    // Click the row's own link so the loading bar and page transition behave like any other link.
    const a=tr.querySelector('a.rowlink-main')||tr.querySelector('a[href="'+CSS.escape(tr.dataset.href)+'"]');
    if(a){a.click()}else{location.href=tr.dataset.href}
  });
  document.addEventListener('auxclick',e=>{
    if(e.button!==1)return;const tr=target(e);if(!tr)return;
    e.preventDefault();window.open(tr.dataset.href,'_blank','noopener');
  });
})();
