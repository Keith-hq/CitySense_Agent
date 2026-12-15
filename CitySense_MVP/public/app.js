const state = {
  role: 'citizen',
  page: 'city',
  data: null,
  detail: null,
  selectedEvent: null,
  filter: 'ALL',
  queryResult: null,
  queryError: '',
  queryBusy: false,
  answeredQuestion: '',
  reportResult: null,
  trackingResult: null,
  reportKey: crypto.randomUUID(),
  busy: false,
  reportDraft: { issue_type: '', location: '', description: '', contact: '', confirmed: false },
  queryDraft: '',
  trackingDraft: '',
  eventSearch: '',
  drawer: null,
};

const main = document.querySelector('#main-content');
const toastRegion = document.querySelector('#toast-region');
const modalRoot = document.querySelector('#modal-root');
let reloadSequence = 0;
let modalPreviousFocus = null;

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
  if (!value || Number.isNaN(new Date(value).getTime())) return '时间未知';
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
  toastRegion.replaceChildren();
  const item = document.createElement('div');
  item.className = `toast ${type}`;
  item.textContent = message;
  toastRegion.append(item);
  setTimeout(() => item.remove(), 3600);
}

async function reload({ preserveSelection = true } = {}) {
  const sequence = ++reloadSequence;
  const previous = state.selectedEvent;
  const role = state.role;
  const data = await api('/api/bootstrap');
  if (role !== state.role || sequence !== reloadSequence) return;
  if (role !== 'citizen') data.events = (await api('/api/events')).events;
  if (role !== state.role || sequence !== reloadSequence) return;
  const selected = preserveSelection && data.events.some(event => event.id === previous)
    ? previous : (data.events.find(event => event.status === 'PENDING_APPROVAL') || data.events[0])?.id ?? null;
  const detail = selected ? await api(`/api/events/${encodeURIComponent(selected)}`) : null;
  if (role !== state.role || sequence !== reloadSequence) return;
  state.data = data;
  state.selectedEvent = selected;
  state.detail = detail;
  document.querySelector('#connection-status').textContent = '服务已连接';
  render();
}

function setRole(role) {
  state.drawer = null;
  state.role = role;
  state.page = role === 'citizen' ? 'city' : role === 'admin' ? 'sources' : 'operations';
  state.detail = null;
  state.selectedEvent = null;
  document.querySelectorAll('[data-role]').forEach(button => button.classList.toggle('active', button.dataset.role === role));
  document.querySelectorAll('[data-nav]').forEach(button => button.classList.toggle('active', button.dataset.nav === state.page));
  reload({ preserveSelection: false }).catch(showError);
}

function goTo(page) {
  if (state.role === 'citizen' && page !== 'city') {
    toast('请先切换到运营或管理员角色。', 'error');
    return;
  }
  state.page = page;
  state.drawer = null;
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
  return simulated ? '<span class="badge simulated">演示数据</span>' : '<span class="badge resolved">外部估算</span>';
}

function metricFor(metric) {
  return state.data?.observations?.find(item => item.metric === metric);
}

function observationCard(metric, label) {
  const item = metricFor(metric);
  if (!item) return `<div class="observation-item"><span>${esc(label)}</span><strong>暂无数据</strong></div>`;
  const period = ['rain', 'showers', 'precipitation', 'snowfall'].includes(metric) && item.interval_seconds ? ` · ${number(item.interval_seconds / 60)}分钟累计` : '';
  return `<div class="observation-item"><span>${esc(label)}</span><strong>${item.description ? esc(item.description) : `${number(item.value, 1)} <small>${esc(item.unit)}</small>`}</strong><span class="observation-meta">${item.simulated ? '模拟数据' : esc(item.source_name)} · ${fmtTime(item.observed_at, true)}${period}${item.current === false ? ' · 可能已过期或来源不可用' : ''}</span></div>`;
}

function pageHeading(kicker, title, subtitle, actions = '') {
  return `<div class="page-heading"><div><h1>${esc(title)}</h1><p class="page-subtitle">${esc(subtitle)}</p></div>${actions ? `<div class="heading-actions">${actions}</div>` : ''}</div>`;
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
    <div class="metric-cell alert"><div class="metric-label"><span class="status-dot"></span>空气质量 AQI</div><div class="metric-value">${aqiValue}<small>${aqi ? esc(aqi.unit) : ''}</small></div><div class="metric-foot">${aqi ? esc(ageText(aqi.observed_at)) : '暂无观测'} · ${aqi?.simulated ? '演示源' : '外部估算'}</div></div>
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
  document.querySelectorAll('[data-role]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.role === state.role)));
  document.querySelectorAll('.main-nav [data-nav]').forEach(button => {
    button.classList.toggle('active', button.dataset.nav === state.page);
    button.hidden = state.role === 'citizen' && button.dataset.nav !== 'city';
    if (button.dataset.nav === state.page) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  if (state.page === 'city') main.innerHTML = renderCity();
  else if (state.page === 'sources') main.innerHTML = renderSources();
  else main.innerHTML = renderOperations();
  if (state.drawer) main.insertAdjacentHTML('beforeend', renderDrawer());
  document.body.classList.toggle('drawer-open', Boolean(state.drawer));
  if (state.drawer && !modalRoot.firstElementChild) main.querySelector('.drawer-close')?.focus({ preventScroll: true });
}

function renderCity() {
  const aqi = metricFor('european_aqi');
  const pm25 = metricFor('pm2_5');
  const temperature = metricFor('temperature_2m');
  const wind = metricFor('wind_speed_10m');
  const actions = state.role === 'citizen' ? '' : `<button class="button" data-action="refresh-data"><span class="button-icon">↻</span>刷新城市数据</button>`;
  return `${pageHeading('CITIZEN SERVICES', '城市服务', '查看徐汇区状态，报告公共设施问题。', actions)}
    <div class="service-actions"><div><strong>需要帮助？</strong><span>提交设施问题，或查询已提交的问题。</span></div><div class="service-actions-buttons"><button class="button primary" type="button" data-action="open-report">报告设施问题</button><button class="button" type="button" data-action="open-tracking">查询处理进度</button></div></div>
    <div class="city-grid">
      <section>
        <div class="air-quality-band">
          <div class="air-copy">
            <div class="air-kicker"><span class="status-dot"></span>徐汇区 · 环境观测 ${aqi ? dataMarker(aqi.simulated) : ''}</div>
            <h2>空气质量</h2>
            <div class="air-main"><span class="air-value">${aqi ? number(aqi.value) : '--'}</span><span class="air-unit">AQI</span></div>
            <div class="air-caption">${aqi ? `欧洲空气质量指数 · ${fmtTime(aqi.observed_at, true)} 数据` : '当前没有可用数据。'}</div>
          </div>
          <div class="air-aside"><span>数据来源</span><strong>${aqi ? esc(aqi.source_name) : '暂不可用'}</strong><p>${aqi?.simulated ? '当前使用模拟数据' : '以观测时间为准'}</p></div>
        </div>
        <div class="climate-row">
          ${observationCard('pm2_5', 'PM2.5')}
          ${observationCard('temperature_2m', '气温')}
          ${observationCard('wind_speed_10m', '风速')}
        </div>
        <p class="data-age">${aqi?.simulated ? '当前为模拟观测，请勿用于现实决策。' : '数据为附近网格估算，可能存在更新延迟。'}</p>
        <div class="weather-access"><button class="button" type="button" data-action="open-weather">查看天气、空气与预报</button></div>
        <section class="surface content-wide">
          <div class="surface-head"><div><h2>查询城市信息</h2><p>空气、天气、交通与公共资源 · 查询由第三方模型处理</p></div></div>
          <div class="surface-body">
            <form id="query-form" class="query-form" aria-busy="${state.queryBusy}"><label class="visually-hidden" for="city-question">输入查询内容</label><input id="city-question" class="field" name="question" maxlength="200" value="${esc(state.queryDraft)}" placeholder="例如：今天空气质量怎么样？" required /><button class="button primary" type="submit" ${state.queryBusy ? 'disabled' : ''}>${state.queryBusy ? '查询中…' : '查询'}</button></form>
            <div class="query-examples"><button class="example-chip" data-query="查询徐汇区空气质量" ${state.queryBusy ? 'disabled' : ''}>空气质量</button><button class="example-chip" data-query="徐汇区天气怎么样" ${state.queryBusy ? 'disabled' : ''}>天气</button><button class="example-chip" data-query="漕溪路交通拥堵吗" ${state.queryBusy ? 'disabled' : ''}>交通</button><button class="example-chip" data-query="公共资源占用情况" ${state.queryBusy ? 'disabled' : ''}>公共资源</button></div>
            ${state.queryBusy ? '<div class="query-pending" role="status"><span class="spinner" aria-hidden="true"></span>正在整理信息，请稍候…</div>' : ''}
            ${state.queryError ? `<div class="query-error" role="alert">${esc(state.queryError)}</div>` : ''}
            ${state.queryResult ? `<div class="query-answer" role="status"><div class="answered-question">${esc(state.answeredQuestion)}</div><strong>模型回答</strong><div class="model-answer">${esc(state.queryResult.answer)}</div>${state.queryResult.items?.length ? `<details class="query-sources"><summary>查看提供给模型的数据</summary>${state.queryResult.items.map(item => `<div>${esc(item.label)}：${item.description ? esc(item.description) : `${esc(item.value)} ${esc(item.unit)}`} · ${esc(item.source_name)} · ${fmtTime(item.observed_at, true)} · ${item.simulated ? '模拟数据' : '外部网格估算'}${item.current ? '' : ' · 可能已过期'}</div>`).join('')}${state.queryResult.forecast ? `<div>天气预报：Open-Meteo · 获取于 ${fmtTime(state.queryResult.forecast.fetched_at, true)}${state.queryResult.forecast.current ? '' : ' · 可能已过期'}</div>` : ''}</details>` : ''}<p class="answer-disclaimer">回答由第三方模型生成，请核对数据来源和时间。</p></div>` : ''}
          </div>
        </section>
        <section class="surface content-wide"><div class="surface-head"><div><h2>区域运行状态</h2><p>最近一次可用观测</p></div></div><div class="observation-grid">${observationCard('congestion_index', '交通拥堵指数')}${observationCard('resource_occupancy', '公共资源占用率')}</div></section>
      </section>
    </div>`;
}

function renderReport() {
  const draft = state.reportDraft;
  const option = text => `<option ${draft.issue_type === text ? 'selected' : ''}>${text}</option>`;
  return `<p class="drawer-intro">填写问题信息，提交后可使用跟踪编号查询进度。</p>
          <form id="report-form" class="report-form">
            <label class="form-label">问题类型<select class="select-field" name="issue_type" required><option value="">请选择问题类型</option>${['道路设施','环境卫生','公共资源','照明设施','其他'].map(option).join('')}</select></label>
            <label class="form-label">问题地点<input class="field" name="location" maxlength="160" value="${esc(draft.location)}" placeholder="道路、路口或设施名称" required /></label>
            <label class="form-label">问题描述<textarea class="textarea-field" name="description" minlength="5" maxlength="1000" placeholder="请描述看到的问题，至少 5 个字" required>${esc(draft.description)}</textarea></label>
            <label class="form-label">联系电话（选填）<input class="field" name="contact" maxlength="80" value="${esc(draft.contact)}" placeholder="仅用于处理该问题" /></label>
            <label class="checkbox-row"><input type="checkbox" name="confirmed" ${draft.confirmed ? 'checked' : ''} required /><span>我确认上述信息准确，并同意提交处理。</span></label>
            <button class="button primary" type="submit">确认提交问题</button>
          </form>
          ${state.reportResult ? `<div class="report-result">已收到，跟踪编号 <strong>${esc(state.reportResult.tracking_code)}</strong><br>状态：待运营人员查看。请保存此编号查询进度。</div>` : ''}
          ${state.reportResult ? '<button class="button" type="button" data-action="open-tracking">查询此问题进度</button>' : ''}`;
}

function renderTracking() {
  return `<p class="drawer-intro">输入提交问题后获得的跟踪编号。</p><form id="tracking-form" class="tracking-form"><label class="form-label" for="tracking-code">跟踪编号</label><input id="tracking-code" class="field" name="tracking_code" value="${esc(state.trackingDraft)}" placeholder="输入 CS- 跟踪编号" required /><button class="button primary" type="submit">查询进度</button></form>
    ${state.trackingResult ? `<div class="query-answer" role="status"><strong>${esc(state.trackingResult.status)}</strong><p>${esc(state.trackingResult.issue_type)} · ${esc(state.trackingResult.location)}</p><p>${esc(state.trackingResult.tracking_code)} · ${fmtTime(state.trackingResult.created_at, true)}</p></div>` : ''}`;
}

function renderWeather() {
  const groups = [
    ['当前天气', [['weather_code','天气状况'],['temperature_2m','气温'],['apparent_temperature','体感温度'],['relative_humidity_2m','相对湿度'],['precipitation','降水量'],['rain','降雨量'],['showers','阵雨量'],['snowfall','降雪量'],['cloud_cover','云量'],['surface_pressure','地面气压'],['wind_speed_10m','风速'],['wind_direction_10m','风向'],['wind_gusts_10m','阵风']]],
    ['空气质量', [['european_aqi','欧洲 AQI'],['pm2_5','PM2.5'],['pm10','PM10'],['nitrogen_dioxide','二氧化氮'],['ozone','臭氧'],['sulphur_dioxide','二氧化硫'],['carbon_monoxide','一氧化碳']]],
  ];
  const forecast = state.data.forecast;
  const days = forecast?.daily || [];
  const hours = (forecast?.hourly || []).slice(0, 6);
  const hourly = hours.length ? hours.map(hour => `<div class="forecast-row"><strong>${fmtTime(hour.valid_at, true)}</strong><span>${esc(hour.weather_description || '天气未知')}</span><span>${hour.temperature_2m == null ? '--' : number(hour.temperature_2m, 1)} °C</span><span>降水概率 ${hour.precipitation_probability == null ? '--' : number(hour.precipitation_probability)}%</span></div>`).join('') : '<p class="source-note">暂无逐小时预报。</p>';
  const daily = days.length ? days.map(day => `<div class="forecast-row"><strong>${esc(day.date)}</strong><span>${esc(day.weather_description || '天气未知')}</span><span>${day.temperature_2m_min == null ? '--' : number(day.temperature_2m_min, 1)} ~ ${day.temperature_2m_max == null ? '--' : number(day.temperature_2m_max, 1)} °C</span><span>降水概率 ${day.precipitation_probability_max == null ? '--' : number(day.precipitation_probability_max)}%</span></div>`).join('') : '<p class="source-note">暂无可用预报。</p>';
  return `<p class="drawer-intro">徐家汇附近网格估算，数值与实际地点可能有差异。降水值为相应时间段累计，预报不代表实际发生。</p>${groups.map(([title, metrics]) => `<section class="weather-section"><h3>${title}</h3><div class="weather-metrics">${metrics.map(([key, label]) => observationCard(key, label)).join('')}</div></section>`).join('')}<section class="weather-section"><h3>逐小时预报</h3><p class="source-note">${forecast ? `Open-Meteo · 获取于 ${fmtTime(forecast.fetched_at, true)}${forecast.current ? '' : ' · 可能已过期'}` : ''}</p>${hourly}</section><section class="weather-section"><h3>未来三天</h3>${daily}</section>`;
}

function renderDrawer() {
  const titles = { report: '报告设施问题', tracking: '查询处理进度', event: '事件详情', audits: '最近操作', weather: '天气与空气' };
  const content = state.drawer === 'report' ? renderReport() : state.drawer === 'tracking' ? renderTracking() : state.drawer === 'event' ? renderEventDetail() : state.drawer === 'weather' ? renderWeather() : '<div id="audit-list"><div class="loading-state">正在读取审计记录…</div></div>';
  return `<div class="drawer-backdrop" data-drawer-backdrop><section class="drawer" role="dialog" aria-modal="true" aria-labelledby="drawer-title"><header class="drawer-head"><h2 id="drawer-title">${titles[state.drawer]}</h2><button class="drawer-close" type="button" data-action="close-drawer" aria-label="关闭面板">×</button></header><div class="drawer-content">${content}</div></section></div>`;
}

function eventRow(event) {
  return `<button type="button" class="event-row ${state.selectedEvent === event.id ? 'selected' : ''}" data-event="${esc(event.id)}" aria-label="查看 ${esc(event.title)}" aria-pressed="${state.selectedEvent === event.id}">
    <span class="event-severity ${event.severity.toLowerCase()}"></span>
    <div class="event-main"><div class="event-title">${esc(event.title)}</div><div class="event-summary">${esc(event.summary)}</div><div class="event-meta">${severityBadge(event.severity)}${statusBadge(event.status)}<span class="event-value">${esc(event.value)} ${esc(event.unit)}</span><span>${esc(event.location)}</span></div></div>
    <time class="event-time">${fmtTime(event.detected_at)}</time>
  </button>`;
}

function filteredEvents() {
  const search = state.eventSearch.trim().toLowerCase();
  const events = (state.data.events || []).filter(event => !search || `${event.title} ${event.location} ${event.summary}`.toLowerCase().includes(search));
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
        <div class="event-search"><label class="visually-hidden" for="event-search">搜索事件</label><input id="event-search" type="search" class="field" placeholder="搜索事件名称、地点或描述" value="${esc(state.eventSearch)}" /></div><div class="event-list">${filteredEvents().length ? filteredEvents().map(eventRow).join('') : '<div class="empty-state">没有找到符合条件的事件。</div>'}</div>
      </section>
    </div>
    <div class="audit-bar"><span>审批和操作记录</span><button class="button" data-action="open-audits">查看审计记录</button></div>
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
    ${latestPlan ? `<div class="detail-section"><h3>处置方案</h3><div class="plan-box"><div class="plan-heading"><strong>${esc(latestPlan.title)}</strong><span class="badge ${latestPlan.status === 'PENDING_APPROVAL' ? 'pending' : latestPlan.status === 'APPROVED' ? 'resolved' : 'open'}">v${latestPlan.version} · ${esc(planStatus(latestPlan.status))}</span></div><p class="plan-summary">${esc(latestPlan.summary)}</p><div class="action-list">${(latestPlan.actions || []).map(item => `<div class="action-item">${esc(item.label)} · ${esc(item.target)}</div>`).join('')}</div>${actionPanel}</div></div>` : `<div class="detail-section"><h3>处置方案</h3><p class="source-note">尚未生成处置方案。</p>${actionPanel}</div>`}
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
  const ruleRows = rules.map(rule => `<div class="rule-row"><div><div class="rule-name">${esc(rule.name)}</div><div class="rule-description">${esc(rule.description)}</div></div><label><span class="source-note">阈值</span><input class="threshold-input" type="number" min="0" max="500" step="1" value="${esc(rule.threshold)}" data-threshold="${esc(rule.id)}" aria-label="${esc(rule.name)}阈值" ${state.role !== 'admin' ? 'disabled' : ''} /></label><input class="toggle" type="checkbox" ${rule.enabled ? 'checked' : ''} data-rule-toggle="${esc(rule.id)}" aria-label="启用 ${esc(rule.name)}" ${state.role !== 'admin' ? 'disabled' : ''} /></div>`).join('');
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
    toast(result.live ? `${result.detail}，更新 ${result.observations.length} 条数据。` : '数据源暂不可用，已保留上一次数据。', result.live ? 'success' : 'error');
  } catch (error) { showError(error); }
  finally { if (button?.isConnected) { button.disabled = false; button.textContent = '刷新数据'; } }
}

async function selectEvent(eventId) {
  state.selectedEvent = eventId;
  state.detail = await api(`/api/events/${encodeURIComponent(eventId)}`);
  state.drawer = 'event';
  render();
  main.querySelector('.drawer-close')?.focus({ preventScroll: true });
}

function openModal(title, body, onSubmit, submitLabel = '确认', style = 'primary') {
  modalPreviousFocus = document.activeElement;
  modalRoot.innerHTML = `<div class="modal-backdrop" data-action="close-modal"><section class="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title"><div class="modal-head"><h2 id="modal-title">${esc(title)}</h2><button class="icon-button" type="button" data-action="close-modal" aria-label="关闭">×</button></div><form id="modal-form"><div class="modal-body">${body}</div><div class="modal-actions"><button class="button" type="button" data-action="close-modal">取消</button><button class="button ${style}" type="submit">${esc(submitLabel)}</button></div></form></section></div>`;
  const form = modalRoot.querySelector('#modal-form');
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    try { await onSubmit(new FormData(form)); closeModal(); }
    catch (error) { submit.disabled = false; showError(error); }
  });
  form.querySelector('input, textarea, select, button')?.focus();
}

function closeModal() {
  modalRoot.innerHTML = '';
  if (modalPreviousFocus?.isConnected) modalPreviousFocus.focus({ preventScroll: true });
  else main.querySelector('.drawer-close')?.focus({ preventScroll: true });
  modalPreviousFocus = null;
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
    if (state.queryBusy) return;
    const input = document.querySelector('#query-form [name="question"]');
    input.value = query.dataset.query;
    state.queryDraft = input.value;
    input.form.requestSubmit();
    return;
  }
  const control = event.target.closest('[data-action]');
  if (!control) return;
  const action = control.dataset.action;
  try {
    if (action === 'open-report' || action === 'open-tracking' || action === 'open-audits' || action === 'open-weather') {
      state.drawer = action === 'open-report' ? 'report' : action === 'open-tracking' ? 'tracking' : action === 'open-weather' ? 'weather' : 'audits';
      if (action === 'open-report') state.reportResult = null;
      render();
      main.querySelector('.drawer-close')?.focus({ preventScroll: true });
      if (state.drawer === 'audits') await loadAudits();
    }
    else if (action === 'close-drawer') closeDrawer();
    else if (action === 'refresh-data') await refreshData();
    else if (action === 'simulate-open') openSimulation();
    else if (action === 'investigate') { control.disabled = true; control.textContent = '正在整理证据…'; try { await investigate(control.dataset.eventId); } finally { if (control.isConnected) { control.disabled = false; control.textContent = '开始只读调查'; } } }
    else if (action === 'decision') requestDecision(control.dataset.plan, control.dataset.decision);
    else if (action === 'modify-plan') requestModification(control.dataset.plan);
    else if (action === 'execute') executePlan(control.dataset.plan);
    else if (action === 'close-event') requestEventClosure(control.dataset.eventId);
    else if (action === 'load-audits') await loadAudits();
    else if (action === 'close-modal') modalRoot.innerHTML = '';
  } catch (error) { showError(error); }
});

function closeDrawer() {
  const previous = state.drawer;
  state.drawer = null;
  render();
  const selector = previous === 'event' ? `[data-event="${CSS.escape(state.selectedEvent || '')}"]` : `[data-action="open-${previous}"]`;
  main.querySelector(selector)?.focus({ preventScroll: true });
}

main.addEventListener('click', event => {
  if (event.target.matches('[data-drawer-backdrop]')) closeDrawer();
});

main.addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.target;
  const data = new FormData(form);
  if (form.id === 'query-form') {
    if (state.queryBusy) return;
    const question = String(data.get('question') || '').trim();
    if (!question) { state.queryError = '请输入想查询的城市信息。'; render(); main.querySelector('#city-question')?.focus(); return; }
    const keepFocus = document.activeElement === form.elements.question;
    state.queryBusy = true;
    state.queryResult = null;
    state.queryError = '';
    render();
    if (keepFocus) main.querySelector('#city-question')?.focus({ preventScroll: true });
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 55000);
    try {
      state.queryResult = await api('/api/citizen/query', { method: 'POST', body: JSON.stringify({ question }), signal: controller.signal });
      state.answeredQuestion = question;
    } catch (error) {
      state.queryError = error.name === 'AbortError' ? '查询超时，请稍后重试。' : error instanceof TypeError ? '无法连接服务，请检查网站是否正在运行。' : (error.message || '查询失败，请稍后重试。');
    } finally {
      clearTimeout(timeout);
      state.queryBusy = false;
      const active = document.activeElement;
      const restoreInput = active?.id === 'city-question';
      const selection = restoreInput ? [active.selectionStart, active.selectionEnd] : null;
      render();
      if (restoreInput) {
        const input = main.querySelector('#city-question');
        if (input) { input.focus({ preventScroll: true }); input.setSelectionRange(...selection); }
      }
    }
    return;
  }
  const submit = form.querySelector('[type="submit"]');
  const originalLabel = submit?.textContent;
  if (submit) { submit.disabled = true; submit.textContent = form.id === 'report-form' ? '正在提交…' : '正在查询…'; }
  try {
    if (form.id === 'report-form') {
      const result = await api('/api/reports', { method: 'POST', body: JSON.stringify({ issue_type: data.get('issue_type'), description: data.get('description'), location: data.get('location'), contact: data.get('contact'), confirmed: data.get('confirmed') === 'on', idempotency_key: state.reportKey }) });
      state.reportResult = result;
      state.reportDraft = { issue_type: '', location: '', description: '', contact: '', confirmed: false };
      state.trackingDraft = result.tracking_code;
      state.trackingResult = null;
      state.reportKey = crypto.randomUUID();
      render();
      toast(`已提交，跟踪编号 ${result.tracking_code}`);
      reload().catch(() => toast('已提交，工作台刷新失败。可稍后查询进度。', 'error'));
    } else if (form.id === 'tracking-form') {
      state.trackingResult = await api(`/api/reports/${encodeURIComponent(data.get('tracking_code'))}`);
      state.trackingResult.status = ({ RECEIVED: '已收到', UNDER_REVIEW: '运营审核中', IN_PROGRESS: '处理中，待现场核验', RESOLVED: '已核验结案', CANCELLED: '已取消' })[state.trackingResult.status] || '状态更新中';
      render();
    }
  } catch (error) { showError(error); }
  finally {
    if (submit?.isConnected) { submit.disabled = false; submit.textContent = originalLabel; }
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

main.addEventListener('input', event => {
  const field = event.target;
  if (field.form?.id === 'report-form' && field.name) state.reportDraft[field.name] = field.type === 'checkbox' ? field.checked : field.value;
  if (field.form?.id === 'query-form') state.queryDraft = field.value;
  if (field.form?.id === 'tracking-form') state.trackingDraft = field.value;
  if (field.id === 'event-search') {
    state.eventSearch = field.value;
    const list = main.querySelector('.event-list');
    const events = filteredEvents();
    list.innerHTML = events.length ? events.map(eventRow).join('') : '<div class="empty-state">没有找到符合条件的事件。</div>';
  }
});

modalRoot.addEventListener('click', event => {
  const closeButton = event.target.closest('button[data-action="close-modal"]');
  if (closeButton || event.target.classList.contains('modal-backdrop')) closeModal();
});
document.addEventListener('keydown', event => {
  if (!modalRoot.firstElementChild) {
    const drawer = main.querySelector('.drawer');
    if (!drawer) return;
    if (event.key === 'Escape') { closeDrawer(); return; }
    if (event.key !== 'Tab') return;
    const controls = [...drawer.querySelectorAll('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), a[href]')];
    if (!controls.length) return;
    const first = controls[0], last = controls[controls.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    return;
  }
  if (event.key === 'Escape') { closeModal(); return; }
  if (event.key !== 'Tab') return;
  const controls = [...modalRoot.querySelectorAll('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), a[href]')];
  if (!controls.length) return;
  const first = controls[0], last = controls[controls.length - 1];
  if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
  else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
});

reload({ preserveSelection: false }).catch(error => {
  main.innerHTML = `<section class="surface"><div class="surface-body"><h1>CitySense 无法连接</h1><p class="page-subtitle">${esc(error.message)}</p><p class="page-subtitle">请从 citysense-app 文件夹运行 python server.py 后重试。</p></div></section>`;
});

window.setInterval(() => {
  if (state.data && !document.hidden && !modalRoot.firstChild && !main.contains(document.activeElement)) reload().catch(() => {});
}, 60000);
