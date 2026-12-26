const { chromium } = require('playwright');
const fs = require('node:fs');
const { performance } = require('node:perf_hooks');

const url = process.env.CITYSENSE_TEST_URL || 'http://127.0.0.1:8016';
const sessions = Number(process.env.CITYSENSE_BROWSER_SAMPLES || 200);
const interval = Number(process.env.CITYSENSE_BROWSER_INTERVAL_MS || 8000);

async function main() {
  const browser = await chromium.launch({
    executablePath: process.env.CITYSENSE_CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe',
    headless: true,
  });
  const results = [];
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const client = await page.context().newCDPSession(page);
    await client.send('Network.enable');
    await client.send('Network.emulateNetworkConditions', {
      offline: false, latency: 50, downloadThroughput: 1250000, uploadThroughput: 1250000,
    });
    await page.goto(url);
    const form = page.locator('#query-form');
    await form.waitFor();
    const start = performance.now();
    for (let i = 0; i < sessions; i++) {
      const delay = start + i * interval - performance.now();
      if (delay > 0) await new Promise(resolve => setTimeout(resolve, delay));
      await form.locator('#city-question').fill('徐汇区空气质量怎么样');
      const sent = performance.now();
      let ok = false;
      try {
        await form.getByRole('button', { name: '查询', exact: true }).click({ timeout: 5000 });
        const result = page.locator('#query-feedback article,.query-error').first();
        await result.waitFor({ timeout: 8000 });
        ok = await result.evaluate(node => node.tagName === 'ARTICLE' && node.innerText.trim().length > 0);
      } catch {}
      results.push({ milliseconds: performance.now() - sent, ok });
      if ((i + 1) % 25 === 0) console.log(`${i + 1}/${sessions} browser samples`);
    }
    const values = results.map(sample => sample.milliseconds).sort((a, b) => a - b);
    const report = {
      browser: browser.version(),
      samples: results.length,
      failures: results.filter(result => !result.ok).length,
      p50_ms: Math.round(values[Math.ceil(values.length * .5) - 1]),
      p95_ms: Math.round(values[Math.ceil(values.length * .95) - 1]),
      p99_ms: Math.round(values[Math.ceil(values.length * .99) - 1]),
      network: 'CDP 50 ms / 10 Mbps, warm page',
    };
    console.log(JSON.stringify(report, null, 2));
    if (process.env.CITYSENSE_BROWSER_OUTPUT) fs.writeFileSync(process.env.CITYSENSE_BROWSER_OUTPUT, JSON.stringify(report, null, 2) + '\n');
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
