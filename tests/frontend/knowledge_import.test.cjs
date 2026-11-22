// Exercise real click handlers without a browser dependency; browser QA covers layout.
const assert = require('node:assert/strict');
const {test} = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

class Element {
  constructor(tag, text='') { this.tagName=tag; this.children=[]; this.text=text; this.classList={toggle(){}}; }
  set textContent(value) { this.text=value; this.children=[]; }
  get textContent() { return this.text + this.children.map(child=>child.textContent).join(''); }
  get options() { return this.children; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.text=''; this.children=children; }
  setAttribute() {}
  focus() { this.focused=true; }
}

function fixture() {
  const elements = new Map();
  const storage = new Map();
  const batches = new Map();
  const ids = ['imp_11111111aaaaaaaa', 'imp_22222222bbbbbbbb'];
  for (const id of ids) batches.set(id, {
    import_id:id, created_at:'2026-10-04T17:02:29+00:00', status:'awaiting_configuration',
    version:1, attempt:0, documents:[{document_id:'doc_'+id, name:'same.md', existing_matches:[]}]
  });
  for (const [id, batch] of batches) batch.documents[0].existing_matches = ids.filter(other=>other!==id).map(other=>({
    import_id:other, created_at:batch.created_at, status:batch.status
  }));
  const context = {
    document:{getElementById(id) { if (!elements.has(id)) elements.set(id,new Element('div')); return elements.get(id); },
      createElement:tag=>new Element(tag), createTextNode:text=>new Element('#text',text), addEventListener(){}},
    Option:class extends Element { constructor(text,value) { super('option',text); this.value=value; } },
    sessionStorage:{getItem:key=>storage.get(key)||null, setItem:(key,value)=>storage.set(key,value), removeItem:key=>storage.delete(key)},
    clearTimeout(){}, setTimeout(){return 1;},
    URLSearchParams,
    fetch:async url=>{
      const endpoint = url.replace('/api/knowledge-imports','');
      const payload = endpoint==='/capabilities' ? {enabled:false} : endpoint.startsWith('?') ? {items:[...batches.values()]} : batches.get(endpoint.slice(1));
      return {ok:!!payload, status:payload ? 200 : 404,
        json:async()=>payload ? structuredClone(payload) : {error:{code:'IMPORT_NOT_FOUND',message:'导入记录不存在'}}};
    }
  };
  const source = fs.readFileSync(path.join(__dirname,'../../src/static/knowledge_import.js'),'utf8');
  const app = vm.runInNewContext(source+'\nKnowledgeImportApp;',context);
  return {app,elements,storage,batches,ids};
}

function descendants(element) { return [element,...element.children.flatMap(descendants)]; }
function buttons(f) { return descendants(f.elements.get('ki-content')).filter(node=>node.tagName==='button'); }
function heading(f) { return descendants(f.elements.get('ki-content')).find(node=>node.tagName==='h3').textContent; }

test('same-name, same-status history clicks visibly identify the selected batch', async()=>{
  const f=fixture();
  await f.app.load(f.ids[0]);
  assert.match(heading(f),/11111111/);
  const link=buttons(f).find(button=>button.textContent.startsWith('历史记录：'));
  assert.match(link.textContent,/22222222/);
  await link.onclick();
  assert.equal(f.app.batch.import_id,f.ids[1]);
  assert.equal(f.storage.get('knowledge-import-id'),f.ids[1]);
  assert.match(heading(f),/22222222/);
  assert.equal(descendants(f.elements.get('ki-content')).find(node=>node.tagName==='h3').focused,true);
  await buttons(f).find(button=>button.textContent==='返回导入记录').onclick();
  const history=buttons(f);
  assert.equal(history.length,2);
  assert.notEqual(history[0].textContent,history[1].textContent);
  await history[0].onclick();
  assert.match(heading(f),/11111111/);
});

test('reopening a removed batch clears the remembered selection and obsolete actions', async()=>{
  const f=fixture();
  await f.app.load(f.ids[0]);
  f.batches.delete(f.ids[0]);
  await f.app.open();
  assert.equal(f.app.batch,null);
  assert.equal(f.storage.has('knowledge-import-id'),false);
  assert.match(f.elements.get('ki-status').textContent,/已删除或重置/);
  assert.deepEqual(buttons(f).map(button=>button.textContent),['查看导入记录']);
  await buttons(f)[0].onclick();
  assert.equal(buttons(f).length,1);
  assert.match(buttons(f)[0].textContent,/22222222/);
});

test('loading feedback appears immediately and a slow previous click cannot undo a newer click', async()=>{
  const f=fixture();
  const pending=new Map();
  f.app.api=path=>new Promise(resolve=>pending.set(path,resolve));
  const first=f.app.load(f.ids[0]);
  assert.match(f.elements.get('ki-status').textContent,/正在加载/);
  const second=f.app.load(f.ids[1]);
  pending.get('/'+f.ids[1])(f.batches.get(f.ids[1]));
  await second;
  pending.get('/'+f.ids[0])(f.batches.get(f.ids[0]));
  await first;
  assert.match(heading(f),/22222222/);
  assert.equal(f.storage.get('knowledge-import-id'),f.ids[1]);
});

test('rule mode requires visible category and side defaults before starting', async()=>{
  const f=fixture();
  await f.app.load(f.ids[0]);
  const calls=[];
  f.app.command=async(action,body)=>calls.push({action,body});
  const [mode,cat,side]=descendants(f.elements.get('ki-content')).filter(node=>node.tagName==='select');
  const start=buttons(f).find(button=>button.textContent==='开始导入');
  assert.equal(mode.value,'auto');
  assert.equal(cat.hidden,false);
  assert.equal(side.hidden,false);
  assert.equal(cat.required,true);
  assert.equal(side.required,true);
  await start.onclick();
  assert.equal(calls.length,0);
  assert.match(f.elements.get('ki-status').textContent,/缺省类别和缺省阵营/);
  cat.value='weapon';
  await start.onclick();
  assert.equal(calls.length,0);
  assert.equal(side.focused,true);
  side.value='blue';
  await start.onclick();
  assert.equal(calls.length,1);
  assert.equal(calls[0].action,'start');
  assert.equal(calls[0].body.documents[0].classification_mode,'auto');
  assert.equal(calls[0].body.documents[0].category,'weapon');
  assert.equal(calls[0].body.documents[0].side,'blue');
});

test('packing savings and missing provider usage are displayed without inventing zero tokens', async()=>{
  const f=fixture();
  const batch=f.batches.get(f.ids[0]);
  batch.status='failed';
  batch.documents[0].chunk_count=2;
  batch.documents[0].chunk_packing={completed:true,before_chunks:4,after_chunks:2,after_average_tokens:900};
  batch.build_metrics={llm_callback_calls:4,chunk_extractions_reused:2,duration_ms:1200,llm_token_usage:null};
  await f.app.load(f.ids[0]);
  const content=f.elements.get('ki-content').textContent;
  assert.match(content,/4 → 2 块/);
  assert.match(content,/平均 900 token/);
  assert.match(content,/模型回调 4 次/);
  assert.match(content,/未知（供应商未完整返回用量）/);
  batch.build_metrics.llm_token_usage={total_tokens:1234};
  await f.app.load(f.ids[0]);
  assert.match(f.elements.get('ki-content').textContent,/LLM token 1234/);
});

test('review pagination and filter refresh chunks without reloading batch header or form', async()=>{
  const f=fixture();
  const batch=f.batches.get(f.ids[0]);
  batch.status='needs_review';
  batch.documents[0].issues=[];
  batch.review_summary={total:60,accepted:10,needs_review:50,awaiting_classification:0,excluded:0};
  const calls=[];
  const makeChunk=(i)=>({
    chunk_id:`chunk-${i}`,name:'doc.md',location:{page:i},review_state:'needs_review',
    content_characters:12,content:`正文内容 ${i}`,reason:'',category:'task',side:'red',excluded:false,
  });
  f.app.api=async(endpoint)=>{
    calls.push(endpoint);
    if (endpoint===`/${f.ids[0]}`) return structuredClone(batch);
    if (endpoint.startsWith(`/${f.ids[0]}/chunks?`)) {
      const params=new URLSearchParams(endpoint.split('?')[1]);
      const offset=Number(params.get('offset')||0);
      return {total:60,items:[makeChunk(offset+1)],review_summary:batch.review_summary};
    }
    throw new Error('unexpected endpoint: '+endpoint);
  };
  await f.app.load(f.ids[0]);
  const root=f.elements.get('ki-content');
  const form=descendants(root).find(node=>node.tagName==='form');
  assert.ok(form);
  assert.deepEqual(calls.map(c=>c.split('?')[0]),[`/${f.ids[0]}`,`/${f.ids[0]}/chunks`]);
  calls.length=0;

  await buttons(f).find(b=>b.textContent==='下一页').onclick();
  assert.equal(f.app.offset,50);
  assert.deepEqual(calls.map(c=>c.split('?')[0]),[`/${f.ids[0]}/chunks`]);
  assert.match(root.textContent,/正文内容 51/);
  assert.equal(descendants(root).find(node=>node.tagName==='form'),form);

  calls.length=0;
  await buttons(f).find(b=>b.textContent==='上一页').onclick();
  assert.equal(f.app.offset,0);
  assert.deepEqual(calls.map(c=>c.split('?')[0]),[`/${f.ids[0]}/chunks`]);
  assert.match(root.textContent,/正文内容 1/);

  calls.length=0;
  await form.onsubmit({preventDefault(){}});
  assert.deepEqual(calls.map(c=>c.split('?')[0]),[`/${f.ids[0]}/chunks`]);
  assert.equal(descendants(root).find(node=>node.tagName==='form'),form);
});

test('hybrid classification evidence details render lazily on toggle', async()=>{
  const f=fixture();
  const batch=f.batches.get(f.ids[0]);
  batch.status='needs_review';
  batch.documents[0].issues=[];
  batch.review_summary={total:1,accepted:0,needs_review:1,awaiting_classification:0,excluded:0};
  f.app.api=async(endpoint)=>{
    if (endpoint===`/${f.ids[0]}`) return structuredClone(batch);
    return {
      total:1,
      review_summary:batch.review_summary,
      items:[{
        chunk_id:'chunk-1',name:'doc.md',location:{page:1},review_state:'needs_review',
        content_characters:8,content:'测试正文',reason:'',category:'weapon',side:'red',excluded:false,
        classification_evidence:{
          mode:'hybrid',
          category:{rule:'weapon',accepted:true,overrode_rule:false,constraint:'role',scores:{weapon:0.9},rule_scores:{weapon:1},similarities:{weapon:0.8}},
          side:{rule:'red',accepted:true,overrode_rule:false,constraint:'role',scores:{red:0.85},rule_scores:{red:1},similarities:{red:0.7}},
        },
      }],
    };
  };
  await f.app.load(f.ids[0]);
  const details=descendants(f.elements.get('ki-content')).find(node=>node.tagName==='details');
  assert.ok(details);
  assert.equal(details.children.length,1);
  assert.equal(details.children[0].tagName,'summary');
  details.open=true;
  details.ontoggle();
  const expandedCount=details.children.length;
  assert.ok(expandedCount>1);
  assert.match(details.textContent,/融合得分/);
  details.ontoggle();
  assert.equal(details.children.length,expandedCount);
});

test('polling identical running batch skips redundant DOM rebuild', async()=>{
  const f=fixture();
  const batch=f.batches.get(f.ids[0]);
  batch.status='building';
  await f.app.load(f.ids[0]);
  const root=f.elements.get('ki-content');
  const firstHeading=descendants(root).find(node=>node.tagName==='h3');
  await f.app.load(f.ids[0]);
  const secondHeading=descendants(root).find(node=>node.tagName==='h3');
  assert.equal(secondHeading,firstHeading);
});
