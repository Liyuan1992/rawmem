// Run with node --test tests/browser_capture.test.cjs. Synthetic browser API.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const code = fs.readFileSync(path.join(__dirname, '../extension/background.js'), 'utf8');

function browser({body = 'fictional page', selection = '', receipt = {ok:true,event_id:'fictional-event'}} = {}) {
  const hooks = {}, requests = [], badges = [], local = {}, titles = [];
  const context = {
    URL, URLSearchParams, console, setTimeout: () => 0,
    document: {body: {innerText: body}, title: 'Fictional page'},
    window: {getSelection: () => selection},
    location: {href:'https://example.test/page', host:'example.test'},
    history: {replaceState: () => {}},
    fetch: async (url, options) => {
      requests.push({url, options});
      return {ok:true, json: async () => receipt};
    },
    chrome: {
      runtime: {onInstalled:{addListener:f=>hooks.install=f}},
      contextMenus:{create:()=>{},onClicked:{addListener:f=>hooks.context=f}},
      commands:{onCommand:{addListener:f=>hooks.command=f}},
      action:{onClicked:{addListener:f=>hooks.click=f},setBadgeText:async x=>badges.push(x.text),setBadgeBackgroundColor:async()=>{},setTitle:async x=>titles.push(x.title)},
      storage:{local:{get:async defaults=>({...defaults,...local}),set:async v=>Object.assign(local,v)},sync:{get:async defaults=>defaults,remove:async()=>{}}},
      scripting:{executeScript:async ({func,args=[]})=>[{result:func(...args)}]},
      tabs:{query:async()=>[{id:1}]},
    }
  };
  vm.createContext(context);
  vm.runInContext(code,context);
  return {context,hooks,requests,badges,local,titles};
}

test('no click means no page read or network request', () => {
  const b=browser();
  assert.equal(b.requests.length,0);
  assert.deepEqual(Object.keys(b.hooks).sort(), ['click','command','context','install']);
});

test('toolbar click preserves long page even with a selection', async () => {
  const text='合成页面\n'.repeat(30000)+'END';
  const b=browser({body:text,selection:'a selected fragment'});
  await b.hooks.click({id:1,url:'https://example.test/page'});
  const saved=JSON.parse(b.requests[0].options.body);
  assert.equal(saved.raw_text,text);
  assert.equal(saved.event_type,'web_page');
  assert.equal(saved.payload.text_scope,'loaded_document');
  assert.deepEqual(b.badges,['ok']);
});

test('explicit selection keeps selected text only', async () => {
  const b=browser({body:'whole document',selection:'selected synthetic text'});
  await vm.runInContext('captureTab({id:1}, "selection")', b.context);
  assert.equal(JSON.parse(b.requests[0].options.body).raw_text,'selected synthetic text');
});

test('HTTP success without ledger receipt cannot show saved', async () => {
  const b=browser({receipt:{ok:true}});
  await b.hooks.click({id:1,url:'https://example.test/page'});
  assert.deepEqual(b.badges,['err']);
});

test('desktop pairing stores local credentials without capturing the page', async () => {
  const b=browser({receipt:{authorized:true}});
  b.context.document.querySelector=()=>({textContent:''});
  await b.hooks.click({id:1,url:'http://127.0.0.1:18765/connect#rawmem_token=fictional-token'});
  assert.equal(b.requests.length,1);
  assert.equal(b.requests[0].url,'http://127.0.0.1:18765/check');
  assert.equal(b.local.token,'fictional-token');
  assert.equal(b.local.endpoint,'http://127.0.0.1:18765/capture');
});

test('non-local connection lookalike never installs credentials', async () => {
  const b=browser();
  await b.hooks.click({id:1,url:'https://example.test/connect#rawmem_token=fictional-token'});
  assert.equal(b.local.token,undefined);
  assert.equal(JSON.parse(b.requests[0].options.body).source,'browser');
});

test('open shadow roots and same-origin frames are captured on click', async () => {
  const b=browser({body:'outer document'});
  b.context.getComputedStyle=()=>({display:'block',visibility:'visible'});
  const shadow={children:[{tagName:'P',innerText:'fictional shadow conversation'}],querySelectorAll:()=>[]};
  const frame={body:{innerText:'fictional embedded text'},querySelectorAll:()=>[]};
  b.context.document.querySelectorAll=()=>[{tagName:'CUSTOM-CHAT',shadowRoot:shadow},{tagName:'IFRAME',contentDocument:frame},{tagName:'IFRAME',contentDocument:null}];
  await b.hooks.click({id:1,url:'https://example.test/remote-chat'});
  const event=JSON.parse(b.requests[0].options.body);
  assert.equal(event.raw_text,'outer document\n\nfictional shadow conversation\n\nfictional embedded text');
  assert.equal(event.payload.inaccessible_frames,1);
  assert.equal(event.payload.shadow_roots,1);
});

test('duplicate receipt is shown without pretending to append a new record', async () => {
  const b=browser({receipt:{ok:true,event_id:'fictional-existing',duplicate:true}});
  await b.hooks.click({id:1,url:'https://example.test/page'});
  assert.deepEqual(b.badges,['same']);
});
