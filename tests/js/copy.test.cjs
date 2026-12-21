const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../../static/js/copy.js'),'utf8');

function setup(writeText,previous=false){
  let click,reset;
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
    setTimeout:fn=>{reset=fn;return 1},clearTimeout:()=>{}});
  return {button,label,classes,press:()=>click({target:{closest:()=>button}}),reset:()=>reset()};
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
