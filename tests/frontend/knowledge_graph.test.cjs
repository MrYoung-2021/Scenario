const assert = require('node:assert/strict');
const {test} = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

class Element {
  constructor(tag, text = '') {
    this.tagName = tag;
    this.children = [];
    this.text = text;
    this.style = {};
    this.value = '';
    this.hidden = false;
    this.disabled = false;
    this.listeners = new Map();
    this.classList = {toggle() {}};
  }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map((child) => child.textContent).join(''); }
  get options() { return this.children; }
  get selectedOptions() { return this.children.filter((child) => child.selected); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.text = ''; this.children = children; }
  setAttribute() {}
  addEventListener(event, handler) {
    if (!this.listeners.has(event)) this.listeners.set(event, []);
    this.listeners.get(event).push(handler);
  }
  trigger(event, payload = {}) {
    for (const handler of this.listeners.get(event) || []) handler(payload);
  }
}

function createFixture({cytoscapeLoaded = true} = {}) {
  const elements = new Map();
  const windowListeners = new Map();
  const fetchCalls = [];
  const cyCalls = {initOptions: [], batches: 0, removes: 0, adds: [], fits: 0, resizes: 0, layoutOpts: []};
  let zoomValue = 1;

  const mockCyInstance = {
    on() {},
    elements() { return {remove() { cyCalls.removes++; }}; },
    add(items) { cyCalls.adds.push(items); },
    batch(fn) { cyCalls.batches++; fn(); },
    resize() { cyCalls.resizes++; },
    fit() { cyCalls.fits++; },
    zoom(val) { if (val !== undefined) zoomValue = val; return zoomValue; },
    center() {},
    layout(opts) {
      cyCalls.layoutOpts.push(opts);
      return {run() {}, stop() {}};
    },
  };

  function mockCytoscape(opts) {
    cyCalls.initOptions.push(opts);
    return mockCyInstance;
  }

  const head = new Element('head');
  const timers = new Map();
  let nextTimerId = 1;

  const context = {
    document: {
      head,
      getElementById(id) {
        if (!elements.has(id)) elements.set(id, new Element('div'));
        return elements.get(id);
      },
      createElement: (tag) => new Element(tag),
    },
    Option: class extends Element {
      constructor(text, value, _defaultSelected = false, selected = false) {
        super('option', text);
        this.value = value;
        this.selected = selected;
      }
    },
    window: {
      addEventListener(event, handler) {
        if (!windowListeners.has(event)) windowListeners.set(event, []);
        windowListeners.get(event).push(handler);
      },
      trigger(event) {
        for (const handler of windowListeners.get(event) || []) handler();
      },
    },
    KnowledgeImportApp: {pause() {}, resume() {}},
    URLSearchParams,
    AbortController,
    setTimeout(fn, delay) {
      const id = nextTimerId++;
      timers.set(id, {fn, delay});
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
    requestAnimationFrame(fn) {
      const id = nextTimerId++;
      timers.set(id, {fn, delay: 16});
      return id;
    },
    fetch: async (url) => {
      fetchCalls.push(url);
      throw new Error('unmocked fetch: ' + url);
    },
  };
  if (cytoscapeLoaded) context.cytoscape = mockCytoscape;

  const source = fs.readFileSync(path.join(__dirname, '../../src/static/knowledge_graph.js'), 'utf8');
  const app = vm.runInNewContext(source + '\nKnowledgeGraphApp;', context);

  return {
    app,
    context,
    elements,
    head,
    fetchCalls,
    cyCalls,
    timers,
    flushTimers() {
      const pending = [...timers.entries()];
      timers.clear();
      for (const [, entry] of pending) entry.fn();
    },
    setCytoscapeLoaded() {
      context.cytoscape = mockCytoscape;
    },
  };
}

test('render batches updates, sets viewport optimizations, straight/parallel edges, and fits once', () => {
  const f = createFixture();
  f.app.source = 'unified';
  f.app.visible = true;
  f.app.render({
    nodes: [
      {id: 'n1', label: 'Node 1', entity_type: 'weapon'},
      {id: 'n2', label: 'Node 2', entity_type: 'task'},
      {id: 'n3', label: 'Node 3', entity_type: 'task'},
    ],
    edges: [
      {id: 'e1', source: 'n1', target: 'n2', directed: true},
      {id: 'e2', source: 'n2', target: 'n1', directed: true},
      {id: 'e3', source: 'n2', target: 'n3', directed: false},
    ],
  });

  assert.equal(f.cyCalls.initOptions.length, 1);
  const initOpt = f.cyCalls.initOptions[0];
  assert.equal(initOpt.hideEdgesOnViewport, true);
  assert.equal(initOpt.textureOnViewport, true);
  assert.equal(initOpt.style.find((s) => s.selector === 'node').style['min-zoomed-font-size'], 7);
  assert.equal(initOpt.style.find((s) => s.selector === 'edge').style['curve-style'], 'straight');
  assert.equal(initOpt.style.find((s) => s.selector === 'edge[?parallel]').style['curve-style'], 'bezier');

  assert.equal(f.cyCalls.batches, 1);
  assert.equal(f.cyCalls.removes, 1);
  assert.equal(f.cyCalls.adds.length, 1);
  const addedEdges = f.cyCalls.adds[0].filter((el) => el.data.source);
  assert.equal(addedEdges.find((e) => e.data.id === 'e1').data.parallel, true);
  assert.equal(addedEdges.find((e) => e.data.id === 'e2').data.parallel, true);
  assert.equal(addedEdges.find((e) => e.data.id === 'e3').data.parallel, false);

  assert.equal(f.cyCalls.layoutOpts.length, 1);
  assert.equal(f.cyCalls.layoutOpts[0].fit, false);
  assert.equal(f.cyCalls.fits, 1);
});

test('detail caches results per source and revision and clears on revision change', async () => {
  const f = createFixture();
  f.app.source = 'unified';
  f.app.visible = true;
  let detailCalls = 0;
  f.app.request = async (_channel, urlPath) => {
    if (urlPath.startsWith('/nodes/') || urlPath.startsWith('/edges/')) detailCalls++;
    return {
      label: urlPath,
      entity_type: 'weapon',
      description: 'desc',
      description_truncated: false,
      keywords: 'kw',
      weight: 1,
      sources: ['chunk-1'],
      verified: true,
    };
  };

  await f.app.detail('n1', false);
  assert.equal(detailCalls, 1);
  await f.app.detail('n1', false);
  assert.equal(detailCalls, 1);

  f.app.selectSource('other');
  await f.app.detail('n1', false);
  assert.equal(detailCalls, 2);

  f.app.request = async (_channel, urlPath) => {
    if (urlPath === '/graph') {
      return {
        source_revision: 'rev-2',
        nodes: [],
        edges: [],
        displayed_nodes: 0,
        displayed_edges: 0,
        truncated: false,
        truncation_reasons: [],
        selection: {kind: 'overview'},
        stale: false,
      };
    }
    if (urlPath.startsWith('/nodes/') || urlPath.startsWith('/edges/')) detailCalls++;
    return {
      label: 'fresh',
      entity_type: 'task',
      description: 'desc',
      description_truncated: false,
      keywords: 'kw',
      weight: 1,
      sources: [],
      verified: null,
    };
  };
  await f.app.graph();
  await f.app.detail('n1', false);
  assert.equal(detailCalls, 3);
});

test('search appends on cursor pagination and replaces on new query', async () => {
  const f = createFixture();
  f.app.source = 'unified';
  f.app.visible = true;
  f.context.document.getElementById('kg-query').value = '导弹';

  f.app.request = async (_channel, _path, params) => ({
    items: params.cursor ? [{id: 'n2', label: 'Node 2'}] : [{id: 'n1', label: 'Node 1'}],
    next_cursor: params.cursor ? null : 'cur-2',
  });

  await f.app.search();
  assert.deepEqual(f.elements.get('kg-results').children.map((b) => b.textContent), ['Node 1']);
  assert.equal(f.elements.get('kg-more').hidden, false);

  await f.app.search(f.app.cursor);
  assert.deepEqual(f.elements.get('kg-results').children.map((b) => b.textContent), ['Node 1', 'Node 2']);
  assert.equal(f.elements.get('kg-more').hidden, true);

  await f.app.search();
  assert.deepEqual(f.elements.get('kg-results').children.map((b) => b.textContent), ['Node 1']);
});

test('stats preserves scope option nodes when available_scopes are unchanged and debounces filter changes', async () => {
  const f = createFixture();
  f.app.init();
  f.app.source = 'legacy';
  f.app.visible = true;

  let statsCalls = 0;
  f.app.request = async () => {
    statsCalls++;
    return {
      status: 'ok',
      stale: false,
      observed_at: '2026-11-13T10:00:00Z',
      warnings: [],
      vectors: {total: 10, chunks: 4, entities: 3, relationships: 3},
      graph: {nodes: 3, edges: 2},
      capabilities: {
        available_scopes: ['environment', 'red_weapon'],
        scope_counts: {chunks: true, entities: false, relationships: false},
        category_side: false,
      },
      classification: {
        chunks: {unclassified_count: 0},
        entities: {unclassified_count: null},
        relationships: {unclassified_count: null},
      },
      filtered_vectors: null,
    };
  };

  await f.app.stats();
  const select = f.elements.get('kg-scopes');
  const initialOptions = [...select.options];
  assert.equal(initialOptions.length, 2);

  await f.app.stats();
  assert.equal(select.options[0], initialOptions[0]);
  assert.equal(select.options[1], initialOptions[1]);

  statsCalls = 0;
  select.trigger('change');
  f.elements.get('kg-category').trigger('change');
  f.elements.get('kg-side').trigger('change');
  assert.equal(statsCalls, 0);
  f.flushTimers();
  await Promise.resolve();
  assert.equal(statsCalls, 1);
});

test('ensureCytoscape lazily injects script only once when global cytoscape is absent', async () => {
  const f = createFixture({cytoscapeLoaded: false});
  const p1 = f.app.ensureCytoscape();
  const p2 = f.app.ensureCytoscape();
  assert.equal(p1, p2);
  assert.equal(f.head.children.length, 1);
  assert.equal(f.head.children[0].src, '/static/vendor/cytoscape-3.30.4.min.js');
  f.setCytoscapeLoaded();
  f.head.children[0].onload();
  const loaded = await p1;
  assert.equal(typeof loaded, 'function');
});
