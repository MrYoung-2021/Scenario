const assert = require('node:assert/strict');
const {test} = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// Small DOM fixture exercises the shipped handlers; browser QA covers rendering.
class Element {
  constructor(tag, document) {
    this.tagName = tag; this.document = document; this.children = []; this.attributes = {};
    this.className = ''; this.text = ''; this.listeners = {}; this.style = {}; this.isConnected = true;
    this.classList = {
      contains: name => this.className.split(' ').includes(name),
      add: name => { if (!this.classList.contains(name)) this.className += ` ${name}`; },
      remove: name => { this.className = this.className.split(' ').filter(item => item !== name).join(' '); },
      toggle: (name, value) => { (value ?? !this.classList.contains(name)) ? this.classList.add(name) : this.classList.remove(name); },
    };
  }
  set textContent(value) { this.text = String(value); this.replaceChildren(); }
  get textContent() { return this.text + this.children.map(child => child.textContent).join(''); }
  append(...children) { children.forEach(child => { child.parent = this; child.isConnected = true; this.children.push(child); }); }
  replaceChildren(...children) { this.children.forEach(child => { child.isConnected = false; }); this.children = []; this.append(...children); }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  getAttribute(key) { return this.attributes[key] ?? null; }
  removeAttribute(key) { delete this.attributes[key]; }
  addEventListener(name, handler) { this.listeners[name] = handler; }
  focus() { this.document.activeElement = this; }
  contains(child) { return child === this || this.children.some(item => item.contains(child)); }
  matches(selector) {
    if (selector === '[data-citation-id]') return 'data-citation-id' in this.attributes;
    if (selector === 'a[href^="#source-"]') return this.tagName === 'a' && this.attributes.href?.startsWith('#source-');
    if (selector === 'a[href]') return this.tagName === 'a' && 'href' in this.attributes;
    if (selector === '[tabindex="0"]') return this.attributes.tabindex === '0';
    return this.tagName === selector;
  }
  closest(selector) { return this.matches(selector) ? this : this.parent?.closest(selector); }
  querySelectorAll(selector) { return this.children.flatMap(child => [...(selector.split(', ').some(item => child.matches(item)) ? [child] : []), ...child.querySelectorAll(selector)]); }
}

function fixture() {
  const elements = new Map();
  const handlers = {};
  const document = {
    addEventListener(name, handler) { handlers[name] = handler; },
    createElement(tag) { return new Element(tag, document); },
    getElementById(id) { if (!elements.has(id)) elements.set(id, new Element('div', document)); return elements.get(id); },
  };
  document.body = new Element('body', document);
  document.body.style.overflow = 'auto';
  const drawer = document.getElementById('citation-drawer');
  drawer.className = 'hidden';
  const close = document.getElementById('citation-drawer-close'); close.tagName = 'button';
  drawer.append(close, document.getElementById('citation-drawer-title'), document.getElementById('citation-drawer-content'));
  const context = vm.createContext({document, setTimeout() {}, clearTimeout() {}});
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../../src/static/citation.js'), 'utf8'), context);
  const ui = vm.runInContext('CitationUI', context);
  ui.init();
  return {ui, context, document, elements, handlers};
}

function source(id, content, metadata = {}) {
  return {id, content, metadata, citation_number: 1, backend: 'lightrag', category: 'environment', source: 'unified', source_id: 'rev:chunk', verified: false};
}

function paragraph(f, id, label = '1') {
  const container = f.document.createElement('div');
  const anchor = f.document.createElement('a');
  anchor.setAttribute('href', `#source-${id}`); anchor.textContent = label; container.append(anchor);
  return {container, anchor};
}

test('body and cards open full safe snapshots, Escape restores focus and traps Tab', () => {
  const f = fixture();
  const item = source('c_first', '<img src=x onerror=alert(1)>\n' + '正文'.repeat(900), {name: '<script>资料</script>.md', location: {page: 8}, revision: 'rev_old'});
  const {container, anchor} = paragraph(f, item.id);
  const cited = f.ui.decorate(container, [item, source('unused', '未引用')]);
  assert.equal(anchor.textContent, '[1]');
  const cards = f.document.createElement('div');
  f.ui.renderSources(cards, cited, [item], true);
  assert.equal(cards.children.length, 2);
  const button = cards.children[1];
  button.onclick();
  assert.equal(f.elements.get('citation-drawer').classList.contains('hidden'), false);
  const content = f.elements.get('citation-drawer-content');
  assert.equal(content.children.find(child => child.className === 'citation-full-text').textContent, item.content);
  assert.equal(content.querySelectorAll('img, script').length, 0);
  assert.match(content.textContent, /rev_old/);
  assert.match(content.textContent, /未提供/);
  const summary = content.querySelectorAll('summary')[0];
  summary.focus(); let prevented = false;
  f.handlers.keydown({key: 'Tab', shiftKey: false, preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  assert.equal(f.document.activeElement, f.elements.get('citation-drawer-close'));
  f.handlers.keydown({key: 'Escape', preventDefault() {}});
  assert.equal(f.document.activeElement, button);
  assert.equal(f.document.body.style.overflow, 'auto');
  container.onclick({target: anchor, preventDefault() {}});
  f.ui.close();
  assert.equal(f.document.activeElement, anchor);
});

test('identical numbers in separate step summaries resolve within their own snapshots', () => {
  const f = fixture();
  const first = source('one', '第一步原文'), second = source('two', '第二步原文');
  for (const item of [first, second]) {
    const {container, anchor} = paragraph(f, item.id);
    f.ui.decorate(container, [item]);
    container.onclick({target: anchor, preventDefault() {}});
    assert.match(f.elements.get('citation-drawer-content').textContent, new RegExp(item.content));
    f.ui.close();
  }
});

test('unknown anchors are inert; legacy and empty versions explain missing snapshots', () => {
  const f = fixture();
  const {container, anchor} = paragraph(f, 'missing');
  assert.equal(f.ui.decorate(container, []).length, 0);
  assert.equal(anchor.getAttribute('href'), null);
  assert.equal(anchor.textContent, '〔来源未核验〕');
  const cards = f.document.createElement('div');
  f.ui.renderSources(cards, [], [{id: 'legacy', category: 'environment'}], true);
  assert.match(cards.textContent, /未保存完整来源文本/);
  f.ui.renderSources(cards, [], [], true);
  assert.match(cards.textContent, /未附可核验/);
});

test('streaming in another project cannot replace the visible sources and resumes on return', () => {
  const f = fixture();
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../../src/static/scenario.js'), 'utf8'), f.context);
  vm.runInContext(`
    App.current = {id:'other'}; App.step = 'background';
    streamBuffer = '其他项目'; streamSources = [];
    generationStream = {scenarioId:'original', step:'background', text:'', sources:[]};
    handleEvent({type:'source', source:{id:'original-source',content:'原项目来源'}});
    handleEvent({type:'content', delta:'原项目正文'});
  `, f.context);
  assert.equal(vm.runInContext('streamBuffer', f.context), '其他项目');
  assert.equal(vm.runInContext('streamSources.length', f.context), 0);
  assert.equal(vm.runInContext('generationStream.sources[0].content', f.context), '原项目来源');
  vm.runInContext(`App.current={id:'original'}; handleEvent({type:'content', delta:'后续'});`, f.context);
  assert.equal(vm.runInContext('streamBuffer', f.context), '原项目正文后续');
  assert.equal(vm.runInContext('streamSources[0].id', f.context), 'original-source');
  vm.runInContext('renderResultSources();', f.context);
  assert.equal(f.elements.get('result-sources').classList.contains('hidden'), true);
  vm.runInContext('generationStream.done=true; renderResultSources();', f.context);
  assert.equal(f.elements.get('result-sources').classList.contains('hidden'), false);
  assert.match(f.elements.get('result-sources').textContent, /未附可核验/);
});

test('draft status sync, location path mapping, and applied brief return preserve workflow state', async () => {
  const f = fixture();
  f.context.CSS = {escape: value => String(value)};
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../../src/static/scenario.js'), 'utf8'), f.context);
  assert.equal(vm.runInContext("controlNameForPath('background.location')", f.context), 'location_query');

  vm.runInContext(`
    App.current = {id: 'sc_1', title: '测试想定', status: 'active', steps: [{step_type: 'background', status: 'generated', current_version: 1}]};
    App.step = 'background';
    App.view = 'steps';
    App.drafts = {background: {dirty: true}};
    App.draftRuntime = {background: {changed: false}};
    syncStepDraftUI();
  `, f.context);
  assert.equal(f.elements.get('step-status').textContent, '有未提交修改');
  assert.equal(f.elements.get('confirm-step').disabled, true);

  vm.runInContext(`
    App.drafts.background.dirty = false;
    syncStepDraftUI();
  `, f.context);
  assert.equal(f.elements.get('step-status').textContent, '待确认');
  assert.equal(f.elements.get('confirm-step').disabled, false);

  f.document.getElementById('mission-brief-text').value = '冬季山地演训';
  await vm.runInContext(`
    App.missionBrief = {status: 'applied', text: '冬季山地演训', revision: 2};
    App.view = 'brief';
    renderWorkspace = () => {};
    App.skipMissionBrief();
  `, f.context);
  assert.equal(vm.runInContext('App.view', f.context), 'steps');
  assert.equal(vm.runInContext('App.missionBrief.status', f.context), 'applied');
});
