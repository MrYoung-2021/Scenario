/* All imported names, model output and excerpts are rendered as text nodes. */
const KnowledgeImportApp = {
  categories: {environment:'环境', formation:'编成', weapon:'装备', task:'任务'},
  sides: {red:'红方', blue:'蓝方', shared:'通用', unknown:'未确定'},
  statuses: {awaiting_configuration:'待配置', queued:'排队中', parsing:'解析资料', chunking:'准备文本块', classifying:'应用分类', needs_review:'等待复核', ready_to_build:'准备构建', building:'构建图谱', validating:'校验持久化结果', publishing:'发布版本', succeeded:'已完成', failed:'失败', cancelled:'已取消', cleared:'导入资料已清理'},
  reviewStates: {needs_review:'需要人工复核', awaiting_classification:'尚未自动分类', accepted:'分类已确认', excluded:'已排除'},
  visible: false, timer: null, batch: null, offset: 0, delay: 2000, viewSequence: 0, renderSignature: null, reviewContainer: null,
  el(id) { return document.getElementById(id); },
  node(tag, text, parent) { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; parent?.append(n); return n; },
  button(text, action, parent) { const b = this.node('button', text, parent); b.type = 'button'; b.className = 'outline-button'; b.onclick = () => this.run(action); return b; },
  select(values, current, label, parent) { const s = this.node('select', undefined, parent); s.setAttribute('aria-label', label); s.append(new Option('请选择', '')); for (const [v,t] of Object.entries(values)) s.append(new Option(t,v)); s.value = current || ''; return s; },
  message(text, error=false) { this.el('ki-status').textContent = text; this.el('ki-status').classList.toggle('ki-error', error); },
  batchLabel(batch) {
    const date = new Date(batch.created_at);
    const uploaded = Number.isNaN(date.getTime()) ? '上传时间未知' : date.toLocaleString('zh-CN', {hour12:false});
    return `${uploaded} · 批次 ${batch.import_id.replace(/^imp_/, '').slice(0,8)}`;
  },
  async run(action) { try { await action(); } catch (e) { this.message(e.message, true); } },
  async api(path='', method='GET', body) { const r = await fetch('/api/knowledge-imports'+path, {method, headers: body ? {'Content-Type':'application/json'} : {}, body: body ? JSON.stringify(body) : undefined}); const d = await r.json(); if (!r.ok) throw Object.assign(new Error(d.error?.message || '参数无效，请检查输入后刷新'), {code:d.error?.code, status:r.status}); return d; },
  async open(history=false) {
    this.renderSignature = null;
    this.reviewContainer = null;
    this.el('ki-panel').hidden = false;
    const caps = await this.api('/capabilities');
    this.el('ki-limits').textContent = caps.enabled ? `Markdown ${caps.limits.file_bytes['.md']/1048576} MiB · PDF ${caps.limits.file_bytes['.pdf']/1048576} MiB · DOCX ${caps.limits.file_bytes['.docx']/1048576} MiB；每批最多 ${caps.limits.max_files} 文件 / ${caps.limits.max_batch_bytes/1048576} MiB。图片不解析，扫描 PDF 请先外部 OCR。` : '统一库未配置，请联系管理员。';
    if (history) await this.history();
    else if (sessionStorage.getItem('knowledge-import-id')) await this.load(sessionStorage.getItem('knowledge-import-id'));
  },
  init() {
    this.el('ki-open').onclick = () => this.run(() => this.open());
    this.el('ki-history').onclick = () => this.run(() => this.open(true));
    this.el('ki-close').onclick = () => { this.el('ki-panel').hidden = true; this.pause(); };
    this.el('ki-upload').onsubmit = e => { e.preventDefault(); this.run(() => this.upload()); };
  },
  pause() { clearTimeout(this.timer); this.visible = false; this.viewSequence++; this.renderSignature = null; this.reviewContainer = null; },
  resume() { this.visible = true; if (this.batch && !this.el('ki-panel').hidden) this.schedule(); },
  schedule() { clearTimeout(this.timer); if (this.visible && this.batch && !['succeeded','failed','cancelled','needs_review','awaiting_configuration','cleared'].includes(this.batch.status)) this.timer = setTimeout(() => this.load(this.batch.import_id).catch(e => { this.message(e.message, true); this.delay = Math.min(this.delay * 2,15000); this.schedule(); }),this.delay); },
  batchSignature(b) {
    return JSON.stringify([
      b.import_id, b.status, b.version, b.attempt, b.error, b.cleanup_pending,
      b.checkpoints_removed, b.reanalysis_of, b.resume_stage, b.recoverable_until,
      b.resume_reason, b.can_resume, b.revision, b.preview_before_build,
      b.documents, b.review_summary, b.build_metrics, this.reviewOpen
    ]);
  },
  async upload() {
    if (!this.el('ki-files').files.length) throw new Error('请先选择文件');
    const form = new FormData();
    for (const f of this.el('ki-files').files) form.append('files', f);
    form.append('description', this.el('ki-description').value);
    this.message('上传中…');
    const batch = await new Promise((resolve,reject) => { const x = new XMLHttpRequest(); x.open('POST','/api/knowledge-imports'); x.setRequestHeader('Idempotency-Key',crypto.randomUUID()); x.upload.onprogress = e => { if (e.lengthComputable) this.el('ki-upload-progress').value = e.loaded/e.total*100; }; x.onerror = () => reject(new Error('上传中断，请重新上传；完整同文件可找回历史任务')); x.onload = () => { try { const d = JSON.parse(x.responseText); if (x.status >= 400) reject(new Error(d.error?.message || '上传失败')); else resolve(d); } catch { reject(new Error('服务或代理拒绝上传，请检查请求体限额')); } }; x.send(form); });
    await this.load(batch.import_id);
  },
  async history(cursor='',status='') {
    this.pause(); this.visible = true; this.batch = null; this.renderSignature = null; this.reviewContainer = null;
    const sequence = this.viewSequence;
    this.message('正在加载导入记录…');
    const data = await this.api(`?cursor=${encodeURIComponent(cursor)}&status=${encodeURIComponent(status)}`);
    if (sequence !== this.viewSequence) return;
    const root = this.el('ki-content'); root.replaceChildren();
    this.message('导入记录 · 按上传时间和批次编号选择查看');
    const filter=this.select(this.statuses,status,'历史状态筛选',root); filter.options[0].text='全部状态'; filter.onchange=()=>this.run(()=>this.history('',filter.value));
    if (!data.items.length) this.node('p','暂无导入记录',root);
    const list = this.node('div',undefined,root); list.className='ki-history-list';
    for (const b of data.items) this.button(`${this.batchLabel(b)} · ${b.documents.map(d=>d.name).join('、')} · ${this.statuses[b.status]} · 查看`,()=>this.load(b.import_id),list);
    if (data.next_cursor) this.button('下一页记录',()=>this.history(data.next_cursor,status),root);
  },
  async load(id) {
    clearTimeout(this.timer);
    const sequence = ++this.viewSequence;
    if (this.batch?.import_id !== id) {
      this.renderSignature = null;
      this.message('正在加载导入记录…');
    }
    let b;
    try { b = await this.api('/'+encodeURIComponent(id)); }
    catch (error) {
      if (sequence !== this.viewSequence) return;
      if (error.code !== 'IMPORT_NOT_FOUND') throw error;
      this.batch = null;
      this.renderSignature = null;
      this.reviewContainer = null;
      sessionStorage.removeItem('knowledge-import-id');
      const root = this.el('ki-content'); root.replaceChildren();
      this.message('该导入记录已删除或重置，请重新上传资料，或查看其他导入记录。');
      this.button('查看导入记录',()=>this.history(),root);
      return;
    }
    if (sequence !== this.viewSequence) return;
    const changed = this.batch?.import_id !== id;
    if (changed) { this.offset=0; this.reviewFilters=null; this.reviewOpen=false; }
    const sig = this.batchSignature(b);
    if (!changed && sig === this.renderSignature && !['needs_review', 'awaiting_configuration'].includes(b.status) && !(this.reviewOpen && b.status === 'failed')) {
      this.batch = b; this.delay = 2000;
      this.message(`${this.statuses[b.status]} · 版本 ${b.version} · 尝试 ${b.attempt}${b.error ? ' · '+b.error.message : ''}`);
      this.schedule();
      return;
    }
    this.renderSignature = sig;
    this.reviewContainer = null;
    this.batch = b; this.delay = 2000; sessionStorage.setItem('knowledge-import-id',id);
    this.message(`${this.statuses[b.status]} · 版本 ${b.version} · 尝试 ${b.attempt}${b.error ? ' · '+b.error.message : ''}`);
    const root = this.el('ki-content'); root.replaceChildren();
    const heading = this.node('h3',`当前批次：${this.batchLabel(b)}`,root); heading.tabIndex=-1;
    if (changed) heading.focus();
    this.button('返回导入记录',()=>this.history(),root);
    if (b.cleanup_pending) {
      this.node('p','部分导入资料尚未清理完成。请关闭占用文件的程序后重试清理。',root);
      this.cacheActions(root); return;
    }
    if (b.status === 'cleared' || b.checkpoints_removed) {
      this.node('p','此批次的原件、分块和复核记录已清理，仅保留历史摘要。如需导入，请重新上传。',root); return;
    }
    if (b.reanalysis_of) this.node('p','已复用原件创建新批次。点击“开始导入”后按当前规则重新解析、分块和分类；原批次的人工修改仍保留。',root);
    if (b.status === 'awaiting_configuration') this.configuration(root);
    else {
      for (const d of b.documents) this.node('p',`${d.name} · ${d.configuration?.classification_mode === 'manual' ? '应用指定分类' : '自动分类'} · ${this.categories[d.configuration?.category] || '未指定类别'} / ${this.sides[d.configuration?.side] || '未指定阵营'} · ${d.chunk_count} 块${d.error ? ' · '+d.error.message : ''}`,root);
      for (const d of b.documents) if (d.chunk_packing?.completed) this.node('p',`${d.name}：短块合并 ${d.chunk_packing.before_chunks} → ${d.chunk_packing.after_chunks} 块，平均 ${d.chunk_packing.after_average_tokens} token/块`,root);
      if (b.build_metrics) {
        const m=b.build_metrics;
        this.node('p',`本次建图：模型回调 ${m.llm_callback_calls} 次 · 已完成抽取复用 ${m.chunk_extractions_reused || 0} 块 · 耗时 ${(m.duration_ms/1000).toFixed(1)} 秒 · LLM token ${m.llm_token_usage?.total_tokens ?? '未知（供应商未完整返回用量）'}`,root);
        this.node('p',`建图向量缓存命中 ${m.embedding_cache_hits || 0} 份输入 · 新提交 ${m.embedding_texts_submitted || 0} 份输入（含实体、关系）`,root);
      }
      for (const d of b.documents) for (const match of d.content_matches || []) this.node('p',`${d.name} 与 ${match.name} 的规范化正文一致，请核对是否为同一资料的不同表示；仍保留两个来源。`,root);
      const counts=b.review_summary;
      if (counts?.total) this.node('p',`共 ${counts.total} 块：分类已确认 ${counts.accepted} · 需要人工复核 ${counts.needs_review} · 尚未自动分类 ${counts.awaiting_classification} · 已排除 ${counts.excluded}`,root);
      if (counts?.awaiting_classification && ['failed','needs_review'].includes(b.status)) this.node('p','尚未自动分类的块不计入人工复核。请继续自动处理；若处理规则已变化，请用当前规则重新分析。',root);
      if (['failed','cancelled'].includes(b.status)) {
        this.node('p',`恢复阶段：${b.resume_stage}；保留至 ${b.recoverable_until}。${b.resume_reason || '恢复整个原批次，保留人工修改。'}`,root);
        if (b.can_resume) this.button('继续自动处理',()=>this.command('retry'),root);
        else this.node('p','旧检查点无法续接，可用当前规则重新分析原件。',root);
        if (b.resume_reason==='期间已有新版本发布，需要基于最新版本重新构建') this.button('在最新版本上重新构建（复用冻结块）',()=>this.command('rebuild'),root);
        if (b.status==='failed' && !b.revision && b.documents.some(d=>d.chunk_count)) this.button('查看分块与复核状态',async()=>{this.reviewOpen=true;await this.load(id);},root);
        if (b.status === 'failed' && b.documents.some(d=>d.error) && b.documents.some(d=>!d.error && d.chunk_count)) {
          const excluded=[];
          for (const d of b.documents.filter(d=>d.error)) { const label=this.node('label',undefined,root), cb=this.node('input',undefined,label); cb.type='checkbox'; label.append(document.createTextNode(` 明确排除失败文件 ${d.name}`)); excluded.push({d,cb}); }
          this.button('排除已选文件并继续',()=>this.command('continue',{excluded_documents:excluded.filter(x=>x.cb.checked).map(x=>x.d.document_id)}),root);
        }
      }
      if (b.status === 'needs_review' || (this.reviewOpen && b.status === 'failed')) await this.review(root);
      if (b.status === 'succeeded') { this.node('p',`完整版本：${b.revision}；接受 ${b.documents.reduce((n,d)=>n+d.accepted_chunks,0)} 块，排除 ${b.documents.reduce((n,d)=>n+d.excluded_chunks,0)} 块。不同来源保留独立位置。`,root); this.button('查看新库',()=>this.viewGraph(),root); }
      if (!['succeeded','failed','cancelled','publishing'].includes(b.status)) this.button('取消导入',()=>this.command('cancel'),root);
    }
    this.cacheActions(root);
    this.schedule();
  },
  cacheActions(root) {
    const b=this.batch;
    if (!['awaiting_configuration','needs_review','failed','cancelled'].includes(b.status)) return;
    if (!b.cleanup_pending && !b.checkpoints_removed) this.button('用当前规则重新分析',async()=>{
      const token=`knowledge-reanalyze-${b.import_id}-${b.version}`;
      let request_id=sessionStorage.getItem(token);
      if (!request_id) { request_id=crypto.randomUUID(); sessionStorage.setItem(token,request_id); }
      const fresh=await this.api(`/${b.import_id}/reanalyze`,'POST',{expected_version:b.version,request_id});
      await this.load(fresh.import_id);
    },root);
    this.button(b.cleanup_pending ? '重试清理导入资料' : '清理此批次导入资料',async()=>{
      if (!confirm('将删除此未发布批次的上传原件、分块、自动分类及人工复核记录，仅保留历史摘要。已发布知识不会删除。清理后需重新上传才能导入。确定清理？')) return;
      try { await this.command('clear-cache'); }
      catch (error) { await this.load(b.import_id); throw error; }
    },root);
  },
  configuration(root) {
    const configs = [];
    for (const d of this.batch.documents) {
      const section = this.node('div',undefined,root); section.className='ki-document'; this.node('strong',d.name,section);
      const fields = this.node('div',undefined,section); fields.className='ki-config';
      const mode = this.select({auto:'规则与语义联合分类',manual:'整份指定分类'},d.configuration?.classification_mode || 'auto','分类方式 '+d.name,fields);
      const cat = this.select(this.categories,d.configuration?.category,'缺省类别（必填） '+d.name,fields), side = this.select(this.sides,d.configuration?.side,'缺省阵营（必填） '+d.name,fields);
      cat.options[0].text = '缺省类别（必填）'; side.options[0].text = '缺省阵营（必填）';
      cat.required = side.required = true;
      const update = () => { cat.hidden = side.hidden = false; };
      mode.onchange=update; update();
      this.node('small','两种模式均须指定一个类别和一个阵营。自动模式结合规则与向量语义逐块判断，无法确定的字段分别使用缺省值；向量不可用时降级规则分类。分类前完成最终分块，分类后不再合并，正文向量在建图时复用。整份指定模式所有块继承所选分类；混合资料建议勾选全部先预览。',section);
      configs.push({d,mode,cat,side,update});
      if (d.existing_matches.length) this.node('p','同文件的其他导入批次如下。点击查看会切换当前批次，各批次的分块和分类结果独立保存。',section);
      const matches = this.node('div',undefined,section); matches.className='ki-history-list';
      for (const match of d.existing_matches) this.button(`历史记录：${this.batchLabel(match)} · ${this.statuses[match.status]}${match.processing_compatible === false ? '（旧处理规则）' : ''} · 查看`,()=>this.load(match.import_id),matches);
    }
    this.button('将第一个文件的设置应用全部',async()=>{ for (const c of configs.slice(1)) { c.mode.value=configs[0].mode.value; c.update(); c.cat.value=configs[0].cat.value; c.side.value=configs[0].side.value; } },root);
    const label = this.node('label',undefined,root); const preview=this.node('input',undefined,label); preview.type='checkbox'; preview.checked=!!this.batch.preview_before_build; label.append(document.createTextNode(' 全部先预览'));
    this.button('开始导入',async()=>{ const docs = configs.map(c=>{ if (!c.mode.value || !c.cat.value || !c.side.value) { (!c.cat.value ? c.cat : c.side).focus(); throw new Error('请为每个文件指定缺省类别和缺省阵营'); } return {document_id:c.d.document_id,classification_mode:c.mode.value,category:c.cat.value,side:c.side.value}; }); await this.command('start',{documents:docs,preview_before_build:preview.checked}); },root);
  },
  async command(action, extra={}) { await this.api(`/${this.batch.import_id}/${action}`,'POST',{expected_version:this.batch.version,...extra}); await this.load(this.batch.import_id); },
  async review(root) {
    if (!this.reviewFilters) {
      const counts=this.batch.review_summary || {};
      this.reviewFilters={review_state:counts.needs_review ? 'needs_review' : counts.awaiting_classification ? 'awaiting_classification' : ''};
    }
    const filters=this.reviewFilters, form=this.node('form',undefined,root);
    const doc=this.select(Object.fromEntries(this.batch.documents.map(d=>[d.document_id,d.name])),filters.document_id,'筛选文件',form);
    doc.options[0].text='全部文件';
    const catFilter=this.select(this.categories,filters.category,'筛选类别',form), sideFilter=this.select(this.sides,filters.side,'筛选阵营',form);
    catFilter.options[0].text='全部类别'; sideFilter.options[0].text='全部阵营';
    const q=this.node('input',undefined,form); q.placeholder='标题、页码、正文或原因'; q.setAttribute('aria-label','查找复核块'); q.value=filters.q || '';
    const state=this.select(this.reviewStates,filters.review_state,'筛选复核状态',form); state.options[0].text='全部分块';
    this.node('button','筛选',form);
    this.reviewContainer = this.node('div', undefined, root);
    form.onsubmit=e=>{e.preventDefault();this.reviewFilters={document_id:doc.value,category:catFilter.value,side:sideFilter.value,q:q.value,review_state:state.value};this.offset=0;this.run(()=>this.loadReviewChunks());};
    await this.loadReviewChunks();
  },
  async loadReviewChunks(target = this.reviewContainer) {
    if (!target || !this.batch) return;
    const sequence = this.viewSequence;
    const filters = this.reviewFilters || {};
    const query=Object.fromEntries(Object.entries(filters).filter(([,value])=>value));
    const data = await this.api(`/${this.batch.import_id}/chunks?${new URLSearchParams({offset:this.offset,limit:50,include_content:true,...query})}`);
    if (sequence !== this.viewSequence) return;
    const stage = document.createElement('div');
    this.node('p',`符合筛选的分块：${data.total}。正文完整显示，长块可在正文框内滚动。`,stage);
    const wrap=this.node('div',undefined,stage); wrap.className='ki-table-wrap';
    const table=document.createElement('table');
    const head=this.node('tr',undefined,table);
    for (const t of ['来源与完整正文','类别','阵营','排除','确认修改']) this.node('th',t,head);
    const edits=[];
    for (const c of data.items) {
      const row=this.node('tr',undefined,table), cell=this.node('td',undefined,row);
      this.node('strong',c.name,cell); this.node('p',JSON.stringify(c.location),cell);
      this.node('small',`${this.reviewStates[c.review_state]} · 完整正文 ${c.content_characters} 字符`,cell);
      this.node('pre',c.content,cell);
      this.node('p',c.reason || (c.review_state==='awaiting_classification' ? '自动分类尚未完成，建议重试自动处理。' : ''),cell);
      if (Number.isFinite(c.category_score) || Number.isFinite(c.side_score)) {
        this.node('small',`分类得分：类别 ${Number.isFinite(c.category_score) ? c.category_score.toFixed(3) : '未知'} / 阵营 ${Number.isFinite(c.side_score) ? c.side_score.toFixed(3) : '未知'}。得分不是正确概率；缺省字段：${(c.defaulted_fields || []).join('、') || '无'}`,cell);
      }
      if (c.classification_evidence?.mode === 'hybrid') {
        const details=this.node('details',undefined,cell);
        this.node('summary','规则与语义判断依据',details);
        let rendered=false;
        const renderEvidence=()=>{
          if (rendered) return;
          rendered=true;
          for (const [field,title,labels] of [['category','类别',this.categories],['side','阵营',this.sides]]) {
            const evidence=c.classification_evidence[field];
            if (!evidence) continue;
            const constraint={country:'明确国家归属',shared:'明确通用标记',role:'红蓝角色',mixed:'主体混合',none:'缺少主体证据'}[evidence.constraint];
            this.node('p',`${title}：规则判断 ${labels[evidence.rule] || '未确定'}；${evidence.accepted ? '采用自动判断' : '使用文件缺省值'}${evidence.overrode_rule ? '，语义证据覆盖规则' : ''}${constraint ? '；'+constraint : ''}`,details);
            for (const [label,score] of Object.entries(evidence.scores || {})) {
              this.node('p',`${labels[label]}：规则分 ${evidence.rule_scores?.[label] || 0}，相似度 ${evidence.similarities[label].toFixed(3)}，融合得分 ${score.toFixed(3)}`,details);
            }
          }
        };
        details.ontoggle=()=>{ if (details.open !== false) renderEvidence(); };
      }
      const cat=this.select(this.categories,c.category,'块类别',this.node('td',undefined,row)), side=this.select(this.sides,c.side,'块阵营',this.node('td',undefined,row));
      const excluded=this.node('input',undefined,this.node('td',undefined,row)); excluded.type='checkbox'; excluded.checked=c.excluded; excluded.setAttribute('aria-label','排除此块');
      const confirmed=this.node('input',undefined,this.node('td',undefined,row)); confirmed.type='checkbox'; confirmed.setAttribute('aria-label','确认此块分类或排除');
      cat.onchange=side.onchange=excluded.onchange=()=>{confirmed.checked=true;};
      edits.push({c,cat,side,excluded,confirmed});
    }
    wrap.append(table);
    if (edits.length) {
      this.button('将首块设置应用本页',async()=>{ for (const e of edits) {e.cat.value=edits[0].cat.value;e.side.value=edits[0].side.value;e.excluded.checked=edits[0].excluded.checked;e.confirmed.checked=true;} },stage);
      this.button('确认本页已有分类',async()=>{ for (const e of edits) if (e.cat.value && e.side.value) e.confirmed.checked=true; },stage);
      this.button('保存已确认的复核',async()=>{
        const selected=edits.filter(e=>e.confirmed.checked);
        if (!selected.length) throw new Error('请先勾选确认，或调整需要修改的块');
        if (selected.some(e=>!e.excluded.checked && (!e.cat.value || !e.side.value))) throw new Error('请为已确认且未排除的块选择类别和阵营');
        await this.api(`/${this.batch.import_id}/chunks`,'PATCH',{expected_version:this.batch.version,edits:selected.map(e=>({chunk_id:e.c.chunk_id,category:e.cat.value||null,side:e.side.value||null,excluded:e.excluded.checked}))}); await this.load(this.batch.import_id);
      },stage);
    }
    if (this.offset) this.button('上一页',async()=>{this.offset=Math.max(0,this.offset-50);await this.loadReviewChunks();},stage);
    if (this.offset+50<data.total) this.button('下一页',async()=>{this.offset+=50;await this.loadReviewChunks();},stage);
    const partial=[];
    for (const d of this.batch.documents) if (d.issues.some(i=>i.requires_acceptance)) { const label=this.node('label',undefined,stage); const cb=this.node('input',undefined,label); cb.type='checkbox'; label.append(document.createTextNode(` 接受 ${d.name} 仅导入可提取部分：${JSON.stringify(d.issues)}`)); partial.push({d,cb}); }
    if (!data.review_summary?.awaiting_classification) this.button('继续导入',()=>this.command('continue',{accept_partial_documents:partial.filter(x=>x.cb.checked).map(x=>x.d.document_id)}),stage);
    target.replaceChildren(...stage.children);
  },
  async viewGraph() { KnowledgeGraphApp.source=null; await KnowledgeGraphApp.show(); const s=this.el('kg-source'); s.value='unified'; KnowledgeGraphApp.selectSource('unified'); }
};
document.addEventListener('DOMContentLoaded',()=>KnowledgeImportApp.init());
