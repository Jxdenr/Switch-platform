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
  let picked=null;
  // Expand the clicked row into the destination title when cross-document transitions are available.
  document.addEventListener('click',e=>{
    if(e.defaultPrevented||e.button!==0||e.metaKey||e.ctrlKey||e.shiftKey||e.altKey)return;
    const a=e.target.closest('a.rowlink-main');
    if(!a||a.hasAttribute('download')||(a.target&&a.target!=='_self'))return;
    const url=new URL(a.href,location.href);
    if(url.origin===location.origin)picked={a,url:url.href};
  },true);
  addEventListener('pageswap',e=>{
    try{
      if(!e.viewTransition||!picked||e.activation.entry.url!==picked.url)return;
      sessionStorage.setItem('switch-picked',picked.url);
      document.documentElement.classList.remove('picked-arrival');
      picked.a.classList.add('is-picked');
    }catch(_){}
  });
  addEventListener('pageshow',()=>{
    if(picked)picked.a.classList.remove('is-picked');
    picked=null;
  });
  document.addEventListener('click',e=>{
    if(e.defaultPrevented||e.button!==0||e.altKey)return;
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
