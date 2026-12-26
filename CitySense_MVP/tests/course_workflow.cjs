const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { mkdirSync, mkdtempSync } = require('node:fs');
const { tmpdir } = require('node:os');
const path = require('node:path');

const directory = mkdtempSync(path.join(tmpdir(), 'citysense-course-'));
const port = Number(process.env.CITYSENSE_COURSE_TEST_PORT || 8023);
const base = `http://127.0.0.1:${port}`;
const screenshots = process.env.CITYSENSE_SCREENSHOTS;
const env = { ...process.env, CITYSENSE_DB_PATH: path.join(directory, 'test.sqlite3'),
  CITYSENSE_PORT: String(port), CITYSENSE_HOST: '127.0.0.1', CITYSENSE_PUBLIC_ORIGIN: '',
  CITYSENSE_COURSE_MODE: '1', CITYSENSE_SERVICE_STUB: '1', CITYSENSE_POLL_SECONDS: '0',
  CITYSENSE_AMAP_KEY: '', CITYSENSE_LOCAL_PLANNER: '0', CITYSENSE_FACILITY_FEED_URL: '',
  CITYSENSE_TRANSIT_FEED_URL: '' };

async function walkthrough(page, width) {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const button = name => page.getByRole('button', { name, exact: true });
  const drawer = page.locator('#drawer');
  const modal = page.locator('#modal-root');
  const answer = page.getByRole('article', { name: '查询结果' });
  const ask = async question => {
    await page.locator('#city-question').fill(question);
    await button('查询').click();
    await answer.waitFor();
    return answer.innerText();
  };
  const snapshot = async name => {
    if (screenshots) await page.screenshot({ path: path.join(screenshots, `${name}-${width}.png`) });
  };
  await page.goto(base);
  await page.getByRole('heading', { name: '城市服务', exact: true }).waitFor();
  await page.getByRole('heading', { name: '道路通行', exact: true }).waitFor();
  assert.equal(await button('工作人员登录').count(), 0);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
  await snapshot('home');
  assert.match(await ask('合肥市天气'), /暂未覆盖合肥市/);
  assert.match(await ask('武汉市空气质量'), /暂未覆盖武汉市/);
  assert.match(await ask('徐汇区天气和绍兴市天气'), /暂未覆盖绍兴市/);
  assert.match(await ask('天气预报（芜湖市）'), /暂未覆盖芜湖市/);
  assert.match(await ask('新中心的天气'), /还不能确定/);
  await button('收起结果').click();
  if (width === 1440) {
    const switchSource = async reason => {
      await button('管理员').click();
      await page.locator('[data-source-toggle="citysense-mock-traffic"]').click();
      await modal.getByLabel('变更原因', { exact: true }).fill(reason);
      await button('保存配置').click();
      await modal.waitFor({ state: 'hidden' });
      await button('市民').click();
    };
    await switchSource('课程走查停用交通模拟源。');
    await page.getByText('路况暂不可用，请稍后再试。', { exact: true }).waitFor();
    assert.equal(await page.locator('.traffic-row').count(), 0);
    assert.match(await ask('漕溪北路路况'), /暂不可用/);
    await button('收起结果').click();
    await switchSource('课程走查恢复交通模拟源。');
    await page.locator('.traffic-row').first().waitFor();
  }
  const roadway = page.locator('.traffic-row').first();
  const roadText = await roadway.locator('strong').innerText();
  const roadStatus = await roadway.locator('.road-state').innerText();
  await roadway.click();
  await answer.getByText('徐汇区路况', { exact: false }).waitFor();
  assert.ok((await answer.innerText()).includes(`${roadText} · ${roadStatus}`));
  await button('收起结果').click();
  await button('场馆空位').click();
  await answer.waitFor();
  assert.match(await answer.innerText(), /羽毛球|乒乓球/);
  assert.doesNotMatch(await answer.innerText(), /久事体育/);
  await button('收起结果').click();
  await button('接下来会下雨吗').click();
  await answer.getByText('雨雪可能性最高', { exact: false }).waitFor();
  await button('收起结果').click();
  await button('查看空气质量').click();
  await drawer.getByRole('heading', { name: /^(优|良)$/ }).waitFor();
  await button('关闭面板').click();

  await button('填写示例报修').click();
  assert.match(await drawer.getByLabel('问题描述').inputValue(), /路灯不亮/);
  await drawer.getByLabel('我确认信息准确，同意提交处理。').check();
  const submitted = page.waitForResponse(response =>
    response.url().endsWith('/api/reports') && response.request().method() === 'POST');
  await button('提交问题').click();
  const report = await (await submitted).json();
  assert.ok(report.event_id && report.tracking_code);
  await button('切换运营查看此单').click();
  await drawer.getByRole('heading', { name: '市民报修 · 照明设施' }).waitFor();
  const investigate = button('开始只读调查');
  if (await investigate.isVisible()) await investigate.click();
  await button('切换审批员处理此单').click();
  await button('驳回').click();
  await modal.locator('[name="note"]').fill('需补充现场灯具位置。');
  await button('确认驳回').click();
  await button('回市民端查看进度').click();
  const tracking = drawer.locator('.tracking-result');
  await tracking.getByRole('heading', { name: '退回重新调查' }).waitFor();
  assert.doesNotMatch(await tracking.innerText(), /需补充现场灯具位置/);
  await button('切换运营查看此单').click();
  await button('请市民补充资料').click();
  await button('发送补充请求').click();
  await button('回市民端查看进度').click();
  await tracking.getByRole('heading', { name: '待你补充资料' }).waitFor();
  await snapshot('supplement');
  await drawer.getByLabel('补充报修位置').fill('榆湾路口东侧靠近公交站牌的路灯。');
  await button('提交补充资料').click();
  await tracking.getByRole('heading', { name: '已收到补充资料' }).waitFor();
  await button('切换运营查看此单').click();
  await drawer.getByText('榆湾路口东侧靠近公交站牌的路灯。', { exact: true }).waitFor();
  await button('补充证据并生成新方案').click();
  await drawer.getByText('v2 · 待审批', { exact: true }).waitFor();
  await button('切换审批员处理此单').click();
  await button('批准方案').click();
  await modal.getByRole('button', { name: '确认批准', exact: true }).click();
  await button('切换运营执行此单').click();
  await button('执行获批模拟动作').click();
  await modal.getByRole('button', { name: '执行模拟动作', exact: true }).click();
  await drawer.getByRole('heading', { name: '内部工单' }).waitFor();
  const workOrder = await drawer.getByRole('heading', { name: '内部工单' }).locator('..').locator('li strong').innerText();
  await button('记录核验未通过').click();
  await modal.getByLabel('未通过原因').fill('现场核验显示路灯遇振动仍然熄灭。');
  await button('确认返修').click();
  await button('维修后提交复验').waitFor();
  assert.equal(await button('确认现场处理完成').count(), 0);
  await button('回市民端查看进度').click();
  await tracking.getByRole('heading', { name: '核验未通过，继续维修' }).waitFor();
  assert.ok((await tracking.innerText()).includes(workOrder));
  await snapshot('repair');
  await button('切换运营查看此单').click();
  await button('维修后提交复验').click();
  await modal.getByLabel('维修情况').fill('维修人员已重新固定接线端子。');
  await button('提交复验').click();
  await button('回市民端查看进度').click();
  await tracking.getByRole('heading', { name: '已维修，待复验' }).waitFor();
  await button('切换运营查看此单').click();
  await button('确认现场处理完成').click();
  await modal.getByLabel('现场核验说明').fill('课程现场核验样例：更换灯具后已恢复照明。');
  await button('确认结案').click();
  await button('回市民端核对结案进度').click();
  await tracking.getByRole('heading', { name: '已核验结案' }).waitFor();
  assert.ok((await tracking.innerText()).includes(workOrder));
  assert.equal(await drawer.getByLabel('跟踪编号').inputValue(), report.tracking_code);
  assert.deepEqual(errors, []);
  await snapshot('closed');
  await button('关闭面板').click();
  await button('运营').click();
  await page.getByRole('heading', { name: '运营事件中心' }).waitFor();
  await snapshot('operations');
  await button('异常演练').click();
  await modal.getByLabel('观测指标').selectOption('resource_occupancy');
  await modal.getByLabel('模拟观测值').fill('97');
  await button('运行检测').click();
  await drawer.getByRole('heading', { name: /资源接近满载/ }).waitFor();
  if (await investigate.isVisible()) await investigate.click();
  await button('切换审批员处理此单').click();
  await button('批准方案').click();
  await button('确认批准').click();
  await button('切换运营执行此单').click();
  await button('执行获批模拟动作').click();
  await button('执行模拟动作').click();
  const receipt = drawer.locator('li').filter({ hasText: '已发布站内提醒。' });
  await receipt.waitFor();
  const reference = await receipt.locator('.metadata').innerText();
  await button('切换市民查看提醒').click();
  await drawer.getByText(`提醒编号 ${reference}`, { exact: true }).waitFor();
  await snapshot('notice');
  await button('返回运营处理此事件').click();
  await button('确认现场处理完成').click();
  await modal.getByLabel('现场核验说明').fill('课内核验确认该服务点现场拥挤已缓解。');
  await button('确认结案').click();
  await drawer.getByText('已记录运营核验并结案。').waitFor();
  await button('关闭面板').click();
  await button('市民').click();
  await button('城市提醒').click();
  await drawer.getByText('所选主题暂无已发布的提醒。', { exact: true }).waitFor();
  console.log(`${width}px: rejection, supplement, re-approval, repair, closure and published/withdrawn notice passed.`);
}

(async () => {
  const server = spawn(process.env.CITYSENSE_PYTHON || 'python', ['-u', 'server.py'],
    { env, windowsHide: true, stdio: 'ignore' });
  let browser;
  try {
    for (let attempt = 0; ; attempt++) {
      try {
        const session = await fetch(base + '/api/auth/session').then(response => response.json());
        assert.equal(session.course, true);
        break;
      } catch (error) {
        if (attempt === 50 || server.exitCode !== null) throw error;
        await new Promise(resolve => setTimeout(resolve, 200));
      }
    }
    if (screenshots) mkdirSync(screenshots, { recursive: true });
    browser = await chromium.launch({ headless: true,
      executablePath: process.env.CITYSENSE_CHROME || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe' });
    for (const width of [1440, 390]) {
      const page = await browser.newPage({ viewport: { width, height: width === 390 ? 844 : 900 } });
      page.setDefaultTimeout(9000);
      try { await walkthrough(page, width); } finally { await page.close(); }
    }
    const narrow = await browser.newPage({ viewport: { width: 320, height: 780 } });
    await narrow.goto(base);
    await narrow.getByRole('navigation', { name: '主导航' }).getByText('城市提醒').waitFor();
    assert.equal(await narrow.locator('#install-app').isVisible(), false);
    assert.ok(await narrow.getByRole('link', { name: 'CitySense 首页' }).getByText('CitySense', { exact: true }).isVisible());
    assert.ok(await narrow.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
    await narrow.close();
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
