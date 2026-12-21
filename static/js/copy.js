/* Shared clipboard feedback for the connector and runbook buttons. */
(function(){
  const timers=new WeakMap(),requests=new WeakMap();
  document.addEventListener('click',async e=>{
    const button=e.target.closest('.copybtn');
    if(!button)return;
    const label=button.querySelector('.copybtn-label');
    const request=(requests.get(button)||0)+1;
    requests.set(button,request);
    clearTimeout(timers.get(button));
    label.textContent='Copy';
    button.classList.remove('is-copied');
    try{
      const target=button.hasAttribute('data-copy-previous')
        ?button.previousElementSibling:document.querySelector(button.dataset.copy);
      if(!target||!navigator.clipboard)throw new Error('Clipboard unavailable');
      await navigator.clipboard.writeText(target.textContent);
      if(requests.get(button)!==request)return;
      label.textContent='Copied';
      void button.offsetWidth;
      button.classList.add('is-copied');
    }catch(_){
      if(requests.get(button)!==request)return;
      label.textContent="Couldn't copy, select the text";
    }
    timers.set(button,setTimeout(()=>{
      if(requests.get(button)!==request)return;
      timers.delete(button);
      label.textContent='Copy';button.classList.remove('is-copied');
    },1500));
  });
})();
