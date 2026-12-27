const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const { randomBytes, randomUUID } = require('node:crypto');
const { spawn, spawnSync } = require('node:child_process');
const { mkdtempSync, writeFileSync } = require('node:fs');
const { tmpdir } = require('node:os');
const path = require('node:path');

const db = path.join(mkdtempSync(path.join(tmpdir(), 'citysense-staff-')), 'test.sqlite3');
const port = Number(process.env.CITYSENSE_STAFF_TEST_PORT || 8019);
const base = `http://127.0.0.1:${port}`;
const python = process.env.CITYSENSE_PYTHON || 'python';
const roles = ['citizen', 'operator', 'reviewer', 'admin'];
const credentials = roles.map(role => [`test-${role}`, role, randomBytes(21).toString('base64url')]);
const otherCitizen = ['test-other-citizen', 'citizen', randomBytes(21).toString('base64url')];
const investigationSamples = Number(process.env.CITYSENSE_INVESTIGATION_UI_SAMPLES || 0);
const env = { ...process.env, CITYSENSE_DB_PATH: db, CITYSENSE_PORT: String(port), CITYSENSE_COURSE_MODE: '0', CITYSENSE_COURSE_DATA: '0',
  CITYSENSE_HOST: '127.0.0.1', CITYSENSE_PUBLIC_ORIGIN: '', CITYSENSE_SERVICE_STUB: '1',
  CITYSENSE_POLL_SECONDS: '0', CITYSENSE_AMAP_KEY: '', CITYSENSE_LOCAL_PLANNER: '0',
  CITYSENSE_FACILITY_FEED_URL: '', CITYSENSE_TRANSIT_FEED_URL: '' };

async function login(page, [username, role, password], { modalAlreadyOpen = false } = {}) {
  if (!modalAlreadyOpen) await page.locator('#staff-account').click();
  await page.locator('[name=username]').fill(username);
  await page.locator('[name=password]').fill(password);
  await page.locator('#modal-form button[type=submit]').click();
  await page.getByRole('button', { name: '退出登录' }).waitFor();
  await page.locator('#modal-form').waitFor({ state: 'hidden' });
  const state = await page.request.get(base + '/api/auth/session').then(result => result.json());
  assert.equal(state.account.role, role);
  return state.account.csrf;
}

async function walkthrough(browser, staff, read) {
  const scenarios = [];
  async function check(name, viewport, task) {
    const began = performance.now();
    await task();
    scenarios.push({ name, viewport, passed: true, elapsed_ms: Math.round(performance.now() - began) });
  }
  for (const width of [1440, 390]) {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    await page.goto(base);
    const answer = page.getByRole('article', { name: '查询结果' });
    const ask = async question => {
      await page.locator('#city-question').fill(question);
      await page.locator('#query-form button[type=submit]').first().click();
      await answer.waitFor();
      return answer.innerText();
    };
    await check('指定对象和地区越界查询', width, async () => {
      assert.match(await ask('地铁11号线到站'), /暂未查到该线路/);
      assert.doesNotMatch(await answer.innerText(), /M1线/);
      assert.match(await ask('西岸梦中心停车场还有空位吗'), /暂未查到你指定场所/);
      assert.doesNotMatch(await answer.innerText(), /云棠广场停车场/);
      assert.match(await ask('香港停车场空位'), /暂未覆盖香港/);
      assert.match(await ask('9010路榆湾路口站到站'), /9010路 · 榆湾路口站/);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
    });
    await check('紧急报修提交和进度查询', width, async () => {
      await page.getByRole('button', { name: '报告设施问题' }).click();
      await login(page, credentials[0], { modalAlreadyOpen: true });
      const form = page.locator('#report-form');
      await form.getByRole('link', { name: '医疗急救 120' }).waitFor();
      await form.getByLabel('问题描述').fill('测试道路坍塌，有人员受伤，需要紧急救援。');
      await form.getByLabel('问题类型').selectOption({ label: '道路设施' });
      await form.getByLabel('问题地点').fill('走查测试路口');
      await form.getByLabel('我确认信息准确，同意提交处理。').check();
      const response = page.waitForResponse(r => r.url().endsWith('/api/reports') && r.request().method() === 'POST');
      await form.getByRole('button', { name: '提交问题' }).click();
      const urgent = await (await response).json();
      assert.equal(urgent.urgent, true);
      await page.getByText('已列入运营优先处理。', { exact: false }).waitFor();
      await page.getByRole('button', { name: '查询此问题进度' }).click();
      await page.locator('#tracking-form button').click();
      await page.locator('.tracking-result').getByText('紧急报修', { exact: false }).waitFor();
      const event = await read('operator', `/api/events/${urgent.event_id}`).then(result => result.json());
      assert.equal(event.severity, 'HIGH');
      assert.match(event.escalation.reason, /优先接管/);
    });
    await page.close();
  }

  const operator = staff.operator.page;
  const reviewer = staff.reviewer.page;
  const admin = staff.admin.page;
  const eventId = 'evt-traffic-2402';
  const eventPath = `/api/events/${eventId}`;
  const selectEvent = page => page.locator(`.event-row[data-event="${eventId}"]`).click();
  const closeDrawer = page => page.getByRole('button', { name: '关闭面板' }).click();
  await check('审批后撤销数据源并拦截执行', 1440, async () => {
    for (const page of [operator, reviewer, admin]) await page.setViewportSize({ width: 1440, height: 900 });
    await operator.reload();
    await selectEvent(operator);
    await operator.getByRole('button', { name: '开始只读调查' }).click();
    await operator.getByText('该方案正等待审批员处理。', { exact: true }).waitFor();
    await closeDrawer(operator);

    await reviewer.reload();
    await selectEvent(reviewer);
    await reviewer.getByRole('button', { name: '批准方案', exact: true }).click();
    await reviewer.getByRole('button', { name: '确认批准' }).click();
    await reviewer.locator('#drawer').getByText(/v\d+ · 已批准/).waitFor();
    await closeDrawer(reviewer);

    await admin.locator('[data-source-toggle=citysense-mock-traffic]').click();
    await admin.getByRole('dialog').getByLabel('变更原因', { exact: true }).fill('走查审批后的来源撤销。');
    const changes = admin.waitForResponse(r => r.url().includes('/api/admin/sources/') && r.request().method() === 'PATCH');
    await admin.getByRole('button', { name: '保存配置' }).click();
    assert.ok((await changes).ok());
    await admin.getByText('走查审批后的来源撤销。', { exact: true }).waitFor();

    await operator.reload();
    await selectEvent(operator);
    await operator.getByRole('button', { name: '执行获批模拟动作' }).click();
    const blocked = operator.waitForResponse(r => r.url().endsWith(eventPath + '/actions'));
    await operator.getByRole('button', { name: '执行模拟动作', exact: true }).click();
    assert.equal((await blocked).status(), 409);
    await operator.locator('#modal-form .form-error').getByText(/方案已失效/).waitFor();
    await operator.keyboard.press('Escape');
    await operator.getByRole('button', { name: '补充证据并生成新方案' }).waitFor();
    const result = await read('operator', eventPath).then(response => response.json());
    assert.equal(result.plans[0].status, 'SUPERSEDED');
    assert.equal(result.actions.length, 0);
    assert.equal(result.work_orders.length, 0);
    await closeDrawer(operator);
  });
  return { scope: 'automated_browser_walkthrough', browser: browser.version(), scenarios };
}

async function main() {
  const setup = spawnSync(python, ['-c', [
    'import json, sys',
    'from citysense.db import Database',
    'from citysense.staff_auth import StaffAuth',
    'auth = StaffAuth(Database())',
    'for username, role, password in json.load(sys.stdin): auth.set_account(username, role, password)',
  ].join('\n')], { env, input: JSON.stringify([...credentials, otherCitizen]), encoding: 'utf8' });
  assert.equal(setup.status, 0, setup.stderr);
  const server = spawn(python, ['-u', 'server.py'], { env, windowsHide: true, stdio: 'ignore' });
  let browser;
  let mobileContext;
  try {
    for (let retry = 0; retry < 40; retry++) {
      try {
        const health = await fetch(base + '/api/health').then(response => response.json());
        assert.equal(health.mode, 'staff-pilot');
        break;
      } catch (error) {
        if (retry === 39 || server.exitCode !== null) throw error;
        await new Promise(resolve => setTimeout(resolve, 200));
      }
    }
    if (investigationSamples) {
      const fixtures = spawnSync(python, ['-c', [
        'import os, sqlite3, sys',
        'with sqlite3.connect(os.environ["CITYSENSE_DB_PATH"]) as conn:',
        ' for i in range(int(sys.argv[1])):',
        '  conn.execute("INSERT INTO events SELECT ?,title,category,metric,value,unit,severity,status,location,summary,detected_at,updated_at,source_observation_id FROM events WHERE id=\'evt-traffic-2402\'", (f"ui-case-{i}",))',
      ].join('\n'), String(investigationSamples)], { env, encoding: 'utf8' });
      assert.equal(fixtures.status, 0, fixtures.stderr);
    }
    browser = await chromium.launch({ executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
    const guest = await browser.newPage({ viewport: { width: 390, height: 844 } });
    assert.equal((await guest.request.get(base + '/api/events', { headers: { 'X-Demo-Role': 'operator' } })).status(), 401);
    const reportBody = {
      issue_type: '道路设施', description: '路口设施破损，申请演练核查。', location: '试点演练路口',
      confirmed: true, idempotency_key: randomUUID(),
    };
    assert.equal((await guest.request.post(base + '/api/reports', { headers: { Origin: base }, data: reportBody })).status(), 401);

    const staff = {};
    for (const account of credentials) {
      const role = account[1];
      const page = await browser.newPage();
      await page.goto(base);
      staff[role] = { page, csrf: await login(page, account) };
      assert.equal(await page.getByRole('group', { name: '演示角色' }).count(), 0);
    }
    const read = async (role, route) => staff[role].page.request.get(base + route);
    const send = async (role, route, data, csrf = staff[role].csrf) =>
      staff[role].page.request.post(base + route, { headers: { Origin: base, 'X-CitySense-CSRF': csrf }, data });
    const submit = await send('citizen', '/api/reports', reportBody);
    assert.equal(submit.status(), 201);
    const report = await submit.json();
    const eventPath = `/api/events/${report.event_id}`;
    const lookup = { tracking_code: report.tracking_code };
    assert.equal((await send('citizen', '/api/reports/lookup', lookup)).status(), 200);
    const someoneElse = await browser.newPage();
    await someoneElse.goto(base);
    const otherCsrf = await login(someoneElse, otherCitizen);
    assert.equal((await someoneElse.request.post(base + '/api/reports/lookup', {
      headers: { Origin: base, 'X-CitySense-CSRF': otherCsrf }, data: lookup,
    })).status(), 404);
    assert.equal((await staff.citizen.page.request.get(base + eventPath, { headers: { 'X-Demo-Role': 'operator' } })).status(), 403);
    assert.equal((await read('admin', eventPath)).status(), 403);
    assert.equal((await read('reviewer', '/api/reports')).status(), 403);
    let event = await read('operator', eventPath).then(result => result.json());
    for (let retry = 0; !event.plans.length && retry < 20; retry++) {
      await new Promise(resolve => setTimeout(resolve, 200));
      event = await read('operator', eventPath).then(result => result.json());
    }
    assert.equal(event.report.location, '试点演练路口');
    assert.ok(!(await read('reviewer', eventPath).then(result => result.json())).report);
    const plan = event.plans[0];
    const decide = `${eventPath}/plans/${plan.id}/decision`;
    const approval = { decision: 'APPROVE', expected_version: plan.version };
    assert.equal((await send('operator', decide, approval)).status(), 403);
    assert.equal((await send('reviewer', decide, approval, '')).status(), 403);
    assert.equal((await send('reviewer', decide, approval)).status(), 200);
    const action = { plan_id: plan.id, expected_version: plan.version };
    assert.equal((await send('reviewer', eventPath + '/actions', action)).status(), 403);
    const execution = await send('operator', eventPath + '/actions', action);
    assert.equal(execution.status(), 200);
    assert.equal((await execution.json()).event.work_orders.length, 1);
    if (process.env.CITYSENSE_WALKTHROUGH_OUTPUT) {
      const report = await walkthrough(browser, staff, read);
      writeFileSync(process.env.CITYSENSE_WALKTHROUGH_OUTPUT, JSON.stringify(report, null, 2) + '\n');
      console.log(JSON.stringify(report, null, 2));
    }
    if (investigationSamples) {
      const page = staff.operator.page;
      const client = await page.context().newCDPSession(page);
      await client.send('Network.enable');
      await client.send('Network.emulateNetworkConditions', {
        offline: false, latency: 50, downloadThroughput: 1250000, uploadThroughput: 1250000,
      });
      const times = [];
      for (let i = 0; i < investigationSamples; i++) {
        await page.locator(`.event-row[data-event="ui-case-${i}"]`).click();
        const investigate = page.getByRole('button', {name: '开始只读调查'});
        await investigate.waitFor();
        const began = performance.now();
        await investigate.click();
        await page.getByText('该方案正等待审批员处理。', {exact: true}).waitFor();
        await page.locator('.evidence-item').first().waitFor();
        times.push(performance.now() - began);
        await page.getByRole('button', {name: '关闭面板'}).click();
      }
      const p95 = Math.round(times.sort((x, y) => x - y)[Math.ceil(times.length * .95) - 1]);
      const report = {samples: times.length, p95_first_reviewable_ms: p95, browser: browser.version()};
      console.log(JSON.stringify(report, null, 2));
      if (process.env.CITYSENSE_INVESTIGATION_UI_OUTPUT) {
        writeFileSync(process.env.CITYSENSE_INVESTIGATION_UI_OUTPUT, JSON.stringify(report, null, 2) + '\n');
      }
    }
    await staff.operator.page.locator('#staff-account').click();
    await staff.operator.page.getByRole('button', { name: '账号登录' }).waitFor();
    assert.equal((await read('operator', eventPath)).status(), 401);

    mobileContext = await chromium.launchPersistentContext(mkdtempSync(path.join(tmpdir(), 'citysense-pwa-')), {
      executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true,
      viewport: { width: 390, height: 844 },
    });
    const mobile = mobileContext.pages()[0];
    await mobile.goto(base);
    await mobile.waitForFunction(() => navigator.serviceWorker.controller !== null);
    const cdp = await mobileContext.newCDPSession(mobile);
    const installability = await cdp.send('Page.getInstallabilityErrors');
    assert.deepEqual(installability.installabilityErrors, []);
    await mobileContext.setOffline(true);
    await mobile.reload();
    await mobile.getByRole('heading', { name: '暂时无法连接 CitySense' }).waitFor();
    const cachedUrls = await mobile.evaluate(async () => (await (await caches.open('citysense-offline-v1')).keys()).map(row => row.url));
    assert.ok(cachedUrls.every(url => !url.includes('/api/')));
    console.log('Staff login, role boundaries, CSRF, approved work order, logout and mobile PWA passed.');
  } finally {
    if (mobileContext) await mobileContext.close();
    if (browser) await browser.close();
    server.kill();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
