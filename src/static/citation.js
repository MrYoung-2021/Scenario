/* 来源来自版本快照，所有来源正文和元数据均作为文本展示。 */
const CitationUI = (() => {
  let trigger = null;
  let previousOverflow = '';
  const backendNames = {standard: '普通知识库', lightrag: '统一资料库'};
  const categoryNames = {environment: '背景环境', formation: '兵力编成', weapon: '武器装备', task: '任务流程', tactics_campaign: '战役战法', tactics_tactical: '战术战法', expert: '专家知识', feedback: '经验反馈'};
  const sideNames = {red: '红方', blue: '蓝方', shared: '共享', all: '共享', unknown: '未确定'};
  const sourceNames = {manual: '人工录入', unified: '统一资料库', standard: '普通知识库'};

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function title(source) {
    return source.metadata?.name || source.metadata?.title || sourceNames[source.source] || source.source || '知识来源';
  }

  function sourceType(source) {
    if (source.category === 'feedback') return '经验反馈';
    if (source.metadata?.deposition_mode === 'summarize') return '沉淀摘要';
    if (source.metadata?.source_backend === 'generated') return '模型生成条目';
    if (source.backend === 'lightrag') return '原文块';
    if (source.source === 'manual') return '人工知识条目';
    return '知识条目';
  }

  function auditLabel(source) {
    return source.verified === true ? '生成时已审核' : source.verified === false ? '生成时未审核' : '审核状态未提供';
  }

  function decorate(container, sources = []) {
    const available = new Map(sources.filter(source => source && typeof source.content === 'string' && source.content.trim()).map(source => [source.id, source]));
    const cited = new Map();
    container.querySelectorAll('a[href^="#source-"]').forEach(anchor => {
      const id = anchor.getAttribute('href').slice('#source-'.length);
      const source = available.get(id);
      const number = Number(anchor.textContent.replace(/[\[\]]/g, ''));
      if (!source || !Number.isInteger(number) || number < 1) {
        anchor.removeAttribute('href');
        anchor.textContent = '〔来源未核验〕';
        return;
      }
      anchor.classList.add('citation-reference');
      anchor.textContent = `[${number}]`;
      anchor.setAttribute('aria-label', `查看来源 ${number}：${title(source)}`);
      anchor.setAttribute('data-citation-id', id);
      anchor.setAttribute('role', 'button');
      cited.set(id, {...source, citation_number: number});
    });
    container.onclick = event => {
      const anchor = event.target.closest('[data-citation-id]');
      if (!anchor || !container.contains(anchor)) return;
      const source = cited.get(anchor.getAttribute('data-citation-id'));
      if (source) {
        event.preventDefault();
        open(source, anchor);
      }
    };
    container.onkeydown = event => {
      if (event.key === ' ' && event.target.closest('[data-citation-id]')) container.onclick(event);
    };
    return [...cited.values()];
  }

  function renderSources(container, cited, sources = [], hasOutput = false) {
    container.replaceChildren();
    container.classList.toggle('hidden', !hasOutput);
    if (!hasOutput) return;
    container.append(node('h4', 'citation-list-heading', '参考文本块'));
    cited.forEach(source => {
      const button = node('button', 'citation-card');
      button.type = 'button';
      button.append(node('strong', 'citation-card-title', `[${source.citation_number}] ${title(source)}`));
      button.append(node('span', 'citation-card-preview', source.content.slice(0, 160)));
      button.append(node('span', 'citation-card-meta', `${sourceType(source)} · ${categoryNames[source.category] || source.category || '类别未提供'} · ${auditLabel(source)}`));
      button.onclick = () => open(source, button);
      container.append(button);
    });
    const legacy = sources.filter(source => source && !source.content);
    legacy.forEach(source => {
      container.append(node('div', 'citation-legacy', `${title(source)} · ${categoryNames[source.category] || source.category || '知识来源'}：此历史记录未保存完整来源文本。`));
    });
    if (!cited.length && !legacy.length) {
      container.append(node('p', 'citation-empty', '此版本未附可核验的知识库引用，未记录可查看的来源文本块。'));
    }
  }

  function valueText(value) {
    if (value === null || value === undefined || value === '') return '未提供';
    return typeof value === 'object' ? JSON.stringify(value, null, 2) : String(value);
  }

  function open(source, element) {
    const drawer = document.getElementById('citation-drawer');
    if (drawer.classList.contains('hidden')) {
      previousOverflow = document.body.style.overflow;
      trigger = element;
    }
    document.getElementById('citation-drawer-title').textContent = `来源 [${source.citation_number}] · ${title(source)}`;
    const content = document.getElementById('citation-drawer-content');
    content.replaceChildren();
    content.append(node('p', 'citation-snapshot-note', '以下为生成该版本时实际提供给模型的文本快照及当时记录的来源信息。'));
    content.append(node('h3', '', '文本块全文'));
    content.append(node('div', 'citation-full-text', source.content));
    content.append(node('h3', '', '来源与元数据'));
    const metadata = source.metadata || {};
    const fields = [
      ['来源', sourceNames[source.source] || source.source], ['文本类型', sourceType(source)],
      ['检索渠道', backendNames[source.backend] || source.backend],
      ['类别', categoryNames[source.category] || source.category], ['阵营', sideNames[metadata.side] || metadata.side],
      ['审核状态', auditLabel(source)], ['相关度', typeof source.score === 'number' ? source.score.toFixed(4) : null],
      ['原文件名', metadata.name], ['页码 / 章节定位', metadata.location],
      ['发布版本', metadata.revision], ['文本块 ID', metadata.chunk_id],
      ['导入 ID', metadata.import_id], ['原始来源 ID', source.source_id],
      ['内容哈希', metadata.content_hash], ['引用来源 ID', source.id],
    ];
    const list = node('dl', 'citation-metadata');
    fields.forEach(([label, value]) => list.append(node('dt', '', label), node('dd', '', valueText(value))));
    content.append(list);
    const extra = node('details', 'citation-extra');
    extra.append(node('summary', '', '全部已有元数据'), node('pre', '', valueText(metadata)));
    content.append(extra);
    drawer.classList.remove('hidden');
    document.body.style.overflow = 'hidden';
    document.getElementById('citation-drawer-close').focus();
    content.scrollTop = 0;
  }

  function close() {
    const drawer = document.getElementById('citation-drawer');
    if (drawer.classList.contains('hidden')) return;
    drawer.classList.add('hidden');
    document.body.style.overflow = previousOverflow;
    const target = trigger?.isConnected ? trigger : document.getElementById('result-output');
    target?.focus();
    trigger = null;
  }

  function init() {
    document.getElementById('citation-drawer-close').addEventListener('click', close);
    document.getElementById('citation-backdrop').addEventListener('click', close);
    document.addEventListener('keydown', event => {
      const drawer = document.getElementById('citation-drawer');
      if (drawer.classList.contains('hidden')) return;
      if (event.key === 'Escape') { event.preventDefault(); close(); }
      if (event.key === 'Tab') {
        const focusable = [...drawer.querySelectorAll('button, summary, a[href], [tabindex="0"]')];
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    });
  }

  return {init, decorate, renderSources, close};
})();
