const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../../static/js/rowlink.js'),'utf8');

function setup(){
  const events={},storage=new Map(),classes=new Set();
  const link={href:'https://switch.example/accounts/1/',target:'',
    hasAttribute:()=>false,classList:{add:x=>classes.add(x),remove:x=>classes.delete(x)}};
  const document={documentElement:{classList:{remove:()=>{}}},
    addEventListener:(name,fn,capture)=>{if(capture)events.capture=fn}};
  vm.runInNewContext(source,{document,URL,location:new URL('https://switch.example/accounts/'),
    sessionStorage:{setItem:(k,v)=>storage.set(k,v)},addEventListener:(name,fn)=>events[name]=fn});
  const click=(extra={})=>events.capture({button:0,target:{closest:()=>link},...extra});
  const swap=()=>events.pageswap({viewTransition:{},activation:{entry:{url:link.href}}});
  return {events,storage,classes,link,click,swap};
}

test('plain same-origin row links share the title transition and clear on Back',()=>{
  const ui=setup();
  ui.click();ui.swap();
  assert.equal(ui.storage.get('switch-picked'),ui.link.href);
  assert.ok(ui.classes.has('is-picked'));
  ui.events.pageshow();
  assert.ok(!ui.classes.has('is-picked'));
});

test('modified, external and download clicks do not animate',()=>{
  for(const change of ['ctrl','external','download']){
    const ui=setup();
    if(change==='external')ui.link.href='https://elsewhere.example/';
    if(change==='download')ui.link.hasAttribute=()=>true;
    ui.click(change==='ctrl'?{ctrlKey:true}:{});
    ui.swap();
    assert.equal(ui.storage.size,0);
    assert.ok(!ui.classes.has('is-picked'));
  }
});
