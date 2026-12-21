/* Shared clipboard feedback for the connector and runbook buttons. */
(function(){
  const timers=new WeakMap();
  document.addEventListener('click',async e=>{
    const button=e.target.closest('.copybtn');
    if(!button)return;
    const label=button.querySelector('.copybtn-label');
    clearTimeout(timers.get(button));
    button.classList.remove('is-copied');
    try{
      const target=button.hasAttribute('data-copy-previous')
        ?button.previousElementSibling:document.querySelector(button.dataset.copy);
      if(!target||!navigator.clipboard)throw new Error('Clipboard unavailable');
      await navigator.clipboard.writeText(target.textContent);
      label.textContent='Copied';
      void button.offsetWidth;
      button.classList.add('is-copied');
    }catch(_){
      label.textContent="Couldn't copy, select the text";
    }
    timers.set(button,setTimeout(()=>{
      label.textContent='Copy';button.classList.remove('is-copied');
    },1500));
  });
})();
