const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../../static/js/copy.js'),'utf8');

function setup(writeText,previous=false){
  let click,reset;
  const resets=[];
  const classes=new Set();
  const label={textContent:'Copy'};
  const button={
    dataset:{copy:'#address'},previousElementSibling:{textContent:'command'},
    hasAttribute:name=>previous&&name==='data-copy-previous',
    querySelector:()=>label,
    classList:{add:x=>classes.add(x),remove:x=>classes.delete(x)}
  };
  const document={
    addEventListener:(_,fn)=>{click=fn},
    querySelector:sel=>sel==='#address'?{textContent:'address'}:null
  };
  vm.runInNewContext(source,{document,navigator:{clipboard:{writeText}},
    setTimeout:fn=>{reset=fn;resets.push(fn);return resets.length},clearTimeout:()=>{}});
  return {button,label,classes,resets,press:()=>click({target:{closest:()=>button}}),reset:()=>reset()};
}

test('copies the selected text and resets the confirmation',async()=>{
  const copied=[];
  const ui=setup(async text=>copied.push(text));
  await ui.press();
  assert.deepEqual(copied,['address']);
  assert.equal(ui.label.textContent,'Copied');
  assert.ok(ui.classes.has('is-copied'));
  ui.reset();
  assert.equal(ui.label.textContent,'Copy');
  assert.ok(!ui.classes.has('is-copied'));
});

test('copies the preceding command and reports clipboard failure without a pulse',async()=>{
  const copied=[];
  const ui=setup(async text=>{copied.push(text);throw Error('denied')},true);
  await ui.press();
  assert.deepEqual(copied,['command']);
  assert.equal(ui.label.textContent,"Couldn't copy, select the text");
  assert.ok(!ui.classes.has('is-copied'));
});

function deferred(){
  let resolve,reject;
  const promise=new Promise((yes,no)=>{resolve=yes;reject=no});
  return {promise,resolve,reject};
}

test('only the latest copy request controls feedback in either completion order',async()=>{
  for(const latestFirst of [false,true]){
    for(const latestSucceeds of [false,true]){
      const writes=[deferred(),deferred()];
      let index=0;
      const ui=setup(()=>writes[index++].promise);
      const first=ui.press(),latest=ui.press();
      const settle=(i,success)=>success?writes[i].resolve():writes[i].reject(Error('denied'));
      if(latestFirst){
        settle(1,latestSucceeds);await latest;
        settle(0,!latestSucceeds);await first;
      }else{
        settle(0,!latestSucceeds);await first;
        settle(1,latestSucceeds);await latest;
      }
      assert.equal(ui.label.textContent,latestSucceeds?'Copied':"Couldn't copy, select the text");
      assert.equal(ui.classes.has('is-copied'),latestSucceeds);
    }
  }
});

test('an old reset cannot clear newer feedback',async()=>{
  let count=0;
  const ui=setup(async()=>{if(++count===2)throw Error('denied')});
  await ui.press();
  await ui.press();
  ui.resets[0]();
  assert.equal(ui.label.textContent,"Couldn't copy, select the text");
  ui.resets[1]();
  assert.equal(ui.label.textContent,'Copy');
});
