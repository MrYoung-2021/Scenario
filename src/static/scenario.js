const API = '';
const STEP_ORDER = ['background', 'formation', 'task', 'final'];
const STEP_NAMES = {
  background: '背景与环境',
  formation: '兵力编成',
  task: '战术与任务',
  final: '完整定稿',
};
const STATUS_NAMES = {
  empty: '未开始',
  draft: '待生成',
  generating: '生成中',
  generated: '待确认',
  confirmed: '已确认',
  stale: '需重生成',
  failed: '生成失败',
};
const SCENARIO_STATUS_NAMES = {active: '进行中', finalized: '已定稿'};
const DEFAULT_OPTIONS = {
  terrain_types: ['海岛', '沿海', '城市', '山地', '高原', '平原', '丘陵', '森林', '荒漠', '河网', '湖泊'].map((value) => ({value, label: value, builtin: true})),
  seasons: ['春', '夏', '秋', '冬', '雨季', '旱季'],
  operation_contexts: ['演训', '危机', '对抗', '其他'],
  scenario_scales: ['战区/战役', '师旅级', '营级及以下', '自定义'],
  branches: ['陆军', '海军', '空军', '火箭军', '无人系统', '电子对抗', '后勤保障'],
  red_branches: ['陆军', '海军', '空军', '火箭军', '无人系统', '电子对抗', '后勤保障'],
  blue_branches: ['陆军', '海军', '空军', '海军陆战队', '太空军', '无人系统', '电子对抗', '后勤保障'],
  echelons: ['班', '排', '连', '营', '团', '旅', '师', '军', '战区'],
  weapon_categories: [],
  red_weapon_categories: [],
  blue_weapon_categories: [],
};
let scenarioOptions = {...DEFAULT_OPTIONS};
let streamBuffer = '';
let streamSources = [];
let generationStream = null;
let markdownTimer = null;

const ERROR_MESSAGES = {
  INVALID_STEP_INPUT: '输入内容不符合要求，请检查必填项和长度限制',
  PREREQUISITE_NOT_CONFIRMED: '请先确认前置步骤',
  STEP_INPUT_REQUIRED: '请先保存当前步骤输入',
  GENERATION_IN_PROGRESS: '当前步骤正在生成，请稍候',
  GENERATION_FAILED: '生成失败，请稍后重试',
  INVALID_MISSION_BRIEF: '任务概述需为 1 至 2,000 个字符',
  BRIEF_VERSION_CONFLICT: '任务概述版本已变化，请刷新后重试',
  DRAFT_VERSION_CONFLICT: '草稿版本已变化，请刷新后重试',
  REQUEST_ID_CONFLICT: '请求标识已用于不同操作，请重试',
  ANALYSIS_ALREADY_APPLIED: '该分析结果已经应用，请重新分析后再修改',
  INVALID_DRAFT_INPUT: '草稿内容不符合字段要求',
  UNCOMMITTED_DRAFT: '存在未正式保存的步骤草稿',
  ANALYSIS_IN_PROGRESS: '任务概述仍在分析中，请稍候',
  BRIEF_ANALYSIS_FAILED: '任务概述分析结果无效，请重试',
  BRIEF_ANALYSIS_UNAVAILABLE: '任务概述分析模型暂不可用，可直接填写',
  BRIEF_ANALYSIS_TIMEOUT: '任务概述分析超时，请重试',
  VERSION_CONFLICT: '内容版本已变化，请刷新后重试',
  LOCATION_SERVICE_UNAVAILABLE: '地点服务暂时不可用',
  LOCATION_PROFILE_UNAVAILABLE: '典型地理气象资料暂时不可用，可继续手动设置气象',
};
const FIELD_LABELS = {
  'background.location_mode': '地点模式', 'background.location_query': '地点搜索词',
  'background.location': '已选地点', 'background.terrain_types': '地理类型',
  'background.custom_terrain_types': '自定义地理类型', 'background.season': '季节',
  'background.weather_mode': '气象模式', 'background.weather': '气象条件',
  'background.weather.temperature': '温度范围', 'background.weather.precipitation': '降水',
  'background.weather.wind': '风况', 'background.weather.visibility': '能见度',
  'background.weather.special': '特殊天气', 'background.time_condition': '时间条件',
  'background.operation_context': '行动背景', 'background.custom_requirements': '背景其他要求',
  'formation.scenario_scale': '想定规模', 'formation.red.branches': '红方军兵种',
  'formation.red.echelon': '红方层级', 'formation.blue.branches': '蓝方军兵种',
  'formation.blue.echelon': '蓝方层级', 'task.red_objective': '红方目标',
  'task.red_objective.custom': '红方自定义目标', 'task.blue_objective': '蓝方目标',
  'task.blue_objective.custom': '蓝方自定义目标', 'task.tactics': '战役或战术战法',
  'task.trigger_conditions': '触发条件', 'task.termination_conditions': '终止条件',
  'task.coordination_focus': '协同重点', 'task.constraints': '限制条件',
};

const App = {
  scenarios: [],
  current: null,
  step: 'background',
  view: 'steps',
  generating: false,
  page: 'workspace',
  missionBrief: null,
  briefAnalysis: null,
  briefApplyRequestId: null,
  briefBusy: false,
  drafts: {},
  draftRuntime: {},
  scenarioRequestId: 0,
  locationSearch: {
    query: '',
    selected: null,
    candidates: [],
    state: 'idle',
    message: '',
    profile: null,
    profileState: 'idle',
    timer: null,
    controller: null,
    requestId: 0,
  },
  recommendations: {state: 'idle', data: null, scenarioId: null, message: '', requestId: 0},
  weaponModal: {side: null},
  projectFilter: '',
  healthTimer: null,

  async init() {
    this.bind();
    await Promise.all([this.checkHealth(), this.loadOptions()]);
    await this.loadScenarios();
    await KnowledgeApp.init();
    if (!this.healthTimer && typeof setInterval === 'function') {
      this.healthTimer = setInterval(() => this.checkHealth(), 30000);
    }
  },

  bind() {
    CitationUI.init();
    document.querySelectorAll('.top-tab').forEach((button) => {
      button.addEventListener('click', () => this.switchPage(button.dataset.page));
    });
    document.getElementById('new-project').addEventListener('click', () => this.openModal('project-modal'));
    document.getElementById('empty-new-project').addEventListener('click', () => this.openModal('project-modal'));
    document.getElementById('empty-create').addEventListener('click', () => this.openModal('project-modal'));
    document.getElementById('create-project').addEventListener('click', () => this.createScenario());
    document.getElementById('delete-current').addEventListener('click', () => this.openModal('delete-modal'));
    document.getElementById('confirm-delete').addEventListener('click', () => this.deleteCurrent());
    document.getElementById('open-mission-brief').addEventListener('click', () => this.openMissionBrief());
    document.getElementById('mission-brief-text').addEventListener('input', () => {
      updateMissionBriefCounter();
      updateSkipMissionBriefLabel();
    });
    document.getElementById('mission-brief-text').addEventListener('keydown', (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
        event.preventDefault();
        this.analyzeMissionBrief();
      }
    });
    document.getElementById('analyze-mission-brief').addEventListener('click', () => this.analyzeMissionBrief());
    document.getElementById('skip-mission-brief').addEventListener('click', () => this.skipMissionBrief());
    document.getElementById('save-draft').addEventListener('click', () => this.saveDraft(this.step, true));
    document.getElementById('save-input').addEventListener('click', () => this.saveInput());
    document.getElementById('generate-step').addEventListener('click', () => this.generate('generate'));
    document.getElementById('confirm-step').addEventListener('click', () => this.confirm());
    document.getElementById('revise-step').addEventListener('click', () => this.openModal('revision-modal'));
    document.getElementById('submit-revision').addEventListener('click', () => this.submitRevision());
    document.getElementById('revision-text').addEventListener('keydown', (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
        event.preventDefault();
        this.submitRevision();
      }
    });
    document.getElementById('confirm-weapon-selection').addEventListener('click', confirmWeaponSelection);
    document.getElementById('project-title').addEventListener('keydown', (event) => {
      if (event.key === 'Enter') this.createScenario();
    });
    document.getElementById('project-search')?.addEventListener('input', (event) => {
      this.projectFilter = event.target.value.trim().toLowerCase();
      renderProjectList(this.scenarios, this.current?.id);
    });
    document.getElementById('copy-result')?.addEventListener('click', copyResultToClipboard);
    document.querySelectorAll('[data-close-modal]').forEach((button) => {
      button.addEventListener('click', () => button.closest('.modal').classList.add('hidden'));
    });
    document.querySelectorAll('.modal').forEach((modal) => {
      modal.addEventListener('click', (event) => {
        if (event.target === modal) modal.classList.add('hidden');
      });
    });
    document.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape') return;
      const drawer = document.getElementById('citation-drawer');
      if (drawer && !drawer.classList.contains('hidden')) return;
      const openModals = [...document.querySelectorAll('.modal:not(.hidden)')];
      if (openModals.length) {
        event.preventDefault();
        openModals[openModals.length - 1].classList.add('hidden');
      }
    });
  },

  async checkHealth() {
    const status = document.getElementById('health-status');
    try {
      const response = await fetch(`${API}/api/health`);
      if (!response.ok) throw new Error();
      if (status) status.innerHTML = '<span class="status-dot"></span>服务在线';
    } catch {
      if (status) status.innerHTML = '<span class="status-dot offline"></span>服务不可用';
    }
  },

  async loadOptions() {
    try {
      const response = await fetch(`${API}/api/scenario-options`);
      if (!response.ok) throw new Error();
      const loaded = await response.json();
      scenarioOptions = {...DEFAULT_OPTIONS, ...loaded};
      scenarioOptions.terrain_types = (scenarioOptions.terrain_types || []).map((item) => (
        typeof item === 'string' ? {value: item, label: item, builtin: true} : item
      ));
    } catch {
      scenarioOptions = {...DEFAULT_OPTIONS};
    }
  },

  async loadScenarios(selectId = null) {
    try {
      const response = await fetch(`${API}/api/scenarios`);
      if (!response.ok) throw new Error();
      this.scenarios = await response.json();
    } catch {
      this.scenarios = [];
      toast('项目列表加载失败', 'error');
    }
    renderProjectList(this.scenarios, selectId || this.current?.id);
    document.getElementById('project-empty').classList.toggle('hidden', this.scenarios.length > 0);
    if (this.scenarios.length === 0) {
      this.current = null;
      showEmptyWorkspace();
      return;
    }
    const id = selectId || this.current?.id || this.scenarios[0].id;
    await this.selectScenario(id);
  },

  async selectScenario(id) {
    if (this.current && this.current.id !== id && !(await this.flushDraft(this.step, {notify: false}))) {
      toast('当前草稿尚未保存，请重试后再切换项目', 'error');
      return;
    }
    const requestId = ++this.scenarioRequestId;
    CitationUI.close();
    try {
      const response = await fetch(`${API}/api/scenarios/${encodeURIComponent(id)}`);
      if (!response.ok) throw new Error();
      const current = await response.json();
      if (requestId !== this.scenarioRequestId) return;
      this.current = current;
    } catch {
      if (requestId !== this.scenarioRequestId) return;
      toast('项目读取失败', 'error');
      return;
    }
    this.missionBrief = this.current.mission_brief;
    this.briefAnalysis = null;
    this.briefApplyRequestId = null;
    this.drafts = this.current.input_drafts || {};
    this.recommendations = {state: 'idle', data: null, scenarioId: id, message: '', requestId: this.recommendations.requestId + 1};
    this.resetDraftRuntime();
    renderProjectList(this.scenarios, id);
    showScenarioWorkspace();
    const available = this.current.steps
      .filter((item) => item.status !== 'empty' || Object.keys(item.input || {}).length)
      .map((item) => item.step_type);
    if (!available.includes(this.step)) this.step = this.current.current_step || 'background';
    this.view = this.missionBrief
      && this.missionBrief.status === 'editing'
      && !this.missionBrief.last_applied_analysis_id
      ? 'brief'
      : 'steps';
    renderWorkspace();
  },

  switchPage(page) {
    CitationUI.close();
    this.page = page;
    document.querySelectorAll('.top-tab').forEach((button) => {
      button.classList.toggle('active', button.dataset.page === page);
    });
    document.getElementById('workspace-page').classList.toggle('hidden', page !== 'workspace');
    document.getElementById('knowledge-page').classList.toggle('hidden', page !== 'knowledge');
    document.getElementById('knowledge-graph-page').classList.toggle('hidden', page !== 'knowledge-graph');
    if (page === 'knowledge-graph') KnowledgeGraphApp.show();
    else KnowledgeGraphApp.hide();
    if (page === 'knowledge') KnowledgeApp.loadBases();
  },

  openModal(id) {
    const modal = document.getElementById(id);
    modal.classList.remove('hidden');
    const field = modal.querySelector('input, textarea, select');
    if (field) setTimeout(() => field.focus(), 0);
  },

  async createScenario() {
    const title = document.getElementById('project-title').value.trim();
    if (!title) {
      toast('请输入项目名称', 'error');
      return;
    }
    const button = document.getElementById('create-project');
    if (button) button.disabled = true;
    try {
      const response = await fetch(`${API}/api/scenarios`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({title, start_with_brief: true}),
      });
      if (!response.ok) throw new Error();
      const scenario = await response.json();
      document.getElementById('project-modal').classList.add('hidden');
      document.getElementById('project-title').value = '';
      this.step = 'background';
      this.view = 'brief';
      await this.loadScenarios(scenario.id);
      toast('项目已创建', 'success');
    } catch {
      toast('项目创建失败', 'error');
    } finally {
      if (button) button.disabled = false;
    }
  },

  async deleteCurrent() {
    if (!this.current) return;
    const button = document.getElementById('confirm-delete');
    if (button) button.disabled = true;
    try {
      const response = await fetch(`${API}/api/scenarios/${encodeURIComponent(this.current.id)}`, {method: 'DELETE'});
      if (!response.ok) throw new Error();
      document.getElementById('delete-modal').classList.add('hidden');
      this.current = null;
      await this.loadScenarios();
      toast('项目已删除', 'success');
    } catch {
      toast('项目删除失败', 'error');
    } finally {
      if (button) button.disabled = false;
    }
  },

  resetDraftRuntime() {
    Object.values(this.draftRuntime).forEach((state) => {
      if (state.timer) clearTimeout(state.timer);
    });
    this.draftRuntime = Object.fromEntries(STEP_ORDER.slice(0, 3).map((step) => [step, {
      timer: null,
      chain: Promise.resolve(true),
      changed: false,
      saving: false,
      status: '',
    }]));
  },

  async openMissionBrief() {
    if (!this.current || this.generating) return;
    if (this.view === 'brief') {
      this.view = 'steps';
      renderWorkspace();
      return;
    }
    if (!(await this.flushDraft(this.step))) return;
    this.view = 'brief';
    renderWorkspace();
    await this.loadMissionBriefState();
  },

  async loadMissionBriefState() {
    if (!this.current) return;
    const scenarioId = this.current.id;
    try {
      const response = await fetch(`${API}/api/scenarios/${encodeURIComponent(scenarioId)}/mission-brief`);
      const body = await response.json();
      if (!response.ok) throw new Error(localizedError(body, '任务概述读取失败'));
      if (this.current?.id !== scenarioId) return;
      this.missionBrief = body.mission_brief;
      this.drafts = body.drafts || this.drafts;
      this.current.input_drafts = this.drafts;
      const successfulRecord = body.latest_successful_analysis;
      const successful = successfulRecord?.brief_revision === body.mission_brief?.revision
        ? successfulRecord.result
        : null;
      this.briefAnalysis = successful ? {...successful, preview: body.preview, auto_apply_allowed: false} : null;
      renderWorkspace();
      if (body.latest_analysis?.status === 'running') showBriefMessage('任务概述仍在分析中，可稍后刷新查看结果。');
      else if (body.latest_analysis?.status === 'failed') showBriefMessage(ERROR_MESSAGES[body.latest_analysis.error_code] || body.latest_analysis.error_message || '上次分析失败，请重试。', true);
    } catch (error) {
      if (this.current?.id === scenarioId) showBriefMessage(error.message, true);
    }
  },

  async saveMissionBrief(status, textOverride = null) {
    if (!this.current) return null;
    const field = document.getElementById('mission-brief-text');
    const text = String(textOverride ?? field?.value ?? '').trim();
    if (status === 'editing' && !text) {
      showBriefMessage('请输入任务概述', true);
      field?.focus();
      return null;
    }
    if (text.length > 2000) {
      showBriefMessage('任务概述不能超过 2,000 个字符', true);
      return null;
    }
    const current = this.missionBrief;
    if (current && current.text === text && current.status === status) return current;
    const response = await fetch(`${API}/api/scenarios/${encodeURIComponent(this.current.id)}/mission-brief`, {
      method: 'PUT',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text, base_revision: current?.revision || 0, status}),
    });
    const body = await response.json();
    if (!response.ok) throw new Error(localizedError(body, '任务概述保存失败'));
    this.missionBrief = body;
    this.current.mission_brief = body;
    return body;
  },

  async analyzeMissionBrief() {
    if (!this.current || this.briefBusy) return;
    const scenarioId = this.current.id;
    const briefText = document.getElementById('mission-brief-text')?.value || '';
    this.briefBusy = true;
    this.briefAnalysis = null;
    renderMissionBrief();
    try {
      const brief = await this.saveMissionBrief('editing', briefText);
      if (!brief) return;
      showBriefMessage('正在分析任务概述并核对字段…');
      const response = await fetch(`${API}/api/scenarios/${encodeURIComponent(scenarioId)}/mission-brief/analyze`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          request_id: requestId('brief-analysis'),
          brief_revision: brief.revision,
        }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(localizedError(body, '任务概述分析失败'));
      if (this.current?.id !== scenarioId) return;
      this.briefAnalysis = body;
      this.briefApplyRequestId = requestId('brief-apply');
      if (body.auto_apply_allowed) {
        await this.applyMissionBrief(true);
      } else {
        showBriefMessage('分析完成，请核对差异后应用预填变更。');
      }
    } catch (error) {
      if (this.current?.id === scenarioId) showBriefMessage(error.message, true);
    } finally {
      this.briefBusy = false;
      if (this.current?.id === scenarioId) renderMissionBrief();
    }
  },

  async applyMissionBrief(autoApply = false) {
    if (!this.current || !this.briefAnalysis) return false;
    const scenarioId = this.current.id;
    const analysis = this.briefAnalysis;
    const overridePaths = autoApply ? [] : [...document.querySelectorAll('[data-brief-override]:checked')].map((item) => item.dataset.briefOverride);
    const baseDraftRevisions = Object.fromEntries(STEP_ORDER.slice(0, 3).map((step) => [step, this.drafts[step]?.revision || 0]));
    this.briefBusy = true;
    renderMissionBrief();
    try {
      const response = await fetch(`${API}/api/scenarios/${encodeURIComponent(scenarioId)}/mission-brief/apply`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          analysis_id: analysis.analysis_id,
          brief_revision: analysis.brief_revision,
          base_draft_revisions: baseDraftRevisions,
          request_id: this.briefApplyRequestId || (this.briefApplyRequestId = requestId('brief-apply')),
          override_paths: overridePaths,
        }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(localizedError(body, '预填应用失败'));
      if (this.current?.id !== scenarioId) return false;
      this.drafts = body.drafts || this.drafts;
      this.current.input_drafts = this.drafts;
      this.missionBrief = {
        ...(this.missionBrief || {}),
        status: 'applied',
        last_applied_analysis_id: analysis.analysis_id,
      };
      this.current.mission_brief = this.missionBrief;
      this.resetDraftRuntime();
      this.briefAnalysis = {...analysis, appliedResult: body};
      toast(`已预填 ${body.prefilled_count} 项，请继续补充缺失内容`, 'success');
      if (autoApply) {
        this.view = 'steps';
        this.step = 'background';
        renderWorkspace();
        scrollWorkspaceToTop();
      } else {
        renderMissionBrief();
      }
      return true;
    } catch (error) {
      if (this.current?.id === scenarioId) showBriefMessage(error.message, true);
      return false;
    } finally {
      this.briefBusy = false;
      if (this.current?.id === scenarioId && this.view === 'brief') renderMissionBrief();
    }
  },

  async skipMissionBrief() {
    if (!this.current || this.briefBusy) return;
    const briefText = document.getElementById('mission-brief-text')?.value || '';
    if (
      this.missionBrief?.status === 'applied'
      && (this.missionBrief?.text || '') === briefText.trim()
    ) {
      this.view = 'steps';
      renderWorkspace();
      return;
    }
    this.briefBusy = true;
    renderMissionBrief();
    try {
      await this.saveMissionBrief('skipped', briefText);
      this.view = 'steps';
      this.step = 'background';
      renderWorkspace();
      toast('已跳过分析，可随时返回任务概述', 'success');
    } catch (error) {
      showBriefMessage(error.message, true);
    } finally {
      this.briefBusy = false;
      if (this.view === 'brief') renderMissionBrief();
    }
  },

  captureDraft(step = this.step) {
    if (!this.current || this.view !== 'steps' || step === 'final' || step !== this.step) return;
    const data = readDraftForm(step);
    if (!data) return;
    const auxiliary = {};
    if (step === 'background') {
      const query = data.location_query;
      delete data.location_query;
      if (query) auxiliary.location_query = query;
    }
    const current = this.drafts[step] || {revision: 0, field_sources: {}, user_touched_paths: []};
    this.drafts[step] = {...current, input: data, auxiliary};
    this.current.input_drafts = this.drafts;
  },

  markDraftTouched(path) {
    if (!this.current || this.view !== 'steps' || this.step === 'final') return;
    this.captureDraft(this.step);
    const draft = this.drafts[this.step];
    draft.user_touched_paths = uniqueValues([...(draft.user_touched_paths || []), path]);
    draft.dirty = true;
    const runtime = this.draftRuntime[this.step];
    if (!runtime) return;
    runtime.changed = true;
    runtime.status = '正在保存草稿…';
    if (runtime.timer) clearTimeout(runtime.timer);
    runtime.timer = setTimeout(() => this.saveDraft(this.step), 500);
    renderDraftSaveStatus();
    syncStepDraftUI();
  },

  async saveDraft(step = this.step, manual = false) {
    if (!this.current || step === 'final') return true;
    if (step === this.step) this.captureDraft(step);
    const runtime = this.draftRuntime[step];
    if (!runtime) return true;
    if (runtime.timer) clearTimeout(runtime.timer);
    runtime.timer = null;
    if (!runtime.changed && !manual) return true;
    const scenarioId = this.current.id;
    runtime.chain = runtime.chain.catch(() => false).then(async () => {
      if (this.current?.id !== scenarioId) return false;
      const currentDraft = this.drafts[step];
      const payloadInput = draftInputForApi(step, currentDraft);
      const signature = JSON.stringify(payloadInput);
      const baseRevision = currentDraft?.revision || 0;
      const touchedPaths = [...(currentDraft?.user_touched_paths || [])];
      runtime.changed = false;
      runtime.saving = true;
      runtime.status = '正在保存草稿…';
      renderDraftSaveStatus();
      try {
        const response = await fetch(`${API}/api/scenarios/${encodeURIComponent(scenarioId)}/steps/${step}/draft`, {
          method: 'PUT',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({input: payloadInput, base_revision: baseRevision, touched_paths: touchedPaths}),
        });
        const body = await response.json();
        if (!response.ok) throw new Error(localizedError(body, '草稿保存失败'));
        if (this.current?.id !== scenarioId) return false;
        const latest = this.drafts[step];
        if (JSON.stringify(draftInputForApi(step, latest)) === signature) {
          this.drafts[step] = body;
        } else {
          this.drafts[step] = {
            ...latest,
            revision: body.revision,
            field_sources: body.field_sources,
            base_input_hash: body.base_input_hash,
          };
          runtime.changed = true;
          runtime.timer = setTimeout(() => this.saveDraft(step), 0);
        }
        this.current.input_drafts = this.drafts;
        runtime.status = '草稿已保存';
        if (manual) toast('草稿已保存', 'success');
        return true;
      } catch (error) {
        runtime.changed = true;
        runtime.status = `草稿未保存：${error.message}`;
        if (manual) toast(error.message, 'error');
        return false;
      } finally {
        runtime.saving = false;
        renderDraftSaveStatus();
        if (this.current?.id === scenarioId) syncStepDraftUI();
      }
    });
    return runtime.chain;
  },

  async flushDraft(step = this.step, {notify = true} = {}) {
    if (!this.current || step === 'final') return true;
    const runtime = this.draftRuntime[step];
    if (!runtime) return true;
    if (runtime.timer) {
      clearTimeout(runtime.timer);
      runtime.timer = null;
    }
    if (step === this.step) this.captureDraft(step);
    const ok = await (runtime.changed ? this.saveDraft(step) : runtime.chain);
    if (!ok && notify) {
      toast(runtime.status || '当前草稿尚未保存，请稍后重试', 'error');
    }
    return ok;
  },

  async saveInput({silent = false} = {}) {
    if (!this.current || this.step === 'final') return false;
    if (!(await this.flushDraft(this.step))) return false;
    const data = readForm(this.step);
    if (!data) return false;
    try {
      const response = await fetch(`${API}/api/scenarios/${this.current.id}/steps/${this.step}/input`, {
        method: 'PUT',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({input: data, draft_revision: this.drafts[this.step]?.revision || 0}),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(localizedError(body, '保存失败'));
      this.current = body;
      this.missionBrief = body.mission_brief;
      this.drafts = body.input_drafts || {};
      this.resetDraftRuntime();
      renderWorkspace();
      if (!silent) toast('输入已保存', 'success');
      return true;
    } catch (error) {
      toast(error.message, 'error');
      return false;
    }
  },

  async generate(mode, extra = {}) {
    if (!this.current || this.generating) return;
    const stepBefore = this.step;
    if (stepBefore !== 'final' && !(await this.saveInput({silent: true}))) return;
    const scenarioId = this.current.id;
    const record = this.current.steps.find((item) => item.step_type === stepBefore) || {};
    if (mode === 'generate' && record.current_version) mode = 'regenerate';
    const payload = {
      mode,
      request_id: `${this.current.id}-${stepBefore}-${Date.now()}-${Math.random().toString(16).slice(2)}`,
      ...extra,
    };
    this.generating = true;
    renderWorkspace();
    clearResult();
    generationStream = {scenarioId, step: stepBefore, text: '', sources: [], version: null, done: false};
    const refreshScenario = async () => {
      const refreshed = await fetch(`${API}/api/scenarios/${scenarioId}`);
      if (refreshed.ok) {
        const updated = await refreshed.json();
        if (this.current?.id === scenarioId) {
          this.current = updated;
          this.missionBrief = updated.mission_brief;
          this.drafts = updated.input_drafts || this.drafts;
        }
      }
    };
    try {
      const url = stepBefore === 'final'
        ? `${API}/api/scenarios/${scenarioId}/finalize`
        : `${API}/api/scenarios/${scenarioId}/steps/${stepBefore}/generate`;
      const response = await fetch(url, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload),
      });
      if (!response.ok) {
        const body = await response.json();
        throw new Error(localizedError(body, '生成前置校验失败'));
      }
      await consumeNdjson(response, handleEvent);
      await refreshScenario();
    } catch (error) {
      if (this.current?.id === scenarioId && this.step === stepBefore) showResultError(error.message);
      toast('生成未完成，已有结果已保留', 'error');
      await refreshScenario();
    } finally {
      generationStream = null;
      this.generating = false;
      if (this.current?.id === scenarioId) {
        renderWorkspace();
      } else if (this.current) {
        renderStepper();
        const briefButton = document.getElementById('open-mission-brief');
        if (briefButton) briefButton.disabled = false;
      }
    }
  },

  async confirm() {
    if (!(await this.flushDraft(this.step))) return;
    if (this.drafts[this.step]?.dirty) {
      toast('请先正式保存当前草稿，再确认生成结果', 'error');
      return;
    }
    const record = this.current?.steps.find((item) => item.step_type === this.step);
    if (!record?.current_version) return;
    try {
      const response = await fetch(`${API}/api/scenarios/${this.current.id}/steps/${this.step}/confirm`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({version: record.current_version}),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(localizedError(body, '确认失败'));
      this.current = body;
      this.missionBrief = body.mission_brief;
      this.drafts = body.input_drafts || this.drafts;
      const idx = this.scenarios.findIndex((item) => item.id === body.id);
      if (idx !== -1) {
        this.scenarios[idx] = {...this.scenarios[idx], status: body.status, current_step: body.current_step};
        renderProjectList(this.scenarios, body.id);
      }
      if (this.step !== 'final') this.step = STEP_ORDER[STEP_ORDER.indexOf(this.step) + 1];
      renderWorkspace();
      scrollWorkspaceToTop();
      toast('步骤已确认', 'success');
    } catch (error) {
      toast(error.message, 'error');
    }
  },

  async submitRevision() {
    const instruction = document.getElementById('revision-text').value.trim();
    const record = this.current?.steps.find((item) => item.step_type === this.step);
    if (!instruction || !record?.current_version) {
      toast('请填写修改意见', 'error');
      return;
    }
    document.getElementById('revision-modal').classList.add('hidden');
    document.getElementById('revision-text').value = '';
    await this.generate('revise', {
      base_version: record.current_version,
      revision_instruction: instruction,
    });
  },

  async loadRecommendations(force = false) {
    if (!this.current || this.step !== 'task') return;
    const ready = this.current.steps.slice(0, 2).every((item) => item.status === 'confirmed');
    if (!ready) return;
    const state = this.recommendations;
    if (!force && state.scenarioId === this.current.id && ['loading', 'loaded'].includes(state.state)) return;
    this.captureDraft('task');
    const scenarioId = this.current.id;
    const contextKey = recommendationContextKey(this.current);
    const requestId = state.requestId + 1;
    state.requestId = requestId;
    state.state = 'loading';
    state.scenarioId = scenarioId;
    state.message = '';
    renderFormPreservingTransientInput();
    try {
      const response = await fetch(`${API}/api/scenarios/${encodeURIComponent(this.current.id)}/tactic-recommendations`, {method: 'POST'});
      const body = await response.json();
      if (!response.ok) throw new Error(localizedError(body));
      if (this.current?.id !== scenarioId || state.requestId !== requestId) return;
      if (recommendationContextKey(this.current) !== contextKey) {
        state.data = null;
        state.state = 'failed';
        state.message = '已确认的上游输入发生变化，请重新生成推荐';
        if (this.view === 'steps' && this.step === 'task') {
          this.captureDraft('task');
          renderFormPreservingTransientInput();
        }
        return;
      }
      state.data = body;
      state.state = 'loaded';
    } catch (error) {
      if (this.current?.id !== scenarioId || state.requestId !== requestId) return;
      state.data = null;
      state.state = 'failed';
      state.message = error.message || '推荐加载失败';
    }
    if (this.view === 'steps' && this.step === 'task') {
      this.captureDraft('task');
      renderFormPreservingTransientInput();
    }
  },
};

function renderFormPreservingTransientInput() {
  const form = document.getElementById('step-form');
  const pendingCustomInputs = {};
  let activeSelector = null;
  let selection = null;
  if (form) {
    form.querySelectorAll('.custom-list-control').forEach((control) => {
      const input = control.querySelector('.custom-add-input');
      if (input?.value) pendingCustomInputs[control.dataset.name] = input.value;
    });
    const active = document.activeElement;
    if (active && form.contains(active)) {
      if (active.name) activeSelector = `[name="${CSS.escape(active.name)}"]`;
      else if (active.classList?.contains('custom-add-input')) {
        const name = active.closest('.custom-list-control')?.dataset.name;
        if (name) activeSelector = `.custom-list-control[data-name="${CSS.escape(name)}"] .custom-add-input`;
      }
      if (typeof active.selectionStart === 'number') {
        selection = [active.selectionStart, active.selectionEnd];
      }
    }
  }
  renderForm();
  const updatedForm = document.getElementById('step-form');
  if (!updatedForm) return;
  Object.entries(pendingCustomInputs).forEach(([name, value]) => {
    const input = updatedForm.querySelector(`.custom-list-control[data-name="${CSS.escape(name)}"] .custom-add-input`);
    if (input) input.value = value;
  });
  if (activeSelector) {
    const target = updatedForm.querySelector(activeSelector);
    if (target) {
      target.focus();
      if (selection && typeof target.setSelectionRange === 'function') {
        try { target.setSelectionRange(selection[0], selection[1]); } catch {}
      }
    }
  }
}

function recommendationContextKey(scenario) {
  const steps = Object.fromEntries((scenario?.steps || []).map((item) => [item.step_type, item]));
  return JSON.stringify(['background', 'formation', 'task'].map((step) => {
    const item = steps[step] || {};
    return {
      step,
      status: item.status || null,
      current_version: item.current_version || null,
      confirmed_version: item.confirmed_version || null,
      updated_at: item.updated_at || null,
      input: item.input || {},
    };
  }));
}

function scrollWorkspaceToTop() {
  window.scrollTo({top: 0, left: 0, behavior: 'auto'});
  document.documentElement.scrollTop = 0;
  document.body.scrollTop = 0;
}

function showEmptyWorkspace() {
  document.getElementById('workspace-empty').classList.remove('hidden');
  document.getElementById('scenario-workspace').classList.add('hidden');
}

function showScenarioWorkspace() {
  document.getElementById('workspace-empty').classList.add('hidden');
  document.getElementById('scenario-workspace').classList.remove('hidden');
}

function renderProjectList(items, activeId) {
  const list = document.getElementById('project-list');
  const searchWrap = document.getElementById('project-search-wrap');
  if (searchWrap) searchWrap.classList.toggle('hidden', items.length < 2);
  const query = (App.projectFilter || '').trim();
  const filtered = query
    ? items.filter((scenario) => String(scenario.title || '').toLowerCase().includes(query))
    : items;
  if (items.length > 0 && filtered.length === 0) {
    list.innerHTML = '<div class="muted" style="padding:12px 8px;text-align:center;">未匹配到想定项目</div>';
    return;
  }
  list.innerHTML = filtered.map((scenario) => `
    <button class="project-item ${scenario.id === activeId ? 'active' : ''} ${scenario.status === 'finalized' ? 'is-finalized' : ''}" data-id="${escapeAttr(scenario.id)}">
      <span class="project-item-title">${escapeHtml(scenario.title)}</span>
      <span class="project-item-state">${escapeHtml(SCENARIO_STATUS_NAMES[scenario.status] || '进行中')}</span>
    </button>`).join('');
  list.querySelectorAll('.project-item').forEach((button) => {
    button.addEventListener('click', () => App.selectScenario(button.dataset.id));
  });
}

function renderWorkspace() {
  if (!App.current) return;
  CitationUI.close();
  document.getElementById('scenario-title').textContent = App.current.title;
  const statePill = document.getElementById('scenario-state-pill');
  if (statePill) {
    statePill.textContent = SCENARIO_STATUS_NAMES[App.current.status] || '进行中';
    statePill.className = `state-badge ${App.current.status === 'finalized' ? 'finalized' : ''}`;
  }
  const briefView = App.view === 'brief';
  document.getElementById('mission-brief-panel').classList.toggle('hidden', !briefView);
  document.getElementById('step-workspace').classList.toggle('hidden', briefView);
  const briefBtn = document.getElementById('open-mission-brief');
  briefBtn.classList.toggle('active', briefView);
  briefBtn.disabled = App.generating;
  renderStepper();
  renderGlobalDraftStatus();
  if (briefView) {
    renderMissionBrief();
    return;
  }
  renderSummary();
  renderForm();
  renderResult();
}

function renderStepper() {
  const container = document.getElementById('stepper');
  container.innerHTML = STEP_ORDER.map((step, index) => {
    const record = App.current.steps.find((item) => item.step_type === step) || {};
    const open = index === 0
      || App.current.steps.slice(0, index).every((item) => item.status === 'confirmed')
      || record.status !== 'empty';
    const isActive = App.view === 'steps' && step === App.step;
    const statusClass = `is-${record.status || 'empty'}`;
    return `<button class="step-tab ${isActive ? 'active' : ''} ${statusClass}" data-step="${step}" ${open && !App.generating ? '' : 'disabled'}>
      <span class="step-tab-index">${record.status === 'confirmed' ? '✓' : `0${index + 1}`}</span>
      <span class="step-tab-name">${STEP_NAMES[step]}</span>
      <span class="step-tab-state">${STATUS_NAMES[record.status] || '未开始'}</span>
    </button>`;
  }).join('');
  container.querySelectorAll('.step-tab').forEach((button) => {
    button.addEventListener('click', () => {
      (async () => {
        if (!(await App.flushDraft(App.step))) return;
        App.step = button.dataset.step;
        App.view = 'steps';
        renderWorkspace();
      })();
    });
  });
}

function renderSummary() {
  const confirmed = App.current.steps.filter((item) => item.status === 'confirmed');
  document.getElementById('summary-content').innerHTML = confirmed.length
    ? confirmed.map((item) => `<div class="summary-block">
        <div class="summary-step">${STEP_NAMES[item.step_type]} · V${item.confirmed_version}</div>
        <div class="summary-text">${renderMarkdown(item.current_output || '已确认，暂无摘要')}</div>
      </div>`).join('')
    : '<span class="muted">确认步骤后显示摘要。</span>';
  document.querySelectorAll('#summary-content > .summary-block > .summary-text').forEach((container, index) => {
    CitationUI.decorate(container, confirmed[index].current_sources || []);
  });
}

function renderForm() {
  const record = App.current.steps.find((item) => item.step_type === App.step) || {};
  const draft = App.drafts[App.step];
  const value = draft?.input || record.input || {};
  document.getElementById('step-title').textContent = STEP_NAMES[App.step];
  document.getElementById('step-kicker').textContent = `STEP ${STEP_ORDER.indexOf(App.step) + 1}`;
  const badge = document.getElementById('step-status');
  const draftDirty = Boolean(draft?.dirty || App.draftRuntime[App.step]?.changed);
  badge.textContent = draftDirty ? '有未提交修改' : (STATUS_NAMES[record.status] || '未开始');
  badge.className = `state-badge ${draftDirty ? 'dirty' : (record.status || '')}`;

  const confirmed = App.current.steps.filter((item) => (
    item.status === 'confirmed' && STEP_ORDER.indexOf(item.step_type) < STEP_ORDER.indexOf(App.step)
  ));
  const context = document.getElementById('confirmed-context');
  context.classList.toggle('hidden', !confirmed.length);
  context.innerHTML = confirmed.map((item) => (
    `<section><strong>${STEP_NAMES[item.step_type]}（V${item.confirmed_version}）</strong>${renderMarkdown(item.current_output || '已确认')}</section>`
  )).join('');

  const form = document.getElementById('step-form');
  if (App.step === 'background') {
    syncLocationSearch(draft || {input: value, auxiliary: {}});
    form.innerHTML = backgroundForm(value);
  } else {
    cancelLocationSearch();
    if (App.step === 'formation') form.innerHTML = formationForm(value);
    else if (App.step === 'task') form.innerHTML = taskForm(value);
    else form.innerHTML = '<div class="form-hint">前三个阶段确认后，生成完整定稿。</div>';
  }
  bindDynamicFormControls();
  bindDraftTracking();
  decorateDraftFields(draft);

  document.getElementById('save-draft').disabled = App.generating || App.step === 'final';
  document.getElementById('save-input').disabled = App.generating || App.step === 'final';
  const finalReady = App.current.steps.slice(0, 3).every((item) => item.status === 'confirmed');
  document.getElementById('generate-step').disabled = App.generating || (App.step === 'final' && !finalReady);
  document.getElementById('generate-step').textContent = App.step === 'final'
    ? '生成最终定稿'
    : record.current_version ? '重新生成草案' : '生成草案';
  document.getElementById('confirm-step').disabled = App.generating || draftDirty || record.status !== 'generated' || !record.current_version;
  document.getElementById('revise-step').disabled = App.generating || draftDirty || !record.current_version;
  renderDraftSaveStatus();
}

function renderMissionBrief() {
  if (!App.current || App.view !== 'brief') return;
  const brief = App.missionBrief;
  const field = document.getElementById('mission-brief-text');
  if (document.activeElement !== field) field.value = brief?.text || '';
  updateMissionBriefCounter();
  updateSkipMissionBriefLabel();
  const status = document.getElementById('mission-brief-status');
  const statusNames = {editing: '编辑中', skipped: '已跳过', applied: '已应用'};
  status.textContent = statusNames[brief?.status] || '待填写';
  status.className = `state-badge ${brief?.status === 'applied' ? 'confirmed' : ''}`;
  const analyze = document.getElementById('analyze-mission-brief');
  analyze.textContent = brief?.last_applied_analysis_id ? '重新分析' : '分析并预填';
  analyze.disabled = App.briefBusy;
  document.getElementById('skip-mission-brief').disabled = App.briefBusy;
  field.disabled = App.briefBusy;

  const container = document.getElementById('mission-brief-result');
  const analysis = App.briefAnalysis;
  if (!analysis) {
    container.classList.add('hidden');
    container.innerHTML = '';
    return;
  }
  const fields = flattenClientPrefill(analysis.prefill || {});
  const evidence = new Map((analysis.field_evidence || []).map((item) => [item.path, item]));
  const applied = analysis.appliedResult;
  const missing = applied?.missing_fields || Object.fromEntries(STEP_ORDER.slice(0, 3).map((step) => [step, App.drafts[step]?.missing_fields || []]));
  const preview = analysis.preview || {};
  const cards = STEP_ORDER.slice(0, 3).map((step) => {
    const stepFields = Object.entries(fields).filter(([path]) => path.startsWith(`${step}.`));
    const stepMissing = missing[step] || [];
    return `<section class="prefill-summary-card">
      <div class="prefill-card-header"><h4>${escapeHtml(STEP_NAMES[step])}</h4><button type="button" class="step-jump-btn" data-goto-step="${escapeAttr(step)}">前往填写 →</button></div>
      ${stepFields.length ? stepFields.map(([path, value]) => {
        const source = evidence.get(path) || {};
        return `<div class="prefill-item"><strong>${escapeHtml(fieldLabel(path))}</strong>：${escapeHtml(displayBriefValue(value))}<span class="prefill-evidence">原文：${escapeHtml(source.evidence || '')}${source.normalization_note ? ` · ${escapeHtml(source.normalization_note)}` : ''}</span></div>`;
      }).join('') : '<div class="muted">未提取到明确字段</div>'}
      ${stepMissing.length ? `<div class="missing-item">待补充：${stepMissing.map(fieldLabel).map(escapeHtml).join('、')}</div>` : '<div class="prefill-item">必填项已完整</div>'}
    </section>`;
  }).join('');
  const diffItems = STEP_ORDER.slice(0, 3).flatMap((step) => {
    const value = preview[step] || {};
    return [
      ...(value.added || []).map((item) => `<div class="diff-item">新增 · ${escapeHtml(fieldLabel(item.path))} → ${escapeHtml(displayBriefValue(item.proposed))}</div>`),
      ...(value.replaced || []).map((item) => `<div class="diff-item">替换 · ${escapeHtml(fieldLabel(item.path))}：${escapeHtml(displayBriefValue(item.current))} → ${escapeHtml(displayBriefValue(item.proposed))}</div>`),
      ...(value.removed || []).map((item) => `<div class="diff-item">移除旧预填 · ${escapeHtml(fieldLabel(item.path))}：${escapeHtml(displayBriefValue(item.current))}</div>`),
      ...(value.conflicts || []).map((item) => `<label class="diff-item conflict-choice"><input type="checkbox" data-brief-override="${escapeAttr(item.path)}"><span>冲突 · ${escapeHtml(fieldLabel(item.path))}：保留 ${escapeHtml(displayBriefValue(item.current))}；勾选后改为 ${escapeHtml(displayBriefValue(item.proposed))}</span></label>`),
    ];
  });
  const issues = [
    ...(analysis.issues || []).map((item) => `${item.evidence}：${item.question}`),
    ...(analysis.unmapped_fragments || []).map((item) => `未映射：${item}`),
  ];
  const alreadyApplied = Boolean(applied || App.missionBrief?.last_applied_analysis_id === analysis.analysis_id);
  container.innerHTML = `<div class="brief-result-heading"><h3>${alreadyApplied ? '预填结果' : '分析与差异预览'}</h3><span class="muted">提取 ${Object.keys(fields).length} 项</span></div>
    <div class="prefill-summary-grid">${cards}</div>
    ${diffItems.length && !alreadyApplied ? `<div class="brief-issues"><strong>拟应用变更</strong>${diffItems.join('')}</div>` : ''}
    ${issues.length ? `<div class="brief-issues"><strong>需要确认</strong>${issues.map((item) => `<div class="brief-issue">${escapeHtml(item)}</div>`).join('')}</div>` : ''}
    ${alreadyApplied
      ? '<div class="brief-apply-actions"><button id="continue-to-steps" type="button" class="primary-button">进入步骤补充填写</button></div>'
      : '<div class="brief-apply-actions"><button id="apply-mission-brief" type="button" class="primary-button">应用预填变更</button></div>'}`;
  container.classList.remove('hidden');
  document.getElementById('apply-mission-brief')?.addEventListener('click', () => App.applyMissionBrief(false));
  document.getElementById('continue-to-steps')?.addEventListener('click', () => {
    App.view = 'steps';
    renderWorkspace();
    scrollWorkspaceToTop();
  });
  container.querySelectorAll('[data-goto-step]').forEach((button) => {
    button.addEventListener('click', () => {
      const targetStep = button.dataset.gotoStep;
      const index = STEP_ORDER.indexOf(targetStep);
      const record = App.current.steps.find((item) => item.step_type === targetStep) || {};
      const open = index === 0
        || App.current.steps.slice(0, index).every((item) => item.status === 'confirmed')
        || record.status !== 'empty';
      App.step = open ? targetStep : 'background';
      App.view = 'steps';
      renderWorkspace();
      scrollWorkspaceToTop();
    });
  });
}

function updateSkipMissionBriefLabel() {
  const skip = document.getElementById('skip-mission-brief');
  const field = document.getElementById('mission-brief-text');
  if (!skip || !field) return;
  const unchangedApplied = App.missionBrief?.status === 'applied'
    && (App.missionBrief?.text || '') === field.value.trim();
  skip.textContent = unchangedApplied ? '返回步骤填写' : '暂不分析，直接填写';
}

function updateMissionBriefCounter() {
  const field = document.getElementById('mission-brief-text');
  const counter = document.getElementById('mission-brief-counter');
  if (field && counter) counter.textContent = `${field.value.trim().length.toLocaleString()} / 2,000`;
}

function showBriefMessage(message, error = false) {
  const element = document.getElementById('mission-brief-message');
  if (!element) return;
  element.textContent = message || '';
  element.className = error ? 'error' : '';
}

function flattenClientPrefill(value, prefix = '') {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return value === null || value === '' || (Array.isArray(value) && !value.length) ? {} : {[prefix]: value};
  }
  return Object.entries(value).reduce((result, [key, item]) => {
    if (['__proto__', 'prototype', 'constructor'].includes(key)) return result;
    return {...result, ...flattenClientPrefill(item, prefix ? `${prefix}.${key}` : key)};
  }, {});
}

function fieldLabel(path) {
  if (FIELD_LABELS[path]) return FIELD_LABELS[path];
  const labels = {red: '红方', blue: '蓝方', branches: '军兵种', echelon: '层级', approximate_scale: '大致规模', weapons: '装备', custom_weapons: '自定义装备', initial_deployment: '初始部署', reserve_requirements: '预备队要求', support_requirements: '保障要求', custom_requirements: '其他要求', custom: '自定义内容', campaign_tactics: '战役战法', tactical_tactics: '战术战法'};
  return path.split('.').slice(1).map((item) => labels[item] || item).join(' · ');
}

function displayBriefValue(value) {
  if (Array.isArray(value)) return value.join('、');
  if (value && typeof value === 'object') return JSON.stringify(value);
  const labels = {terrain_template: '地理类型模板', exact_location: '指定真实地点', manual: '手动设置', inferred: '自动推定'};
  return labels[value] || String(value ?? '');
}

function backgroundForm(value) {
  const weather = value.weather || {};
  const terrainOptions = scenarioOptions.terrain_types.map((item) => item.value);
  return `<div class="form-grid">
    <fieldset class="field full"><legend>地点模式</legend><div class="choice-row">
      ${radioChoice('location_mode', 'terrain_template', '地理类型模板', value.location_mode !== 'exact_location')}
      ${radioChoice('location_mode', 'exact_location', '指定真实地点', value.location_mode === 'exact_location')}
    </div></fieldset>
    <div id="exact-location-fields" class="field full location-search">
      <label for="location-query">地址搜索</label>
      <input id="location-query" name="location_query" maxlength="200" autocomplete="off" value="${escapeAttr(App.locationSearch.query)}" placeholder="输入地点名称">
      <div id="location-selected"></div>
      <div id="location-profile" class="location-profile" aria-live="polite"></div>
      <div id="location-search-status" class="location-search-status" aria-live="polite"></div>
      <div id="location-results" class="location-results" role="listbox" aria-label="地点候选"></div>
    </div>
    <fieldset id="terrain-template-fields" class="field full"><legend>地理类型</legend><div class="choice-row">
      ${withSavedOptions(terrainOptions, value.terrain_types).map((item) => checkChoice('terrain_types', item, value.terrain_types?.includes(item))).join('')}
    </div>${customListControl('custom_terrain_types', value.custom_terrain_types || [], '添加自定义地理类型')}</fieldset>
    ${selectField('season', '季节', scenarioOptions.seasons, value.season)}
    ${selectField('operation_context', '行动背景', scenarioOptions.operation_contexts, value.operation_context)}
    ${inputField('time_condition', '时间条件', value.time_condition, 100, '日期、月份、昼夜条件或不指定')}
    ${selectField('weather_mode', '气象模式', ['inferred', 'manual'], value.weather_mode || 'inferred', {'inferred': '根据地点/地理类型推定', 'manual': '手动设置'}, false)}
    <div id="manual-weather" class="field full manual-weather"><div class="subsection-title">手动气象</div><div class="form-grid">
      ${inputField('weather_temperature', '温度范围', weather.temperature, 100, '例如：-5°C 至 3°C')}
      ${inputField('weather_precipitation', '降水', weather.precipitation, 100, '例如：小雪')}
      ${inputField('weather_wind', '风况', weather.wind, 100, '例如：西北风 4-5 级')}
      ${inputField('weather_visibility', '能见度', weather.visibility, 100, '例如：2-5 千米')}
      <div class="field full">${inputField('weather_special', '特殊天气', weather.special, 200, '例如：局地结冰').replace(/^<div class="field">|<\/div>$/g, '')}</div>
    </div></div>
    <div class="field full"><label for="custom_requirements">其他要求 <span class="form-hint">最多 1,000 字</span></label><textarea id="custom_requirements" name="custom_requirements" maxlength="1000">${escapeHtml(value.custom_requirements || '')}</textarea></div>
  </div>`;
}

function formationForm(value) {
  return `${selectField('scenario_scale', '想定规模', scenarioOptions.scenario_scales, value.scenario_scale)}
    ${sideForm('red', '红方', value.red || {})}
    ${sideForm('blue', '蓝方', value.blue || {})}`;
}

function sideForm(side, label, value) {
  const categories = scenarioOptions[`${side}_weapon_categories`] || [];
  const builtinWeapons = categories.flatMap((category) => category.elements || []);
  const selectedWeapons = (value.weapons || []).filter((item) => builtinWeapons.includes(item));
  const branches = scenarioOptions[`${side}_branches`] || scenarioOptions.branches;
  const savedBranches = side === 'blue'
    ? (value.branches || []).filter((item) => item !== '火箭军')
    : value.branches;
  const customWeapons = withSavedOptions(
    value.custom_weapons || [],
    (value.weapons || []).filter((item) => !builtinWeapons.includes(item)),
  );
  return `<fieldset class="field full side-field" data-side="${escapeAttr(side)}"><legend>${label}编成与装备</legend><div class="form-grid">
    ${selectField(`${side}_echelon`, '编成层级', scenarioOptions.echelons, value.echelon)}
    <fieldset class="field full"><legend>军兵种（多选）</legend><div class="choice-row">
      ${withSavedOptions(branches, savedBranches).map((item) => checkChoice(`${side}_branches`, item, savedBranches?.includes(item))).join('')}
    </div></fieldset>
    ${inputField(`${side}_approximate_scale`, '大致规模', value.approximate_scale, 200, '可留空，由大模型生成；例如：约 3,000 人')}
    <fieldset class="field full weapon-selector"><legend>武器装备（多选）</legend>${weaponSelectionSummary(side, selectedWeapons, customWeapons)}</fieldset>
    ${inputField(`${side}_initial_deployment`, '初始部署方式', value.initial_deployment, 500, '可留空，由大模型生成；例如：沿主要通道梯次部署')}
    ${inputField(`${side}_reserve_requirements`, '预备队要求', value.reserve_requirements, 500, '可留空，由大模型生成；例如：保留一个机动营')}
    <div class="field full">${inputField(`${side}_support_requirements`, '保障要求', value.support_requirements, 500, '可留空，由大模型生成；例如：加强工程与卫勤保障').replace(/^<div class="field">|<\/div>$/g, '')}</div>
    <div class="field full"><label for="${side}_custom_requirements">其他要求 <span class="form-hint">最多 1,000 字</span></label><textarea id="${side}_custom_requirements" name="${side}_custom_requirements" maxlength="1000">${escapeHtml(value.custom_requirements || '')}</textarea></div>
  </div></fieldset>`;
}

function taskForm(value) {
  const recommendation = App.recommendations;
  const data = recommendation.data || {};
  const snapshots = value.recommendation_snapshots || {};
  return `<div class="form-grid">
    <div class="field full recommendation-status ${recommendation.state}">${recommendationStatus(recommendation)}</div>
    ${objectiveField('red_objective', '红方目标', value.red_objective || {}, data.red_objectives || [], snapshots.red_objectives || [])}
    ${objectiveField('blue_objective', '蓝方目标', value.blue_objective || {}, data.blue_objectives || [], snapshots.blue_objectives || [])}
    ${tacticField('campaign_tactics', '战役战法', value.campaign_tactics || {}, data.campaign_tactics || [], snapshots.campaign_tactics || [])}
    ${sideTacticCustomFields('campaign', '战役战法', value)}
    ${tacticField('tactical_tactics', '战术战法', value.tactical_tactics || {}, data.tactical_tactics || [], snapshots.tactical_tactics || [])}
    ${sideTacticCustomFields('tactical', '战术战法', value)}
    ${inputField('trigger_conditions', '触发条件', (value.trigger_conditions || []).join('、'), 500, '可留空，由大模型生成；多个条件用顿号分隔')}
    ${inputField('termination_conditions', '终止条件', (value.termination_conditions || []).join('、'), 500, '可留空，由大模型生成；多个条件用顿号分隔')}
    ${inputField('coordination_focus', '协同重点', (value.coordination_focus || []).join('、'), 500, '可留空，由大模型生成；多个条件用顿号分隔')}
    ${inputField('constraints', '限制条件', (value.constraints || []).join('、'), 500, '可留空，由大模型生成；多个条件用顿号分隔')}
    <div class="field full"><label for="custom_requirements">其他要求 <span class="form-hint">最多 1,000 字</span></label><textarea id="custom_requirements" name="custom_requirements" maxlength="1000">${escapeHtml(value.custom_requirements || '')}</textarea></div>
  </div>`;
}

function sideTacticCustomFields(level, label, value) {
  const redKey = `red_${level}_tactics`;
  const blueKey = `blue_${level}_tactics`;
  return `<div class="side-tactic-custom-grid"><fieldset class="field tactic-group"><legend>红方自定义${label}</legend>${customListControl(`${redKey}_custom`, value[redKey]?.custom || [], `添加红方自定义${label}`)}</fieldset><fieldset class="field tactic-group"><legend>蓝方自定义${label}</legend>${customListControl(`${blueKey}_custom`, value[blueKey]?.custom || [], `添加蓝方自定义${label}`)}</fieldset></div>`;
}

function weaponSelectionSummary(side, selected, customWeapons) {
  const values = uniqueValues([...(selected || []), ...(customWeapons || [])]);
  const names = values.length ? values.map((item) => `<span>${escapeHtml(item)}</span>`).join('') : '<span class="muted">尚未选择装备</span>';
  return `<div class="weapon-summary" data-weapon-summary="${escapeAttr(side)}">
    <div class="weapon-summary-toolbar"><button type="button" class="outline-button weapon-open" data-weapon-side="${escapeAttr(side)}">选择装备</button><strong data-weapon-count="${escapeAttr(side)}">已选择 ${values.length} 项</strong></div>
    <div class="weapon-summary-list" data-weapon-names="${escapeAttr(side)}">${names}</div>
    <div class="weapon-hidden-state" data-weapon-state="${escapeAttr(side)}">
      ${(selected || []).map((item) => `<input type="checkbox" class="weapon-hidden-checkbox" name="${escapeAttr(side)}_weapons" value="${escapeAttr(item)}" checked>`).join('')}
      ${(customWeapons || []).map((item) => `<input type="hidden" name="${escapeAttr(side)}_custom_weapons" value="${escapeAttr(item)}">`).join('')}
    </div>
  </div>`;
}

function weaponCategoryFields(side, selected) {
  const categories = scenarioOptions[`${side}_weapon_categories`] || [];
  if (!categories.length) return '<div class="form-hint">暂无系统装备选项，可直接添加自定义装备。</div>';
  return categories.map((category) => `<div class="weapon-category"><div class="form-hint">${escapeHtml(category.name)}</div><div class="choice-row weapon-option-row">
    ${(category.elements || []).map((item) => `<label class="choice weapon-option"><input type="checkbox" class="weapon-modal-option" value="${escapeAttr(item)}" ${selected.includes(item) ? 'checked' : ''}>${escapeHtml(item)}</label>`).join('')}
  </div></div>`).join('');
}

function openWeaponModal(side) {
  const state = document.querySelector(`[data-weapon-state="${CSS.escape(side)}"]`);
  if (!state) return;
  const selected = [...state.querySelectorAll(`input[name="${side}_weapons"]:checked`)].map((input) => input.value);
  const custom = [...state.querySelectorAll(`input[name="${side}_custom_weapons"]`)].map((input) => input.value);
  App.weaponModal.side = side;
  document.getElementById('weapon-modal-title').textContent = `${side === 'red' ? '红方' : '蓝方'}武器装备`;
  document.getElementById('weapon-modal-content').innerHTML = `${weaponCategoryFields(side, selected)}
    <div class="weapon-modal-custom"><label for="weapon-modal-custom-input">自定义武器装备</label><div id="weapon-modal-custom-items" class="custom-items">${custom.map((item) => weaponCustomItem(item)).join('')}</div><div class="custom-add-row"><input id="weapon-modal-custom-input" class="custom-add-input" maxlength="200" placeholder="添加自定义武器装备"><button type="button" id="weapon-modal-custom-add" class="outline-button">添加</button></div></div>`;
  bindWeaponCustomControls();
  App.openModal('weapon-modal');
}

function weaponCustomItem(value) {
  return `<span class="custom-item weapon-custom-item" data-value="${escapeAttr(value)}">${escapeHtml(value)}<button type="button" class="custom-remove weapon-custom-remove" aria-label="删除 ${escapeAttr(value)}">×</button></span>`;
}

function bindWeaponCustomControls() {
  const add = document.getElementById('weapon-modal-custom-add');
  const input = document.getElementById('weapon-modal-custom-input');
  if (!add || !input) return;
  const addCustom = () => {
    const value = input.value.trim();
    const items = document.getElementById('weapon-modal-custom-items');
    const current = [...items.querySelectorAll('.weapon-custom-item')].map((item) => item.dataset.value);
    if (!value || current.length >= 50 || current.some((item) => item.toLowerCase() === value.toLowerCase())) return;
    items.insertAdjacentHTML('beforeend', weaponCustomItem(value));
    input.value = '';
    bindWeaponCustomRemovers();
  };
  add.onclick = addCustom;
  input.onkeydown = (event) => {
    if (event.key === 'Enter') { event.preventDefault(); addCustom(); }
  };
  bindWeaponCustomRemovers();
}

function bindWeaponCustomRemovers() {
  document.querySelectorAll('.weapon-custom-remove').forEach((button) => {
    button.onclick = () => button.closest('.weapon-custom-item').remove();
  });
}

function confirmWeaponSelection() {
  const side = App.weaponModal.side;
  if (!side) return;
  const state = document.querySelector(`[data-weapon-state="${CSS.escape(side)}"]`);
  const options = [...document.querySelectorAll('.weapon-modal-option:checked')].map((input) => input.value);
  const custom = [...document.querySelectorAll('#weapon-modal-custom-items .weapon-custom-item')].map((item) => item.dataset.value);
  if (!state) return;
  state.innerHTML = `${options.map((item) => `<input type="checkbox" class="weapon-hidden-checkbox" name="${escapeAttr(side)}_weapons" value="${escapeAttr(item)}" checked>`).join('')}${custom.map((item) => `<input type="hidden" name="${escapeAttr(side)}_custom_weapons" value="${escapeAttr(item)}">`).join('')}`;
  updateWeaponSummary(side, [...options, ...custom]);
  document.getElementById('weapon-modal').classList.add('hidden');
  App.markDraftTouched(`formation.${side}.weapons`);
  App.markDraftTouched(`formation.${side}.custom_weapons`);
}

function updateWeaponSummary(side, values) {
  const unique = uniqueValues(values);
  const names = document.querySelector(`[data-weapon-names="${CSS.escape(side)}"]`);
  const count = document.querySelector(`[data-weapon-count="${CSS.escape(side)}"]`);
  if (count) count.textContent = `已选择 ${unique.length} 项`;
  if (names) names.innerHTML = unique.length ? unique.map((item) => `<span>${escapeHtml(item)}</span>`).join('') : '<span class="muted">尚未选择装备</span>';
}

function recommendationStatus(value) {
  const action = value.state === 'loading' ? '' : `<button type="button" id="generate-recommendations" class="outline-button">${value.state === 'loaded' ? '重新生成推荐' : '生成战法推荐'}</button>`;
  if (value.state === 'loading') return '正在加载战法推荐<span class="loading-dots"><i></i><i></i><i></i></span>';
  if (value.state === 'failed') return `<span>${escapeHtml(value.message || '推荐加载失败')}，仍可使用自定义输入。</span>${action}`;
  if (value.state === 'loaded') {
    const count = Object.values(value.data || {}).filter(Array.isArray).reduce((sum, items) => sum + items.length, 0);
    return `${count ? `已加载 ${count} 条推荐` : '暂无匹配推荐，可使用自定义输入。'}${action}`;
  }
  return `确认背景与编成后可生成推荐。${action}`;
}

function objectiveField(name, label, value, recommendations, snapshots) {
  const selected = value.selected || [];
  const options = mergeRecommendationOptions(recommendations, selected, snapshots);
  const side = name.startsWith('red') ? 'red' : 'blue';
  return `<fieldset class="field task-objective" data-side="${side}"><legend>${label}</legend><div class="recommendation-list">
    ${options.map((item) => recommendationChoice(`${name}_selected`, item, selected.includes(item.label))).join('')}
  </div><label for="${name}_custom" class="form-hint">自定义目标</label><textarea id="${name}_custom" name="${name}_custom" maxlength="1000" placeholder="可输入自定义目标">${escapeHtml(value.custom || '')}</textarea></fieldset>`;
}

function tacticField(name, label, value, recommendations, snapshots) {
  const selected = value.selected || [];
  const options = mergeRecommendationOptions(recommendations, selected, snapshots);
  return `<fieldset class="field full tactic-group"><legend>${label}（多选）</legend><div class="recommendation-list">
    ${options.map((item) => recommendationChoice(`${name}_selected`, item, selected.includes(item.label))).join('')}
  </div></fieldset>`;
}

function mergeRecommendationOptions(recommendations, saved, snapshots = []) {
  const mapped = recommendations.map((item) => ({...item, recommended: true}));
  const snapshotByLabel = new Map(snapshots.map((item) => [item.label, item]));
  saved.forEach((label) => {
    if (mapped.some((item) => item.label === label)) return;
    const snapshot = snapshotByLabel.get(label);
    mapped.push(snapshot
      ? {...snapshot, recommended: false}
      : {label, content: '此前保存的选择', source: '历史选择', recommended: false});
  });
  return mapped;
}

function recommendationChoice(name, item, checked) {
  return `<label class="recommendation ${item.recommended ? 'recommended' : 'saved'}" data-recommendation-id="${escapeAttr(item.id || '')}" title="来源：${escapeAttr(item.source || '未知')}"><input type="checkbox" name="${name}" value="${escapeAttr(item.label)}" ${checked ? 'checked' : ''}><span class="recommendation-body"><strong class="recommendation-name">${escapeHtml(item.label)}</strong><span class="recommendation-content">${escapeHtml(item.content || '暂无内容说明')}</span><small class="recommendation-source">${escapeHtml(item.source || '')}</small></span></label>`;
}

function selectedRecommendationSnapshots(form, name) {
  return [...form.querySelectorAll(`input[name="${CSS.escape(name)}"]:checked`)].map((input) => {
    const card = input.closest('.recommendation');
    const snapshot = {
      id: card?.dataset.recommendationId?.trim() || '',
      label: input.value.trim(),
      content: card?.querySelector('.recommendation-content')?.textContent?.trim() || '',
      source: card?.querySelector('.recommendation-source')?.textContent?.trim() || '',
    };
    return snapshot.id && snapshot.label && snapshot.content && snapshot.source ? snapshot : null;
  }).filter(Boolean);
}

function customListControl(name, values, placeholder) {
  return `<div class="custom-list-control" data-name="${escapeAttr(name)}"><div class="custom-items">${uniqueValues(values).map((value) => `<span class="custom-item" data-value="${escapeAttr(value)}">${escapeHtml(value)}<button type="button" class="custom-remove" aria-label="删除 ${escapeAttr(value)}">×</button></span>`).join('')}</div><div class="custom-add-row"><input class="custom-add-input" maxlength="200" placeholder="${escapeAttr(placeholder)}"><button type="button" class="outline-button custom-add">添加</button></div></div>`;
}

function bindDynamicFormControls() {
  document.getElementById('generate-recommendations')?.addEventListener('click', () => App.loadRecommendations(true));
  document.querySelectorAll('.weapon-open').forEach((button) => {
    button.onclick = () => openWeaponModal(button.dataset.weaponSide);
  });
  document.querySelectorAll('.custom-list-control').forEach((control) => {
    const add = () => {
      const input = control.querySelector('.custom-add-input');
      const value = input.value.trim();
      if (!value) return;
      const current = customListValues(control.dataset.name);
      if (current.length >= 50 || current.some((item) => item.toLowerCase() === value.toLowerCase())) {
        input.value = '';
        return;
      }
      control.querySelector('.custom-items').insertAdjacentHTML('beforeend', `<span class="custom-item" data-value="${escapeAttr(value)}">${escapeHtml(value)}<button type="button" class="custom-remove" aria-label="删除 ${escapeAttr(value)}">×</button></span>`);
      input.value = '';
      bindCustomRemovers(control);
      markCustomControlTouched(control.dataset.name);
    };
    control.querySelector('.custom-add')?.addEventListener('click', add);
    control.querySelector('.custom-add-input')?.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); add(); }
    });
    bindCustomRemovers(control);
  });
  const weatherMode = document.querySelector('[name=weather_mode]');
  if (weatherMode) {
    const updateWeather = () => {
      document.getElementById('manual-weather').classList.toggle('hidden', weatherMode.value !== 'manual');
    };
    weatherMode.addEventListener('change', updateWeather);
    updateWeather();
  }
  const locationModes = document.querySelectorAll('[name=location_mode]');
  if (locationModes.length) {
    const updateLocationMode = () => {
      const exact = checkedValue(document.getElementById('step-form'), 'location_mode') === 'exact_location';
      document.getElementById('exact-location-fields').classList.toggle('hidden', !exact);
      document.getElementById('terrain-template-fields').classList.toggle('hidden', exact);
    };
    locationModes.forEach((input) => input.addEventListener('change', updateLocationMode));
    const queryField = document.getElementById('location-query');
    queryField.addEventListener('input', onLocationQueryInput);
    updateLocationMode();
    renderLocationSearch();
    if (
      checkedValue(document.getElementById('step-form'), 'location_mode') === 'exact_location'
      && !App.locationSearch.selected
      && App.locationSearch.query.trim().length >= 2
    ) {
      onLocationQueryInput({target: queryField});
    }
  }
}

function syncLocationSearch(draft) {
  cancelLocationSearch();
  const input = draft.input || {};
  const selected = input.location_mode === 'exact_location' ? input.location || null : null;
  App.locationSearch.query = selected?.display_name || draft.auxiliary?.location_query || '';
  App.locationSearch.selected = selected;
  App.locationSearch.candidates = [];
  App.locationSearch.state = selected ? 'selected' : 'idle';
  App.locationSearch.message = '';
  App.locationSearch.profile = selected ? input.location_profile || null : null;
  App.locationSearch.profileState = App.locationSearch.profile ? 'loaded' : 'idle';
}

function cancelLocationSearch() {
  const search = App.locationSearch;
  if (search.timer) clearTimeout(search.timer);
  if (search.controller) search.controller.abort();
  search.timer = null;
  search.controller = null;
  search.requestId += 1;
}

function onLocationQueryInput(event) {
  const search = App.locationSearch;
  cancelLocationSearch();
  search.query = event.target.value;
  if (search.selected && search.query !== search.selected.display_name) search.selected = null;
  search.candidates = [];
  const query = search.query.trim();
  if (query.length < 2) {
    search.state = query ? 'short' : 'idle';
    search.message = query ? '搜索词至少需要 2 个字符' : '';
    renderLocationSearch();
    return;
  }
  search.state = 'debouncing';
  search.message = '';
  const requestId = search.requestId;
  search.timer = setTimeout(() => searchLocations(query, requestId), 500);
  renderLocationSearch();
}

async function searchLocations(query, requestId) {
  const search = App.locationSearch;
  if (requestId !== search.requestId) return;
  search.state = 'loading';
  search.message = '正在搜索地点...';
  search.controller = new AbortController();
  renderLocationSearch();
  try {
    const response = await fetch(`${API}/api/locations/search?q=${encodeURIComponent(query)}`, {
      signal: search.controller.signal,
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error?.message || '地址服务不可用');
    if (requestId !== search.requestId) return;
    search.candidates = body;
    search.state = body.length ? 'results' : 'empty';
    search.message = body.length ? '' : '未找到匹配地点';
  } catch (error) {
    if (error.name === 'AbortError' || requestId !== search.requestId) return;
    search.candidates = [];
    search.state = 'error';
    search.message = error.message || '地址服务不可用';
  } finally {
    if (requestId === search.requestId) search.controller = null;
    renderLocationSearch();
  }
}

function renderLocationSearch() {
  const selectedContainer = document.getElementById('location-selected');
  const status = document.getElementById('location-search-status');
  const results = document.getElementById('location-results');
  const profile = document.getElementById('location-profile');
  if (!selectedContainer || !status || !results || !profile) return;
  const search = App.locationSearch;
  selectedContainer.innerHTML = search.selected ? `<div class="location-selected">
    <div><strong>${escapeHtml(search.selected.display_name)}</strong><span>${escapeHtml(locationMeta(search.selected))}</span></div>
    <button type="button" class="icon-button location-clear" title="清除地点" aria-label="清除地点">×</button>
  </div>` : '';
  selectedContainer.querySelector('.location-clear')?.addEventListener('click', clearSelectedLocation);
  profile.innerHTML = renderLocationProfile(search);
  status.textContent = search.message;
  status.className = `location-search-status ${search.state === 'error' ? 'error' : ''}`;
  results.innerHTML = search.state === 'results' ? search.candidates.map((location, index) => `
    <button type="button" class="location-result" data-index="${index}" role="option">
      <strong>${escapeHtml(location.display_name)}</strong>
      <span>${escapeHtml(locationMeta(location))}</span>
    </button>`).join('') : '';
  results.querySelectorAll('.location-result').forEach((button) => {
    button.addEventListener('click', () => selectLocation(Number(button.dataset.index)));
  });
}

async function selectLocation(index) {
  const location = App.locationSearch.candidates[index];
  if (!location) return;
  cancelLocationSearch();
  const scenarioId = App.current?.id;
  const requestId = App.locationSearch.requestId;
  App.locationSearch.selected = location;
  App.locationSearch.query = location.display_name;
  App.locationSearch.candidates = [];
  App.locationSearch.state = 'selected';
  App.locationSearch.message = '';
  App.locationSearch.profile = null;
  App.locationSearch.profileState = 'loading';
  document.getElementById('location-query').value = location.display_name;
  renderLocationSearch();
  App.markDraftTouched('background.location');
  try {
    const season = fieldValue(document.getElementById('step-form'), 'season');
    const response = await fetch(`${API}/api/locations/profile`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({location, season: season || null}),
    });
    const body = await response.json();
    if (!response.ok) throw new Error(localizedError(body));
    if (
      App.current?.id !== scenarioId
      || App.locationSearch.requestId !== requestId
      || App.locationSearch.selected?.place_id !== location.place_id
      || fieldValue(document.getElementById('step-form'), 'season') !== season
    ) return;
    App.locationSearch.profile = body;
    App.locationSearch.profileState = 'loaded';
    App.markDraftTouched('background.location');
  } catch (error) {
    if (
      App.current?.id !== scenarioId
      || App.locationSearch.requestId !== requestId
      || App.locationSearch.selected?.place_id !== location.place_id
    ) return;
    App.locationSearch.profileState = 'failed';
    App.locationSearch.message = error.message || '典型资料加载失败，可手动设置气象';
  }
  renderLocationSearch();
}

function clearSelectedLocation() {
  cancelLocationSearch();
  App.locationSearch.selected = null;
  App.locationSearch.query = '';
  App.locationSearch.candidates = [];
  App.locationSearch.state = 'idle';
  App.locationSearch.message = '';
  App.locationSearch.profile = null;
  App.locationSearch.profileState = 'idle';
  document.getElementById('location-query').value = '';
  document.getElementById('location-query').focus();
  renderLocationSearch();
  App.markDraftTouched('background.location');
}

function locationMeta(location) {
  const regions = [location.country, location.admin1, location.admin2].filter(Boolean);
  if (location.address && !regions.includes(location.address)) regions.push(location.address);
  const coordinates = `${Number(location.latitude).toFixed(4)}, ${Number(location.longitude).toFixed(4)}`;
  return [...new Set(regions)].join(' · ') + `${regions.length ? ' · ' : ''}${coordinates}`;
}

function renderLocationProfile(search) {
  if (!search.selected) return '';
  if (search.profileState === 'loading') return '<div class="profile-status">正在加载典型地理气象资料<span class="loading-dots"><i></i><i></i><i></i></span></div>';
  if (search.profileState === 'failed') return '<div class="profile-status error">资料加载失败，可继续保存地点并手动设置气象。</div>';
  if (!search.profile) return '';
  const geography = search.profile.geography || {};
  const climate = search.profile.climate || {};
  return `<div class="location-profile-card"><div><strong>典型地理</strong><p>${escapeHtml(geography.terrain || '暂无资料')}</p></div><div><strong>典型气象</strong><p>${escapeHtml(climate.seasonal_temperature || '暂无资料')}</p></div><small>${escapeHtml(search.profile.notice || '典型值')} · 来源：${escapeHtml(search.profile.source || '环境知识库')}</small></div>`;
}

function readDraftForm(step) {
  const form = document.getElementById('step-form');
  if (!form) return null;
  if (step === 'background') {
    const locationMode = checkedValue(form, 'location_mode') || 'terrain_template';
    const weatherMode = fieldValue(form, 'weather_mode');
    let weather;
    if (weatherMode === 'manual') {
      weather = compactObject({
        temperature: fieldValue(form, 'weather_temperature'),
        precipitation: fieldValue(form, 'weather_precipitation'),
        wind: fieldValue(form, 'weather_wind'),
        visibility: fieldValue(form, 'weather_visibility'),
        special: fieldValue(form, 'weather_special'),
      });
    }
    return {
      location_mode: locationMode,
      location: locationMode === 'exact_location' ? App.locationSearch.selected : null,
      location_profile: locationMode === 'exact_location' && App.locationSearch.selected ? App.locationSearch.profile : null,
      location_query: fieldValue(form, 'location_query'),
      terrain_types: checkedValues(form, 'terrain_types'),
      custom_terrain_types: customListValues('custom_terrain_types'),
      season: fieldValue(form, 'season'),
      weather_mode: weatherMode || 'inferred',
      weather: weather || null,
      time_condition: fieldValue(form, 'time_condition') || null,
      operation_context: fieldValue(form, 'operation_context'),
      custom_requirements: fieldValue(form, 'custom_requirements'),
    };
  }
  if (step === 'formation') {
    const readSide = (side) => ({
        branches: checkedValues(form, `${side}_branches`),
        echelon: fieldValue(form, `${side}_echelon`),
        approximate_scale: fieldValue(form, `${side}_approximate_scale`) || null,
        weapons: checkedValues(form, `${side}_weapons`),
        custom_weapons: hiddenValues(form, `${side}_custom_weapons`),
        initial_deployment: fieldValue(form, `${side}_initial_deployment`) || null,
        reserve_requirements: fieldValue(form, `${side}_reserve_requirements`) || null,
        support_requirements: fieldValue(form, `${side}_support_requirements`) || null,
        custom_requirements: fieldValue(form, `${side}_custom_requirements`),
      });
    return {scenario_scale: fieldValue(form, 'scenario_scale'), red: readSide('red'), blue: readSide('blue')};
  }
  const redObjective = {selected: checkedValues(form, 'red_objective_selected'), custom: fieldValue(form, 'red_objective_custom')};
  const blueObjective = {selected: checkedValues(form, 'blue_objective_selected'), custom: fieldValue(form, 'blue_objective_custom')};
  const campaignTactics = {selected: checkedValues(form, 'campaign_tactics_selected'), custom: []};
  const tacticalTactics = {selected: checkedValues(form, 'tactical_tactics_selected'), custom: []};
  const redCampaignTactics = {selected: [], custom: customListValues('red_campaign_tactics_custom')};
  const blueCampaignTactics = {selected: [], custom: customListValues('blue_campaign_tactics_custom')};
  const redTacticalTactics = {selected: [], custom: customListValues('red_tactical_tactics_custom')};
  const blueTacticalTactics = {selected: [], custom: customListValues('blue_tactical_tactics_custom')};
  return {
    red_objective: redObjective,
    blue_objective: blueObjective,
    campaign_tactics: campaignTactics,
    tactical_tactics: tacticalTactics,
    red_campaign_tactics: redCampaignTactics,
    blue_campaign_tactics: blueCampaignTactics,
    red_tactical_tactics: redTacticalTactics,
    blue_tactical_tactics: blueTacticalTactics,
    recommendation_snapshots: {
      red_objectives: selectedRecommendationSnapshots(form, 'red_objective_selected'),
      blue_objectives: selectedRecommendationSnapshots(form, 'blue_objective_selected'),
      campaign_tactics: selectedRecommendationSnapshots(form, 'campaign_tactics_selected'),
      tactical_tactics: selectedRecommendationSnapshots(form, 'tactical_tactics_selected'),
    },
    trigger_conditions: splitList(fieldValue(form, 'trigger_conditions')),
    termination_conditions: splitList(fieldValue(form, 'termination_conditions')),
    coordination_focus: splitList(fieldValue(form, 'coordination_focus')),
    constraints: splitList(fieldValue(form, 'constraints')),
    custom_requirements: fieldValue(form, 'custom_requirements'),
  };
}

function readForm(step) {
  const data = readDraftForm(step);
  if (!data) return null;
  if (step === 'background') {
    if (data.location_mode === 'exact_location' && !data.location) {
      toast('请从地址搜索结果中选择一个地点', 'error');
      focusFormField('location_query');
      return null;
    }
    if (data.location_mode === 'terrain_template' && !data.terrain_types.length && !data.custom_terrain_types.length) {
      toast('请至少选择一种地理类型', 'error');
      return null;
    }
    if (!data.season || !data.operation_context) {
      toast('请选择季节和行动背景', 'error');
      focusFormField(!data.season ? 'season' : 'operation_context');
      return null;
    }
    if (data.weather_mode === 'manual' && !Object.keys(data.weather || {}).length) {
      toast('手动气象模式下请至少填写一项气象条件', 'error');
      focusFormField('weather_temperature');
      return null;
    }
    delete data.location_query;
    return data;
  }
  if (step === 'formation') {
    if (!data.scenario_scale) {
      toast('请选择想定规模', 'error');
      focusFormField('scenario_scale');
      return null;
    }
    for (const [side, label] of [['red', '红方'], ['blue', '蓝方']]) {
      if (!data[side].branches.length || !data[side].echelon) {
        toast(`请填写${label}编成层级并至少选择一个军兵种`, 'error');
        focusFormField(`${side}_echelon`);
        return null;
      }
    }
    return data;
  }
  const objectivesReady = [data.red_objective, data.blue_objective].every((item) => item.selected.length || item.custom);
  if (!objectivesReady) {
    toast('红蓝双方目标均需选择推荐项或填写自定义目标', 'error');
    focusFormField(!data.red_objective.selected.length && !data.red_objective.custom ? 'red_objective_custom' : 'blue_objective_custom');
    return null;
  }
  const tacticGroups = ['campaign_tactics', 'tactical_tactics', 'red_campaign_tactics', 'blue_campaign_tactics', 'red_tactical_tactics', 'blue_tactical_tactics'];
  if (!tacticGroups.some((key) => data[key].selected.length || data[key].custom.length)) {
    toast('请至少选择或添加一种战役战法或战术战法', 'error');
    return null;
  }
  return data;
}

function renderResult() {
  const record = App.current.steps.find((item) => item.step_type === App.step) || {};
  const live = activeGenerationStream();
  if (record.status !== 'failed') document.getElementById('result-error').classList.add('hidden');
  const version = live?.version || record.current_version;
  document.getElementById('result-version').textContent = version ? `V${version}` : '';
  const output = document.getElementById('result-output');
  streamBuffer = live ? live.text : (record.current_output || '');
  streamSources = live ? live.sources : (record.current_sources || []);
  output.innerHTML = streamBuffer ? renderMarkdown(streamBuffer) : '<span class="muted">填写表单后可直接保存或生成草案。</span>';
  document.getElementById('copy-result')?.classList.toggle('hidden', !streamBuffer.trim());
  renderResultSources();
  document.getElementById('result-progress').classList.toggle('hidden', !live || live.done);
}

function clearResult() {
  CitationUI.close();
  if (markdownTimer) clearTimeout(markdownTimer);
  markdownTimer = null;
  streamBuffer = '';
  streamSources = [];
  document.getElementById('result-output').innerHTML = '';
  document.getElementById('copy-result')?.classList.add('hidden');
  document.getElementById('result-sources').replaceChildren();
  document.getElementById('result-sources').classList.add('hidden');
  document.getElementById('result-error').classList.add('hidden');
  document.getElementById('result-progress').classList.add('hidden');
}

async function copyResultToClipboard() {
  const text = String(streamBuffer || '').trim();
  if (!text) return;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const textarea = document.createElement('textarea');
      textarea.value = text;
      textarea.style.position = 'fixed';
      textarea.style.opacity = '0';
      document.body.appendChild(textarea);
      textarea.select();
      document.execCommand('copy');
      textarea.remove();
    }
    toast('已复制正文内容', 'success');
  } catch {
    toast('复制失败，请手动选择复制', 'error');
  }
}

function handleEvent(event) {
  if (!generationStream) return;
  if (event.type === 'source' && !generationStream.sources.some(source => source.id === event.source.id)) {
    generationStream.sources.push(event.source);
  } else if (event.type === 'content') {
    generationStream.text += event.delta || '';
  } else if (event.type === 'done') {
    generationStream.done = true;
    generationStream.version = event.version;
    if (Array.isArray(event.sources)) generationStream.sources = event.sources;
  }
  if (!activeGenerationStream()) return;
  streamBuffer = generationStream.text;
  streamSources = generationStream.sources;
  if (event.type === 'progress') {
    const progress = document.getElementById('result-progress');
    progress.innerHTML = `${escapeHtml(event.message || '正在生成')}<span class="loading-dots"><i></i><i></i><i></i></span>`;
    progress.classList.remove('hidden');
  } else if (event.type === 'source') {
    renderResultSources();
  } else if (event.type === 'content') {
    scheduleMarkdownRender();
  } else if (event.type === 'error') {
    showResultError(ERROR_MESSAGES[event.code] || '生成失败，请稍后重试');
  } else if (event.type === 'done') {
    document.getElementById('result-version').textContent = `V${event.version}`;
    document.getElementById('result-progress').classList.add('hidden');
    flushMarkdownRender();
  }
}

function activeGenerationStream() {
  return generationStream && App.current?.id === generationStream.scenarioId && App.step === generationStream.step
    ? generationStream : null;
}

function scheduleMarkdownRender() {
  if (markdownTimer) return;
  markdownTimer = setTimeout(flushMarkdownRender, 60);
}

function flushMarkdownRender() {
  if (markdownTimer) clearTimeout(markdownTimer);
  markdownTimer = null;
  const output = document.getElementById('result-output');
  const stickToBottom = !output.scrollHeight || (output.scrollHeight - (output.scrollTop || 0) - (output.clientHeight || 0) < 80);
  output.innerHTML = renderMarkdown(streamBuffer);
  document.getElementById('copy-result')?.classList.toggle('hidden', !streamBuffer.trim());
  renderResultSources();
  if (stickToBottom) output.scrollTop = output.scrollHeight;
}

function renderResultSources() {
  const cited = CitationUI.decorate(document.getElementById('result-output'), streamSources);
  const live = activeGenerationStream();
  CitationUI.renderSources(document.getElementById('result-sources'), cited, streamSources, Boolean(streamBuffer) && (!live || live.done || cited.length > 0));
}

function renderMarkdown(text) {
  if (!window.marked || !window.DOMPurify) return escapeHtml(text).replace(/\n/g, '<br>');
  const parsed = window.marked.parse(String(text || ''), {gfm: true, breaks: true});
  return window.DOMPurify.sanitize(parsed, {
    USE_PROFILES: {html: true},
    FORBID_TAGS: ['script', 'style', 'iframe', 'object', 'embed', 'form'],
    FORBID_ATTR: ['style', 'onerror', 'onload', 'onclick'],
  });
}

async function consumeNdjson(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const {done, value} = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, {stream: true});
    const lines = buffer.split('\n');
    buffer = lines.pop();
    for (const line of lines) {
      if (line.trim()) onEvent(JSON.parse(line));
    }
  }
  buffer += decoder.decode();
  if (buffer.trim()) onEvent(JSON.parse(buffer));
}

function showResultError(message) {
  const error = document.getElementById('result-error');
  error.textContent = message;
  error.classList.remove('hidden');
}

const KnowledgeApp = {
  bases: [],
  selected: null,
  entries: [],
  pendingDelete: null,
  searchQuery: '',
  statusFilter: 'all',
  deduplication: {enabled: true, threshold: 0.95},

  async init() {
    document.getElementById('refresh-kb').addEventListener('click', () => this.loadBases());
    document.getElementById('toggle-deduplication').addEventListener('click', () => this.toggleDeduplication());
    document.getElementById('add-knowledge').addEventListener('click', () => this.openCreate());
    document.getElementById('submit-knowledge').addEventListener('click', () => this.create());
    document.getElementById('confirm-knowledge-delete').addEventListener('click', () => this.confirmRemove());
    document.getElementById('knowledge-content')?.addEventListener('keydown', (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
        event.preventDefault();
        this.create();
      }
    });
    document.getElementById('kb-search')?.addEventListener('input', (event) => {
      this.searchQuery = event.target.value.trim().toLowerCase();
      renderKnowledgeEntries();
    });
    document.getElementById('kb-filter-status')?.addEventListener('change', (event) => {
      this.statusFilter = event.target.value;
      renderKnowledgeEntries();
    });
    await Promise.all([this.loadBases(), this.loadDeduplication()]);
  },

  async loadDeduplication() {
    try {
      const response = await fetch(`${API}/api/knowledge_deduplication`);
      if (response.ok) this.deduplication = await response.json();
    } catch {}
    this.renderDeduplication();
  },

  async toggleDeduplication() {
    try {
      const response = await fetch(`${API}/api/knowledge_deduplication/toggle`, {method: 'POST'});
      if (!response.ok) throw new Error();
      this.deduplication = await response.json();
      this.renderDeduplication();
      toast(this.deduplication.enabled ? '相似度检查已开启' : '相似度检查已关闭', 'success');
    } catch { toast('相似度检查开关更新失败', 'error'); }
  },

  renderDeduplication() {
    const button = document.getElementById('toggle-deduplication');
    if (!button) return;
    button.textContent = `相似度检查：${this.deduplication.enabled ? '开启' : '关闭'}`;
    button.title = `阈值 ${Number(this.deduplication.threshold || 0.95).toFixed(2)}`;
  },

  async loadBases() {
    try {
      const response = await fetch(`${API}/api/get_knowledge_bases`);
      if (!response.ok) throw new Error();
      this.bases = await response.json();
      if (!this.bases.some((item) => item.kb_id === this.selected)) this.selected = null;
      if (!this.selected && this.bases.length > 0 && App.page === 'knowledge') {
        this.selected = this.bases[0].kb_id;
      }
    } catch {
      this.bases = [];
      this.selected = null;
      toast('知识库列表加载失败', 'error');
    }
    renderKbBases(this.bases, this.selected);
    if (this.selected) await this.loadEntries();
    else {
      this.entries = [];
      renderKnowledgeEntries();
    }
  },

  async select(id) {
    this.selected = id;
    renderKbBases(this.bases, id);
    await this.loadEntries();
  },

  async loadEntries() {
    if (!this.selected) return;
    document.getElementById('knowledge-list').innerHTML = '<div class="empty-state">正在加载...</div>';
    try {
      const response = await fetch(`${API}/api/get_knowledge?kb_id=${encodeURIComponent(this.selected)}`);
      if (!response.ok) throw new Error();
      this.entries = await response.json();
      renderKnowledgeEntries();
    } catch {
      this.entries = [];
      renderKnowledgeEntries();
      toast('知识条目加载失败', 'error');
    }
  },

  openCreate() {
    if (!this.bases.length) {
      toast('当前没有可用知识库', 'error');
      return;
    }
    const select = document.getElementById('knowledge-base-select');
    select.innerHTML = this.bases.map((base) => (
      `<option value="${escapeAttr(base.kb_id)}" ${base.kb_id === this.selected ? 'selected' : ''}>${escapeHtml(base.name)}</option>`
    )).join('');
    document.getElementById('knowledge-content').value = '';
    document.getElementById('knowledge-level').value = 'general';
    document.getElementById('knowledge-source').value = 'manual';
    App.openModal('knowledge-modal');
  },

  async create() {
    const kbId = document.getElementById('knowledge-base-select').value;
    const content = document.getElementById('knowledge-content').value.trim();
    if (!kbId || !content) {
      toast('请选择知识库并填写知识内容', 'error');
      return;
    }
    const button = document.getElementById('submit-knowledge');
    button.disabled = true;
    try {
      const response = await fetch(`${API}/api/add_knowledge`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          kb_id: kbId,
          content,
          level: document.getElementById('knowledge-level').value,
          source: document.getElementById('knowledge-source').value.trim() || 'manual',
        }),
      });
      if (!response.ok) throw new Error();
      const body = await response.json();
      document.getElementById('knowledge-modal').classList.add('hidden');
      this.selected = kbId;
      renderKbBases(this.bases, kbId);
      await this.loadEntries();
      if (body.duplicate) {
        toast(body.similarity_warning ? '检测到完全相同的知识，相似度 100.0%，未重复添加' : '相同知识已存在，未重复添加', 'error');
      } else {
        toast(body.similarity_warning ? `知识已添加，检测到高相似度 ${(Number(body.similarity_score) * 100).toFixed(1)}%，请人工审核` : '知识已添加', body.similarity_warning ? 'error' : 'success');
      }
    } catch {
      toast('知识添加失败', 'error');
    } finally {
      button.disabled = false;
    }
  },

  async remove(id) {
    this.pendingDelete = id;
    App.openModal('knowledge-delete-modal');
  },

  async approve(id) {
    try {
      const response = await fetch(`${API}/api/knowledge/${encodeURIComponent(id)}/approve`, {method: 'POST'});
      if (!response.ok) throw new Error();
      await this.loadEntries();
      toast('知识已审核通过', 'success');
    } catch {
      toast('知识审核失败', 'error');
    }
  },

  async confirmRemove() {
    if (!this.pendingDelete) return;
    const id = this.pendingDelete;
    const button = document.getElementById('confirm-knowledge-delete');
    if (button) button.disabled = true;
    try {
      const response = await fetch(`${API}/api/delete_knowledge?k_id=${encodeURIComponent(id)}&kb_id=${encodeURIComponent(this.selected)}`, {method: 'DELETE'});
      const body = await response.json();
      if (!response.ok || !body.success) throw new Error();
      document.getElementById('knowledge-delete-modal').classList.add('hidden');
      this.pendingDelete = null;
      await this.loadEntries();
      if (this.entries.some((entry) => entry.k_id === id)) throw new Error('删除后条目仍然存在');
      toast('知识已删除', 'success');
    } catch {
      toast('知识删除失败', 'error');
    } finally {
      if (button) button.disabled = false;
    }
  },
};

function renderKbBases(items, activeId) {
  const list = document.getElementById('kb-list');
  list.innerHTML = items.length
    ? items.map((base) => `<button class="kb-item ${base.kb_id === activeId ? 'active' : ''}" data-id="${escapeAttr(base.kb_id)}">${escapeHtml(base.name)}</button>`).join('')
    : '<div class="empty-sidebar">暂无知识集合</div>';
  list.querySelectorAll('.kb-item').forEach((button) => {
    button.addEventListener('click', () => KnowledgeApp.select(button.dataset.id));
  });
  const title = document.getElementById('knowledge-title');
  const selected = items.find((item) => item.kb_id === activeId);
  if (title) title.textContent = selected ? selected.name : '选择知识库';
}

function renderKnowledgeEntries() {
  const container = document.getElementById('knowledge-list');
  if (!KnowledgeApp.selected) {
    document.getElementById('kb-count').textContent = '';
    container.innerHTML = '<div class="empty-state">选择左侧知识集合查看内容。</div>';
    return;
  }
  const query = KnowledgeApp.searchQuery || '';
  const statusFilter = KnowledgeApp.statusFilter || 'all';
  const filtered = KnowledgeApp.entries.filter((entry) => {
    if (statusFilter === 'verified' && !entry.verified) return false;
    if (statusFilter === 'unverified' && entry.verified) return false;
    if (!query) return true;
    const haystack = `${entry.content || ''} ${entry.source || ''} ${entry.level || ''} ${entry.k_id || ''}`.toLowerCase();
    return haystack.includes(query);
  });
  document.getElementById('kb-count').textContent = filtered.length === KnowledgeApp.entries.length
    ? `${KnowledgeApp.entries.length} 条`
    : `${filtered.length} / ${KnowledgeApp.entries.length} 条`;
  if (!KnowledgeApp.entries.length) {
    container.innerHTML = '<div class="empty-state">该知识集合暂无条目。</div>';
    return;
  }
  if (!filtered.length) {
    container.innerHTML = '<div class="empty-state">没有符合当前筛选条件的知识条目。</div>';
    return;
  }
  const base = KnowledgeApp.bases.find((item) => item.kb_id === KnowledgeApp.selected);
  container.innerHTML = filtered.map((entry) => `<article class="knowledge-card">
    <div class="knowledge-card-body"><div class="knowledge-card-content">${escapeHtml(entry.content)}</div>
    <div class="knowledge-card-meta">来源：${escapeHtml(entry.source || base?.name || entry.kb_id)} · 层级：${escapeHtml(entry.level || 'general')} · ${escapeHtml(entry.k_id)}</div>
    <div class="knowledge-card-review ${entry.verified ? 'approved' : ''}">${entry.verified ? '已审核' : '待审核'}</div>${entry.similarity_warning ? `<div class="knowledge-similarity-warning">高相似度提醒：${(Number(entry.similarity_score) * 100).toFixed(1)}%<br>最相似知识：${escapeHtml(entry.similar_content || '')}</div>` : ''}</div>
    <div class="knowledge-card-actions">${entry.verified ? '' : `<button class="outline-button knowledge-approve" data-id="${escapeAttr(entry.k_id)}" title="审核通过">审核通过</button>`}<button class="danger-button knowledge-delete" data-id="${escapeAttr(entry.k_id)}" title="删除知识">删除</button></div>
  </article>`).join('');
  container.querySelectorAll('.knowledge-delete').forEach((button) => {
    button.addEventListener('click', () => KnowledgeApp.remove(button.dataset.id));
  });
  container.querySelectorAll('.knowledge-approve').forEach((button) => {
    button.addEventListener('click', () => KnowledgeApp.approve(button.dataset.id));
  });
}

function bindDraftTracking() {
  const form = document.getElementById('step-form');
  if (!form || App.step === 'final') return;
  const track = (event) => {
    const target = event.target;
    if (!target.name || target.classList.contains('custom-add-input')) return;
    if (target.name === 'season' && App.locationSearch.selected) {
      cancelLocationSearch();
      App.locationSearch.profile = null;
      App.locationSearch.profileState = 'idle';
      App.locationSearch.message = '季节已变化，请重新选择地点以更新典型资料';
      renderLocationSearch();
    }
    const path = controlPathForName(target.name);
    if (path) App.markDraftTouched(path);
  };
  form.addEventListener('input', track);
  form.addEventListener('change', track);
}

function controlPathForName(name) {
  if (!name || App.step === 'final') return null;
  if (App.step === 'background') {
    if (name.startsWith('weather_')) return `background.weather.${name.slice('weather_'.length)}`;
    return `background.${name}`;
  }
  if (App.step === 'formation') {
    if (name === 'scenario_scale') return 'formation.scenario_scale';
    const match = name.match(/^(red|blue)_(.+)$/);
    return match ? `formation.${match[1]}.${match[2]}` : null;
  }
  const selected = name.match(/^(red_objective|blue_objective|campaign_tactics|tactical_tactics)_selected$/);
  if (selected) return `task.${selected[1]}.selected`;
  const custom = name.match(/^(red_objective|blue_objective)_custom$/);
  if (custom) return `task.${custom[1]}.custom`;
  const sideCustom = name.match(/^(red|blue)_(campaign|tactical)_tactics_custom$/);
  if (sideCustom) return `task.${sideCustom[1]}_${sideCustom[2]}_tactics.custom`;
  return `task.${name}`;
}

function markCustomControlTouched(name) {
  const path = controlPathForName(name);
  if (path) App.markDraftTouched(path);
}

function syncStepDraftUI() {
  if (!App.current) return;
  renderGlobalDraftStatus();
  if (App.view !== 'steps') return;
  const record = App.current.steps.find((item) => item.step_type === App.step) || {};
  const draft = App.drafts[App.step];
  const draftDirty = Boolean(draft?.dirty || App.draftRuntime[App.step]?.changed);
  const badge = document.getElementById('step-status');
  if (badge) {
    badge.textContent = draftDirty ? '有未提交修改' : (STATUS_NAMES[record.status] || '未开始');
    badge.className = `state-badge ${draftDirty ? 'dirty' : (record.status || '')}`;
  }
  const confirmBtn = document.getElementById('confirm-step');
  if (confirmBtn) {
    confirmBtn.disabled = App.generating || draftDirty || record.status !== 'generated' || !record.current_version;
  }
  const reviseBtn = document.getElementById('revise-step');
  if (reviseBtn) {
    reviseBtn.disabled = App.generating || draftDirty || !record.current_version;
  }
  decorateDraftFields(draft);
}

function decorateDraftFields(draft) {
  if (!draft || App.step === 'final') return;
  const form = document.getElementById('step-form');
  if (!form || typeof form.querySelector !== 'function') return;
  form.querySelectorAll('.field-source-badge, .field-missing-badge').forEach((el) => el.remove());
  const decorate = (path, className, text, title = '') => {
    const controlName = controlNameForPath(path);
    const control = form.querySelector(`[name="${CSS.escape(controlName)}"]`) || form.querySelector(`.custom-list-control[data-name="${CSS.escape(controlName)}"]`);
    const field = control?.closest('.field');
    const label = field?.querySelector('label, legend');
    if (!label || label.querySelector(`.${className}`)) return;
    const badge = document.createElement('span');
    badge.className = className;
    badge.textContent = text;
    if (title) badge.title = title;
    label.appendChild(badge);
  };
  Object.entries(draft.field_sources || {}).forEach(([path, source]) => {
    if (source?.source !== 'brief') return;
    decorate(path, 'field-source-badge', '来自任务概述', source.evidence || '');
  });
  (draft.missing_fields || []).forEach((path) => decorate(path, 'field-missing-badge', '待补充'));
  const existingNote = form.querySelector('.dirty-note');
  if (draft.dirty || App.draftRuntime[App.step]?.changed) {
    if (!existingNote) {
      const note = document.createElement('div');
      note.className = 'dirty-note';
      note.textContent = '当前表单含未正式保存的修改；旧正文仍对应上一次保存的输入，确认操作已暂停。';
      form.prepend(note);
    }
  } else if (existingNote) {
    existingNote.remove();
  }
}

function controlNameForPath(path) {
  const relative = path.split('.').slice(1);
  if (path === 'background.location') return 'location_query';
  if (path === 'task.tactics') return 'red_campaign_tactics_custom';
  if (relative[0] === 'weather') return `weather_${relative[1] || 'temperature'}`;
  if (App.step === 'formation') return relative.join('_');
  if (App.step === 'task') {
    if (relative[0]?.endsWith('_objective')) return `${relative[0]}_${relative[1] || 'custom'}`;
    if (relative[0]?.endsWith('_tactics')) return `${relative[0]}_${relative[1] || 'custom'}`;
  }
  return relative.join('_');
}

function draftInputForApi(step, draft) {
  const input = JSON.parse(JSON.stringify(draft?.input || {}));
  if (step === 'background' && draft?.auxiliary?.location_query) input.location_query = draft.auxiliary.location_query;
  return input;
}

function renderDraftSaveStatus() {
  const element = document.getElementById('draft-save-status');
  if (!element || App.view !== 'steps') return;
  element.textContent = App.draftRuntime[App.step]?.status || '';
}

function renderGlobalDraftStatus() {
  const element = document.getElementById('draft-global-status');
  if (!element || !App.current) return;
  const dirty = STEP_ORDER.slice(0, 3).filter((step) => App.drafts[step]?.dirty || App.draftRuntime[step]?.changed);
  element.textContent = dirty.length ? `${dirty.map((step) => STEP_NAMES[step]).join('、')}有未提交修改` : '';
}

function focusFormField(name) {
  const control = document.querySelector(`[name="${CSS.escape(name)}"]`);
  control?.focus();
}

function requestId(prefix) {
  if (window.crypto?.randomUUID) return `${prefix}-${window.crypto.randomUUID()}`;
  return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function selectField(name, label, options, selectedValue, labels = {}, allowEmpty = true) {
  const availableOptions = withSavedOptions(options, selectedValue ? [selectedValue] : []);
  return `<div class="field"><label for="${name}">${label}</label><select id="${name}" name="${name}">
    ${allowEmpty ? `<option value="" ${selectedValue ? '' : 'selected'}>请选择 / 待补充</option>` : ''}
    ${availableOptions.map((option) => `<option value="${escapeAttr(option)}" ${option === selectedValue ? 'selected' : ''}>${escapeHtml(labels[option] || option)}</option>`).join('')}
  </select></div>`;
}

function withSavedOptions(options, saved = []) {
  return [...new Set([...(options || []), ...(saved || [])].filter(Boolean))];
}

function inputField(name, label, value = '', maxLength = 500, placeholder = '') {
  return `<div class="field"><label for="${name}">${label}</label><input id="${name}" name="${name}" maxlength="${maxLength}" value="${escapeAttr(value || '')}" placeholder="${escapeAttr(placeholder)}"></div>`;
}

function radioChoice(name, value, label, checked) {
  return `<label class="choice"><input type="radio" name="${name}" value="${escapeAttr(value)}" ${checked ? 'checked' : ''}>${escapeHtml(label)}</label>`;
}

function checkChoice(name, value, checked) {
  return `<label class="choice"><input type="checkbox" name="${name}" value="${escapeAttr(value)}" ${checked ? 'checked' : ''}>${escapeHtml(value)}</label>`;
}

function fieldValue(form, name) {
  return form.querySelector(`[name="${name}"]`)?.value.trim() || '';
}

function checkedValue(form, name) {
  return form.querySelector(`[name="${name}"]:checked`)?.value || '';
}

function checkedValues(form, name) {
  return [...form.querySelectorAll(`[name="${name}"]:checked`)].map((item) => item.value);
}

function hiddenValues(form, name) {
  return [...form.querySelectorAll(`input[type="hidden"][name="${name}"]`)].map((item) => item.value);
}

function splitList(value) {
  return value.split(/[、,，;；\n]/).map((item) => item.trim()).filter(Boolean);
}

function uniqueValues(values) {
  return [...new Map((values || []).filter(Boolean).map((value) => [String(value).trim().toLowerCase(), String(value).trim()])).values()];
}

function bindCustomRemovers(control) {
  control.querySelectorAll('.custom-remove').forEach((button) => {
    button.onclick = () => {
      button.closest('.custom-item').remove();
      markCustomControlTouched(control.dataset.name);
    };
  });
}

function customListValues(name) {
  const control = document.querySelector(`.custom-list-control[data-name="${CSS.escape(name)}"]`);
  return control ? uniqueValues([...control.querySelectorAll('.custom-item')].map((item) => item.dataset.value)) : [];
}

function compactObject(value) {
  return Object.fromEntries(Object.entries(value).filter(([, item]) => item));
}

function validationMessage(body) {
  const detail = body?.detail;
  return Array.isArray(detail) ? detail.map((item) => item.msg).filter(Boolean).join('；') : '';
}

function localizedError(body, fallback = '操作失败，请稍后重试') {
  const code = body?.error?.code;
  return ERROR_MESSAGES[code] || validationMessage(body) || fallback;
}

function escapeHtml(value) {
  const element = document.createElement('div');
  element.textContent = value ?? '';
  return element.innerHTML;
}

function escapeAttr(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

function toast(message, type = 'info') {
  const element = document.createElement('div');
  element.className = `toast ${type}`;
  element.textContent = message;
  document.getElementById('toast-container').appendChild(element);
  setTimeout(() => element.remove(), 3200);
}

document.addEventListener('DOMContentLoaded', () => App.init());
