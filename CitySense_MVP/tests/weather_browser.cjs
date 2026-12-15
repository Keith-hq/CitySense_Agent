const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const os = require('node:os');

let browser;
(async () => {
  browser = await chromium.launch({ headless: true, executablePath: 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe' });
  for (const width of [1440, 375]) {
    const page = await browser.newPage({ viewport: { width, height: 850 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(process.env.CITYSENSE_TEST_URL || 'http://127.0.0.1:8018');
    await page.getByRole('button', { name: '天气、空气与预报', exact: true }).click();
    await page.getByRole('heading', { name: '天气、空气与预报' }).waitFor();
    await page.getByRole('heading', { name: '未来三天' }).waitFor();
    assert.ok(await page.getByText('降雨量', { exact: true }).count());
    assert.ok(await page.getByText('PM10', { exact: true }).count());
    assert.ok(await page.locator('.forecast-row').count());
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
    assert.deepEqual(errors, []);
    await page.screenshot({ path: path.join(os.tmpdir(), `citysense-weather-${width}.png`) });
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('.drawer[open]').count(), 0);
    await page.close();
  }
  console.log('Weather drawer passed at desktop and mobile sizes.');
  await browser.close();
})().catch(async error => { console.error(error); if (browser) await browser.close(); process.exitCode = 1; });
