const alertTopics = [
  ['ENVIRONMENT', '空气与环境'],
  ['TRAFFIC', '道路交通'],
  ['RESOURCE', '公共资源'],
];

function loadAlertPreferences() {
  try {
    const saved = JSON.parse(localStorage.getItem('citysense-alert-preferences') || 'null');
    const allowed = new Set(alertTopics.map(([category]) => category));
    const categories = Array.isArray(saved?.categories)
      ? saved.categories.filter(category => allowed.has(category))
      : alertTopics.map(([category]) => category);
    return { enabled: saved?.enabled === true, categories };
  } catch {
    return { enabled: false, categories: alertTopics.map(([category]) => category) };
  }
}

function emptyReportDraft() {
  return { issue_type: '', location: '', description: '', confirmed: false, urgent: false };
}

const exampleReport = {
  issue_type: '照明设施',
  location: '榆湾路口东侧人行道',
  description: '榆湾路口东侧的人行道路灯不亮，晚间经过时看不清路面，请安排检查。',
};

function readRecentReport() {
  try { return JSON.parse(sessionStorage.getItem(reportStorageKey('recent-report')) || 'null'); }
  catch { return null; }
}

function reportStorageKey(kind) {
  const account = state.auth.account?.username;
  return `citysense-${kind}${account ? `:${account}` : ''}`;
}

const state = {
  role: 'citizen',
  auth: { mode: 'pending', account: null },
  page: 'city',
  data: null,
  detail: null,
  filter: 'ALL',
  queryResult: null,
  queryQuestion: '',
  queryError: '',
  queryBusy: false,
  reportResult: null,
  recentReport: null,
  reportPending: false,
  reportAttempt: null,
  trackingResult: null,
  noticeEventId: null,
  reportDraft: emptyReportDraft(),
  queryDraft: '',
  trackingDraft: '',
  eventSearch: '',
  drawer: null,
  audits: null,
  auditError: '',
  alertPreferences: loadAlertPreferences(),
  travelDraft: { origin: '', destination: '', mode: 'transit' },
  travelResult: null,
  history: null,
  historyMetric: 'china_aqi',
  historyLoading: false,
  historyError: '',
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
      ...(state.auth.mode === 'demo' ? { 'X-Demo-Role': state.role } : {}),
      ...(state.auth.account ? { 'X-CitySense-CSRF': state.auth.account.csrf } : {}),
      ...(options.headers || {}),
    },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && state.auth.account && !path.startsWith('/api/auth/')) {
      applySession({ mode: 'staff', account: null });
    }
    const error = new Error(body.error || `请求失败 (${response.status})`);
    error.status = response.status;
    throw error;
  }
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

async function reload({ updateDrawer = false, expectedDrawer = null } = {}) {
  const sequence = ++reloadSequence;
  const role = state.role;
  const isCurrent = () => role === state.role && sequence === reloadSequence && (!expectedDrawer || state.drawer === expectedDrawer);
  const previousAlerts = state.data?.alerts;
  let data;
  try {
    data = await api('/api/bootstrap');
    if (!isCurrent()) return;
    if (state.auth.mode === 'staff' && (data.access_role !== role || data.access_account !== (state.auth.account?.username || null))) {
      await startSession();
      return;
    }
    if (role === 'operator' || role === 'reviewer') data.events = (await api('/api/events')).events;
  } catch (error) {
    if (!isCurrent()) return;
    throw error;
  }
  if (!isCurrent()) return;
  state.data = data;
  render();
  if (updateDrawer && ['event', 'weather'].includes(state.drawer)) refreshDrawer();
  if (state.drawer === 'alerts') refreshDrawer();
  if (role === 'citizen' && previousAlerts && state.alertPreferences.enabled) {
    const previousIds = new Set(previousAlerts.filter(alertMatchesPreferences).map(alert => alert.id));
    const newCount = (data.alerts || []).filter(alertMatchesPreferences).filter(alert => !previousIds.has(alert.id)).length;
    if (newCount) toast(`关注的主题有 ${newCount} 条新提醒。`);
  }
}

async function setRole(role, { newSession = false } = {}) {
  if (!newSession && state.data && state.role === role) return;
  closeDrawer({ restoreFocus: false });
  eventSequence++;
  state.role = role;
  state.page = role === 'citizen' ? 'city' : role === 'admin' ? 'sources' : 'operations';
  state.detail = null;
  state.filter = role === 'reviewer' ? 'PENDING_APPROVAL' : 'ALL';
  state.eventSearch = '';
  state.queryResult = null;
  state.queryError = '';
  state.data = null;
  render();
  await reload();
}

async function applySession(session) {
  const changed = state.auth.mode !== session.mode || state.auth.account?.username !== session.account?.username ||
    state.auth.account?.role !== session.account?.role;
  state.auth = session;
  if (changed) {
    state.reportResult = null;
    state.reportDraft = emptyReportDraft();
    state.reportAttempt = null;
    state.reportPending = false;
    state.trackingDraft = '';
    state.trackingResult = null;
    state.recentReport = session.mode === 'demo' || session.account?.role === 'citizen' ? readRecentReport() : null;
  }
  await setRole(session.account?.role || 'citizen', { newSession: changed });
}

async function startSession() {
  await applySession(await api('/api/auth/session'));
}

document.querySelector('#staff-account').addEventListener('click', async () => {
  if (state.auth.account) {
    try {
      const session = await api('/api/auth/logout', { method: 'POST', body: '{}' });
      await applySession(session);
    } catch (error) { showError(error); }
    return;
  }
  openAccountLogin();
});

function openAccountLogin(afterLogin) {
  openModal('账号登录', `<div class="drawer-form">
    ${afterLogin ? '<p>请用市民账号登录后继续。</p>' : ''}
    <label class="form-label">账号<input class="field" name="username" autocomplete="username" maxlength="64" required /></label>
    <label class="form-label">密码<input type="password" class="field" name="password" autocomplete="current-password" maxlength="256" required /></label>
  </div>`, async data => {
    const session = await api('/api/auth/login', {
      method: 'POST', body: JSON.stringify({ username: data.get('username'), password: data.get('password') }),
    });
    await applySession(session);
    if (session.account.role === 'citizen' && afterLogin) await afterLogin();
  }, '登录');
}

function goTo(page) {
  if (state.role === 'citizen' && page !== 'city') return;
  if (state.role === 'admin' && page === 'operations') return;
  if (state.role === 'reviewer' && page === 'sources') return;
  if (state.page === page) return;
  closeDrawer({ restoreFocus: false });
  eventSequence++;
  state.page = page;
  render();
  if (state.data) main.focus({ preventScroll: true });
}

function statusBadge(status) {
  const labels = { PENDING_APPROVAL: ['待审批', 'pending'], OPEN: ['待处理', 'open'], IN_PROGRESS: ['处理中', 'progress'],
    WAITING_FOR_DETAILS: ['待市民补充', 'pending'], NEEDS_REPAIR: ['待返修', 'pending'],
    SIMULATED_COMPLETE: ['待现场核验', 'pending'], RESOLVED: ['已结案', 'resolved'], CANCELLED: ['已取消', 'open'] };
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

function environmentalAttribution(observations, forecast) {
  const air = observations.some(item => !item.simulated && item.source_id === 'open-meteo-air');
  const weather = forecast || observations.some(item => !item.simulated && item.source_id === 'open-meteo-weather');
  if (!air && !weather) return '';
  const cams = air ? ' · <a href="https://atmosphere.copernicus.eu/">Copernicus CAMS</a>' : '';
  return `<p class="data-attribution">网格估算 · <a href="https://open-meteo.com/">Open-Meteo</a>${cams} · <a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a><span class="visually-hidden"> · 按城市指标整理</span></p>`;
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

function alertMatchesPreferences(alert) {
  return state.alertPreferences.enabled && state.alertPreferences.categories.includes(alert.category);
}

function matchingAlerts() {
  return (state.data?.alerts || []).filter(alert => state.alertPreferences.categories.includes(alert.category));
}

function pageHeading(title, actions = '', context = '') {
  return `<div class="page-heading"><div><h1>${esc(title)}</h1>${context ? `<p class="page-context">${esc(context)}</p>` : ''}</div>${actions ? `<div class="heading-actions">${actions}</div>` : ''}</div>`;
}

const iconPaths = {
  home: '<path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1zM9 21v-7h6v7"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
  road: '<path d="M7 3 3 21M17 3l4 18M12 3v4m0 3v4m0 3v4"/>',
  bus: '<rect x="5" y="3" width="14" height="16" rx="3"/><path d="M5 12h14M8 19v2m8-2v2M9 15h.01m6 0h.01M9 7h6"/>',
  parking: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M10 17V8h3a2.5 2.5 0 0 1 0 5h-3"/>',
  sports: '<circle cx="12" cy="12" r="8"/><path d="M4 12h16M12 4v16M6.5 6.5a8 8 0 0 1 0 11m11-11a8 8 0 0 0 0 11"/>',
  report: '<path d="M9 4H6a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-6M12 4l1-1h3l1 1v2h-5zm0 11 1-4 5-5 3 3-5 5zM8 17h2"/>',
  track: '<circle cx="12" cy="12" r="8"/><path d="M12 8v5l3 2"/>',
  route: '<circle cx="5" cy="18" r="2"/><circle cx="19" cy="6" r="2"/><path d="M7 18h9a3 3 0 0 0 0-6H8a3 3 0 0 1 0-6h9"/>',
  bell: '<path d="M20 17H4l2-3V9a6 6 0 0 1 12 0v5zM9 21h6"/>',
  queue: '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M8 8h8m-8 4h8m-8 4h5"/>',
  rules: '<path d="M5 6h14M5 12h14M5 18h14m-9-9V3m5 12V9m-5 12v-6"/>',
  pin: '<path d="M19 10c0 5-7 10-7 10S5 15 5 10a7 7 0 1 1 14 0Z"/><circle cx="12" cy="10" r="2"/>',
  weather: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1m0-14-1 1M6 18l-1 1"/>',
  air: '<path d="M3 8h12a2 2 0 1 0-2-2M3 12h16a2 2 0 1 1-2 2M5 16h7a2 2 0 1 1-2 2"/>',
  arrow: '<path d="M4 12h15m-6-6 6 6-6 6"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
};

function icon(name) {
  return `<svg class="ui-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${iconPaths[name]}</svg>`;
}

function render() {
  const staffButton = document.querySelector('#staff-account');
  staffButton.hidden = state.auth.mode !== 'staff';
  staffButton.textContent = state.auth.account ? '退出登录' : '账号登录';
  staffButton.title = state.auth.account?.username || '';
  document.querySelector('.role-switch').hidden = state.auth.mode !== 'demo';
  document.querySelectorAll('[data-role]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.role === state.role)));
  const nav = document.querySelector('.main-nav');
  const view = `${state.role}:${state.page}`;
  const workspace = {
    citizen: '市民服务台', operator: '运营工作台', reviewer: '方案审批台', admin: '管理工作台',
  }[state.role];
  document.querySelector('#workspace-label').textContent = state.auth.account ? `${workspace} · ${state.auth.account.username}` : workspace;
  document.querySelector('.sidebar-course').hidden = !state.auth.course;
  document.querySelector('.brand small').textContent = state.auth.course ? '徐汇 · 课程工作台' : '徐汇城市服务';
  if (state.auth.course) document.querySelector('#install-app').hidden = true;
  if (nav.dataset.view !== view) {
    nav.dataset.view = view;
    const tabs = state.role === 'citizen' ? [
      ['home', '服务首页', 'nav', 'city'],
      ['report', '问题上报', 'action', 'open-report'],
      ['track', '我的进度', 'action', 'open-tracking'],
      ['bell', '城市提醒', 'action', 'open-alerts'],
    ] : ([
      ['home', '城市服务', 'nav', 'city'],
      ['queue', '事件中心', 'nav', 'operations'],
      ['rules', '数据与规则', 'nav', 'sources'],
    ].filter(([, , , page]) => !(state.role === 'admin' && page === 'operations') && !(state.role === 'reviewer' && page === 'sources')));
    nav.innerHTML = tabs.map(([symbol, label, key, target]) =>
      `<button type="button" data-${key}="${target}"${key === 'nav' && target === state.page ? ' aria-current="page"' : ''}${key === 'action' ? ' aria-haspopup="dialog"' : ''}>${icon(symbol)}<span>${label}</span></button>`).join('');
  }
  if (!state.data) {
    main.innerHTML = '<div class="loading-state" role="status"><span class="spinner" aria-hidden="true"></span>加载中…</div>';
    return;
  }
  if (state.page === 'city') main.innerHTML = renderCity();
  else if (state.page === 'sources') main.innerHTML = renderSources();
  else main.innerHTML = renderOperations();
}

const queryExamples = [
  ['road', '交通路况', '主要道路通行情况', '徐汇区路况'],
  ['bus', '公交到站', '线路、站点和到站时间', '9010路榆湾路口站到站'],
  ['parking', '停车余位', '周边停车场和空余车位', '附近停车场还有空位吗？'],
  ['sports', '场馆空位', '查看可用场地和时段', '附近体育场馆还有可用场地吗？'],
];

const cityLiveLinks = {
  traffic: { url: 'https://amap-pc-ssr.amap.com/ssr/city-map/shanghai-310000', text: '在地图上看路况' },
  parking: { url: 'https://jtw.sh.gov.cn/ggtc/20231101/881f12f29878465fb8a9d79852509a0c.html', text: '上海停车 · 查实时余位' },
  charging: { url: 'https://zwdt.sh.gov.cn/govPortals/bsfw/item/f36c1355-fdb1-478d-9e18-8e85e9b19fac', text: '查看附近充电桩' },
  transit: { url: 'https://jtw.sh.gov.cn/zsk/20231124/0d2cfeb1c4324e1094df0b152f8b47cc.html', text: '随申行 · 查看实时公交入口' },
};

function cityServiceLink(topic) {
  if (!Object.hasOwn(cityLiveLinks, topic)) return '';
  const { url, text } = cityLiveLinks[topic];
  return `<a href="${url}">${text}</a>`;
}

function renderParkingPlaces(places) {
  if (!places.length) return '';
  return `<section class="parking-results" aria-label="徐家汇周边停车场">
    <h3>徐家汇周边停车场</h3>
    <ul class="record-list">${places.map(place => {
      const marker = new URLSearchParams({position: place.location, name: place.name, src: 'CitySense'});
      return `<li><a href="https://uri.amap.com/marker?${esc(marker.toString())}">${esc(place.name)}</a>
        ${place.address ? `<p>${esc(place.address)}</p>` : ''}</li>`;
    }).join('')}</ul>
  </section>`;
}

function queryFeedback() {
  if (state.queryError) return `<div class="query-error" role="alert">${esc(state.queryError)}</div>`;
  if (!state.queryResult) return '';
  const { answer, items = [], forecast, live_topics: liveTopics = [], parking_places: parkingPlaces = [] } = state.queryResult;
  if (state.role === 'citizen') {
    const links = state.auth.course ? '' : liveTopics.map(cityServiceLink).join('');
    const canRefresh = liveTopics.some(topic => ['parking', 'sports', 'transit'].includes(topic));
    return `<article class="query-answer" aria-label="查询结果" tabindex="-1"><header class="section-heading"><h2>查询结果</h2><button class="button text-button" type="button" data-action="clear-query">收起结果</button></header>
      <div class="model-answer">${esc(answer)}</div>
      ${links || canRefresh ? `<div class="query-live-links">${canRefresh ?
        `<button class="button" type="submit" form="query-form" data-query="${esc(state.queryQuestion)}">刷新结果</button>` : ''}${links}</div>` : ''}
      ${renderParkingPlaces(parkingPlaces)}</article>`;
  }
  const sources = items.map(item => `<li><strong>${esc(item.label)}</strong><span>${item.description ? esc(item.description) : `${esc(item.value)} ${esc(item.unit)}`}</span>${observationMeta(item, true)}</li>`).join('');
  return `<article class="query-answer" aria-label="查询结果" tabindex="-1"><div class="model-answer">${esc(answer)}</div>${sources || forecast ? `<details class="query-sources"><summary>数据来源与明细</summary><ul>${sources}${forecast ? `<li><strong>天气预报</strong>${forecastMeta(forecast)}</li>` : ''}</ul>${environmentalAttribution(items, forecast)}</details>` : ''}</article>`;
}

function syncQuery() {
  const form = main.querySelector('#query-form');
  if (!form) return;
  form.setAttribute('aria-busy', String(state.queryBusy));
  const submit = form.querySelector('[type="submit"]');
  submit.disabled = state.queryBusy;
  submit.textContent = state.queryBusy ? '查询中…' : '查询';
  main.querySelectorAll('[data-query]').forEach(button => { button.disabled = state.queryBusy; });
  main.querySelector('#query-status').textContent = state.queryBusy ? '查询中' : state.queryResult ? '查询完成。可在下方查看结果。' : '';
  main.querySelector('#query-feedback').innerHTML = queryFeedback();
}

function summaryMetric({ title, action, item, value, detail, label, timeLabel = '', observedAt = item?.observed_at }) {
  const status = item?.simulated && !state.auth.course ? '演示数据'
    : item && item.source_status !== 'ONLINE' ? '来源暂不可用'
    : item?.current === false ? '观测已过期' : '';
  const timestamp = observedAt ? timeTag(observedAt, Boolean(status)) : '';
  return `<button class="city-condition" type="button" data-action="${action}" aria-label="${label}" aria-describedby="${action}-reading" aria-haspopup="dialog">
    <span class="condition-label">${icon(action === 'open-weather' ? 'weather' : 'air')}${title}</span>
    <span id="${action}-reading">
      <span class="condition-reading">${value ?? '<span class="condition-empty">暂无数据</span>'}${detail ? ` <span class="condition-detail">${esc(detail)}</span>` : ''}</span>
      ${timestamp || status ? `<span class="metadata">${timeLabel ? `<span>${esc(timeLabel)}</span>` : ''}${timestamp}${status ? `<strong class="stale">${status}</strong>` : ''}</span>` : ''}
    </span>
  </button>`;
}

function currentCitizenMetric(metric) {
  const item = metricFor(metric);
  return item?.current && !item.simulated ? item : null;
}

function plainWeatherDescription(description) {
  return description === '未知天气代码' ? undefined : description;
}

function citizenWeatherLabel(weather) {
  if (weather.simulated) return '参考天气';
  return weather.estimated ? '天气估算' : '天气实况';
}

function cityConditions() {
  const isCitizen = state.role === 'citizen';
  const observation = isCitizen ? currentCitizenMetric : metricFor;
  const live = isCitizen ? state.data.live_weather : null;
  const temperature = isCitizen ? (live && { ...live, value: live.temperature, source_status: 'ONLINE' }) : observation('temperature_2m');
  const condition = isCitizen ? live : observation('weather_code');
  const air = isCitizen ? state.data.course_air || observation('china_aqi') : observation('european_aqi');
  const description = plainWeatherDescription(condition?.description);
  const matchingCondition = condition?.observed_at === temperature?.observed_at ? description : undefined;
  const weatherValue = temperature ? `${number(temperature.value, 1)} <span class="unit">${isCitizen ? '度' : '°C'}</span>` : esc(description) || null;
  const airValue = isCitizen ? esc(air?.aqi_category) || null
    : air ? `${number(air.value, 1)} <span class="unit">欧洲 AQI</span>` : null;
  return `<section aria-label="天气和空气概览">
    <div class="city-conditions">
      ${summaryMetric({ title: '天气与预报', action: 'open-weather', label: '查看天气与预报',
        item: temperature || condition, value: weatherValue, detail: matchingCondition,
        timeLabel: live ? citizenWeatherLabel(live) : '' })}
      ${summaryMetric({ title: '空气质量', action: 'open-air', label: '查看空气质量',
        item: isCitizen ? null : air, value: airValue,
        observedAt: air?.observed_at, timeLabel: isCitizen ? '更新时间' : '',
        detail: !isCitizen && air?.current && !air.simulated ? air.aqi_category : undefined })}
    </div>
    ${isCitizen ? '' : environmentalAttribution([temperature, condition, air].filter(Boolean))}
  </section>`;
}

function trafficBoard() {
  const sample = state.data.course_traffic;
  const unavailable = state.data.course_traffic_enabled === false;
  return `<section class="surface city-board" aria-labelledby="traffic-title">
    <header class="section-heading"><div><h2 id="traffic-title">道路通行</h2>
      <p class="board-context">${sample ? `${state.auth.course ? '徐汇区' : '路况样例'} · ${timeTag(sample.observed_at, false)} 更新` : '徐汇区主要道路的通行情况'}</p></div>
      ${unavailable ? '' : `<button type="submit" form="query-form" formnovalidate class="button text-button" data-query="徐汇区路况">看全部路况 ${icon('arrow')}</button>`}
    </header>
    ${sample ? `<ul class="traffic-list">${sample.roads.slice(0, 4).map(road =>
      `<li><button class="traffic-row" type="submit" form="query-form" formnovalidate data-query="${esc(road.name)}路况">
        <span><strong>${esc(road.name)}</strong><small>${esc(road.segment)}</small></span>
        <span class="road-state level-${Number(road.level)}">${esc(road.status)}</span>
        ${icon('arrow')}
      </button></li>`).join('')}</ul>` :
      `<p class="board-empty">${unavailable ? '路况暂不可用，请稍后再试。' : '可输入道路名称，例如漕溪北路。'}</p>`}
  </section>`;
}

function progressSteps(steps, current, label, cancelled = false) {
  return `<ol class="progress-steps" aria-label="${esc(label)}">${steps.map(([step, title], index) => {
    const status = cancelled ? '' : index < current ? 'done' : index === current ? 'current' : '';
    return `<li class="${status}"${status === 'current' ? ' aria-current="step"' : ''}>
      <span class="step-marker" aria-hidden="true">${status === 'done' ? icon('check') : ''}</span>
      <span><strong>${esc(step)}</strong>${title ? `<small>${esc(title)}</small>` : ''}</span></li>`;
  }).join('')}</ol>`;
}

function reportBoard() {
  return `<section class="surface city-board report-board" aria-labelledby="report-board-title">
    <header class="section-heading"><div><h2 id="report-board-title">市民报修</h2><p class="board-context">提交后可跟踪同一张单据</p></div>
      <button type="button" class="button text-button" data-action="open-tracking" aria-haspopup="dialog">查询处理进度 ${icon('arrow')}</button></header>
    <div class="sample-report">
      <div class="sample-icon">${icon('report')}</div>
      <div><h3>路灯故障</h3><p>试填榆湾路口路灯故障，查看问题如何处理。</p></div>
      <button type="button" class="button" data-action="example-report" aria-haspopup="dialog">填写示例报修</button>
    </div>
    ${progressSteps([['市民上报', ''], ['调查审批', ''], ['派单处理', ''], ['核验结案', '']], -1, '报修处理流程')}
    <div class="report-board-actions"><button class="button primary" type="button" data-action="open-report" aria-haspopup="dialog">${icon('report')} 报告设施问题</button>
      ${state.recentReport ? `<button type="button" class="button text-button" data-action="recent-report" aria-haspopup="dialog">${icon('track')} 查看最近上报</button>` : ''}</div>
  </section>`;
}

function renderCity() {
  const isCitizen = state.role === 'citizen';
  return `<div class="city-home">
    <section class="query-panel" aria-labelledby="query-title">
      <div class="hero-content">
        <p class="district">${icon('pin')} 上海市 · 徐汇区</p>
        <h1 id="query-title">城市服务</h1>
        <p class="hero-description">查路况、找空位，也可以上报身边的问题。</p>
        <form id="query-form" class="query-form" aria-busy="${state.queryBusy}">
          <label class="visually-hidden" for="city-question">城市信息问题</label>
          <div class="query-input">${icon('search')}<input id="city-question" class="field" name="question" maxlength="200" value="${esc(state.queryDraft)}" placeholder="试试「漕溪北路堵吗」" enterkeyhint="search" required /></div>
          <button class="button primary" type="submit" ${state.queryBusy ? 'disabled' : ''}>${state.queryBusy ? '查询中…' : '查询'}</button>
        </form>
      </div>
      <div class="hero-image" aria-hidden="true"></div>
    </section>
    <p id="query-status" class="query-status" role="status"></p>
    <div id="query-feedback">${queryFeedback()}</div>
    <section class="quick-services" aria-labelledby="services-title">
      <div class="section-heading"><h2 id="services-title">常用查询</h2>
        ${isCitizen ? `<button class="button text-button" type="button" data-action="open-travel" aria-haspopup="dialog">${icon('route')} 出行建议</button>` : ''}</div>
      <div class="city-shortcuts query-examples">${queryExamples.map(([symbol, label, detail, question]) =>
        `<button type="submit" form="query-form" formnovalidate class="service-shortcut" data-query="${esc(question)}" aria-label="${label}" aria-describedby="shortcut-${symbol}" ${state.queryBusy ? 'disabled' : ''}>
          <span class="shortcut-icon">${icon(symbol)}</span><span><strong>${label}</strong><small id="shortcut-${symbol}">${detail}</small></span>${icon('arrow')}
        </button>`).join('')}</div>
    </section>
    <div class="city-grid">
      ${trafficBoard()}
      ${isCitizen ? reportBoard() : ''}
    </div>
    <div class="city-utilities">
      ${cityConditions()}
      ${isCitizen ? `<button class="button" type="submit" form="query-form" formnovalidate data-query="未来几小时会下雨吗">${icon('weather')} 接下来会下雨吗</button>` : ''}
    </div>
  </div>`;
}

function renderReport() {
  if (state.reportPending) return '<p class="loading-state" role="status">正在提交报修。关闭面板后，可在本页重新打开报修面板查看结果。</p>';
  if (state.reportResult) return `<div class="report-result" tabindex="-1"><h3>报修已提交</h3><p>保存跟踪编号，即可查询这张单据的处理进度。</p>${state.reportResult.urgent ? emergencyReportNotice(true) : ''}<dl><div><dt>跟踪编号</dt><dd><strong>${esc(state.reportResult.tracking_code)}</strong></dd></div></dl><div class="receipt-actions"><button class="button primary" type="button" data-action="track-submitted-report">查询此问题进度</button>${state.auth.course ? '<button class="button" type="button" data-action="follow-event" data-next-role="operator">切换运营查看此单</button>' : ''}<button class="button" type="button" data-action="new-report">再报一个问题</button></div></div>`;
  const draft = state.reportDraft;
  const options = ['道路设施', '环境卫生', '公共资源', '照明设施', '其他'];
  return `<form id="report-form" class="drawer-form" autocomplete="off" aria-describedby="report-privacy">
    <p id="report-privacy" class="notice-band">本地报修用于课程演示。请填写公共设施或道路位置，避免填写姓名、联系方式和私人住址。非紧急政务诉求可拨打 12345。</p>
    ${emergencyReportNotice()}
    <label class="form-label">问题描述<textarea class="textarea-field" name="description" minlength="5" maxlength="1000" required>${esc(draft.description)}</textarea></label>
    <label class="form-label">问题类型<select class="select-field" name="issue_type" required><option value="">请选择</option>${options.map(text => `<option ${draft.issue_type === text ? 'selected' : ''}>${text}</option>`).join('')}</select></label>
    <p class="metadata" data-report-suggestion aria-live="polite"></p>
    <label class="form-label">问题地点<input class="field" name="location" maxlength="160" value="${esc(draft.location)}" placeholder="例如漕溪路与田林路路口" required /></label>
    <label class="checkbox-row"><input type="checkbox" name="urgent" ${draft.urgent ? 'checked' : ''} /><span>涉及人身危险或需要紧急救援</span></label>
    <label class="checkbox-row"><input type="checkbox" name="confirmed" ${draft.confirmed ? 'checked' : ''} required /><span>我确认信息准确，同意提交处理。</span></label>
    <button class="button primary" type="submit">提交问题</button>
  </form>`;
}

function emergencyReportNotice(routed = false) {
  return `<p class="notice-band">${routed ? '已列入运营优先处理。' : ''}如现场有人身危险，请立即联系
    <a href="tel:110">报警 110</a>、<a href="tel:119">消防救援 119</a>或<a href="tel:120">医疗急救 120</a>。</p>`;
}

const reportStages = {
  RECEIVED: ['已收到', '运营人员将核对报修内容。'],
  UNDER_REVIEW: ['运营审核中', '运营已提交方案，正在等待审批。'],
  RETURNED: ['退回重新调查', '原方案未获批准。运营将更新资料并重新提交审批。'],
  EVIDENCE_CHANGED: ['退回重新调查', '审批依据已发生变化，运营将重新核对并提交方案。'],
  NEEDS_INFO: ['待你补充资料', '收到补充后，运营会继续处理这张报修单。'],
  INFO_RECEIVED: ['已收到补充资料', '运营将根据新资料继续调查。'],
  IN_PROGRESS: ['处理中', '方案已批准，等待运营派单处理。'],
  AWAITING_VERIFICATION: ['已派单，待核验', '运营将现场核对设施是否恢复。'],
  NEEDS_REPAIR: ['核验未通过，继续维修', '问题尚未解决，运营会在原工单上继续处理并复验。'],
  AWAITING_RECHECK: ['已维修，待复验', '运营已提交维修结果，正在等待再次现场核验。'],
  RESOLVED: ['已核验结案', '运营已确认现场处理完成。'],
  CANCELLED: ['已取消', '本次处理已结束。'],
};
const reportRequestLabels = {
  LOCATION: ['补充报修位置', '请提供公共道路或设施旁的明显地标，例如路口、方向或设施编号。'],
  DETAIL: ['补充问题情况', '请说明问题发生的时间、现象或影响范围。'],
};

function renderTracking() {
  const result = state.trackingResult;
  const stage = result?.event_status === 'SIMULATED_COMPLETE' && result.status === 'IN_PROGRESS'
    ? 'AWAITING_VERIFICATION' : result?.status;
  const [label, next] = reportStages[stage] || ['状态更新中', '可稍后再次查询。'];
  const request = result?.information_request;
  const requestLabels = reportRequestLabels[request?.kind];
  const latestCode = state.recentReport?.tracking_code === state.trackingDraft.toUpperCase();
  const step = ({ UNDER_REVIEW: 1, RETURNED: 1, EVIDENCE_CHANGED: 1, NEEDS_INFO: 1, INFO_RECEIVED: 1,
    IN_PROGRESS: 1, AWAITING_VERIFICATION: 2, NEEDS_REPAIR: 2, AWAITING_RECHECK: 2, RESOLVED: 3 })[stage] ?? 0;
  return `<form id="tracking-form" class="drawer-form" autocomplete="off"><label class="form-label">跟踪编号<input id="tracking-code" class="field" name="tracking_code" value="${esc(state.trackingDraft)}" spellcheck="false" required /></label><button class="button primary" type="submit">查询进度</button></form>
    ${result ? `<section class="tracking-result" aria-labelledby="tracking-stage" tabindex="-1"><h3 id="tracking-stage">${label}</h3>
      <p>${esc(result.issue_type)}${result.urgent ? ' · 紧急报修' : ''}</p>
      ${progressSteps([['已受理', ''], ['调查审批', ''], ['派单处理', ''], ['核验结案', '']], step, '本次报修进度', stage === 'CANCELLED')}
      <p class="tracking-next">${next}</p>
      ${result.work_order_id ? `<p>内部工单 ${esc(result.work_order_id)}</p>` : ''}<p class="metadata">提交于 ${timeTag(result.created_at)} · 更新于 ${timeTag(result.updated_at)}</p>
      ${requestLabels ? `<form id="supplement-form" class="drawer-form tracking-supplement">
        <label class="form-label">${requestLabels[0]}<textarea class="textarea-field" name="details" minlength="5" maxlength="500" aria-describedby="supplement-help" required></textarea></label>
        <p id="supplement-help" class="muted">${requestLabels[1]}</p>
        <button class="button primary" type="submit">提交补充资料</button>
      </form>` : ''}
      ${result.history?.length ? `<details class="detail-record"><summary>处理记录</summary><ol class="record-list">${result.history.map(item =>
        `<li><strong>${reportStages[item.stage]?.[0] || '进度更新'}</strong> <span class="metadata">${timeTag(item.created_at)}</span></li>`).join('')}</ol></details>` : ''}
      ${state.auth.course && latestCode && stage !== 'RESOLVED' ? `<button class="button text-button" type="button" data-action="follow-event" data-next-role="operator" data-event-id="${esc(state.recentReport.event_id)}">切换运营查看此单</button>` : ''}
    </section>` : ''}`;
}

function renderAlerts() {
  const alerts = matchingAlerts();
  const topicInputs = alertTopics.map(([category, label]) => `<label class="checkbox-row"><input type="checkbox" name="category" value="${category}" ${state.alertPreferences.categories.includes(category) ? 'checked' : ''} /><span>${label}</span></label>`).join('');
  const alertRows = alerts.map(alert => `<li class="alert-card"><div class="section-heading"><strong>${esc(alert.title)}</strong>${severityBadge(alert.severity)}</div><p>${esc(alert.location)} · ${statusBadge(alert.status)}</p><p class="metadata">${timeTag(alert.published_at || alert.detected_at)} ${alert.reference ? `<span>提醒编号 ${esc(alert.reference)}</span>` : ''}</p>
    ${state.auth.course && state.noticeEventId === alert.id ? `<button class="button text-button" type="button" data-action="follow-event" data-next-role="operator" data-event-id="${esc(alert.id)}">返回运营处理此事件</button>` : ''}</li>`).join('');
  return `<form id="alerts-form" class="drawer-form">
      <fieldset class="alert-topics"><legend>关注的主题</legend>${topicInputs}</fieldset>
      <label class="checkbox-row"><input type="checkbox" name="enabled" ${state.alertPreferences.enabled ? 'checked' : ''} /><span>在此浏览器中开启应用内提醒</span></label>
      <p class="notice-band">提醒偏好保存在此浏览器。工作台自动刷新时会检查新提醒，不发送短信或系统推送。</p>
      <button class="button primary" type="submit">保存提醒设置</button>
    </form>
    <section class="detail-section" aria-labelledby="alerts-list-title">
      <div class="section-heading"><h3 id="alerts-list-title">匹配的城市提醒</h3><span class="badge">${alerts.length}</span></div>
      ${alerts.length ? `<ul class="alert-list">${alertRows}</ul>` : '<p class="empty-state" role="status">所选主题暂无已发布的提醒。</p>'}
    </section>`;
}

function createTravelAdvice(route) {
  const { origin, destination, mode } = state.travelDraft;
  const modeLabels = { walk: '步行', cycle: '骑行', transit: '公共交通', drive: '驾车' };
  const air = currentCitizenMetric('china_aqi');
  const live = state.data.live_weather;
  const facts = [];
  if (air) facts.push(`徐汇区空气质量为${air.aqi_category}`);
  if (live) facts.push(`${citizenWeatherLabel(live)} · ${live.description}`);

  const advice = [];
  if ((mode === 'walk' || mode === 'cycle') && air?.value > 100) {
    advice.push('出门前可查看上海官方发布的空气质量提示。');
  }
  if (live?.description.includes('雨')) {
    advice.push('现在可能有雨，出门可带伞。');
  }
  if (mode === 'transit' && route?.status === 'ok') {
    advice.push('公共交通时间为路线预估，出发前可核对到站和末班车信息。');
  }

  return { origin: route?.origin || origin, destination: route?.destination || destination, mode: modeLabels[mode], facts, advice, route };
}

function renderTravel() {
  const draft = state.travelDraft;
  const result = state.travelResult;
  const advice = result ? `<section class="travel-result" role="status" tabindex="-1" aria-labelledby="travel-result-title">
      <h3 id="travel-result-title">出行方案</h3>
      <p class="travel-route">${esc(result.origin)} → ${esc(result.destination)} · ${esc(result.mode)}</p>
      ${result.route?.options?.length ? `<ol class="record-list">${result.route.options.map(option => `<li>
        <strong>约 ${number(option.duration_minutes)} 分钟 · ${option.distance_meters < 1000 ? `${number(option.distance_meters)} 米` : `${number(option.distance_meters / 1000, 1)} 公里`}</strong>
        ${Number.isFinite(option.emissions_g_estimate) ? `<p>出行排放估算约 ${number(option.emissions_g_estimate)} 克</p>` : ''}
        ${option.via.length ? `<p>${option.via.map(esc).join('、')}</p>` : ''}</li>`).join('')}</ol>
        <p class="metadata">${esc(result.route.source || '高德地图')} · ${timeTag(result.route.checked_at, false)} 查询</p>` : `<p>${esc(result.route?.message || '暂时查不到可用路线。')}</p>`}
      ${result.advice.length ? `<ul class="travel-advice">${result.advice.map(item => `<li>${esc(item)}</li>`).join('')}</ul>` : ''}
      ${result.facts.length ? `<ul class="travel-facts">${result.facts.map(item => `<li>${esc(item)}</li>`).join('')}</ul>` : ''}
    </section>` : '';
  return `<form id="travel-form" class="drawer-form">
      <p class="notice-band">请填写上海的公共地点。查询时会把地点名称发送给高德地图。</p>
      <p class="query-live-links">${cityServiceLink('transit')}</p>
      <label class="form-label">出发地<input class="field" name="origin" maxlength="60" value="${esc(draft.origin)}" placeholder="例如徐家汇地铁站" required /></label>
      <label class="form-label">目的地<input class="field" name="destination" maxlength="60" value="${esc(draft.destination)}" placeholder="例如上海体育场" required /></label>
      <label class="form-label">出行方式<select class="select-field" name="mode"><option value="transit" ${draft.mode === 'transit' ? 'selected' : ''}>公共交通</option><option value="drive" ${draft.mode === 'drive' ? 'selected' : ''}>驾车</option><option value="walk" ${draft.mode === 'walk' ? 'selected' : ''}>步行</option><option value="cycle" ${draft.mode === 'cycle' ? 'selected' : ''}>骑行</option></select></label>
      <button class="button primary" type="submit">生成出行建议</button>
    </form>
    ${advice}`;
}

function forecastMeta(forecast) {
  if (!forecast) return '';
  return `<span class="metadata"><span>${esc(forecast.source_name || 'Open-Meteo')}</span>${timeTag(forecast.fetched_at)}${forecast.current === false ? '<strong class="stale">可能已过期</strong>' : ''}</span>`;
}

function forecastTable(label, values, daily = false) {
  const isCitizen = state.role === 'citizen';
  const temperature = value => value == null ? '—' : number(value, 1);
  const probability = value => value == null ? '—' : `${number(value)}%`;
  const unit = isCitizen ? '度' : '°C';
  const rainLabel = isCitizen ? '雨雪可能性' : '降水概率';
  return `<section class="forecast-section" aria-label="${label}"><h4>${label}</h4>${values.length ? `<table class="forecast-table" aria-label="${label}"><thead><tr><th scope="col">${daily ? '日期' : '时间'}</th><th scope="col">天气</th><th scope="col">气温（${unit}）</th><th scope="col">${rainLabel}</th></tr></thead><tbody>${values.map(row => `<tr class="forecast-row"><th scope="row">${daily ? `<time datetime="${esc(row.date)}">${esc(row.date.slice(5).replace('-', '/'))}</time>` : timeTag(row.valid_at)}</th><td>${esc(plainWeatherDescription(row.weather_description) || '未知')}</td><td>${daily ? `${temperature(row.temperature_2m_min)} 至 ${temperature(row.temperature_2m_max)}` : temperature(row.temperature_2m)}</td><td>${probability(daily ? row.precipitation_probability_max : row.precipitation_probability)}</td></tr>`).join('')}</tbody></table>` : '<p class="empty-state">暂无预报</p>'}</section>`;
}

function observationGrid(metrics) {
  return `<dl class="observation-grid">${metrics.map(([key, label]) => observationCard(key, label, true)).join('')}</dl>`;
}

function renderWeather() {
  const weather = [['weather_code', '天气状况'], ['temperature_2m', '气温'], ['apparent_temperature', '体感温度'],
    ['relative_humidity_2m', '相对湿度'], ['precipitation', '降水量'], ['rain', '降雨量'], ['showers', '阵雨量'],
    ['snowfall', '降雪量'], ['cloud_cover', '云量'], ['surface_pressure', '地面气压'], ['wind_speed_10m', '风速'],
    ['wind_direction_10m', '风向'], ['wind_gusts_10m', '阵风']];
  const forecast = state.data.forecast;
  const hourly = (forecast?.hourly || []).filter(row => Date.parse(row.valid_at) + 3600000 > Date.now()).slice(0, 6);
  if (state.role === 'citizen') {
    const live = state.data.live_weather;
    const place = live?.estimated ? '徐家汇附近' : '徐汇区';
    return `${live ? `<p><strong>${place}${citizenWeatherLabel(live)}</strong> · ${esc(live.description)} · ${number(live.temperature, 1)} 度</p><p class="metadata">${timeTag(live.observed_at)} ${live.simulated ? '更新' : live.estimated ? '数据时间' : '发布'}</p>` : '<p class="muted">徐汇区天气实况暂未更新</p>'}
      ${forecast ? `<p class="metadata">${forecast.simulated ? '参考预报' : `预报获取于 ${timeTag(forecast.fetched_at)} · <a href="https://open-meteo.com/">预报来源</a>`}</p>
      ${forecastTable('未来六小时', hourly)}
      ${forecastTable('今起三天', forecast.daily || [], true)}` : '<p class="empty-state">暂无天气预报</p>'}
      <p><a href="https://www.weather.com.cn/weather1dn/101021200.shtml">查看徐汇区官方天气</a></p>`;
  }
  return `${forecastMeta(forecast)}
    ${forecastTable('未来六小时', hourly)}
    ${forecastTable('近三天', forecast?.daily || [], true)}
    <details class="observation-details"><summary>当前天气明细</summary>${observationGrid(weather)}</details>
    ${environmentalAttribution(state.data.observations.filter(item => item.source_id === 'open-meteo-weather'), forecast)}`;
}

function renderAir() {
  if (state.role === 'citizen') {
    const air = state.data.course_air || currentCitizenMetric('china_aqi');
    return `<section class="air-summary" aria-label="徐汇区空气质量">
      <p class="muted">上海市徐汇区</p>
      <h3>${esc(air?.aqi_category || '暂未更新')}</h3>
      ${air ? `<p class="metadata">更新时间 ${timeTag(air.observed_at, false)}</p>` : ''}
    </section>`;
  }
  const pollutants = [['pm10', 'PM10'], ['nitrogen_dioxide', '二氧化氮'], ['ozone', '臭氧'],
    ['sulphur_dioxide', '二氧化硫'], ['carbon_monoxide', '一氧化碳']];
  return `${observationGrid([['european_aqi', '欧洲 AQI'], ['pm2_5', 'PM2.5']])}
    <details class="observation-details"><summary>更多污染物</summary>${observationGrid(pollutants)}</details>
    ${environmentalAttribution(state.data.observations.filter(item => item.source_id === 'open-meteo-air'))}`;
}

const historyMetrics = [
  ['china_aqi', '徐汇区空气质量'],
  ['temperature_2m', '气温估算'],
  ['congestion_index', '交通演练'],
  ['traffic_slow_share', '徐家汇通行缓慢路段'],
  ['resource_occupancy', '公共资源演练'],
  ['charger_occupancy', '充电桩演练'],
  ['waste_fill', '环卫演练'],
  ['lighting_power', '照明演练'],
  ['noise_level', '环境噪声'],
  ['water_oxygen', '河道溶解氧'],
];

function renderHistory() {
  const points = state.history?.points || [];
  const extremes = points.map(point => point.average);
  const low = Math.min(...extremes);
  const span = Math.max(...extremes) - low || 1;
  return `<form id="history-form" class="drawer-form">
    <label class="form-label">监测指标<select class="select-field" name="metric">${historyMetrics.map(([id, title]) =>
      `<option value="${id}" ${id === state.historyMetric ? 'selected' : ''}>${title}</option>`).join('')}</select></label>
    <button class="button" type="submit" ${state.historyLoading ? 'disabled' : ''}>查看近 24 小时</button>
  </form>
  ${state.historyLoading ? '<p role="status">正在读取观测…</p>' : ''}
  ${state.historyError ? `<p role="status">${esc(state.historyError)}</p>` : ''}
  ${!state.historyLoading && state.history && !points.length ? '<p class="empty-state">该指标近 24 小时暂无已保存的观测。</p>' : ''}
  ${points.length ? `<section class="detail-section" aria-label="按小时汇总">
    <h3>${state.history.simulated ? '演练数据' : '按小时汇总'}</h3>
    <ol class="history-bars">${points.map(point => `<li>
      ${timeTag(point.hour, true)}<span class="history-bar" aria-hidden="true" style="--bar-width:${12 + (point.average - low) / span * 88}%"></span>
      <span>${number(point.average, 1)} ${esc(point.unit)}</span></li>`).join('')}</ol>
  </section>` : ''}`;
}

async function loadHistory() {
  const metric = state.historyMetric;
  state.history = null;
  state.historyError = '';
  state.historyLoading = true;
  refreshDrawer();
  try {
    const history = await api(`/api/operations/history/${encodeURIComponent(metric)}`);
    if (metric === state.historyMetric) state.history = history;
  } catch (error) {
    if (metric === state.historyMetric) state.historyError = errorMessage(error);
  } finally {
    if (metric === state.historyMetric) {
      state.historyLoading = false;
      if (state.drawer === 'history') refreshDrawer();
    }
  }
}

const drawerViews = {
  history: { title: '监测趋势', render: renderHistory },
  report: { title: '报告设施问题', render: renderReport, initialFocus: '[name="issue_type"]' },
  tracking: { title: '查询处理进度', render: renderTracking, initialFocus: '#tracking-code' },
  alerts: { title: '城市提醒', render: renderAlerts },
  travel: { title: '出行建议', render: renderTravel, initialFocus: '[name="origin"]' },
  event: { title: () => state.detail?.title || '事件详情', render: renderEventDetail },
  audits: { title: '审计记录', render: renderAudits },
  weather: { title: '天气与预报', render: renderWeather },
  air: { title: '空气质量', render: renderAir },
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
    <span class="event-meta"><span>${esc(event.location)}</span>${severityBadge(event.severity)}
    ${['INFO_RECEIVED', 'RETURNED', 'EVIDENCE_CHANGED'].includes(event.report_status) ? `<span class="badge pending">${reportStages[event.report_status][0]}</span>` : ''}
    ${event.escalation_reason && event.status !== 'RESOLVED' ? `<span>${event.assigned_to ? '已接管' : '待人工接管'}</span>` : ''}
    ${event.investigation_queue_status === 'QUEUED' ? '<span>等待自动调查</span>' : ''}${timeTag(event.detected_at)}</span>
    <span class="row-arrow" aria-hidden="true">›</span>
  </button></li>`;
}

const activeStatuses = new Set(['OPEN', 'IN_PROGRESS', 'SIMULATED_COMPLETE', 'WAITING_FOR_DETAILS', 'NEEDS_REPAIR']);
const eventFilters = [
  ['ALL', '全部', () => true],
  ['PENDING_APPROVAL', '待审批', event => event.status === 'PENDING_APPROVAL'],
  ['ESCALATED', '待接管', event => Boolean(event.escalation_reason && !event.assigned_to && !['RESOLVED', 'CANCELLED'].includes(event.status))],
  ['ACTIVE', '待处理', event => activeStatuses.has(event.status)],
  ['OPEN', '待调查', event => event.status === 'OPEN'],
  ['DETAILS', '待补充', event => event.status === 'WAITING_FOR_DETAILS'],
  ['REPAIR', '待返修', event => event.status === 'NEEDS_REPAIR'],
  ['VERIFY', '待核验', event => event.status === 'SIMULATED_COMPLETE'],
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
  const operator = state.role === 'operator';
  const pendingReview = all.filter(event => event.status === 'PENDING_APPROVAL').length;
  const counts = [
    ['待调查', all.filter(event => event.status === 'OPEN').length, 'OPEN'],
    ['待审批', pendingReview, 'PENDING_APPROVAL'],
    ['待核验', all.filter(event => event.status === 'SIMULATED_COMPLETE').length, 'VERIFY'],
    ['已结案', all.filter(event => event.status === 'RESOLVED').length, 'RESOLVED'],
  ];
  const actions = (operator ? '<button class="button" type="button" data-action="refresh-data">刷新数据源</button>' : '') +
    '<button class="button" type="button" data-action="open-history" aria-haspopup="dialog">监测趋势</button>' +
    (operator ? '<button class="button" type="button" data-action="open-audits" aria-haspopup="dialog">审计记录</button><button class="button primary" type="button" data-action="simulate-open" aria-haspopup="dialog">异常演练</button>' : '');
  return `<div class="ops-layout">${pageHeading(operator ? '运营事件中心' : '方案审批', actions, operator ? '调查异常、执行获批方案，并在现场核验后结案。' : '核对证据与处置方案，记录审批决定。')}
    <div class="queue-summary" aria-label="事件处理概览">
      ${counts.map(([label, count, filter]) => `<button type="button" data-filter="${filter}" aria-pressed="${state.filter === filter}"><span>${label}</span><strong>${count}</strong>${icon('arrow')}</button>`).join('')}
    </div>
    <div class="ops-columns">
    <section class="surface event-queue" aria-label="事件队列">
      <header class="section-heading queue-heading"><h2>事件队列</h2><span>${all.length} 条记录</span></header>
      <div class="queue-controls">
        <div class="event-filters" role="group" aria-label="按事件状态筛选">${eventFilters.map(([key, label, match]) => `<button type="button" class="filter-button" data-filter="${key}" aria-pressed="${key === state.filter}">${label} <span>${all.filter(match).length}</span></button>`).join('')}</div>
        <label class="visually-hidden" for="event-search">搜索事件</label><input id="event-search" type="search" class="field" placeholder="搜索事件名称、地点或描述" value="${esc(state.eventSearch)}" />
      </div>
      <div id="event-results">${eventList()}</div>
    </section>
    <aside class="surface ops-side" aria-label="处置流程和监测">
      <h2>处置流程</h2>
      ${progressSteps([['受理与调查', '核对上报内容或观测记录'], ['方案审批', '审批员确认处置动作'], ['执行与派单', '复验依据后记录执行回执'], ['现场核验', '确认结果，市民端同步结案']], -1, '运营处置流程')}
      <h2>运行监测</h2>
      <dl class="ops-overview">
        ${observationCard('china_aqi', '徐汇区空气质量')}
        ${metricFor('traffic_slow_share')?.current ? observationCard('traffic_slow_share', '徐家汇通行缓慢路段') : observationCard('congestion_index', '交通拥堵样例')}
        ${observationCard('resource_occupancy', '公共资源占用')}
      </dl>
    </aside></div></div>`;
}

function renderEventDetail() {
  const detail = state.detail;
  if (!detail) return '<p class="empty-state">无法读取事件详情。</p>';
  const report = state.role === 'operator' ? detail.report : null;
  const latestPlan = detail.plans?.[0];
  const evidence = detail.evidence || [];
  const assessment = detail.investigation?.assessment;
  const actionPanel = renderPlanActions(detail, latestPlan);
  const currentStep = ({ PENDING_APPROVAL: 1, IN_PROGRESS: 2, SIMULATED_COMPLETE: 3, NEEDS_REPAIR: 3, RESOLVED: 4 })[detail.status] ?? 0;
  const sameReport = state.recentReport?.event_id === detail.id;
  const followRole = state.auth.course && (detail.status === 'PENDING_APPROVAL' && state.role === 'operator' ? 'reviewer'
    : detail.status === 'IN_PROGRESS' && state.role === 'reviewer' ? 'operator' : null);
  const handoff = [
    followRole ? `<button class="button" type="button" data-action="follow-event" data-next-role="${followRole}">${followRole === 'reviewer' ? '切换审批员处理此单' : '切换运营执行此单'} ${icon('arrow')}</button>` : '',
    state.auth.course && sameReport ? `<button class="button ${detail.status === 'RESOLVED' ? 'primary' : ''}" type="button" data-action="return-to-tracking">${detail.status === 'RESOLVED' ? '回市民端核对结案进度' : '回市民端查看进度'}</button>` : '',
    state.auth.course && detail.status === 'SIMULATED_COMPLETE' && detail.actions.some(action => action.receipt.mode === 'IN_APP')
      ? '<button class="button" type="button" data-action="follow-notice">切换市民查看提醒</button>' : '',
  ].join(' ');
  const requestDetails = report && ['OPEN', 'PENDING_APPROVAL'].includes(detail.status)
    ? '<button class="button" type="button" data-action="request-report-details">请市民补充资料</button>' : '';
  const planBadge = latestPlan?.status === 'PENDING_APPROVAL' ? 'pending' : latestPlan?.status === 'APPROVED' ? 'resolved' : 'open';
  const actions = items => `<ul class="action-list">${items.map(item => `<li>${esc(item.label)} · ${esc(item.target)}</li>`).join('')}</ul>`;
  return `<div class="event-detail">
    <div class="event-detail-meta">${statusBadge(detail.status)}${severityBadge(detail.severity)}<span>${esc(detail.location)}</span></div>
    <p class="detail-description">${esc(detail.summary)}</p>
    ${progressSteps([['调查', ''], ['审批', ''], ['执行', ''], ['核验', ''], ['结案', '']], currentStep, '当前事件进度', detail.status === 'CANCELLED')}
    ${actionPanel || handoff.trim() || requestDetails ? `<section class="event-next" aria-label="下一步"><h3>下一步</h3>${actionPanel}
      ${handoff.trim() || requestDetails ? `<div class="approval-actions">${requestDetails}${handoff}</div>` : ''}</section>` : ''}
    ${detail.escalation && detail.status !== 'RESOLVED' ? `<section class="notice-band">
      <strong>${detail.escalation.assigned_to ? '已由运营接管' : '待人工接管'}</strong>
      <p>${esc(detail.escalation.reason)}</p>
      ${detail.escalation.assigned_to ? `<p>${esc(detail.escalation.assigned_to)} · ${timeTag(detail.escalation.updated_at)}</p>` :
        state.role === 'operator' ? `<button class="button" type="button" data-action="claim-escalation" data-event-id="${esc(detail.id)}">接管事件</button>` : ''}
    </section>` : ''}
    <dl class="detail-facts">
      ${detail.source_observation_id ? `<div><dt>触发值</dt><dd>${number(detail.value, 1)} ${esc(detail.unit)}</dd></div>` : '<div><dt>来源</dt><dd>市民上报</dd></div>'}
      <div><dt>发现时间</dt><dd>${timeTag(detail.detected_at)}</dd></div>
      <div><dt>最近更新</dt><dd>${timeTag(detail.updated_at)}</dd></div>
    </dl>
    ${report ? `<section class="detail-section" aria-labelledby="event-report-title">
      <h3 id="event-report-title">报修内容</h3>
      <dl class="detail-facts">
        <div><dt>问题类型</dt><dd>${esc(report.issue_type)}</dd></div>
        <div><dt>报修地点</dt><dd>${esc(report.location)}</dd></div>
        <div><dt>提交时间</dt><dd>${timeTag(report.created_at)}</dd></div>
        <div><dt>处理状态</dt><dd>${reportStages[report.status]?.[0] || '状态更新中'}</dd></div>
      </dl>
      <p class="detail-description">${esc(report.description)}</p>
      ${report.updates?.length ? `<section aria-label="补充与复验记录"><h4>补充与复验记录</h4><ol class="record-list">${report.updates.map(update =>
        `<li><strong>${reportStages[update.stage]?.[0] || '进度更新'}</strong> <span class="metadata">${timeTag(update.created_at)}</span>
          ${update.request_kind ? `<p>${reportRequestLabels[update.request_kind]?.[0] || ''}</p>` : ''}${update.details ? `<p>${esc(update.details)}</p>` : ''}</li>`).join('')}</ol></section>` : ''}
    </section>` : ''}
    ${assessment?.finding ? `<section class="detail-section" aria-label="调查结论">
      <h3>调查结论</h3>
      <p>${esc(assessment.finding)}</p>
      <dl class="detail-facts">
        <div><dt>触发核对</dt><dd>${esc(assessment.trigger)}</dd></div>
        <div><dt>下一步核验</dt><dd>${esc(assessment.field_check)}</dd></div>
        ${assessment.missing_checks.length ? `<div><dt>缺少可用记录</dt><dd>${assessment.missing_checks.map(esc).join('、')}</dd></div>` : ''}
      </dl>
    </section>` : ''}
    ${renderCauseVerification(detail)}
    <section class="detail-section"><h3>调查证据</h3>
      ${detail.investigation?.trace?.length ? `<ul class="record-list">${detail.investigation.trace.map(tool =>
        `<li>${esc(tool.name)} · ${tool.available ? '已查到记录' : '缺少可用记录'}</li>`).join('')}</ul>` : ''}
      ${detail.investigation_queue?.status === 'QUEUED' ? '<p role="status">等待自动调查，可立即启动只读调查。</p>' : ''}
      ${detail.investigation_queue?.status === 'FAILED' ? '<p role="status">自动调查已停止，请人工核查。</p>' : ''}
      ${evidence.length ? `<ul class="evidence-list">${evidence.map(item => `<li class="evidence-item"><p>${esc(item.summary)}</p><p class="metadata"><span>${esc(item.source_name)}</span>${timeTag(item.observed_at)}<span>${item.simulated ? '演示数据' : '待核验'}</span><span>${esc(item.id)}</span></p></li>`).join('')}</ul>` : '<p class="muted">暂无证据</p>'}
      ${renderModelCheck(detail.investigation?.planning)}
      ${detail.investigation || detail.source_observation_id ? `<details class="detail-record"><summary>调查记录</summary>${detail.source_observation_id ? `<p>观测编号 ${esc(detail.source_observation_id)}</p>` : ''}${detail.investigation ? `<p>${esc(detail.investigation.id)} · ${esc(detail.investigation.status)} · ${timeTag(detail.investigation.completed_at || detail.investigation.started_at)}</p>` : ''}</details>` : ''}
    </section>
    ${latestPlan ? `<section class="detail-section"><h3>处置方案</h3><div class="plan-box"><div class="section-heading"><strong>${esc(latestPlan.title)}</strong><span class="badge ${planBadge}">v${esc(latestPlan.version)} · ${esc(planStatus(latestPlan.status))}</span></div><p>${esc(latestPlan.summary)}</p>${actions(latestPlan.actions || [])}</div></section>` : ''}
    ${detail.approvals?.length ? `<section class="detail-section"><h3>审批记录</h3><ul class="record-list">${detail.approvals.slice(0, 3).map(item => `<li><strong>${decisionLabel(item.decision)}</strong> <span class="metadata"><span>${esc(item.approver)}</span>${timeTag(item.decided_at)}</span>${item.note ? `<p>${esc(item.note)}</p>` : ''}</li>`).join('')}</ul></section>` : ''}
    ${detail.work_orders?.length ? `<section class="detail-section"><h3>内部工单</h3><ul class="record-list">${detail.work_orders.map(order => `<li>
      <strong>${esc(order.id)}</strong> · ${esc(order.assigned_team)}<p>${order.status === 'RESOLVED' ? '已核验结案' : detail.status === 'NEEDS_REPAIR' ? '返修中' : '待现场核验'} · ${timeTag(order.updated_at)}</p>
    </li>`).join('')}</ul></section>` : ''}
    ${detail.actions?.length ? `<section class="detail-section"><h3>执行回执</h3><ul class="record-list">${detail.actions.map(item => `<li>
      <p>${esc(item.receipt.message)}</p><p class="metadata"><span>${esc(item.receipt.reference)}</span></p>
      ${item.receipt.external_work_order ? `<p>市政对接样例 · ${esc(item.receipt.external_work_order.reference)} · ${item.receipt.external_work_order.status === 'CLOSED' ? '已结案' : '已受理'}</p>` : ''}
      ${item.receipt.simulation ? signalResult(item.receipt.simulation) : ''}
    </li>`).join('')}</ul></section>` : ''}
  </div>`;
}

function renderCauseVerification(detail) {
  const investigation = detail.investigation;
  if (investigation?.status !== 'COMPLETED') return '';
  const hypotheses = investigation.assessment?.hypotheses || [];
  const verifications = investigation.cause_verifications || [];
  const canRecord = state.role === 'operator' && detail.status !== 'CANCELLED';
  return `<section class="detail-section" aria-label="原因核验">
    <h3>原因核验</h3>
    ${hypotheses.length ? `<ul class="record-list">${hypotheses.map(item => `<li>
      <strong>${esc(item.title)}</strong><p>${esc(item.limit)}${esc(item.next_check)}</p>
      <p class="metadata">依据 ${esc(item.evidence_id)}${item.simulated ? ' · 演练数据' : ''}</p>
    </li>`).join('')}</ul>` : '<p class="muted">当前没有足够的同期观测提出原因线索。</p>'}
    ${verifications.length ? `<ol class="record-list">${verifications.map(item => `<li>
      <strong>${item.exercise ? '演练记录' : '运营核实'} · ${item.outcome === 'CONFIRMED' ? esc(item.cause) : '原因待确定'}</strong>
      <p>${esc(item.explanation)}</p>
      <p class="metadata">${esc(item.source_label)} · ${esc(item.source_ref)} · ${esc(item.actor)} · ${timeTag(item.recorded_at)}</p>
    </li>`).join('')}</ol>` : '<p class="muted">尚无人工核验记录。</p>'}
    ${canRecord ? '<button type="button" class="button" data-action="record-cause">记录原因核验</button>' : ''}
  </section>`;
}

function renderModelCheck(result) {
  if (!result) return '';
  if (['queued', 'running'].includes(result.status)) return '<p role="status">本地模型正在选择下一步核验。</p>';
  if (result.status !== 'ready') return `<p>${esc(result.message)}</p>`;
  return `<section aria-label="本地模型建议">
    <h4>建议优先核验</h4>
    <p>${esc(result.label)}</p>
    ${result.evidence_ids.length ? `<p class="metadata">参考记录 ${result.evidence_ids.map(esc).join('、')}</p>` : ''}
    ${result.readings?.length ? `<ul class="record-list">${result.readings.map(reading => `<li>
      ${esc(reading.label)} · ${number(reading.value, 1)} ${esc(reading.unit)} · ${timeTag(reading.observed_at)}${reading.simulated ? ' · 演练数据' : ''}
    </li>`).join('')}</ul>` : ''}
  </section>`;
}

function signalResult(result) {
  return `<details class="detail-record"><summary>查看配时演练结果</summary>
    <p>${esc(result.scenario)} · 每周期 ${number(result.cycle_seconds)} 秒 · 观察 ${number(result.minutes_tested)} 分钟</p>
    <ul>${[result.baseline, result.alternative].map(item => `<li>主向绿灯 ${number(item.main_green_seconds)} 秒，
      支向绿灯 ${number(item.side_green_seconds)} 秒，车辆平均累积排队 ${number(item.average_accumulated_delay_seconds, 1)} 秒。</li>`).join('')}</ul>
  </details>`;
}

function planStatus(status) {
  return ({ PENDING_APPROVAL: '待审批', APPROVED: '已批准', REJECTED: '已驳回', SUPERSEDED: '已失效' })[status] || status;
}

function decisionLabel(value) {
  return ({ APPROVE: '批准', REJECT: '驳回', MODIFY: '修改并重新审批' })[value] || value;
}

function renderPlanActions(detail, plan) {
  if (state.role === 'admin') return '<p class="notice-band">管理员负责配置数据源与工具，运营审批仍由运营角色完成。</p>';
  if (detail.status === 'WAITING_FOR_DETAILS') return '<p class="notice-band">等待市民用原编号补充资料。收到后可重新调查。</p>';
  if (detail.status === 'NEEDS_REPAIR') return state.role === 'operator'
    ? '<div class="approval-actions"><p>请在原工单上继续维修，之后提交复验。</p><button class="button primary" type="button" data-action="repair-ready">维修后提交复验</button></div>' : '';
  const mayReview = state.role === 'reviewer' || (state.auth.mode === 'demo' && !state.auth.course);
  if (!plan) {
    if (detail.status === 'RESOLVED' || state.role === 'reviewer') return '';
    return `<div class="approval-actions"><button class="button primary" data-action="investigate" data-event-id="${esc(detail.id)}">开始只读调查</button></div>`;
  }
  const disabledActions = (plan.actions || []).filter(action => detail.action_tools?.[action.type] === false);
  if (plan.status === 'PENDING_APPROVAL') {
    if (!mayReview) return '<p class="notice-band">该方案正等待审批员处理。</p>';
    if (disabledActions.length) {
      const names = [...new Set(disabledActions.map(action => action.label))].map(esc).join('、');
      return `<p class="notice-band" role="status">${names}对应的工具已停用。方案暂不能批准，请联系管理员调整配置；仍可驳回此方案。</p><div class="approval-actions"><button class="button danger" data-action="decision" data-decision="REJECT" data-plan="${esc(plan.id)}">驳回</button></div>`;
    }
    const ownPlan = state.auth.account && plan.created_by === `reviewer:${state.auth.account.username}`;
    const approve = ownPlan ? '<p class="notice-band">该版本需要另一名审批员审核。</p>' :
      `<button class="button primary" data-action="decision" data-decision="APPROVE" data-plan="${esc(plan.id)}">批准方案</button>`;
    return `<div class="approval-actions">${approve}<button class="button" data-action="modify-plan" data-plan="${esc(plan.id)}">修改方案</button><button class="button danger" data-action="decision" data-decision="REJECT" data-plan="${esc(plan.id)}">驳回</button></div>`;
  }
  if (state.role === 'reviewer') return '';
  if (plan.status === 'APPROVED' && detail.status === 'SIMULATED_COMPLETE') {
    return `<div class="approval-actions"><button class="button primary" data-action="close-event" data-event-id="${esc(detail.id)}">确认现场处理完成</button>
      ${detail.report ? '<button class="button" type="button" data-action="repair-failed">记录核验未通过</button>' : ''}</div>`;
  }
  if (plan.status === 'APPROVED' && detail.status !== 'RESOLVED') {
    if (!plan.approval_valid_until || Date.parse(plan.approval_valid_until) <= Date.now() ||
        (state.auth.mode === 'staff' && !plan.staff_approved)) {
      return `<p class="notice-band">批准有效期已结束，请更新证据并重新审批。</p>
        <button type="button" class="button" data-action="investigate" data-event-id="${esc(detail.id)}">生成新方案</button>`;
    }
    if (disabledActions.length) {
      const names = [...new Set(disabledActions.map(action => action.label))].map(esc).join('、');
      return `<p class="notice-band" role="status">${names}对应的工具已停用。该方案无法执行，请联系管理员确认工具配置。</p>`;
    }
    return `<div class="approval-actions"><button class="button primary" data-action="execute" data-plan="${esc(plan.id)}">执行获批模拟动作</button></div>`;
  }
  if (['REJECTED', 'SUPERSEDED'].includes(plan.status) && detail.status !== 'RESOLVED') {
    return `<div class="approval-actions"><button class="button" data-action="investigate" data-event-id="${esc(detail.id)}">补充证据并生成新方案</button></div>`;
  }
  return '';
}

function sourceStatus(source) {
  if (source.enabled === false) return '<span class="badge open">已停用</span>';
  if (source.status !== 'ONLINE') return '<span class="badge pending">源不可用</span>';
  if (source.kind === 'citizen') return '<span class="badge open">市民提交</span>';
  if (source.simulated) return '<span class="badge simulated">演示数据</span>';
  return '<span class="badge resolved">可用</span>';
}

function configurationValue(change, value) {
  if (change.category === 'strategy') return value ? '允许模拟数据' : '跳过模拟数据';
  if (change.category === 'rule' && value && typeof value === 'object') {
    return `阈值 ${number(value.threshold, 2)} · ${value.enabled ? '已启用' : '已停用'}`;
  }
  if (typeof value === 'boolean') return value ? '已启用' : '已停用';
  return String(value ?? '未知');
}

function renderSources() {
  const { sources = [], rules = [] } = state.data;
  const canEdit = state.role === 'admin';
  const rows = sources.map(source => {
    const toggle = source.id === 'citysense-citizen-reports'
      ? '<span class="badge resolved">系统必需</span>'
      : `<input class="toggle" type="checkbox" ${source.enabled !== false ? 'checked' : ''} data-source-toggle="${esc(source.id)}" aria-label="启用${esc(source.name)}" />`;
    return `<tr><th scope="row"><details><summary>${esc(source.name)}</summary><p class="muted">${esc(source.detail)}</p><code>${esc(source.id)}</code></details></th><td>${sourceStatus(source)}</td><td>${source.last_sync ? timeTag(source.last_sync) : '尚未同步'}</td>${canEdit ? `<td>${toggle}</td>` : ''}</tr>`;
  }).join('');
  const ruleRows = rules.map(rule => `<tr><th scope="row">${esc(rule.name)}</th><td><div class="rule-threshold"><span aria-hidden="true">${esc(rule.operator)}</span>${canEdit ? `<input class="threshold-input" type="number" min="0" max="500" step="any" required value="${esc(rule.threshold)}" data-threshold="${esc(rule.id)}" aria-label="${esc(rule.name)}的阈值（${esc(rule.unit)}）" />` : `<span>${esc(rule.threshold)}</span>`}<span>${esc(rule.unit)}</span></div></td><td>${canEdit ? `<input class="toggle" type="checkbox" ${rule.enabled ? 'checked' : ''} data-rule-toggle="${esc(rule.id)}" aria-label="启用${esc(rule.name)}" />` : rule.enabled ? '已启用' : '已停用'}</td></tr>`).join('');
  const actions = canEdit ? '' : '<button class="button" type="button" data-action="refresh-data">刷新数据源</button>';
  const sourceHeading = canEdit
    ? `<table class="data-table source-table" aria-labelledby="source-title"><thead><tr><th scope="col">名称</th><th scope="col">状态</th><th scope="col">最近同步</th><th scope="col">启用</th></tr></thead><tbody>${rows}</tbody></table>`
    : `<table class="data-table source-table" aria-labelledby="source-title"><thead><tr><th scope="col">名称</th><th scope="col">状态</th><th scope="col">最近同步</th></tr></thead><tbody>${rows}</tbody></table>`;
  const tools = state.data.tools || [];
  const toolRows = tools.map(tool => `<tr><th scope="row">${esc(tool.name)}</th><td>${esc(tool.detail || tool.id)}</td><td>${canEdit ? `<input class="toggle" type="checkbox" ${tool.enabled !== false ? 'checked' : ''} data-tool-toggle="${esc(tool.id)}" aria-label="启用${esc(tool.name)}" />` : tool.enabled ? '已启用' : '已停用'}</td></tr>`).join('');
  const strategy = state.data.strategy || { allow_simulated_evidence: true, human_approval_required: true };
  const configuration = canEdit ? `<section class="surface config-policy" aria-labelledby="policy-title">
      <div class="surface-head section-heading"><h2 id="policy-title">Agent 策略</h2><span class="badge">配置版本 v${esc(state.data.config_version || 1)}</span></div>
      <div class="config-policy-body">
        <label class="checkbox-row"><input class="toggle" type="checkbox" ${strategy.allow_simulated_evidence ? 'checked' : ''} data-strategy-toggle="allow_simulated_evidence" aria-label="允许模拟数据作为调查证据" /><span>允许模拟数据参与新调查</span></label>
        <p class="muted">停用后，新调查会跳过模拟观测。受控动作仍需运营人员审批。</p>
        <p class="policy-lock">人工审批要求始终开启</p>
      </div>
    </section>
    <section class="surface" aria-labelledby="tools-title">
      <div class="surface-head section-heading"><h2 id="tools-title">动作工具</h2><span class="muted">停用后，待执行方案会在审批和执行时重新校验</span></div>
      <table class="data-table"><thead><tr><th scope="col">工具</th><th scope="col">说明</th><th scope="col">启用</th></tr></thead><tbody>${toolRows || '<tr><td colspan="3">暂无工具配置</td></tr>'}</tbody></table>
    </section>
    <section class="surface config-history" aria-labelledby="config-history-title">
      <div class="surface-head"><h2 id="config-history-title">配置变更记录</h2></div>
      ${(state.data.config_changes || []).length ? `<ol class="config-change-list">${state.data.config_changes.map(change => `<li><div class="section-heading"><strong>v${esc(change.version)} · ${esc(change.category)} / ${esc(change.item_id)}</strong>${timeTag(change.created_at)}</div><p>${esc(change.reason)}</p><p class="metadata"><span>${esc(change.actor)}</span><span>${esc(configurationValue(change, change.old_value))} → ${esc(configurationValue(change, change.new_value))}</span></p></li>`).join('')}</ol>` : '<p class="empty-state">暂无配置变更</p>'}
    </section>` : '';
  return `${pageHeading('数据源与检测规则', actions)}
    <div class="configuration-grid">
      <section class="surface" aria-labelledby="source-title">
        <div class="surface-head"><h2 id="source-title">数据源</h2></div>
        ${canEdit ? '<div class="surface-head"><p class="muted">当前没有来源授权范围或剩余额度接口，因此授权范围和额度均标记为“未核实”。</p></div>' : ''}
        ${sourceHeading}
      </section>
      <section class="surface" aria-labelledby="rules-title">
        <div class="surface-head"><h2 id="rules-title">检测规则</h2></div>
        <table class="data-table rule-table" aria-labelledby="rules-title"><thead><tr><th scope="col">事件</th><th scope="col">触发阈值</th><th scope="col">启用</th></tr></thead><tbody>${ruleRows}</tbody></table>
      </section>
      ${configuration}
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
    const observations = result.observations.length
      ? `写入 ${result.observations.length} 条观测`
      : '没有新增观测';
    toast(result.live ? `${result.detail}。${observations}。` : `${result.detail}。`, result.live ? 'success' : 'error');
  } finally {
    if (button.isConnected) { button.disabled = false; button.textContent = label; }
  }
}

async function selectEvent(id, button) {
  const sequence = ++eventSequence;
  button?.setAttribute('aria-busy', 'true');
  try {
    const detail = await api(`/api/events/${encodeURIComponent(id)}`);
    if (sequence !== eventSequence || state.page !== 'operations') return;
    state.detail = detail;
    openDrawer('event', button);
  } catch (error) {
    if (sequence === eventSequence) showError(error);
  } finally {
    button?.removeAttribute('aria-busy');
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
  const expectedPlanVersion = state.detail?.plans?.[0]?.version ?? 0;
  const result = await api(`/api/events/${encodeURIComponent(eventId)}/investigations`, {
    method: 'POST', body: JSON.stringify({ expected_plan_version: expectedPlanVersion }),
  });
  const sameEvent = state.drawer === 'event' && state.detail?.id === eventId;
  if (sameEvent) state.detail = result;
  await reload({ updateDrawer: sameEvent });
  if (sameEvent) drawer.querySelector('.approval-actions .button')?.focus({ preventScroll: true });
  toast('调查完成，方案待审批。');
}

function openCauseVerification() {
  const eventId = state.detail?.id;
  const investigationId = state.detail?.investigation?.id;
  if (!eventId || !investigationId) return;
  openModal('记录原因核验', `
    <label class="form-label">核实结果<select class="select-field" name="outcome" required>
      <option value="UNDETERMINED">原因待确定</option><option value="CONFIRMED">已核实原因</option>
    </select></label>
    <label class="form-label">已核实的原因（选「已核实原因」时填写）<input class="field" name="cause" maxlength="120"></label>
    <label class="form-label">证据来源<select class="select-field" name="source_type" required>
      <option value="FIELD">现场核查</option><option value="OPERATOR_RECORD">主管部门或设施方记录</option>
    </select></label>
    <label class="form-label">业务记录编号<input class="field" name="source_ref" minlength="3" maxlength="120" required></label>
    <label class="form-label">核实依据<textarea class="textarea-field" name="explanation" minlength="12" maxlength="500" required></textarea></label>`,
  async data => {
    const detail = await api(`/api/events/${encodeURIComponent(eventId)}/cause-verifications`, {
      method: 'POST', body: JSON.stringify({ ...Object.fromEntries(data), investigation_id: investigationId }),
    });
    if (state.detail?.id === eventId) {
      state.detail = detail;
      await reload({ updateDrawer: true });
    }
    toast('已记录原因核验。');
  }, '保存核验记录');
}

async function executePlan(planId) {
  const plan = state.detail?.plans?.[0];
  if (!plan) return;
  const eventPath = `/api/events/${encodeURIComponent(state.detail.id)}`;
  openModal('执行模拟动作', `<div class="notice-band">获批的工单会保存在 CitySense，外部市政动作按模拟方式记录。</div><div class="action-list">${plan.actions.map(action => `<div class="action-item">${esc(action.label)} · ${esc(action.target)}</div>`).join('')}</div>`, async () => {
    let result;
    try {
      result = await api(`${eventPath}/actions`, { method: 'POST', body: JSON.stringify({ plan_id: planId, expected_version: plan.version }) });
    } catch (error) {
      if (error.status === 409) {
        const updated = await api(eventPath).catch(() => null);
        if (updated && state.drawer === 'event' && updated.id === state.detail?.id) {
          state.detail = updated;
          refreshDrawer();
          await reload().catch(() => {});
        }
      }
      throw error;
    }
    state.detail = result.event;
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

function requestReportDetails() {
  const eventId = state.detail?.id;
  if (!eventId) return;
  openModal('请市民补充资料', `<p class="notice-band">市民可用原跟踪编号补充。当前待审批方案会失效，收到资料后请重新调查。</p>
    <label class="form-label">补充内容<select class="select-field" name="kind">
      <option value="LOCATION">报修地点或设施位置</option><option value="DETAIL">发生时间、现象或影响范围</option>
    </select></label>`, async data => {
    state.detail = await api(`/api/events/${encodeURIComponent(eventId)}/request-details`, {
      method: 'POST', body: JSON.stringify({ kind: data.get('kind') }),
    });
    await reload({ updateDrawer: true });
    toast('已请求补充资料，市民可在原单查看。');
  }, '发送补充请求');
}

function requestRepairResult(outcome) {
  const detail = state.detail;
  if (!detail) return;
  const failed = outcome === 'FAILED';
  const title = failed ? '记录核验未通过' : '维修后提交复验';
  openModal(title, `<p class="notice-band">${failed
    ? '工单将退回继续维修，市民端会同步显示当前状态。'
    : '维修记录将写入原工单。现场复验通过后才可结案。'}</p>
    <label class="form-label">${failed ? '未通过原因' : '维修情况'}<textarea class="textarea-field" name="note" minlength="8" maxlength="500" required></textarea></label>`, async data => {
    state.detail = await api(`/api/events/${encodeURIComponent(detail.id)}/repair-result`, {
      method: 'POST',
      body: JSON.stringify({ outcome, note: data.get('note'), expected_update_id: detail.report?.latest_update_id ?? null }),
    });
    await reload({ updateDrawer: true });
    toast(failed ? '原工单已退回维修。' : '已提交复验，原工单继续跟踪。');
  }, failed ? '确认返修' : '提交复验');
}

function openSimulation() {
  const rules = (state.data.rules || []).filter(rule => ['european_aqi', 'congestion_index', 'resource_occupancy'].includes(rule.metric));
  const options = rules.map(rule => `<option value="${esc(rule.metric)}" ${rule.metric === 'european_aqi' ? 'selected' : ''}>${esc(rule.name)} (${rule.enabled ? `${esc(rule.operator)} ${esc(rule.threshold)} ${esc(rule.unit)}` : '已停用'})</option>`).join('');
  openModal('异常演练', `
    <label class="form-label">观测指标<select class="select-field" name="metric" required>${options}</select></label>
    <div id="simulation-road" hidden><label class="form-label">路段<select class="select-field" name="road">
      <option value="漕溪路">漕溪路</option><option value="青杉路">青杉路</option>
    </select></label></div>
    <label class="form-label">模拟观测值<input class="field" name="value" type="number" min="0" max="500" step="1" value="118" required /></label>`, async data => {
    const result = await api('/api/operations/simulate', {
      method: 'POST', body: JSON.stringify({ metric: data.get('metric'), value: Number(data.get('value')), road: data.get('road') }),
    });
    state.filter = 'ALL';
    await reload();
    if (state.auth.course && result.event?.id) {
      const id = result.event.id;
      await selectEvent(id, main.querySelector(`[data-event="${CSS.escape(id)}"]`));
    }
    const message = result.event?.created ? '已创建演练事件。' : result.event?.duplicate ? '已有活跃事件，已追加观测。' : '已记录观测，未触发规则。';
    toast(message);
  }, '运行检测');
  const metric = modalRoot.querySelector('[name="metric"]');
  const road = modalRoot.querySelector('#simulation-road');
  const value = modalRoot.querySelector('[name="value"]');
  const syncFields = () => {
    road.hidden = metric.value !== 'congestion_index';
    value.max = metric.value === 'resource_occupancy' ? '100' : '500';
    if (metric.value === 'resource_occupancy' && value.valueAsNumber > 100) value.value = '95';
  };
  metric.addEventListener('change', syncFields);
  syncFields();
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
    PLAN_EXECUTION_BLOCKED: '执行复验拦截', URGENT_REPORT_ROUTED: '紧急报修优先分流',
    REPORT_DETAILS_REQUESTED: '请求补充报修资料', REPORT_DETAILS_RECEIVED: '收到补充资料',
    REPORT_VERIFICATION_FAILED: '核验未通过并返修', REPORT_REPAIR_READY: '维修后提交复验',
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

document.querySelectorAll('[data-role]').forEach(button => button.addEventListener('click', () => {
  if (state.auth.mode === 'demo') setRole(button.dataset.role).catch(showLoadError);
}));
document.querySelector('.main-nav').addEventListener('click', event => {
  const button = event.target.closest('[data-nav]');
  if (button) goTo(button.dataset.nav);
  else handleClick(event);
});
document.querySelector('.brand[data-nav]').addEventListener('click', event => { event.preventDefault(); goTo('city'); });
document.querySelector('#refresh-all').addEventListener('click', async event => {
  const button = event.currentTarget;
  button.disabled = true;
  try { await reload(); toast('工作台已刷新'); }
  catch (error) { if (state.data) showError(error); else showLoadError(error); }
  finally { button.disabled = false; }
});

const drawerActions = { 'open-report': 'report', 'open-tracking': 'tracking', 'open-audits': 'audits', 'open-weather': 'weather', 'open-air': 'air', 'open-alerts': 'alerts', 'open-travel': 'travel', 'open-history': 'history' };
async function handleClick(event) {
  const row = event.target.closest('[data-event]');
  if (row) { await selectEvent(row.dataset.event, row); return; }
  const filter = event.target.closest('[data-filter]');
  if (filter) {
    state.filter = filter.dataset.filter;
    eventSequence++;
    main.querySelectorAll('[data-filter]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.filter === state.filter)));
    main.querySelector('#event-results').innerHTML = eventList();
    return;
  }
  const control = event.target.closest('[data-action]');
  if (!control) return;
  const action = control.dataset.action;
  if (state.auth.mode === 'staff' && !state.auth.account && ['open-report', 'open-tracking', 'example-report'].includes(action)) {
    openAccountLogin(() => handleClick({ target: control }));
    return;
  }
  try {
    if (Object.hasOwn(drawerActions, action)) {
      if (action === 'open-audits') { state.audits = null; state.auditError = ''; }
      if (action === 'open-travel') state.travelResult = null;
      openDrawer(drawerActions[action], control);
      if (action === 'open-audits') await loadAudits();
      if (action === 'open-history') await loadHistory();
      if (action === 'open-weather' && state.role === 'citizen') await reload({ updateDrawer: true, expectedDrawer: 'weather' });
    } else if (action === 'close-drawer') closeDrawer();
    else if (action === 'clear-query') {
      state.queryResult = null;
      syncQuery();
      main.querySelector('#city-question')?.focus();
    }
    else if (action === 'example-report') {
      if (state.reportPending) return;
      state.reportResult = null;
      state.reportDraft = { ...emptyReportDraft(), ...exampleReport };
      openDrawer('report', control);
    }
    else if (action === 'track-submitted-report' && state.reportResult) {
      state.trackingDraft = state.reportResult.tracking_code;
      state.trackingResult = null;
      openDrawer('tracking', control);
    }
    else if (action === 'follow-event' && state.auth.course) {
      const eventId = control.dataset.eventId || state.detail?.id || state.reportResult?.event_id;
      if (!eventId) return;
      await setRole(control.dataset.nextRole);
      await selectEvent(eventId, main.querySelector(`[data-event="${CSS.escape(eventId)}"]`));
    }
    else if (action === 'follow-notice' && state.auth.course && state.detail) {
      state.noticeEventId = state.detail.id;
      await setRole('citizen');
      openDrawer('alerts', control);
    }
    else if ((action === 'recent-report' || action === 'return-to-tracking') && state.recentReport) {
      if (state.role !== 'citizen') await setRole('citizen');
      state.trackingDraft = state.recentReport.tracking_code;
      state.trackingResult = null;
      openDrawer('tracking', control);
      drawer.querySelector('#tracking-form').requestSubmit();
    }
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
    else if (action === 'record-cause') openCauseVerification();
    else if (action === 'claim-escalation') {
      const eventId = control.dataset.eventId;
      control.disabled = true;
      try {
        const detail = await api(`/api/events/${encodeURIComponent(eventId)}/escalation`, { method: 'POST', body: '{}' });
        const sameEvent = state.drawer === 'event' && state.detail?.id === eventId;
        if (sameEvent) state.detail = detail;
        await reload({ updateDrawer: sameEvent });
        toast('接管已记录。');
      } finally {
        if (control.isConnected) control.disabled = false;
      }
    }
    else if (action === 'decision') requestDecision(control.dataset.plan, control.dataset.decision);
    else if (action === 'modify-plan') requestModification(control.dataset.plan);
    else if (action === 'execute') executePlan(control.dataset.plan);
    else if (action === 'close-event') requestEventClosure(control.dataset.eventId);
    else if (action === 'request-report-details') requestReportDetails();
    else if (action === 'repair-failed') requestRepairResult('FAILED');
    else if (action === 'repair-ready') requestRepairResult('READY');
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
  const input = form.elements.question;
  const quickQuestion = event.submitter?.dataset.query;
  if (quickQuestion) input.value = state.queryDraft = quickQuestion;
  const question = input.value.trim();
  const role = state.role;
  const previousFocus = document.activeElement;
  state.queryResult = null;
  state.queryQuestion = question;
  state.queryError = '';
  if (!question) {
    state.queryError = '请输入问题。';
    syncQuery();
    input.focus();
    return;
  }
  state.queryBusy = true;
  syncQuery();
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 55000);
  try {
    const result = await api('/api/citizen/query', { method: 'POST', body: JSON.stringify({ question }), signal: controller.signal });
    if (state.role === role) state.queryResult = result;
  } catch (error) {
    if (state.role === role) state.queryError = error.name === 'AbortError' ? '查询超时，请重试。' : errorMessage(error);
  } finally {
    clearTimeout(timeout);
    state.queryBusy = false;
    syncQuery();
    const active = document.activeElement;
    const canFocusResult = form.isConnected && !drawer.open && !modalRoot.open
      && input.value.trim() === question && (active === previousFocus || active === document.body);
    if (canFocusResult && state.queryResult) main.querySelector('.query-answer')?.focus();
  }
});

async function submitReport(form) {
  if (state.reportPending || state.reportResult) return;
  const account = state.auth.account;
  const attemptKey = reportStorageKey('report-idempotency-key');
  const recentKey = reportStorageKey('recent-report');
  const data = new FormData(form);
  const report = {
    issue_type: String(data.get('issue_type') || '').trim(),
    location: String(data.get('location') || '').trim(),
    description: String(data.get('description') || '').trim(),
    confirmed: data.get('confirmed') === 'on',
    urgent: data.get('urgent') === 'on',
  };
  const payload = JSON.stringify(report);
  if (state.reportAttempt?.payload !== payload) {
    let previousKey = null;
    try { previousKey = sessionStorage.getItem(attemptKey); } catch {}
    state.reportAttempt = { payload, key: previousKey || crypto.randomUUID() };
  }
  state.reportDraft = report;
  state.reportPending = true;
  refreshDrawer();
  let failure;
  const persistAttemptKey = key => {
    try { sessionStorage.setItem(attemptKey, key); } catch {}
  };
  const send = key => api('/api/reports', {
    method: 'POST',
    body: JSON.stringify({ ...report, idempotency_key: key }),
  });
  persistAttemptKey(state.reportAttempt.key);
  try {
    let result;
    try {
      result = await send(state.reportAttempt.key);
    } catch (error) {
      if (state.auth.account !== account) return;
      if (error.status !== 409 || !error.message.includes('其他报修内容')) throw error;
      state.reportAttempt = { payload, key: crypto.randomUUID() };
      persistAttemptKey(state.reportAttempt.key);
      result = await send(state.reportAttempt.key);
    }
    if (state.auth.account !== account) return;
    state.reportResult = result;
    state.reportDraft = emptyReportDraft();
    state.reportAttempt = null;
    try { sessionStorage.removeItem(attemptKey); } catch {}
    const { event_id, tracking_code } = state.reportResult;
    state.recentReport = { event_id, tracking_code };
    try { sessionStorage.setItem(recentKey, JSON.stringify(state.recentReport)); } catch {}
    render();
  } catch (error) {
    failure = error;
  } finally {
    if (state.auth.account === account) state.reportPending = false;
  }
  if (state.auth.account !== account) return;
  if (state.drawer === 'report') {
    refreshDrawer(failure ? '[name="issue_type"]' : '.report-result');
    if (failure) showError(failure);
  } else {
    toast(failure ? '报修暂未确认。请重新打开报修面板重试。' : '报修已提交。请重新打开报修面板查看跟踪编号。', failure ? 'error' : 'success');
  }
}

drawer.addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.target;
  if (form.id === 'report-form') {
    await submitReport(form);
    return;
  }
  if (form.id === 'history-form') {
    state.historyMetric = form.elements.metric.value;
    await loadHistory();
    return;
  }
  if (form.getAttribute('aria-busy') === 'true') return;
  const isTracking = form.id === 'tracking-form';
  const isSupplement = form.id === 'supplement-form';
  const isAlerts = form.id === 'alerts-form';
  const isTravel = form.id === 'travel-form';
  if (!isTracking && !isSupplement && !isAlerts && !isTravel) return;
  const data = new FormData(form);
  const submit = form.querySelector('[type="submit"]');
  const label = submit.textContent;
  form.setAttribute('aria-busy', 'true');
  submit.disabled = true;
  submit.textContent = isTracking ? '查询中…' : isSupplement ? '提交中…' : isAlerts ? '保存中…' : '生成中…';
  drawer.querySelector('.drawer-feedback').replaceChildren();
  try {
    if (isTracking) {
      const trackingCode = String(data.get('tracking_code') || '').trim();
      state.trackingDraft = trackingCode;
      state.trackingResult = null;
      drawer.querySelector('.tracking-result')?.remove();
      const result = await api('/api/reports/lookup', {
        method: 'POST',
        body: JSON.stringify({ tracking_code: trackingCode }),
      });
      if (form.isConnected && state.trackingDraft.trim() === trackingCode) {
        state.trackingResult = result;
        refreshDrawer('.tracking-result');
      }
    } else if (isSupplement) {
      const result = await api('/api/reports/supplement', {
        method: 'POST', body: JSON.stringify({
          tracking_code: state.trackingDraft.trim(), request_id: state.trackingResult?.information_request?.id,
          details: data.get('details'),
        }),
      });
      if (form.isConnected) {
        state.trackingResult = result;
        refreshDrawer('.tracking-result');
        toast('补充资料已提交。');
      }
    } else if (isAlerts) {
      const categories = data.getAll('category').filter(category => alertTopics.some(([key]) => key === category));
      const preferences = { enabled: data.get('enabled') === 'on', categories };
      try {
        localStorage.setItem('citysense-alert-preferences', JSON.stringify(preferences));
      } catch {
        throw new Error('浏览器无法保存提醒设置。');
      }
      state.alertPreferences = preferences;
      render();
      refreshDrawer();
      toast('提醒设置已保存到此浏览器。');
    } else if (isTravel) {
      state.travelDraft = {
        origin: String(data.get('origin') || '').trim(),
        destination: String(data.get('destination') || '').trim(),
        mode: String(data.get('mode') || 'transit'),
      };
      const request = JSON.stringify(state.travelDraft);
      const route = await api('/api/citizen/trip', { method: 'POST', body: request });
      if (form.isConnected && request === JSON.stringify(state.travelDraft)) {
        state.travelResult = createTravelAdvice(route);
        refreshDrawer('.travel-result');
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

function requestConfigurationChange({ category, id, enabled, label }) {
  const strategyChange = category === 'strategy';
  const title = `${enabled ? '启用' : '停用'}${label}`;
  const endpoint = strategyChange
    ? '/api/admin/strategy'
    : `/api/admin/${category === 'source' ? 'sources' : 'tools'}/${encodeURIComponent(id)}`;
  const fieldName = strategyChange ? 'allow_simulated_evidence' : 'enabled';
  openModal(title, `<div class="notice-band">此变更将写入配置版本和审计记录。请填写变更原因。</div><label class="form-label">变更原因<textarea class="textarea-field" name="reason" minlength="3" maxlength="300" required></textarea></label>`, async data => {
    const reason = String(data.get('reason') || '').trim();
    await api(endpoint, { method: 'PATCH', body: JSON.stringify({ [fieldName]: enabled, reason }) });
    await reload();
    toast(`${label}配置已更新。`);
  }, '保存配置');
}

main.addEventListener('change', async event => {
  const field = event.target;
  if (state.role !== 'admin') return;

  if (field.matches('[data-source-toggle]')) {
    const source = state.data.sources.find(item => item.id === field.dataset.sourceToggle);
    if (!source) return;
    const enabled = field.checked;
    field.checked = source.enabled !== false;
    if (enabled !== (source.enabled !== false)) requestConfigurationChange({ category: 'source', id: source.id, enabled, label: source.name });
    return;
  }

  if (field.matches('[data-tool-toggle]')) {
    const tool = (state.data.tools || []).find(item => item.id === field.dataset.toolToggle);
    if (!tool) return;
    const enabled = field.checked;
    field.checked = tool.enabled !== false;
    if (enabled !== (tool.enabled !== false)) requestConfigurationChange({ category: 'tool', id: tool.id, enabled, label: tool.name });
    return;
  }

  if (field.matches('[data-strategy-toggle="allow_simulated_evidence"]')) {
    const previous = Boolean(state.data.strategy?.allow_simulated_evidence);
    const enabled = field.checked;
    field.checked = previous;
    if (enabled !== previous) requestConfigurationChange({ category: 'strategy', id: 'allow_simulated_evidence', enabled, label: '模拟证据策略' });
    return;
  }

  if (!field.matches('[data-threshold], [data-rule-toggle]')) return;
  const isToggle = field.type === 'checkbox';
  const id = isToggle ? field.dataset.ruleToggle : field.dataset.threshold;
  const rule = state.data.rules.find(item => item.id === id);
  if (!isToggle && !field.reportValidity()) return;
  const body = isToggle ? { enabled: field.checked } : { threshold: field.valueAsNumber };
  field.disabled = true;
  try {
    Object.assign(rule, await api(`/api/admin/rules/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(body) }));
    state.data.config_version = rule.config_version || state.data.config_version;
    reload().catch(() => {});
    toast(`已更新「${rule.name}」。`);
  } catch (error) {
    if (isToggle) field.checked = rule.enabled;
    else field.value = rule.threshold;
    showError(error);
  } finally { field.disabled = false; }
});

drawer.addEventListener('input', event => {
  const field = event.target;
  if (field.form?.id === 'report-form' && Object.hasOwn(state.reportDraft, field.name)) {
    if (field.type === 'checkbox') state.reportDraft[field.name] = field.checked;
    else {
      if (state.reportDraft[field.name] !== field.value) state.reportAttempt = null;
      state.reportDraft[field.name] = field.value;
    }
    if (field.name === 'description') {
      const categories = [
        [/信号灯|红绿灯|坑洼|井盖|人行道|积水/, '道路设施'],
        [/路灯|照明|灯杆/, '照明设施'],
        [/垃圾|异味|污水|清扫/, '环境卫生'],
        [/车位|停车场|充电桩|球场|公厕/, '公共资源'],
      ];
      const matches = categories.filter(([pattern]) => pattern.test(field.value));
      const suggestion = drawer.querySelector('[data-report-suggestion]');
      suggestion.textContent = matches.length === 1 ? `建议选择「${matches[0][1]}」` : '';
    }
  }
  if (field.form?.id === 'tracking-form') {
    state.trackingDraft = field.value;
    state.trackingResult = null;
    drawer.querySelector('.tracking-result')?.remove();
  }
  if (field.form?.id === 'travel-form') {
    state.travelDraft[field.name] = field.value;
    state.travelResult = null;
    drawer.querySelector('.travel-result')?.remove();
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

startSession().catch(showLoadError);

if (window.isSecureContext && 'serviceWorker' in navigator) {
  navigator.serviceWorker.register('/service-worker.js').catch(() => {});
}
window.addEventListener('beforeinstallprompt', event => {
  event.preventDefault();
  if (state.auth.course) return;
  const installButton = document.querySelector('#install-app');
  installButton.hidden = false;
  installButton.onclick = async () => {
    installButton.hidden = true;
    await event.prompt();
  };
});
window.addEventListener('appinstalled', () => {
  document.querySelector('#install-app').hidden = true;
});
window.setInterval(async () => {
  const detail = state.detail;
  const button = drawer.querySelector('[data-action="investigate"]');
  const pending = event => event?.investigation_queue?.status === 'QUEUED' ||
    ['queued', 'running'].includes(event?.investigation?.planning?.status);
  if (document.hidden || modalRoot.open || state.drawer !== 'event' ||
      !pending(detail) || button?.disabled) return;
  try {
    const updated = await api(`/api/events/${encodeURIComponent(detail.id)}`);
    if (state.detail === detail && state.drawer === 'event' &&
        (updated.investigation_queue?.status !== detail.investigation_queue?.status || !pending(updated))) {
      state.detail = updated;
      await reload({ updateDrawer: true });
    }
  } catch {}
}, 3000);
window.setInterval(() => {
  if (state.data && !document.hidden && !drawer.open && !modalRoot.open && !main.contains(document.activeElement)) reload().catch(() => {});
}, 60000);
