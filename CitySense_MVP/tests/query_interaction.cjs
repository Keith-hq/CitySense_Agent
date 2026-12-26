const { chromium } = require('playwright');
const assert = require('node:assert/strict');

let browser;
(async () => {
  browser = await chromium.launch({ headless: true, executablePath: 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe' });
  for (const width of [1440, 375]) {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    let requests = 0;
    await page.route('**/api/citizen/query', async route => {
      requests++;
      await new Promise(resolve => setTimeout(resolve, 600));
      if (requests === 1) await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ answer: '测试回答', items: [] }) });
      else await route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: '城市查询暂不可用，请稍后重试。' }) });
    });
    await page.goto(process.env.CITYSENSE_TEST_URL || 'http://127.0.0.1:8017');
    await page.getByRole('heading', { name: '城市服务', exact: true }).waitFor();
    assert.equal(await page.locator('.query-privacy').count(), 0);
    await page.getByRole('button', { name: '接下来会下雨吗', exact: true }).click();
    await page.getByRole('button', { name: '查询中…', exact: true }).waitFor();
    assert.equal(await page.locator('#query-form button').isDisabled(), true);
    assert.equal(await page.getByRole('button', { name: '交通路况', exact: true }).isDisabled(), true);
    assert.equal(await page.locator('#city-question').evaluate(input => input !== document.activeElement), true);
    await page.locator('#city-question').fill('下一次想问的内容');
    await page.getByText('测试回答').waitFor();
    assert.equal(await page.locator('#city-question').inputValue(), '下一次想问的内容');
    assert.ok(!(await page.locator('.query-answer').textContent()).includes('未来几小时会下雨吗'));
    assert.equal(requests, 1);
    await page.locator('#query-form button').click();
    await page.getByRole('alert').getByText('城市查询暂不可用，请稍后重试。').waitFor();
    assert.equal(await page.locator('#city-question').inputValue(), '下一次想问的内容');
    assert.equal(await page.locator('#query-form button').isEnabled(), true);
    assert.equal(await page.locator('.query-answer').count(), 0);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
    await page.close();
  }
  console.log('Query interaction tests passed at desktop and mobile sizes.');
  await browser.close();
})().catch(async error => { console.error(error); if (browser) await browser.close(); process.exitCode = 1; });
