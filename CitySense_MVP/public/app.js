const state = {
  role: 'operator',
  page: 'operations',
  data: null,
  detail: null,
  selectedEvent: null,
  filter: 'ALL',
  queryResult: null,
  reportResult: null,
  trackingResult: null,
  reportKey: crypto.randomUUID(),
  busy: false,
};

const main = document.querySelector('#main-content');
const toastRegion = document.querySelector('#toast-region');
const modalRoot = document.querySelector('#modal-root');

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
}

function fmtTime(value, includeDate = false) {
  if (!value) return '暂无记录';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return esc(value);
  return new Intl.DateTimeFormat('zh-CN', includeDate ? { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' } : { hour: '2-digit', minute: '2-digit' }).format(date);
}

function ageText(value) {
  const minutes = Math.max(0, Math.round((Date.now() - new Date(value).getTime()) / 60000));
  return minutes < 1 ? '刚刚更新' : `${minutes} 分钟前`;
}

function number(value, digits = 0) {
  return Number(value ?? 0).toLocaleString('zh-CN', { maximumFractionDigits: digits });
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      'X-Demo-Role': state.role,
      ...(options.headers || {}),
    },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `请求失败 (${response.status})`);
  return body;
}

function toast(message, type = 'success') {
  const item = document.createElement('div');
  item.className = `toast ${type}`;
  item.textContent = message;
  toastRegion.append(item);
  setTimeout(() => item.remove(), 3600);
}

async function reload({ preserveSelection = true } = {}) {
  const previous = state.selectedEvent;
  state.data = await api('/api/bootstrap');
  if (!preserveSelection || !state.data.events.some(event => event.id === previous)) {
    const next = state.data.events.find(event => event.status === 'PENDING_APPROVAL') || state.data.events[0];
    state.selectedEvent = next?.id ?? null;
  }
  if (state.selectedEvent) {
    state.detail = await api(`/api/events/${encodeURIComponent(state.selectedEvent)}`);
  } else {
    state.detail = null;
  }
  render();
}

function setRole(role) {
  state.role = role;
  state.page = role === 'citizen' ? 'city' : role === 'admin' ? 'sources' : 'operations';
  state.detail = null;
  document.querySelectorAll('[data-role]').forEach(button => button.classList.toggle('active', button.dataset.role === role));
  document.querySelectorAll('[data-nav]').forEach(button => button.classList.toggle('active', button.dataset.nav === state.page));
  reload({ preserveSelection: false }).catch(showError);
}

function goTo(page) {
  state.page = page;
  document.querySelectorAll('.main-nav [data-nav]').forEach(button => button.classList.toggle('active', button.dataset.nav === page));
  render();
}

function statusBadge(status) {
  const labels = { PENDING_APPROVAL: ['待审批', 'pending'], OPEN: ['待处理', 'open'], IN_PROGRESS: ['处理中', 'progress'], SIMULATED_COMPLETE: ['待现场核验', 'pending'], RESOLVED: ['已结案', 'resolved'], CANCELLED: ['已取消', 'open'] };
  const [label, cls] = labels[status] || [status || '未知', 'open'];
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}

function severityBadge(severity) {
  const label = severity === 'HIGH' ? '高' : severity === 'MEDIUM' ? '中' : '低';
  const cls = severity === 'HIGH' ? 'high' : severity === 'MEDIUM' ? 'medium' : 'open';
  return `<span class="badge ${cls}">${label}优先级</span>`;
}

function dataMarker(simulated) {
  return simulated ? '<span class="badge simulated">演示数据</span>' : '<span class="badge resolved">实时数据</span>';
}

function metricFor(metric) {
  return state.data?.observations?.find(item => item.metric === metric);
}

function pageHeading(kicker, title, subtitle, actions = '') {
  return `<div class="page-heading"><div><div class="eyebrow">${esc(kicker)}</div><h1>${esc(title)}</h1><p class="page-subtitle">${esc(subtitle)}</p></div>${actions ? `<div class="heading-actions">${actions}</div>` : ''}</div>`;
}

function metricStrip() {
  const aqi = metricFor('european_aqi');
  const traffic = metricFor('congestion_index');
  const resource = metricFor('resource_occupancy');
  const stats = state.data?.stats || {};
  const pending = (stats.pending ?? 0) + (stats.open ?? 0) + (stats.in_progress ?? 0) + (stats.simulated_complete ?? 0);
  const aqiValue = aqi ? number(aqi.value) : '--';
  const trafficValue = traffic ? number(traffic.value) : '--';
  const resourceValue = resource ? number(resource.value) : '--';
  return `<div class="metric-strip">
    <div class="metric-cell alert"><div class="metric-label"><span class="status-dot"></span>空气质量 AQI</div><div class="metric-value">${aqiValue}<small>${aqi ? esc(aqi.unit) : ''}</small></div><div class="metric-foot">${aqi ? esc(ageText(aqi.observed_at)) : '暂无观测'} · ${aqi?.simulated ? '演示源' : '实时源'}</div></div>
    <div class="metric-cell"><div class="metric-label">交通拥堵指数</div><div class="metric-value">${trafficValue}<small>${traffic ? esc(traffic.unit) : ''}</small></div><div class="metric-foot">${traffic ? esc(traffic.location.split('·').slice(-1)[0].trim()) : '暂无观测'}</div></div>
    <div class="metric-cell"><div class="metric-label">公共资源占用</div><div class="metric-value">${resourceValue}<small>${resource ? esc(resource.unit) : ''}</small></div><div class="metric-foot">${resource ? esc(resource.location.split('·').slice(-1)[0].trim()) : '暂无观测'}</div></div>
    <div class="metric-cell good"><div class="metric-label">待运营处理</div><div class="metric-value">${pending}<small>项</small></div><div class="metric-foot">待审批、处理中及待现场核验</div></div>
  </div>`;
}

function render() {
  if (!state.data) return;
  const stats = state.data.stats || {};
  document.querySelector('#pending-nav-count').textContent = String((stats.pending || 0) + (stats.open || 0) + (stats.in_progress || 0) + (stats.simulated_complete || 0));
  document.querySelectorAll('[data-role]').forEach(button => button.classList.toggle('active', button.dataset.role === state.role));
  document.querySelectorAll('.main-nav [data-nav]').forEach(button => button.classList.toggle('active', button.dataset.nav === state.page));
  if (state.page === 'city') main.innerHTML = renderCity();
  else if (state.page === 'sources') main.innerHTML = renderSources();
  else main.innerHTML = renderOperations();
}

function renderCity() {
  const aqi = metricFor('european_aqi');
  const pm25 = metricFor('pm2_5');
  const temperature = metricFor('temperature_2m');
  const wind = metricFor('wind_speed_10m');
  const actions = `<button class="button" data-action="refresh-data"><span class="button-icon">↻</span>刷新城市数据</button>`;
  return `${pageHeading('CITIZEN SERVICES', '城市状态与便民服务', '查询区域观测，或提交公共设施问题并获取跟踪编号。', actions)}
    <div class="city-grid">
      <section>
        <div class="air-quality-band">
          <div class="air-copy">
            <div class="air-kicker"><span class="status-dot"></span>徐汇区 · 环境观测 ${aqi ? dataMarker(aqi.simulated) : ''}</div>
            <h2>空气质量指数</h2>
            <div class="air-main"><span class="air-value">${aqi ? number(aqi.value) : '--'}</span><span class="air-unit">AQI</span></div>
            <div class="air-caption">${aqi ? '指数偏高，请留意观测来源与时间。' : '当前没有可用观测。'}</div>
          </div>
          <div class="air-art" aria-hidden="true"><span class="sun"></span><span class="hill"></span><span class="hill second"></span><span class="building"></span><span class="building tall"></span><span class="building small"></span></div>
        </div>
        <div class="climate-row">
          <div class="climate-cell"><span class="climate-icon">◌</span><span class="climate-copy"><small>PM2.5</small><strong>${pm25 ? `${number(pm25.value, 1)} ${esc(pm25.unit)}` : '--'}</strong></span></div>
          <div class="climate-cell"><span class="climate-icon">☼</span><span class="climate-copy"><small>气温</small><strong>${temperature ? `${number(temperature.value, 1)} ${esc(temperature.unit)}` : '--'}</strong></span></div>
          <div class="climate-cell"><span class="climate-icon">↝</span><span class="climate-copy"><small>风速</small><strong>${wind ? `${number(wind.value, 1)} ${esc(wind.unit)}` : '--'}</strong></span></div>
        </div>
        <p class="data-age">${aqi ? `观测时间 ${fmtTime(aqi.observed_at, true)} · 来源 ${esc(aqi.source_name)} · ` : ''}${aqi?.simulated ? '演示数据，不代表实时公共服务信息。' : '请以主管部门发布信息为准。'}</p>
        <section class="surface content-wide">
          <div class="surface-head"><h2>城市信息查询</h2><span class="source-note">数据会显示来源与时间</span></div>
          <div class="surface-body">
            <form id="query-form" class="query-form"><input class="field" name="question" maxlength="200" placeholder="例如：今天空气质量怎么样？" required /><button class="button primary" type="submit">查询</button></form>
            <div class="query-examples"><button class="example-chip" data-query="查询徐汇区空气质量">空气质量</button><button class="example-chip" data-query="徐汇区天气怎么样">天气</button><button class="example-chip" data-query="漕溪路交通拥堵吗">交通</button><button class="example-chip" data-query="公共资源占用情况">公共资源</button></div>
            ${state.queryResult ? `<div class="query-answer">${esc(state.queryResult.answer)}${state.queryResult.items?.length ? `<div class="event-meta">${state.queryResult.items.map(item => `${esc(item.source_name)} · ${fmtTime(item.observed_at, true)} ${item.simulated ? '· 演示' : '· 实时'}`).join('<br>')}</div>` : ''}</div>` : ''}
          </div>
        </section>
      </section>
      <section class="surface">
        <div class="surface-head"><h2>提交公共设施问题</h2><span class="source-note">提交后可查询进度</span></div>
        <div class="surface-body">
          <form id="report-form" class="report-form">
            <label class="form-label">问题类型<select class="select-field" name="issue_type" required><option value="">请选择</option><option>道路设施</option><option>环境卫生</option><option>公共资源</option><option>照明设施</option><option>其他</option></select></label>
            <label class="form-label">问题地点<input class="field" name="location" maxlength="160" placeholder="道路、路口或设施名称" required /></label>
            <label class="form-label">问题描述<textarea class="textarea-field" name="description" minlength="5" maxlength="1000" placeholder="请描述看到的问题，至少 5 个字" required></textarea></label>
            <label class="form-label">联系电话 <span class="source-note">选填</span><input class="field" name="contact" maxlength="80" placeholder="仅用于处理该问题" /></label>
            <label class="checkbox-row"><input type="checkbox" name="confirmed" required /><span>我确认上述信息准确，并同意将其提交给运营人员处理。</span></label>
            <button class="button primary" type="submit">确认提交问题</button>
          </form>
          ${state.reportResult ? `<div class="report-result">已收到，跟踪编号 <strong>${esc(state.reportResult.tracking_code)}</strong><br>状态：待运营人员查看。请保存此编号查询进度。</div>` : ''}
          <form id="tracking-form" class="tracking-form"><input class="field" name="tracking_code" placeholder="输入 CS- 跟踪编号" required /><button class="button" type="submit">查进度</button></form>
          ${state.trackingResult ? `<div class="query-answer">${esc(state.trackingResult.tracking_code)} · ${esc(state.trackingResult.issue_type)} · ${esc(state.trackingResult.status === 'RECEIVED' ? '已收到' : state.trackingResult.status)}<br>${esc(state.trackingResult.location)} · ${fmtTime(state.trackingResult.created_at, true)}</div>` : ''}
        </div>
      </section>
    </div>`;
}

function eventRow(event) {
  return `<article class="event-row ${state.selectedEvent === event.id ? 'selected' : ''}" data-event="${esc(event.id)}" tabindex="0" role="button" aria-label="查看 ${esc(event.title)}">
    <span class="event-severity ${event.severity.toLowerCase()}"></span>
    <div class="event-main"><div class="event-title">${esc(event.title)}</div><div class="event-summary">${esc(event.summary)}</div><div class="event-meta">${severityBadge(event.severity)}${statusBadge(event.status)}<span class="event-value">${esc(event.value)} ${esc(event.unit)}</span><span>${esc(event.location)}</span></div></div>
    <time class="event-time">${fmtTime(event.detected_at)}</time>
  </article>`;
}

function filteredEvents() {
  const events = state.data.events || [];
  if (state.filter === 'ALL') return events;
  if (state.filter === 'ACTIVE') return events.filter(event => ['OPEN', 'IN_PROGRESS', 'SIMULATED_COMPLETE'].includes(event.status));
  return events.filter(event => event.status === state.filter);
}

function renderOperations() {
  const all = state.data.events || [];
  const activeCount = all.filter(event => ['OPEN', 'IN_PROGRESS', 'SIMULATED_COMPLETE'].includes(event.status)).length;
  const pendingCount = all.filter(event => event.status === 'PENDING_APPROVAL').length;
  const actions = `<button class="button" data-action="refresh-data"><span class="button-icon">↻</span>刷新数据源</button><button class="button primary" data-action="simulate-open"><span class="button-icon">＋</span>异常演练</button>`;
  return `${pageHeading('OPERATIONS DESK', '运营事件中心', '规则负责发现异常；跨域调查提供线索，获批动作由运营人员确认。', actions)}
    ${metricStrip()}
    <div class="content-grid">
      <section class="surface">
        <div class="surface-head"><div><h2>事件队列</h2><p>待审批 ${pendingCount} · 待处理 ${activeCount}</p></div><div class="event-filters"><button class="filter-button ${state.filter === 'ALL' ? 'active' : ''}" data-filter="ALL">全部</button><button class="filter-button ${state.filter === 'PENDING_APPROVAL' ? 'active' : ''}" data-filter="PENDING_APPROVAL">待审批</button><button class="filter-button ${state.filter === 'ACTIVE' ? 'active' : ''}" data-filter="ACTIVE">待处理</button><button class="filter-button ${state.filter === 'RESOLVED' ? 'active' : ''}" data-filter="RESOLVED">已结案</button></div></div>
        <div class="event-list">${filteredEvents().length ? filteredEvents().map(eventRow).join('') : '<div class="empty-state">当前筛选没有事件。</div>'}</div>
      </section>
      <section class="surface detail-panel">${renderEventDetail()}</section>
    </div>
    <section class="surface content-wide audit-preview"><div class="surface-head"><div><h2>最近操作</h2><p>审批、数据刷新和受控动作均记录在审计日志</p></div><button class="text-link" data-action="load-audits">查看审计记录</button></div><div id="audit-list"><div class="empty-state">选择“查看审计记录”加载最近操作。</div></div></section>
    <section class="notice-band content-wide">当前工作台使用演示角色选择器，没有真实账号认证。数据刷新失败时会回退为明确标注的演示数据；演练动作不会连接真实市政系统。</section>`;
}

function renderEventDetail() {
  const detail = state.detail;
  if (!detail) return '<div class="empty-state">请选择左侧事件查看详情。</div>';
  const latestPlan = detail.plans?.[0];
  const evidence = detail.evidence || [];
  const actionPanel = renderPlanActions(detail, latestPlan);
  return `<div class="surface-body">
    <div class="section-heading"><div>${statusBadge(detail.status)} ${severityBadge(detail.severity)}</div><span class="source-note">${fmtTime(detail.detected_at, true)}</span></div>
    <h2 class="detail-title">${esc(detail.title)}</h2><p class="detail-location">${esc(detail.location)} · 更新于 ${fmtTime(detail.updated_at)}</p>
    <div class="detail-stat-row"><span class="detail-number">${number(detail.value)}</span><span class="detail-stat-caption"><span>${esc(detail.unit)} · 触发指标</span><span>来源观测 ${detail.source_observation_id ? esc(detail.source_observation_id) : '市民上报'}</span></span></div>
    <p class="detail-description">${esc(detail.summary)}</p>
    <div class="detail-section"><h3>调查证据 ${evidence.length ? `(${evidence.length})` : ''}</h3>${evidence.length ? `<div class="evidence-list">${evidence.map(item => `<div class="evidence-item ${item.simulated ? 'demo' : ''}"><div class="evidence-source"><span>${esc(item.source_name)} · ${fmtTime(item.observed_at, true)}</span><span>${item.simulated ? '演示 / 样例来源' : '来源已登记，内容待核验'}</span></div><div class="evidence-summary">${esc(item.summary)}</div></div>`).join('')}</div>` : '<p class="source-note">尚无可用证据。请核对地点、观测时间和数据源状态。</p>'}</div>
    ${latestPlan ? `<div class="detail-section"><h3>处置方案</h3><div class="plan-box"><div class="plan-heading"><strong>${esc(latestPlan.title)}</strong><span class="badge ${latestPlan.status === 'PENDING_APPROVAL' ? 'pending' : latestPlan.status === 'APPROVED' ? 'resolved' : 'open'}">v${latestPlan.version} · ${esc(planStatus(latestPlan.status))}</span></div><p class="plan-summary">${esc(latestPlan.summary)}</p><div class="action-list">${(latestPlan.actions || []).map(item => `<div class="action-item">${esc(item.label)} · ${esc(item.target)}</div>`).join('')}</div>${actionPanel}</div></div>` : ''}
    ${detail.approvals?.length ? `<div class="detail-section"><h3>审批记录</h3>${detail.approvals.slice(0,3).map(item => `<div class="event-meta">${decisionLabel(item.decision)} · ${esc(item.approver)} · ${fmtTime(item.decided_at, true)}${item.note ? ` · ${esc(item.note)}` : ''}</div>`).join('')}</div>` : ''}
    ${detail.actions?.length ? `<div class="detail-section"><h3>动作回执</h3>${detail.actions.map(item => `<div class="action-receipt">${esc(item.action_type)} · ${esc(item.status)} · ${esc(item.receipt.reference)}<br>${esc(item.receipt.message)}</div>`).join('')}</div>` : ''}
    ${detail.investigation ? `<p class="data-age">调查任务 ${esc(detail.investigation.id)} · ${esc(detail.investigation.status)} · ${fmtTime(detail.investigation.completed_at || detail.investigation.started_at, true)} · 规则/模板辅助</p>` : ''}
  </div>`;
}

function planStatus(status) {
  return ({ PENDING_APPROVAL: '待审批', APPROVED: '已批准', REJECTED: '已驳回', SUPERSEDED: '已被新版本替代' })[status] || status;
}

function decisionLabel(value) {
  return ({ APPROVE: '批准', REJECT: '驳回', MODIFY: '修改并重新审批' })[value] || value;
}

function renderPlanActions(detail, plan) {
  if (!plan) {
    if (detail.status === 'RESOLVED') return '';
    return `<div class="approval-actions"><button class="button primary" data-action="investigate" data-event-id="${esc(detail.id)}">开始只读调查</button></div>`;
  }
  if (plan.status === 'PENDING_APPROVAL') {
    return `<div class="approval-actions"><button class="button primary" data-action="decision" data-decision="APPROVE" data-plan="${esc(plan.id)}">批准方案</button><button class="button" data-action="modify-plan" data-plan="${esc(plan.id)}">修改方案</button><button class="button danger" data-action="decision" data-decision="REJECT" data-plan="${esc(plan.id)}">驳回</button></div>`;
  }
  if (plan.status === 'APPROVED' && detail.status === 'SIMULATED_COMPLETE') {
    return `<div class="approval-actions"><button class="button primary" data-action="close-event" data-event-id="${esc(detail.id)}">确认现场处理完成</button></div>`;
  }
  if (plan.status === 'APPROVED' && detail.status !== 'RESOLVED') {
    return `<div class="approval-actions"><button class="button primary" data-action="execute" data-plan="${esc(plan.id)}">执行获批模拟动作</button></div>`;
  }
  if (plan.status === 'REJECTED' && detail.status !== 'RESOLVED') {
    return `<div class="approval-actions"><button class="button" data-action="investigate" data-event-id="${esc(detail.id)}">补充证据并生成新方案</button></div>`;
  }
  return '';
}

function renderSources() {
  const sources = state.data.sources || [];
  const rules = state.data.rules || [];
  const rows = sources.map(source => `<div class="table-row"><div><div class="source-title">${esc(source.name)}</div><div class="source-kind">${esc(source.kind)} · ${esc(source.id)}</div></div><div>${source.status === 'ONLINE' ? '<span class="badge resolved">可用</span>' : '<span class="badge pending">演示回退</span>'}</div><div>${source.last_sync ? fmtTime(source.last_sync, true) : '尚未同步'}</div><div>${source.kind === 'citizen' ? '<span class="badge progress">用户提交</span>' : source.simulated ? '<span class="badge simulated">模拟 / 样例</span>' : '<span class="badge resolved">实时</span>'}</div></div>`).join('');
  const ruleRows = rules.map(rule => `<div class="rule-row"><div><div class="rule-name">${esc(rule.name)}</div><div class="rule-description">${esc(rule.description)}</div></div><label><span class="source-note">阈值</span><input class="threshold-input" type="number" min="0" max="500" step="1" value="${esc(rule.threshold)}" data-threshold="${esc(rule.id)}" aria-label="${esc(rule.name)}阈值" /></label><input class="toggle" type="checkbox" ${rule.enabled ? 'checked' : ''} data-rule-toggle="${esc(rule.id)}" aria-label="启用 ${esc(rule.name)}" /></div>`).join('');
  const actions = `<button class="button" data-action="refresh-data"><span class="button-icon">↻</span>尝试刷新实时源</button>`;
  return `${pageHeading('DATA & POLICY', '数据源与检测规则', '管理接入状态和阈值。源失效时保留数据时间并标注演示回退。', actions)}
    <div class="two-column">
      <section class="surface"><div class="surface-head"><div><h2>数据源状态</h2><p>每条观测保留来源、时间、质量和模拟标志</p></div><span class="badge open">${sources.length} 个源</span></div><div class="table-list"><div class="table-row table-head"><div>数据源</div><div>连接状态</div><div>最近同步</div><div>数据类型</div></div>${rows}</div></section>
      <section class="surface"><div class="surface-head"><div><h2>异常检测规则</h2><p>规则负责创建事件，调查模块不改变阈值判断</p></div><span class="badge progress">管理员</span></div><div>${ruleRows}</div></section>
    </div>
    <section class="notice-band content-wide">当前数据与规则仅用于本地课程演示。真实公共数据的访问授权、刷新频率和规则阈值仍需由项目团队确认。</section>`;
}

async function refreshData() {
  const button = document.querySelector('[data-action="refresh-data"]');
  if (button) { button.disabled = true; button.innerHTML = '<span class="spinner"></span>正在刷新'; }
  try {
    const result = await api('/api/data/refresh', { method: 'POST', body: '{}' });
    await reload();
    toast(result.live ? `已更新 ${result.observations.length} 条实时观测。` : '外部数据不可用，已显示明确标注的演示数据。', result.live ? 'success' : 'error');
  } catch (error) { showError(error); }
}

async function selectEvent(eventId) {
  state.selectedEvent = eventId;
  state.detail = await api(`/api/events/${encodeURIComponent(eventId)}`);
  render();
}

function openModal(title, body, onSubmit, submitLabel = '确认', style = 'primary') {
  modalRoot.innerHTML = `<div class="modal-backdrop" data-action="close-modal"><section class="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title"><div class="modal-head"><h2 id="modal-title">${esc(title)}</h2><button class="icon-button" type="button" data-action="close-modal" aria-label="关闭">×</button></div><form id="modal-form"><div class="modal-body">${body}</div><div class="modal-actions"><button class="button" type="button" data-action="close-modal">取消</button><button class="button ${style}" type="submit">${esc(submitLabel)}</button></div></form></section></div>`;
  const form = modalRoot.querySelector('#modal-form');
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    try { await onSubmit(new FormData(form)); modalRoot.innerHTML = ''; }
    catch (error) { submit.disabled = false; showError(error); }
  });
}

async function decide(planId, decision, formData) {
  if (!state.detail) return;
  const body = { decision, expected_version: state.detail.plans[0].version, note: String(formData.get('note') || '') };
  if (decision === 'MODIFY') body.modification = { title: String(formData.get('title') || ''), summary: String(formData.get('summary') || '') };
  const result = await api(`/api/events/${encodeURIComponent(state.detail.id)}/plans/${encodeURIComponent(planId)}/decision`, { method: 'POST', body: JSON.stringify(body) });
  state.detail = result;
  await reload();
  toast(decision === 'APPROVE' ? '方案已批准，动作仍需单独执行。' : decision === 'REJECT' ? '方案已驳回，未执行任何动作。' : '已创建新版本，必须重新审批。');
}

function requestDecision(planId, decision) {
  const detail = state.detail;
  const plan = detail?.plans?.[0];
  if (!plan) return;
  if (decision === 'APPROVE') {
    openModal('批准处置方案', `<div class="notice-band">将批准方案 v${plan.version}。系统仍不会自动执行动作；执行需要下一步单独确认。</div><label class="form-label">审批备注 <span class="source-note">选填</span><textarea class="textarea-field" name="note" maxlength="300" placeholder="例如：已核实区域和影响范围"></textarea></label>`, data => decide(planId, decision, data), '确认批准');
  } else if (decision === 'REJECT') {
    openModal('驳回处置方案', `<div class="notice-band">驳回后此版本不能执行。事件会回到待处理队列。</div><label class="form-label">驳回原因<textarea class="textarea-field" name="note" minlength="3" maxlength="300" required placeholder="说明缺少的证据或不适用原因"></textarea></label>`, data => decide(planId, decision, data), '确认驳回', 'danger');
  }
}

function requestModification(planId) {
  const plan = state.detail?.plans?.[0];
  if (!plan) return;
  openModal('修改方案并提交新版本', `<div class="notice-band">修改会生成 v${plan.version + 1}，旧版本立即失效，必须重新审批后才能执行。</div><label class="form-label">方案标题<input class="field" name="title" minlength="4" maxlength="120" value="${esc(plan.title)}" required /></label><label class="form-label">方案说明<textarea class="textarea-field" name="summary" minlength="8" maxlength="1000" required>${esc(plan.summary)}</textarea></label><label class="form-label">修改备注<textarea class="textarea-field" name="note" maxlength="300" placeholder="说明本次修改内容"></textarea></label>`, data => decide(planId, 'MODIFY', data), '保存为新版本');
}

async function investigate(eventId) {
  const result = await api(`/api/events/${encodeURIComponent(eventId)}/investigations`, { method: 'POST', body: '{}' });
  state.detail = result;
  await reload();
  toast('调查完成，已生成带来源的处置草案供运营审核。');
}

async function executePlan(planId) {
  const plan = state.detail?.plans?.[0];
  if (!plan) return;
  openModal('执行获批演示动作', `<div class="notice-band">将对方案 v${plan.version} 中的 ${plan.actions.length} 项动作写入本地模拟回执。不会连接真实通知、工单或市政控制系统。</div><div class="action-list">${plan.actions.map(action => `<div class="action-item">${esc(action.label)} · ${esc(action.target)}</div>`).join('')}</div>`, async () => {
    const result = await api(`/api/events/${encodeURIComponent(state.detail.id)}/actions`, { method: 'POST', body: JSON.stringify({ plan_id: planId, expected_version: plan.version }) });
    await reload();
    toast(result.idempotent_replay ? '该方案动作已执行，重复请求已去重。' : '模拟回执已记录，事件等待现场核验。');
  }, '执行模拟动作');
}

function requestEventClosure(eventId) {
  openModal('确认现场处理完成', '<div class="notice-band">只有现场核验完成后才能结案。模拟动作回执本身不代表现实问题已经解决。</div><label class="form-label">现场核验说明<textarea class="textarea-field" name="note" minlength="8" maxlength="500" required placeholder="记录核验时间、结果和处理依据"></textarea></label>', async data => {
    const result = await api(`/api/events/${encodeURIComponent(eventId)}/closure`, { method: 'POST', body: JSON.stringify({ note: String(data.get('note') || '') }) });
    state.detail = result;
    await reload();
    toast('已记录运营核验并结案。');
  }, '确认结案');
}

function openSimulation() {
  openModal('异常规则演练', `<p class="role-notice">生成一条模拟观测并运行现有阈值规则。事件详情会标明演示来源。</p><label class="form-label">观测指标<select class="select-field" name="metric"><option value="european_aqi">空气质量 AQI（阈值 100）</option><option value="congestion_index">交通拥堵指数（阈值 75）</option><option value="resource_occupancy">公共资源占用率（阈值 90）</option></select></label><label class="form-label">模拟观测值<input class="field" name="value" type="number" min="0" max="500" step="1" value="118" required /></label>`, async data => {
    const result = await api('/api/operations/simulate', { method: 'POST', body: JSON.stringify({ metric: data.get('metric'), value: Number(data.get('value')) }) });
    if (result.event?.id) state.selectedEvent = result.event.id;
    state.filter = 'ALL';
    await reload();
    const message = result.event?.created ? '规则命中，已新建待处理事件。' : result.event?.duplicate ? '命中已有活跃事件，已去重并追加观测。' : '观测已记录，未触发告警规则。';
    toast(message, 'success');
  }, '运行规则检测');
}

async function loadAudits() {
  const container = document.querySelector('#audit-list');
  if (!container) return;
  container.innerHTML = '<div class="loading-state"><span class="spinner"></span>正在读取审计记录…</div>';
  const result = await api('/api/audits');
  container.innerHTML = result.audits.length ? result.audits.slice(0, 8).map(item => `<div class="audit-row"><span class="audit-time">${fmtTime(item.created_at, true)}</span><span class="audit-action">${esc(item.action)} · ${esc(item.entity_type)} ${esc(item.entity_id)}</span><span class="audit-actor">${esc(item.actor)}</span></div>`).join('') : '<div class="empty-state">暂无审计记录。</div>';
}

function showError(error) {
  toast(error?.message || '操作失败，请稍后重试。', 'error');
}

document.querySelectorAll('[data-role]').forEach(button => button.addEventListener('click', () => setRole(button.dataset.role)));
document.querySelectorAll('.main-nav [data-nav]').forEach(button => button.addEventListener('click', () => goTo(button.dataset.nav)));
document.querySelector('.brand[data-nav]').addEventListener('click', event => { event.preventDefault(); goTo('city'); });
document.querySelector('#refresh-all').addEventListener('click', () => reload().catch(showError));

main.addEventListener('click', async event => {
  const eventRowElement = event.target.closest('[data-event]');
  if (eventRowElement) {
    selectEvent(eventRowElement.dataset.event).catch(showError);
    return;
  }
  const filter = event.target.closest('[data-filter]');
  if (filter) { state.filter = filter.dataset.filter; render(); return; }
  const query = event.target.closest('[data-query]');
  if (query) {
    const input = document.querySelector('#query-form [name="question"]');
    input.value = query.dataset.query;
    input.form.requestSubmit();
    return;
  }
  const control = event.target.closest('[data-action]');
  if (!control) return;
  const action = control.dataset.action;
  try {
    if (action === 'refresh-data') await refreshData();
    else if (action === 'simulate-open') openSimulation();
    else if (action === 'investigate') await investigate(control.dataset.eventId);
    else if (action === 'decision') requestDecision(control.dataset.plan, control.dataset.decision);
    else if (action === 'modify-plan') requestModification(control.dataset.plan);
    else if (action === 'execute') executePlan(control.dataset.plan);
    else if (action === 'close-event') requestEventClosure(control.dataset.eventId);
    else if (action === 'load-audits') await loadAudits();
    else if (action === 'close-modal') modalRoot.innerHTML = '';
  } catch (error) { showError(error); }
});

main.addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.target;
  const data = new FormData(form);
  const submit = form.querySelector('[type="submit"]');
  if (submit) submit.disabled = true;
  try {
    if (form.id === 'query-form') {
      state.queryResult = await api('/api/citizen/query', { method: 'POST', body: JSON.stringify({ question: data.get('question') }) });
      render();
    } else if (form.id === 'report-form') {
      const result = await api('/api/reports', { method: 'POST', body: JSON.stringify({ issue_type: data.get('issue_type'), description: data.get('description'), location: data.get('location'), contact: data.get('contact'), confirmed: data.get('confirmed') === 'on', idempotency_key: state.reportKey }) });
      state.reportResult = result;
      state.trackingResult = null;
      state.reportKey = crypto.randomUUID();
      await reload();
      toast(`已提交，跟踪编号 ${result.tracking_code}`);
    } else if (form.id === 'tracking-form') {
      state.trackingResult = await api(`/api/reports/${encodeURIComponent(data.get('tracking_code'))}`);
      state.trackingResult.status = ({ RECEIVED: '已收到', UNDER_REVIEW: '运营审核中', IN_PROGRESS: '处理中，待现场核验', RESOLVED: '已核验结案', CANCELLED: '已取消' })[state.trackingResult.status] || '状态更新中';
      render();
    }
  } catch (error) { showError(error); }
  finally {
    if (submit?.isConnected) submit.disabled = false;
  }
});

main.addEventListener('change', async event => {
  const toggle = event.target.closest('[data-rule-toggle]');
  const thresholdInput = event.target.closest('[data-threshold]');
  if (!toggle && !thresholdInput) return;
  if (state.role !== 'admin') { showError(new Error('请切换到管理员演示角色。')); return; }
  const ruleId = toggle?.dataset.ruleToggle || thresholdInput.dataset.threshold;
  const rule = state.data.rules.find(item => item.id === ruleId);
  try {
    const body = toggle ? { enabled: toggle.checked } : { threshold: Number(thresholdInput.value) };
    await api(`/api/admin/rules/${encodeURIComponent(ruleId)}`, { method: 'PATCH', body: JSON.stringify(body) });
    await reload();
    toast(`已更新规则“${rule.name}”。`);
  } catch (error) { showError(error); await reload().catch(() => {}); }
});

modalRoot.addEventListener('click', event => {
  const close = event.target.closest('[data-action="close-modal"]');
  if (close && (close.classList.contains('modal-backdrop') || close.tagName === 'BUTTON')) modalRoot.innerHTML = '';
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') modalRoot.innerHTML = '';
});

reload({ preserveSelection: false }).catch(error => {
  main.innerHTML = `<section class="surface"><div class="surface-body"><h1>CitySense 无法连接</h1><p class="page-subtitle">${esc(error.message)}</p><p class="page-subtitle">请从 citysense-app 文件夹运行 python server.py 后重试。</p></div></section>`;
});

window.setInterval(() => {
  if (state.data && !document.hidden) reload().catch(() => {});
}, 60000);
