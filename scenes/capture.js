// Record a time-driven page frame by frame: node capture.js <url> <outDir> <w> <h> <fps> [t0] [t1] [--at=t1,t2,...]
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const [, , url, out, w, h, fps, t0arg, t1arg] = process.argv;
const at = (process.argv.find(a => a.startsWith('--at=')) || '').slice(5);
const shard = (process.argv.find(a => a.startsWith('--shard=')) || '').slice(8);   // "k/n": every n-th frame from k

(async () => {
  const browser = await chromium.launch({ args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] });
  const page = await browser.newPage({ viewport: { width: +w, height: +h }, deviceScaleFactor: 1 });
  page.on('console', m => { if (m.type() === 'error' || m.type() === 'warning') console.log('[page]', m.text().slice(0, 300)); });
  page.on('pageerror', e => console.log('[pageerror]', e.message));
  await page.goto(url);
  await page.waitForFunction(() => window.ready === true, null, { timeout: 180000 });
  fs.mkdirSync(out, { recursive: true });
  const F = +fps;
  let times;
  if (at) times = at.split(',').map(Number);
  else {
    const dur = await page.evaluate(() => window.DUR);
    const start = Math.round((t0arg && t0arg !== '-' ? +t0arg : 0) * F);
    const end = Math.round((t1arg && t1arg !== '-' ? +t1arg : dur) * F);
    times = [];
    for (let i = start; i < end; i++) times.push(i);
    if (shard) { const [k, n] = shard.split('/').map(Number); times = times.filter(i => i % n === k); }
    times = times.map(i => i / F);
  }
  const t0 = Date.now();
  for (const [n, t] of times.entries()) {
    await page.evaluate(t => window.renderAt(t), t);
    const name = at ? `t${t.toFixed(2)}.jpg` : `f${String(Math.round(t * F)).padStart(5, '0')}.jpg`;
    await page.screenshot({ path: path.join(out, name), type: 'jpeg', quality: 94 });
    if (n % 30 === 0) console.log(`frame ${n + 1}/${times.length} t=${t.toFixed(2)} avg ${((Date.now() - t0) / (n + 1)).toFixed(0)} ms`);
  }
  await browser.close();
})();
