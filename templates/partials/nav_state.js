/* Sidebar sections fold away (UI UX Pro Max "progressive disclosure"). Inline, so a folded menu never
   flashes open while the page loads. Remembers which sections you opened (this browser only); the
   section holding the page you're on always opens. A folded section shows a red dot if something
   inside it needs attention (a bind down), so folding never hides an alarm (UI UX Pro Max "never
   colour alone": the dot has a tooltip and the button says so to screen readers). */
(function(){
 const K='nav-open',nav=document.currentScript.closest('.nav'),groups=[...nav.querySelectorAll('.navgroup')];
 let open;try{open=JSON.parse(localStorage.getItem(K))}catch(e){}
 if(!Array.isArray(open))open=['overview'];
 const set=g=>{const here=!!g.querySelector('.navlink.on'),o=here&&!g.dataset.closedHere||open.includes(g.dataset.g),
   h=g.querySelector('.navhead'),alarm=!!g.querySelector('.navitems .navdot');
  g.classList.toggle('shut',!o);h.setAttribute('aria-expanded',o);h.querySelector('.navdot').hidden=o||!alarm;
  h.dataset.name=h.dataset.name||h.textContent.trim();h.setAttribute('aria-label',h.dataset.name+(alarm&&!o?', something inside needs attention':''))};
 groups.forEach(g=>{set(g);g.querySelector('.navhead').addEventListener('click',()=>{
  const was=!g.classList.contains('shut'),here=!!g.querySelector('.navlink.on');
  open=open.filter(x=>x!==g.dataset.g);if(!was)open.push(g.dataset.g);
  if(here)g.dataset.closedHere=was?'1':'';
  try{localStorage.setItem(K,JSON.stringify(open))}catch(e){}
  set(g);if(!was){g.classList.remove('opening');void g.offsetWidth;g.classList.add('opening')}})});
})();
