/* Cytoscape 3.30.4；只读、同源请求，属性均按纯文本呈现。 */
const KnowledgeGraphApp = {
  scopeLabels: {environment: '环境', red_formation: '红方编成', blue_formation: '蓝方编成', red_weapon: '红方武器', blue_weapon: '蓝方武器', red_task: '红方任务', blue_task: '蓝方任务'},
  vectorLabels: {chunks: '文本块', entities: '实体', relationships: '关系'},
  initialized: false, visible: false, source: null, sequence: 0, requests: new Map(), cy: null,
  cytoscapePromise: null, colorCache: new Map(), detailCache: new Map(), graphRevision: null, resizeFrame: null, statsTimer: null,
  text(id, value) { document.getElementById(id).textContent = value; },
  ensureCytoscape() {
    if (typeof cytoscape === 'function') return Promise.resolve(cytoscape);
    if (this.cytoscapePromise) return this.cytoscapePromise;
    this.cytoscapePromise = new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = '/static/vendor/cytoscape-3.30.4.min.js';
      script.onload = () => typeof cytoscape === 'function' ? resolve(cytoscape) : reject(new Error('图谱组件加载失败'));
      script.onerror = () => { this.cytoscapePromise = null; reject(new Error('图谱组件加载失败')); };
      (document.head || document.documentElement || document.body).append(script);
    });
    return this.cytoscapePromise;
  },
  scheduleResize() {
    if (!this.visible || !this.cy || this.resizeFrame) return;
    const raf = typeof requestAnimationFrame === 'function' ? requestAnimationFrame : (fn) => setTimeout(fn, 16);
    this.resizeFrame = raf(() => {
      this.resizeFrame = null;
      if (this.visible) this.cy?.resize();
    });
  },
  scheduleStats(delay = 150) {
    clearTimeout(this.statsTimer);
    this.statsTimer = setTimeout(() => {
      this.statsTimer = null;
      if (this.visible) this.stats();
    }, delay);
  },
  color(type) {
    if (this.colorCache.has(type)) return this.colorCache.get(type);
    const palette = ['#367d91', '#b37645', '#8065a7', '#538d63', '#b75d75', '#63738e'];
    let hash = 0;
    for (const c of type) hash = ((hash * 31) + c.codePointAt(0)) >>> 0;
    const value = palette[hash % palette.length];
    this.colorCache.set(type, value);
    return value;
  },
  fit() {
    if (!this.cy) return;
    this.cy.fit(undefined, 35);
    if (this.cy.zoom() > 1.8) { this.cy.zoom(1.8); this.cy.center(); }
  },
  init() {
    if (this.initialized) return;
    this.initialized = true;
    document.getElementById('kg-source').addEventListener('change', (e) => this.selectSource(e.target.value));
    document.getElementById('kg-refresh').addEventListener('click', () => this.load(true));
    document.getElementById('kg-search-form').addEventListener('submit', (e) => { e.preventDefault(); this.search(); });
    document.getElementById('kg-more').addEventListener('click', () => this.search(this.cursor));
    document.getElementById('kg-fit').addEventListener('click', () => this.fit());
    document.getElementById('kg-reset').addEventListener('click', () => { this.center = null; this.graph(); });
    document.getElementById('kg-depth').addEventListener('change', () => { if (this.center) this.graph(); });
    document.getElementById('kg-scopes').addEventListener('change', () => this.scheduleStats());
    for (const id of ['kg-category', 'kg-side']) document.getElementById(id).addEventListener('change', () => this.scheduleStats());
    window.addEventListener('resize', () => this.scheduleResize());
  },
  async show() {
    KnowledgeImportApp.resume();
    this.visible = true;
    this.init();
    if (!this.source) {
      try {
        const data = await this.request('sources', '/sources');
        if (!data) return;
        const select = document.getElementById('kg-source');
        select.replaceChildren(...data.sources.map((source) => new Option(`${source.label} · ${{ready:'可读', unconfigured:'未配置', unavailable:'不可用', unsupported:'不支持'}[source.availability] || source.availability}`, source.source_id)));
        if (!data.default_source_id) throw new Error('没有已注册的数据源');
        select.value = data.default_source_id;
        this.selectSource(data.default_source_id);
      } catch (error) { this.text('kg-status', error.message); }
    } else {
      this.cy?.resize();
      this.fit();
      if (this.needsReload) this.load();
    }
  },
  hide() {
    KnowledgeImportApp.pause();
    this.visible = false;
    this.sequence++;
    clearTimeout(this.statsTimer);
    this.statsTimer = null;
    this.needsReload = this.requests.size > 0;
    for (const controller of this.requests.values()) controller.abort();
    this.requests.clear();
    this.layout?.stop();
  },
  async request(channel, path, params = {}) {
    this.requests.get(channel)?.abort();
    const controller = new AbortController();
    this.requests.set(channel, controller);
    const sequence = this.sequence;
    const query = new URLSearchParams(params);
    if (path !== '/sources') query.set('source_id', this.source);
    try {
      const response = await fetch(`/api/knowledge-graph${path}?${query}`, {signal: controller.signal});
      const result = await response.json();
      if (sequence !== this.sequence || controller.signal.aborted || !this.visible) return null;
      if (!response.ok) throw new Error(result.error?.message || (typeof result.detail === 'string' ? result.detail : '参数无效或服务不可用'));
      return result;
    } catch (error) {
      if (error.name === 'AbortError' || sequence !== this.sequence) return null;
      throw error;
    } finally {
      if (this.requests.get(channel) === controller) this.requests.delete(channel);
    }
  },
  selectSource(source) {
    this.sequence++;
    clearTimeout(this.statsTimer);
    this.statsTimer = null;
    for (const controller of this.requests.values()) controller.abort();
    this.requests.clear();
    this.source = source;
    this.detailCache.clear();
    this.graphRevision = null;
    document.getElementById('kg-category-side').hidden = true;
    this.center = null;
    this.cursor = null;
    this.text('kg-detail', '点击节点或关系查看详情');
    this.text('kg-results', '搜索当前源的全部节点');
    this.text('kg-filtered', '');
    for (const name of ['total', 'chunks', 'entities', 'relationships', 'nodes', 'edges']) this.text(`kg-${name}`, '—');
    this.text('kg-scope-note', '正在检测分类能力');
    document.getElementById('kg-scopes').replaceChildren();
    document.getElementById('kg-query').value = '';
    document.getElementById('kg-more').hidden = true;
    this.cy?.elements().remove();
    this.load();
  },
  load(refresh = false) {
    this.needsReload = false;
    if (refresh) {
      this.detailCache.clear();
      clearTimeout(this.statsTimer);
      this.statsTimer = null;
    }
    this.stats(refresh);
    this.graph(refresh);
  },
  async stats(refresh = false) {
    this.text('kg-status', '正在读取同源持久化统计…');
    const params = new URLSearchParams({refresh});
    if (!document.getElementById('kg-category-side').hidden) {
      const category = document.getElementById('kg-category').value;
      if (category) params.set('category', category);
      params.set('side', document.getElementById('kg-side').value);
    }
    for (const option of document.getElementById('kg-scopes').selectedOptions) params.append('scope', option.value);
    try {
      const data = await this.request('stats', '/stats', params);
      if (!data) return;
      for (const name of ['total', 'chunks', 'entities', 'relationships']) this.text(`kg-${name}`, data.vectors[name] ?? '未知');
      this.text('kg-nodes', data.graph.nodes ?? '未知');
      this.text('kg-edges', data.graph.edges ?? '未知');
      this.text('kg-status', `${data.stale ? '旧快照 · 刷新失败' : data.status === 'partial' ? '部分组件不可用' : '只读快照'} · 读取于 ${new Date(data.observed_at).toLocaleString()} · 各组件独立快照${data.warnings.length ? ' · ' + data.warnings.join('、') : ''}`);
      const select = document.getElementById('kg-scopes');
      const available = data.capabilities.available_scopes;
      const currentScopes = [...select.options].map((o) => o.value);
      if (currentScopes.length !== available.length || currentScopes.some((v, i) => v !== available[i])) {
        const selected = new Set([...select.selectedOptions].map((o) => o.value));
        select.replaceChildren(...available.map((scope) => new Option(this.scopeLabels[scope] || scope, scope, false, selected.has(scope))));
      }
      select.disabled = !available.length;
      const unsupported = Object.entries(data.capabilities.scope_counts).filter(([, v]) => !v).map(([k]) => this.vectorLabels[k]);
      this.text('kg-scope-note', (unsupported.length ? `分类不支持/元数据缺失：${unsupported.join('、')}` : '可多选（OR 去重）；取消选择显示全部') + ' · 未分类：' + Object.entries(data.classification).map(([k,v]) => `${this.vectorLabels[k]} ${v.unclassified_count ?? '未知'}`).join('、'));
      const f = data.filtered_vectors;
      document.getElementById('kg-category-side').hidden = !data.capabilities.category_side;
      if (data.capabilities.category_side) this.text('kg-scope-note', 'category/side 分类已启用；实体与关系通过来源块追溯，不重复保存分类。');
      this.text('kg-filtered', data.capabilities.category_side ? `筛选文本块 ${f.chunks}；${f.note}` : f ? `筛选统计：文本块 ${f.chunks ?? '不支持'} · 实体 ${f.entities ?? '不支持'} · 关系 ${f.relationships ?? '不支持'} · 总数 ${f.total ?? '未知'}\n分类覆盖：${Object.entries(f.classification_status).map(([k,v]) => this.vectorLabels[k] + ' ' + ({complete:'完整', partial:'部分缺失', unsupported:'不支持'}[v])).join('、')}` : '主卡片包含未分类记录；筛选不改变图画布。');
    } catch (error) {
      this.text('kg-status', `${error.message}；可点击刷新重试`);
      for (const name of ['total', 'chunks', 'entities', 'relationships', 'nodes', 'edges']) this.text(`kg-${name}`, '未知');
    }
  },
  async graph(refresh = false) {
    this.text('kg-graph-status', '正在读取图…');
    const params = {refresh, depth: document.getElementById('kg-depth').value};
    if (this.center) params.center_id = this.center;
    try {
      const [data] = await Promise.all([this.request('graph', '/graph', params), this.ensureCytoscape()]);
      if (!data) return;
      if (data.source_revision && data.source_revision !== this.graphRevision) {
        this.detailCache.clear();
        this.graphRevision = data.source_revision;
      }
      this.render(data);
      this.text('kg-graph-status', `${data.selection.kind === 'overview' ? '概览' : data.selection.depth + ' 跳邻域'}：当前展示 ${data.displayed_nodes} 个节点、${data.displayed_edges} 条关系${data.truncated ? ' · 已截断：' + data.truncation_reasons.map(r => r === 'node_limit' ? '节点上限' : '关系上限').join('、') : ''}${data.stale ? ' · 旧快照' : ''}${data.nodes.length ? '' : ' · 空图'}`);
    } catch (error) { this.text('kg-graph-status', `${error.message}；可点击刷新重试`); this.cy?.elements().remove(); }
  },
  render(data) {
    if (!this.cy) {
      this.cy = cytoscape({
        container: document.getElementById('kg-canvas'),
        elements: [],
        minZoom: .08,
        maxZoom: 5,
        wheelSensitivity: .15,
        hideEdgesOnViewport: true,
        textureOnViewport: true,
        style: [
          {selector: 'node', style: {'label': 'data(label)', 'background-color': 'data(color)', 'font-size': 10, 'min-zoomed-font-size': 7, 'text-max-width': 110, 'text-wrap': 'ellipsis', 'width': 24, 'height': 24, 'color': '#263a46'}},
          {selector: 'edge', style: {'width': 1.2, 'line-color': '#b8c6cf', 'curve-style': 'straight', 'target-arrow-shape': 'data(arrow)', 'target-arrow-color': '#8c9da9'}},
          {selector: 'edge[?parallel]', style: {'curve-style': 'bezier'}},
          {selector: ':selected', style: {'border-width': 3, 'border-color': '#d98b29', 'line-color': '#d98b29'}}
        ]});
      this.cy.on('tap', 'node', (event) => this.detail(event.target.id(), false));
      this.cy.on('tap', 'edge', (event) => this.detail(event.target.id(), true));
    }
    const pairCounts = new Map();
    for (const e of data.edges) {
      const key = e.source < e.target ? `${e.source}\0${e.target}` : `${e.target}\0${e.source}`;
      pairCounts.set(key, (pairCounts.get(key) || 0) + 1);
    }
    const elements = [
      ...data.nodes.map((n) => ({data: {...n, color: this.color(n.entity_type)}})),
      ...data.edges.map((e) => {
        const key = e.source < e.target ? `${e.source}\0${e.target}` : `${e.target}\0${e.source}`;
        return {data: {...e, arrow: e.directed ? 'triangle' : 'none', parallel: e.source === e.target || pairCounts.get(key) > 1}};
      })
    ];
    this.layout?.stop();
    this.cy.batch(() => {
      this.cy.elements().remove();
      this.cy.add(elements);
    });
    this.cy.resize();
    this.layout = this.cy.layout({name: 'concentric', animate: false, fit: false, padding: 35, minNodeSpacing: 12});
    this.layout.run();
    this.fit();
    const legend = document.getElementById('kg-legend');
    legend.replaceChildren(...[...new Set(data.nodes.map((n) => n.entity_type))].map((type) => {
      const item = document.createElement('span');
      item.textContent = `● ${type}　`;
      item.style.color = this.color(type);
      return item;
    }));
  },
  async search(cursor = null) {
    const q = document.getElementById('kg-query').value.trim();
    if (!q) { this.text('kg-results', '请输入节点名称'); return; }
    const params = {q, limit: 20};
    if (cursor) params.cursor = cursor;
    try {
      const data = await this.request('search', '/nodes', params);
      if (!data) return;
      const container = document.getElementById('kg-results');
      if (!cursor) container.replaceChildren();
      if (!data.items.length && !cursor) container.textContent = '没有匹配的节点';
      const buttons = data.items.map((node) => {
        const button = document.createElement('button');
        button.className = 'outline-button';
        button.textContent = node.label;
        button.addEventListener('click', () => { this.center = node.id; this.graph(); this.detail(node.id, false); });
        return button;
      });
      if (buttons.length) container.append(...buttons);
      this.cursor = data.next_cursor;
      document.getElementById('kg-more').hidden = !this.cursor;
    } catch (error) { this.text('kg-results', `${error.message}；请重新搜索`); document.getElementById('kg-more').hidden = true; }
  },
  async detail(id, edge) {
    const cacheKey = `${this.source}:${edge ? 'edge' : 'node'}:${id}`;
    try {
      let item = this.detailCache.get(cacheKey);
      if (!item) {
        item = await this.request('detail', `/${edge ? 'edges' : 'nodes'}/${encodeURIComponent(id)}`);
        if (!item) return;
        this.detailCache.set(cacheKey, item);
      }
      const lines = [item.label, edge ? `起点 ${item.source_label}\n终点 ${item.target_label}\n${item.directed ? '有向' : '无向'}` : `类型：${item.entity_type}`, item.description || '暂无描述', item.description_truncated ? '描述已截断' : '', `关键词：${item.keywords || '无'}`, `权重：${item.weight ?? '未知'}`, `来源文本块：${item.sources.join('、') || '未知'}`, `审核状态：${item.verified === null ? '未知' : item.verified ? '已审核' : '未审核'}`];
      this.text('kg-detail', lines.filter(Boolean).join('\n\n'));
    } catch (error) { this.text('kg-detail', error.message); }
  }
};
