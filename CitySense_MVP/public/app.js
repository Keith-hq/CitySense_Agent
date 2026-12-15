const state = {
  role: 'citizen',
  page: 'city',
  data: null,
  detail: null,
  filter: 'ALL',
  queryResult: null,
  queryError: '',
  queryBusy: false,
  answeredQuestion: '',
  reportResult: null,
  trackingResult: null,
  reportKey: crypto.randomUUID(),
  reportDraft: { issue_type: '', location: '', description: '', contact: '', confirmed: false },
  queryDraft: '',
  trackingDraft: '',
  eventSearch: '',
  drawer: null,
  audits: null,
  auditError: '',
};

const main = document.querySelector('#main-content');
const toastRegion = document.querySelector('#toast-region');
const drawer = document.querySelector('#drawer');
const modalRoot = document.querySelector('#modal-root');
let eventSequence = 0;
let auditSequence = 0;
let drawerOpener = null;
let reloadSequence = 0;


function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
}

const shanghaiTime = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit' });
const shanghaiDateTime = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });

function fmtTime(value, includeDate = false) {
  const date = value ? new Date(value) : null;
  if (!date || Number.isNaN(date.getTime())) return '时间未知';
  return (includeDate ? shanghaiDateTime : shanghaiTime).format(date);
}

function timeTag(value, includeDate = true, className = '') {
  return value ? `<time class="${className}" datetime="${esc(value)}">${fmtTime(value, includeDate)}</time>` : '时间未知';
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
  const region = drawer.open ? drawer.querySelector('.drawer-feedback') : toastRegion;
  region.replaceChildren();
  const item = document.createElement('div');
  item.className = `toast ${type}`;
  item.textContent = message;
  region.append(item);
  setTimeout(() => item.remove(), 3600);
}

async function reload({ updateDrawer = false } = {}) {
  const sequence = ++reloadSequence;
  const role = state.role;
  let data;
  try {
    data = await api('/api/bootstrap');
    if (role !== state.role || sequence !== reloadSequence) return;
    if (role !== 'citizen') data.events = (await api('/api/events')).events;
  } catch (error) {
    if (sequence !== reloadSequence) return;
    throw error;
  }
  if (role !== state.role || sequence !== reloadSequence) return;
  state.data = data;
  render();
  if (updateDrawer && state.drawer === 'event') refreshDrawer();
}

function setRole(role) {
  if (state.data && state.role === role) return;
  closeDrawer({ restoreFocus: false });
  eventSequence++;
  state.role = role;
  state.page = role === 'citizen' ? 'city' : role === 'admin' ? 'sources' : 'operations';
  state.detail = null;
  state.data = null;
  render();
  reload().catch(showLoadError);
}

function goTo(page) {
  if (state.role === 'citizen' && page !== 'city') return;
  if (state.page === page) return;
  closeDrawer({ restoreFocus: false });
  eventSequence++;
  state.page = page;
  render();
  if (state.data) main.focus({ preventScroll: true });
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

function metricFor(metric) {
  return state.data?.observations?.find(item => item.metric === metric);
}

function observationMeta(item, full = false) {
  const sourceUnavailable = item.source_status && item.source_status !== 'ONLINE';
  const warning = sourceUnavailable ? '源不可用' : item.current === false ? '可能已过期' : '';
  const period = ['rain', 'showers', 'precipitation', 'snowfall'].includes(item.metric) && item.interval_seconds
    ? `<span>${number(item.interval_seconds / 60)} 分钟累计</span>` : '';
  return `<span class="metadata">${full ? `<span>${esc(item.source_name)}</span>` : ''}<span>${item.simulated ? '演示数据' : '网格估算'}</span>${timeTag(item.observed_at)}${period}${warning ? `<strong class="stale">${warning}</strong>` : ''}</span>`;
}

function observationCard(metric, label, full = false) {
  const item = metricFor(metric);
  const value = item?.description ? esc(item.description) : item?.value == null ? '暂无数据' : `${number(item.value, 1)} <span class="unit">${esc(item.unit)}</span>`;
  const site = item?.location?.split('·').slice(2).join('·').trim();
  return `<div class="observation-item"><dt>${esc(label)}</dt><dd>${value}</dd>${item ? `<dd class="observation-meta">${site ? `<span class="observation-site">${esc(site)}</span>` : ''}${observationMeta(item, full)}</dd>` : ''}</div>`;
}

function pageHeading(title, actions = '', context = '') {
  return `<div class="page-heading"><div><h1>${esc(title)}</h1>${context ? `<p class="page-context">${esc(context)}</p>` : ''}</div>${actions ? `<div class="heading-actions">${actions}</div>` : ''}</div>`;
}

function render() {
  document.querySelectorAll('[data-role]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.role === state.role)));
  document.querySelector('.main-nav').hidden = state.role === 'citizen';
  document.querySelectorAll('.main-nav [data-nav]').forEach(button => {
    if (button.dataset.nav === state.page) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  if (!state.data) {
    main.innerHTML = '<div class="loading-state" role="status"><span class="spinner" aria-hidden="true"></span>加载中…</div>';
    return;
  }
  if (state.page === 'city') main.innerHTML = renderCity();
  else if (state.page === 'sources') main.innerHTML = renderSources();
  else main.innerHTML = renderOperations();
}

const queryExamples = [
  ['空气质量', '查询徐汇区空气质量'],
  ['天气', '徐汇区天气怎么样'],
  ['交通', '漕溪路交通拥堵吗'],
  ['公共资源', '公共资源占用情况'],
];

function queryFeedback() {
  if (state.queryError) return `<div class="query-error" role="alert">${esc(state.queryError)}</div>`;
  if (!state.queryResult) return '';
  const { answer, items = [], forecast } = state.queryResult;
  const sources = items.map(item => `<li><strong>${esc(item.label)}</strong><span>${item.description ? esc(item.description) : `${esc(item.value)} ${esc(item.unit)}`}</span>${observationMeta(item, true)}</li>`).join('');
  return `<article class="query-answer" aria-label="模型回答" tabindex="-1"><h3 class="answered-question">${esc(state.answeredQuestion)}</h3><div class="model-answer">${esc(answer)}</div>${sources || forecast ? `<details class="query-sources"><summary>模型参考数据</summary><ul>${sources}${forecast ? `<li><strong>天气预报</strong>${forecastMeta(forecast)}</li>` : ''}</ul></details>` : ''}</article>`;
}

function syncQuery() {
  const form = main.querySelector('#query-form');
  if (!form) return;
  form.setAttribute('aria-busy', String(state.queryBusy));
  const submit = form.querySelector('[type="submit"]');
  submit.disabled = state.queryBusy;
  submit.textContent = state.queryBusy ? '查询中…' : '查询';
  main.querySelectorAll('[data-query]').forEach(button => { button.disabled = state.queryBusy; });
  main.querySelector('#query-status').textContent = state.queryBusy ? '查询中' : state.queryResult ? '查询完成。可在下方查看模型回答。' : '';
  main.querySelector('#query-feedback').innerHTML = queryFeedback();
}

function renderCity() {
  const actions = state.role === 'citizen' ? '' : '<button class="button" type="button" data-action="refresh-data">刷新数据源</button>';
  return `${pageHeading('城市服务', actions, '上海市徐汇区')}
    <section class="query-panel" aria-labelledby="query-title">
      <h2 id="query-title">查询城市信息</h2>
      <form id="query-form" class="query-form" aria-busy="${state.queryBusy}">
        <label class="visually-hidden" for="city-question">城市信息问题</label>
        <input id="city-question" class="field" name="question" maxlength="200" value="${esc(state.queryDraft)}" placeholder="输入问题" required />
        <button class="button primary" type="submit" ${state.queryBusy ? 'disabled' : ''}>${state.queryBusy ? '查询中…' : '查询'}</button>
      </form>
      <div class="query-examples">${queryExamples.map(([label, question]) => `<button type="button" class="example-chip" data-query="${esc(question)}" ${state.queryBusy ? 'disabled' : ''}>${label}</button>`).join('')}</div>
      <p id="query-status" class="visually-hidden" role="status"></p>
      <div id="query-feedback">${queryFeedback()}</div>
    </section>
    <div class="city-grid">
      <section aria-labelledby="observations-title">
        <div class="section-heading"><h2 id="observations-title">城市观测</h2><button class="button text-button" type="button" data-action="open-weather" aria-haspopup="dialog">天气、空气与预报</button></div>
        <dl class="observation-grid">
          ${observationCard('european_aqi', '欧洲空气质量指数')}
          ${observationCard('pm2_5', 'PM2.5')}
          ${observationCard('temperature_2m', '气温')}
          ${observationCard('wind_speed_10m', '风速')}
          ${observationCard('congestion_index', '交通拥堵指数')}
          ${observationCard('resource_occupancy', '公共资源占用率')}
        </dl>
      </section>
      <section class="facility-section" aria-labelledby="facility-title">
        <div class="section-heading"><h2 id="facility-title">公共设施</h2></div>
        <div class="facility-actions">
          ${state.role === 'citizen' ? '<button class="button primary" type="button" data-action="open-report" aria-haspopup="dialog">报告设施问题</button>' : ''}
          <button class="button ${state.role === 'citizen' ? '' : 'primary'}" type="button" data-action="open-tracking" aria-haspopup="dialog">查询处理进度</button>
        </div>
      </section>
    </div>`;
}

function renderReport() {
  if (state.reportResult) return `<div class="report-result" tabindex="-1"><p>设施问题已收到</p><dl><div><dt>跟踪编号</dt><dd><strong>${esc(state.reportResult.tracking_code)}</strong></dd></div></dl><button class="button primary" type="button" data-action="open-tracking">查询此问题进度</button><button class="button" type="button" data-action="new-report">再报一个问题</button></div>`;
  const draft = state.reportDraft;
  const options = ['道路设施', '环境卫生', '公共资源', '照明设施', '其他'];
  return `<form id="report-form" class="drawer-form">
    <label class="form-label">问题类型<select class="select-field" name="issue_type" required><option value="">请选择</option>${options.map(text => `<option ${draft.issue_type === text ? 'selected' : ''}>${text}</option>`).join('')}</select></label>
    <label class="form-label">问题地点<input class="field" name="location" maxlength="160" value="${esc(draft.location)}" required /></label>
    <label class="form-label">问题描述<textarea class="textarea-field" name="description" minlength="5" maxlength="1000" required>${esc(draft.description)}</textarea></label>
    <label class="form-label">联系电话（选填）<input class="field" name="contact" type="tel" maxlength="80" value="${esc(draft.contact)}" /></label>
    <label class="checkbox-row"><input type="checkbox" name="confirmed" ${draft.confirmed ? 'checked' : ''} required /><span>我确认信息准确，同意提交处理。</span></label>
    <button class="button primary" type="submit">提交问题</button>
  </form>`;
}

function renderTracking() {
  const result = state.trackingResult;
  return `<form id="tracking-form" class="drawer-form"><label class="form-label">跟踪编号<input id="tracking-code" class="field" name="tracking_code" value="${esc(state.trackingDraft)}" spellcheck="false" required /></label><button class="button primary" type="submit">查询进度</button></form>
    ${result ? `<div class="tracking-result" role="status" tabindex="-1"><strong>${esc(result.status)}</strong><p>${esc(result.issue_type)} · ${esc(result.location)}</p><p>${esc(result.tracking_code)} · ${timeTag(result.created_at)}</p></div>` : ''}`;
}

function forecastMeta(forecast) {
  if (!forecast) return '';
  return `<span class="metadata"><span>${esc(forecast.source_name || 'Open-Meteo')}</span>${timeTag(forecast.fetched_at)}${forecast.current === false ? '<strong class="stale">可能已过期</strong>' : ''}</span>`;
}

function forecastTable(label, values, daily = false) {
  const temperature = value => value == null ? '—' : number(value, 1);
  const probability = value => value == null ? '—' : `${number(value)}%`;
  return `<section class="forecast-section" aria-label="${label}"><h4>${label}</h4>${values.length ? `<table class="forecast-table" aria-label="${label}"><thead><tr><th scope="col">${daily ? '日期' : '时间'}</th><th scope="col">天气</th><th scope="col">气温 °C</th><th scope="col">降水概率</th></tr></thead><tbody>${values.map(row => `<tr class="forecast-row"><th scope="row">${daily ? `<time datetime="${esc(row.date)}">${esc(row.date.slice(5).replace('-', '/'))}</time>` : timeTag(row.valid_at)}</th><td>${esc(row.weather_description || '未知')}</td><td>${daily ? `${temperature(row.temperature_2m_min)} 至 ${temperature(row.temperature_2m_max)}` : temperature(row.temperature_2m)}</td><td>${probability(daily ? row.precipitation_probability_max : row.precipitation_probability)}</td></tr>`).join('')}</tbody></table>` : '<p class="empty-state">暂无预报</p>'}</section>`;
}

function renderWeather() {
  const weather = [['weather_code','天气状况'],['temperature_2m','气温'],['apparent_temperature','体感温度'],['relative_humidity_2m','相对湿度'],['precipitation','降水量'],['rain','降雨量'],['showers','阵雨量'],['snowfall','降雪量'],['cloud_cover','云量'],['surface_pressure','地面气压'],['wind_speed_10m','风速'],['wind_direction_10m','风向'],['wind_gusts_10m','阵风']];
  const air = [['european_aqi','欧洲 AQI'],['pm2_5','PM2.5'],['pm10','PM10'],['nitrogen_dioxide','二氧化氮'],['ozone','臭氧'],['sulphur_dioxide','二氧化硫'],['carbon_monoxide','一氧化碳']];
  const forecast = state.data.forecast;
  const group = (title, metrics) => `<section class="weather-section"><h3>${title}</h3><dl class="observation-grid">${metrics.map(([key, label]) => observationCard(key, label, true)).join('')}</dl></section>`;
  return `${group('当前天气', weather)}
    <section class="weather-section"><div class="section-heading"><h3>天气预报</h3>${forecastMeta(forecast)}</div>
      ${forecastTable('逐小时预报', (forecast?.hourly || []).slice(0, 6))}
      ${forecastTable('未来三天', forecast?.daily || [], true)}
    </section>
    ${group('空气质量', air)}`;
}

const drawerViews = {
  report: { title: '报告设施问题', render: renderReport, initialFocus: '[name="issue_type"]' },
  tracking: { title: '查询处理进度', render: renderTracking, initialFocus: '#tracking-code' },
  event: { title: () => state.detail?.title || '事件详情', render: renderEventDetail },
  audits: { title: '审计记录', render: renderAudits },
  weather: { title: '天气、空气与预报', render: renderWeather },
};

function refreshDrawer(focusSelector) {
  if (!state.drawer) return;
  const view = drawerViews[state.drawer];
  const title = typeof view.title === 'function' ? view.title() : view.title;
  const isOpen = drawer.open;
  const scroll = drawer.querySelector('.drawer-content')?.scrollTop ?? 0;
  drawer.innerHTML = `<header class="drawer-head"><h2 id="drawer-title">${esc(title)}</h2><button class="icon-button drawer-close" type="button" data-action="close-drawer" aria-label="关闭面板">×</button></header><div class="drawer-feedback" role="status"></div><div class="drawer-content">${view.render()}</div>`;
  if (!isOpen) drawer.showModal();
  const focus = focusSelector ? drawer.querySelector(focusSelector) : null;
  (focus || drawer.querySelector('.drawer-close'))?.focus({ preventScroll: true });
  drawer.querySelector('.drawer-content').scrollTop = focusSelector ? 0 : scroll;
}

function openDrawer(name, opener) {
  if (!drawer.open) drawerOpener = opener;
  state.drawer = name;
  refreshDrawer(drawerViews[name].initialFocus || '.drawer-close');
}

function closeDrawer({ restoreFocus = true } = {}) {
  if (!drawer.open) return;
  drawer.close();
  drawer.innerHTML = '';
  state.drawer = null;
  if (restoreFocus && drawerOpener) {
    const { action, event } = drawerOpener.dataset;
    const refreshed = event ? main.querySelector(`[data-event="${CSS.escape(event)}"]`) : action ? main.querySelector(`[data-action="${CSS.escape(action)}"]`) : null;
    (drawerOpener.isConnected ? drawerOpener : refreshed || main).focus({ preventScroll: true });
  }
  drawerOpener = null;
}

function eventRow(event) {
  return `<li><button type="button" class="event-row" data-event="${esc(event.id)}" aria-haspopup="dialog">
    <span class="event-title">${esc(event.title)}</span><span class="event-row-status">${statusBadge(event.status)}</span>
    <span class="event-meta"><span>${esc(event.location)}</span>${severityBadge(event.severity)}${timeTag(event.detected_at)}</span>
    <span class="row-arrow" aria-hidden="true">›</span>
  </button></li>`;
}

const activeStatuses = new Set(['OPEN', 'IN_PROGRESS', 'SIMULATED_COMPLETE']);
const eventFilters = [
  ['ALL', '全部', () => true],
  ['PENDING_APPROVAL', '待审批', event => event.status === 'PENDING_APPROVAL'],
  ['ACTIVE', '待处理', event => activeStatuses.has(event.status)],
  ['RESOLVED', '已结案', event => event.status === 'RESOLVED'],
];

function filteredEvents() {
  const search = state.eventSearch.trim().toLowerCase();
  const matchFilter = eventFilters.find(([key]) => key === state.filter)[2];
  return (state.data.events || []).filter(event => matchFilter(event) && (!search || `${event.title} ${event.location} ${event.summary}`.toLowerCase().includes(search)));
}

function eventList() {
  const events = filteredEvents();
  return events.length ? `<ul class="event-list">${events.map(eventRow).join('')}</ul>` : '<p class="empty-state" role="status">没有符合条件的事件。</p>';
}

function renderOperations() {
  const all = state.data.events || [];
  const actions = '<button class="button" type="button" data-action="refresh-data">刷新数据源</button><button class="button" type="button" data-action="open-audits" aria-haspopup="dialog">审计记录</button><button class="button primary" type="button" data-action="simulate-open" aria-haspopup="dialog">异常演练</button>';
  return `${pageHeading('运营事件中心', actions)}
    <section class="surface event-queue" aria-label="事件队列">
      <div class="queue-controls">
        <div class="event-filters" role="group" aria-label="按事件状态筛选">${eventFilters.map(([key, label, match]) => `<button type="button" class="filter-button" data-filter="${key}" aria-pressed="${key === state.filter}">${label} <span>${all.filter(match).length}</span></button>`).join('')}</div>
        <label class="visually-hidden" for="event-search">搜索事件</label><input id="event-search" type="search" class="field" placeholder="搜索事件名称、地点或描述" value="${esc(state.eventSearch)}" />
      </div>
      <div id="event-results">${eventList()}</div>
    </section>`;
}

function renderEventDetail() {
  const detail = state.detail;
  if (!detail) return '<p class="empty-state">无法读取事件详情。</p>';
  const latestPlan = detail.plans?.[0];
  const evidence = detail.evidence || [];
  const actionPanel = renderPlanActions(detail, latestPlan);
  const planBadge = latestPlan?.status === 'PENDING_APPROVAL' ? 'pending' : latestPlan?.status === 'APPROVED' ? 'resolved' : 'open';
  const actions = items => `<ul class="action-list">${items.map(item => `<li>${esc(item.label)} · ${esc(item.target)}</li>`).join('')}</ul>`;
  return `<div class="event-detail">
    <div class="event-detail-meta">${statusBadge(detail.status)}${severityBadge(detail.severity)}<span>${esc(detail.location)}</span></div>
    <p class="detail-description">${esc(detail.summary)}</p>
    <dl class="detail-facts">
      ${detail.source_observation_id ? `<div><dt>触发值</dt><dd>${number(detail.value, 1)} ${esc(detail.unit)}</dd></div>` : '<div><dt>来源</dt><dd>市民上报</dd></div>'}
      <div><dt>发现时间</dt><dd>${timeTag(detail.detected_at)}</dd></div>
      <div><dt>最近更新</dt><dd>${timeTag(detail.updated_at)}</dd></div>
    </dl>
    <section class="detail-section"><h3>调查证据</h3>
      ${evidence.length ? `<ul class="evidence-list">${evidence.map(item => `<li class="evidence-item"><p>${esc(item.summary)}</p><p class="metadata"><span>${esc(item.source_name)}</span>${timeTag(item.observed_at)}<span>${item.simulated ? '演示数据' : '待核验'}</span></p></li>`).join('')}</ul>` : '<p class="muted">暂无证据</p>'}
      ${detail.investigation || detail.source_observation_id ? `<details class="detail-record"><summary>调查记录</summary>${detail.source_observation_id ? `<p>观测编号 ${esc(detail.source_observation_id)}</p>` : ''}${detail.investigation ? `<p>${esc(detail.investigation.id)} · ${esc(detail.investigation.status)} · ${timeTag(detail.investigation.completed_at || detail.investigation.started_at)}</p>` : ''}</details>` : ''}
      ${latestPlan ? '' : actionPanel}
    </section>
    ${latestPlan ? `<section class="detail-section"><h3>处置方案</h3><div class="plan-box"><div class="section-heading"><strong>${esc(latestPlan.title)}</strong><span class="badge ${planBadge}">v${esc(latestPlan.version)} · ${esc(planStatus(latestPlan.status))}</span></div><p>${esc(latestPlan.summary)}</p>${actions(latestPlan.actions || [])}${actionPanel}</div></section>` : ''}
    ${detail.approvals?.length ? `<section class="detail-section"><h3>审批记录</h3><ul class="record-list">${detail.approvals.slice(0, 3).map(item => `<li><strong>${decisionLabel(item.decision)}</strong> <span class="metadata"><span>${esc(item.approver)}</span>${timeTag(item.decided_at)}</span>${item.note ? `<p>${esc(item.note)}</p>` : ''}</li>`).join('')}</ul></section>` : ''}
    ${detail.actions?.length ? `<section class="detail-section"><h3>模拟回执</h3><ul class="record-list">${detail.actions.map(item => `<li><p>${esc(item.receipt.message)}</p><p class="metadata"><span>${esc(item.action_type)}</span><span>${esc(item.status)}</span><span>${esc(item.receipt.reference)}</span></p></li>`).join('')}</ul></section>` : ''}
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

function sourceStatus(source) {
  if (source.status !== 'ONLINE') return '<span class="badge pending">源不可用</span>';
  if (source.kind === 'citizen') return '<span class="badge open">市民提交</span>';
  if (source.simulated) return '<span class="badge simulated">演示数据</span>';
  return '<span class="badge resolved">可用</span>';
}

function renderSources() {
  const { sources = [], rules = [] } = state.data;
  const canEdit = state.role === 'admin';
  const rows = sources.map(source => `<tr><th scope="row"><details><summary>${esc(source.name)}</summary><p class="muted">${esc(source.detail)}</p><code>${esc(source.id)}</code></details></th><td>${sourceStatus(source)}</td><td>${source.last_sync ? timeTag(source.last_sync) : '尚未同步'}</td></tr>`).join('');
  const ruleRows = rules.map(rule => `<tr><th scope="row">${esc(rule.name)}</th><td><div class="rule-threshold"><span aria-hidden="true">${esc(rule.operator)}</span>${canEdit ? `<input class="threshold-input" type="number" min="0" max="500" step="any" required value="${esc(rule.threshold)}" data-threshold="${esc(rule.id)}" aria-label="${esc(rule.name)}的阈值（${esc(rule.unit)}）" />` : `<span>${esc(rule.threshold)}</span>`}<span>${esc(rule.unit)}</span></div></td><td>${canEdit ? `<input class="toggle" type="checkbox" ${rule.enabled ? 'checked' : ''} data-rule-toggle="${esc(rule.id)}" aria-label="启用${esc(rule.name)}" />` : rule.enabled ? '已启用' : '已停用'}</td></tr>`).join('');
  const actions = '<button class="button" type="button" data-action="refresh-data">刷新数据源</button>';
  return `${pageHeading('数据源与检测规则', actions)}
    <div class="data-grid">
      <section class="surface" aria-labelledby="source-title">
        <div class="surface-head"><h2 id="source-title">数据源</h2></div>
        <table class="data-table source-table" aria-labelledby="source-title"><thead><tr><th scope="col">名称</th><th scope="col">状态</th><th scope="col">最近同步</th></tr></thead><tbody>${rows}</tbody></table>
      </section>
      <section class="surface" aria-labelledby="rules-title">
        <div class="surface-head"><h2 id="rules-title">检测规则</h2></div>
        <table class="data-table rule-table" aria-labelledby="rules-title"><thead><tr><th scope="col">事件</th><th scope="col">触发阈值</th><th scope="col">启用</th></tr></thead><tbody>${ruleRows}</tbody></table>
      </section>
    </div>`;
}

async function refreshData(button) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = '刷新中…';
  try {
    const result = await api('/api/data/refresh', { method: 'POST', body: '{}' });
    await reload();
    (button.isConnected ? button : main.querySelector('[data-action="refresh-data"]'))?.focus({ preventScroll: true });
    toast(result.live ? `已更新 ${result.observations.length} 条数据。` : '数据源暂不可用。已保留上次数据。', result.live ? 'success' : 'error');
  } finally {
    if (button.isConnected) { button.disabled = false; button.textContent = label; }
  }
}

async function selectEvent(button) {
  const sequence = ++eventSequence;
  const id = button.dataset.event;
  button.setAttribute('aria-busy', 'true');
  try {
    const detail = await api(`/api/events/${encodeURIComponent(id)}`);
    if (sequence !== eventSequence || state.page !== 'operations') return;
    state.detail = detail;
    openDrawer('event', button);
  } catch (error) {
    if (sequence === eventSequence) showError(error);
  } finally {
    button.removeAttribute('aria-busy');
  }
}

function openModal(title, body, onSubmit, submitLabel, style = 'primary') {
  modalRoot.innerHTML = `<div class="modal-head"><h2 id="modal-title">${esc(title)}</h2><button class="icon-button" type="button" data-action="close-modal" aria-label="关闭">×</button></div><form id="modal-form"><div class="modal-body">${body}<p class="form-error" role="alert"></p></div><div class="modal-actions"><button class="button" type="button" data-action="close-modal">取消</button><button class="button ${style}" type="submit">${esc(submitLabel)}</button></div></form>`;
  const form = modalRoot.querySelector('#modal-form');
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const submit = form.querySelector('[type="submit"]');
    const alert = form.querySelector('.form-error');
    form.setAttribute('aria-busy', 'true');
    alert.textContent = '';
    submit.disabled = true;
    try {
      await onSubmit(new FormData(form));
      closeModal({ afterSubmit: true });
    } catch (error) {
      alert.textContent = errorMessage(error);
      submit.disabled = false;
      submit.focus();
    } finally {
      form.removeAttribute('aria-busy');
    }
  });
  modalRoot.showModal();
  (form.querySelector('input, textarea, select') || form.querySelector('[data-action="close-modal"]'))?.focus();
}

function closeModal({ afterSubmit = false } = {}) {
  if (!afterSubmit && modalRoot.querySelector('[aria-busy="true"]')) return;
  modalRoot.close();
  modalRoot.innerHTML = '';
  if (afterSubmit && drawer.open) (drawer.querySelector('.approval-actions .button') || drawer.querySelector('.drawer-close'))?.focus({ preventScroll: true });
}

async function decide(planId, decision, formData) {
  if (!state.detail) return;
  const body = { decision, expected_version: state.detail.plans[0].version, note: String(formData.get('note') || '') };
  if (decision === 'MODIFY') body.modification = { title: String(formData.get('title') || ''), summary: String(formData.get('summary') || '') };
  const result = await api(`/api/events/${encodeURIComponent(state.detail.id)}/plans/${encodeURIComponent(planId)}/decision`, { method: 'POST', body: JSON.stringify(body) });
  state.detail = result;
  await reload({ updateDrawer: true });
  toast(decision === 'APPROVE' ? '方案已批准，动作仍需单独执行。' : decision === 'REJECT' ? '方案已驳回，未执行任何动作。' : '已创建新版本，必须重新审批。');
}

function requestDecision(planId, decision) {
  const detail = state.detail;
  const plan = detail?.plans?.[0];
  if (!plan) return;
  if (decision === 'APPROVE') {
    openModal('批准处置方案', `<div class="notice-band">批准 v${plan.version} 后，模拟执行仍需另行确认。</div><label class="form-label">审批备注（选填）<textarea class="textarea-field" name="note" maxlength="300"></textarea></label>`, data => decide(planId, decision, data), '确认批准');
  } else if (decision === 'REJECT') {
    openModal('驳回处置方案', `<div class="notice-band">此版本将失效，事件退回待处理。</div><label class="form-label">驳回原因<textarea class="textarea-field" name="note" minlength="3" maxlength="300" required></textarea></label>`, data => decide(planId, decision, data), '确认驳回', 'danger');
  }
}

function requestModification(planId) {
  const plan = state.detail?.plans?.[0];
  if (!plan) return;
  openModal('修改方案并提交新版本', `<div class="notice-band">保存为 v${plan.version + 1}，旧版失效，新版需重新审批。</div><label class="form-label">方案标题<input class="field" name="title" minlength="4" maxlength="120" value="${esc(plan.title)}" required /></label><label class="form-label">方案说明<textarea class="textarea-field" name="summary" minlength="8" maxlength="1000" required>${esc(plan.summary)}</textarea></label><label class="form-label">修改备注（选填）<textarea class="textarea-field" name="note" maxlength="300"></textarea></label>`, data => decide(planId, 'MODIFY', data), '保存为新版本');
}

async function investigate(eventId) {
  const result = await api(`/api/events/${encodeURIComponent(eventId)}/investigations`, { method: 'POST', body: '{}' });
  const sameEvent = state.drawer === 'event' && state.detail?.id === eventId;
  if (sameEvent) state.detail = result;
  await reload({ updateDrawer: sameEvent });
  if (sameEvent) drawer.querySelector('.approval-actions .button')?.focus({ preventScroll: true });
  toast('调查完成，方案待审批。');
}

async function executePlan(planId) {
  const plan = state.detail?.plans?.[0];
  if (!plan) return;
  openModal('执行模拟动作', `<div class="notice-band">仅记录模拟回执，不发送通知或工单。</div><div class="action-list">${plan.actions.map(action => `<div class="action-item">${esc(action.label)} · ${esc(action.target)}</div>`).join('')}</div>`, async () => {
    const result = await api(`/api/events/${encodeURIComponent(state.detail.id)}/actions`, { method: 'POST', body: JSON.stringify({ plan_id: planId, expected_version: plan.version }) });
    state.detail = await api(`/api/events/${encodeURIComponent(state.detail.id)}`);
    await reload({ updateDrawer: true });
    toast(result.idempotent_replay ? '该方案动作已执行，重复请求已去重。' : '模拟回执已记录，事件等待现场核验。');
  }, '执行模拟动作');
}

function requestEventClosure(eventId) {
  openModal('确认现场处理完成', '<div class="notice-band">仅在现场核验完成后结案。</div><label class="form-label">现场核验说明<textarea class="textarea-field" name="note" minlength="8" maxlength="500" required></textarea></label>', async data => {
    const result = await api(`/api/events/${encodeURIComponent(eventId)}/closure`, { method: 'POST', body: JSON.stringify({ note: String(data.get('note') || '') }) });
    state.detail = result;
    await reload({ updateDrawer: true });
    toast('已记录运营核验并结案。');
  }, '确认结案');
}

function openSimulation() {
  const rules = (state.data.rules || []).filter(rule => ['european_aqi', 'congestion_index', 'resource_occupancy'].includes(rule.metric));
  const options = rules.map(rule => `<option value="${esc(rule.metric)}" ${rule.metric === 'european_aqi' ? 'selected' : ''}>${esc(rule.name)} (${rule.enabled ? `${esc(rule.operator)} ${esc(rule.threshold)} ${esc(rule.unit)}` : '已停用'})</option>`).join('');
  openModal('异常演练', `<label class="form-label">观测指标<select class="select-field" name="metric" required>${options}</select></label><label class="form-label">模拟观测值<input class="field" name="value" type="number" min="0" max="500" step="1" value="118" required /></label>`, async data => {
    const result = await api('/api/operations/simulate', { method: 'POST', body: JSON.stringify({ metric: data.get('metric'), value: Number(data.get('value')) }) });
    state.filter = 'ALL';
    await reload();
    const message = result.event?.created ? '已创建演练事件。' : result.event?.duplicate ? '已有活跃事件，已追加观测。' : '已记录观测，未触发规则。';
    toast(message);
  }, '运行检测');
}


function renderAudits() {
  if (state.auditError) return `<p class="form-error" role="alert">${esc(state.auditError)}</p><button type="button" class="button" data-action="load-audits">重试</button>`;
  if (!state.audits) return '<p role="status" class="loading-state"><span class="spinner" aria-hidden="true"></span>加载中…</p>';
  if (!state.audits.length) return '<p class="empty-state">暂无审计记录</p>';
  const labels = {
    RULE_UPDATED: '更新规则', PLAN_APPROVE: '批准方案', PLAN_REJECT: '驳回方案', PLAN_MODIFY: '修改方案',
    RULE_EVENT_UPDATED: '更新规则事件', RULE_EVENT_CREATED: '创建规则事件', CITIZEN_REPORT_SUBMITTED: '收到上报',
    SIMULATED_OBSERVATION_ADDED: '记录演练观测', DATA_REFRESHED: '刷新数据', INVESTIGATION_STARTED: '开始调查',
    PLAN_DRAFTED: '生成方案', APPROVED_ACTIONS_EXECUTED: '执行模拟动作', EVENT_CLOSED_AFTER_FIELD_VERIFICATION: '核验结案',
  };
  return `<ol class="record-list">${state.audits.slice(0, 8).map(item => `<li><strong>${esc(labels[item.action] || item.action)}</strong><p class="metadata">${timeTag(item.created_at)}<span>${esc(item.actor)}</span></p><code>${esc(item.entity_id)}</code></li>`).join('')}</ol>`;
}

async function loadAudits() {
  const request = ++auditSequence;
  state.audits = null;
  state.auditError = '';
  refreshDrawer();
  try {
    const { audits } = await api('/api/audits');
    if (request !== auditSequence) return;
    state.audits = audits;
  } catch (error) {
    if (request !== auditSequence) return;
    state.auditError = errorMessage(error);
  }
  if (state.drawer === 'audits') refreshDrawer();
}

function errorMessage(error) {
  return error instanceof TypeError ? '无法连接服务，请稍后重试。' : error?.message || '操作失败，请重试。';
}

function showError(error) {
  toast(errorMessage(error), 'error');
}

function showLoadError(error) {
  main.innerHTML = `<section aria-labelledby="load-error"><h1 id="load-error">无法加载工作台</h1><p role="alert">${esc(errorMessage(error))}</p><button class="button primary" type="button" data-action="retry">重试</button></section>`;
}

document.querySelectorAll('[data-role]').forEach(button => button.addEventListener('click', () => setRole(button.dataset.role)));
document.querySelectorAll('.main-nav [data-nav]').forEach(button => button.addEventListener('click', () => goTo(button.dataset.nav)));
document.querySelector('.brand[data-nav]').addEventListener('click', event => { event.preventDefault(); goTo('city'); });
document.querySelector('#refresh-all').addEventListener('click', async event => {
  const button = event.currentTarget;
  button.disabled = true;
  try { await reload(); toast('工作台已刷新'); }
  catch (error) { if (state.data) showError(error); else showLoadError(error); }
  finally { button.disabled = false; }
});

const drawerActions = { 'open-report': 'report', 'open-tracking': 'tracking', 'open-audits': 'audits', 'open-weather': 'weather' };
async function handleClick(event) {
  const row = event.target.closest('[data-event]');
  if (row) { await selectEvent(row); return; }
  const filter = event.target.closest('[data-filter]');
  if (filter) {
    state.filter = filter.dataset.filter;
    eventSequence++;
    main.querySelectorAll('[data-filter]').forEach(button => button.setAttribute('aria-pressed', String(button === filter)));
    main.querySelector('#event-results').innerHTML = eventList();
    return;
  }
  const query = event.target.closest('[data-query]');
  if (query) {
    if (state.queryBusy) return;
    const input = main.querySelector('#city-question');
    input.value = state.queryDraft = query.dataset.query;
    input.form.requestSubmit();
    return;
  }
  const control = event.target.closest('[data-action]');
  if (!control) return;
  const action = control.dataset.action;
  try {
    if (Object.hasOwn(drawerActions, action)) {
      if (action === 'open-report') state.reportResult = null;
      if (action === 'open-audits') { state.audits = null; state.auditError = ''; }
      openDrawer(drawerActions[action], control);
      if (action === 'open-audits') await loadAudits();
    } else if (action === 'close-drawer') closeDrawer();
    else if (action === 'new-report') { state.reportResult = null; refreshDrawer('[name="issue_type"]'); }
    else if (action === 'refresh-data') await refreshData(control);
    else if (action === 'retry') await reload().catch(showLoadError);
    else if (action === 'simulate-open') openSimulation();
    else if (action === 'investigate') {
      const label = control.textContent;
      control.disabled = true;
      control.textContent = '调查中…';
      try { await investigate(control.dataset.eventId); }
      finally { if (control.isConnected) { control.disabled = false; control.textContent = label; } }
    }
    else if (action === 'decision') requestDecision(control.dataset.plan, control.dataset.decision);
    else if (action === 'modify-plan') requestModification(control.dataset.plan);
    else if (action === 'execute') executePlan(control.dataset.plan);
    else if (action === 'close-event') requestEventClosure(control.dataset.eventId);
    else if (action === 'load-audits') await loadAudits();
  } catch (error) { showError(error); }
}

main.addEventListener('click', handleClick);
drawer.addEventListener('click', handleClick);
for (const [dialog, close] of [[drawer, closeDrawer], [modalRoot, closeModal]]) {
  dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
  // A native dialog reports backdrop clicks on the dialog itself.
  let startedOutside = false;
  const outside = ({ clientX, clientY }) => {
    const box = dialog.getBoundingClientRect();
    return clientX < box.left || clientX >= box.right || clientY < box.top || clientY >= box.bottom;
  };
  dialog.addEventListener('pointerdown', event => { startedOutside = event.target === dialog && outside(event); });
  dialog.addEventListener('click', event => {
    if (startedOutside && event.target === dialog && outside(event)) close();
    startedOutside = false;
  });
}
modalRoot.addEventListener('click', event => { if (event.target.closest('[data-action="close-modal"]')) closeModal(); });

main.addEventListener('submit', async event => {
  const form = event.target;
  if (form.id !== 'query-form') return;
  event.preventDefault();
  if (state.queryBusy) return;
  const question = form.elements.question.value.trim();
  state.queryResult = null;
  state.queryError = '';
  if (!question) {
    state.queryError = '请输入问题。';
    syncQuery();
    form.elements.question.focus();
    return;
  }
  if (form.contains(document.activeElement) || document.activeElement?.matches('[data-query]')) form.elements.question.focus({ preventScroll: true });
  state.queryBusy = true;
  syncQuery();
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 55000);
  try {
    state.queryResult = await api('/api/citizen/query', { method: 'POST', body: JSON.stringify({ question }), signal: controller.signal });
    state.answeredQuestion = question;
  } catch (error) {
    state.queryError = error.name === 'AbortError' ? '查询超时，请重试。' : errorMessage(error);
  } finally {
    clearTimeout(timeout);
    state.queryBusy = false;
    syncQuery();
  }
});

drawer.addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.target;
  if (form.getAttribute('aria-busy') === 'true') return;
  const data = new FormData(form);
  const submit = form.querySelector('[type="submit"]');
  const label = submit.textContent;
  const isReport = form.id === 'report-form';
  form.setAttribute('aria-busy', 'true');
  submit.disabled = true;
  submit.textContent = isReport ? '提交中…' : '查询中…';
  drawer.querySelector('.drawer-feedback').replaceChildren();
  try {
    if (isReport) {
      const result = await api('/api/reports', { method: 'POST', body: JSON.stringify({ ...Object.fromEntries(data), confirmed: data.get('confirmed') === 'on', idempotency_key: state.reportKey }) });
      state.reportResult = result;
      state.reportDraft = { issue_type: '', location: '', description: '', contact: '', confirmed: false };
      state.trackingDraft = result.tracking_code;
      state.trackingResult = null;
      state.reportKey = crypto.randomUUID();
      if (state.drawer === 'report') refreshDrawer('.report-result');
      else toast(`已提交，跟踪编号 ${result.tracking_code}`);
    } else if (form.id === 'tracking-form') {
      const result = await api(`/api/reports/${encodeURIComponent(String(data.get('tracking_code')).trim())}`);
      result.status = ({ RECEIVED: '已收到', UNDER_REVIEW: '运营审核中', IN_PROGRESS: '处理中，待现场核验', RESOLVED: '已核验结案', CANCELLED: '已取消' })[result.status] || '状态更新中';
      if (form.isConnected) {
        state.trackingResult = result;
        refreshDrawer('.tracking-result');
      }
    }
  } catch (error) { showError(error); }
  finally {
    if (form.isConnected) {
      form.removeAttribute('aria-busy');
      submit.disabled = false;
      submit.textContent = label;
    }
  }
});

main.addEventListener('change', async event => {
  const field = event.target;
  if (!field.matches('[data-threshold], [data-rule-toggle]') || state.role !== 'admin') return;
  const isToggle = field.type === 'checkbox';
  const id = isToggle ? field.dataset.ruleToggle : field.dataset.threshold;
  const rule = state.data.rules.find(item => item.id === id);
  if (!isToggle && !field.reportValidity()) return;
  const body = isToggle ? { enabled: field.checked } : { threshold: field.valueAsNumber };
  field.disabled = true;
  try {
    Object.assign(rule, await api(`/api/admin/rules/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(body) }));
    toast(`已更新「${rule.name}」。`);
  } catch (error) {
    if (isToggle) field.checked = rule.enabled;
    else field.value = rule.threshold;
    showError(error);
  } finally { field.disabled = false; }
});

drawer.addEventListener('input', event => {
  const field = event.target;
  if (field.form?.id === 'report-form' && field.name) state.reportDraft[field.name] = field.type === 'checkbox' ? field.checked : field.value;
  if (field.form?.id === 'tracking-form') {
    state.trackingDraft = field.value;
    state.trackingResult = null;
    drawer.querySelector('.tracking-result')?.remove();
  }
});

main.addEventListener('input', event => {
  const field = event.target;
  if (field.form?.id === 'query-form') state.queryDraft = field.value;
  if (field.id === 'event-search') {
    state.eventSearch = field.value;
    eventSequence++;
    main.querySelector('#event-results').innerHTML = eventList();
  }
});

reload().catch(showLoadError);
window.setInterval(() => {
  if (state.data && !document.hidden && !drawer.open && !modalRoot.open && !main.contains(document.activeElement)) reload().catch(() => {});
}, 60000);
