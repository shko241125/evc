'use strict';
// End-to-end check in a real VS Code (server web build) driven by a browser.
//
//   node vscode/test/e2e.js <server-url> <repo-dir> <screenshot.png>
//
// The server must already be running with the extension installed and the repository's
// `evc.command` configured. The script opens src/cart/core.py of the demo repository, waits for
// evc's CodeLens, and prints what is on screen as JSON. See GUIDE.md section 2.4.

const { chromium } = require('playwright');

(async () => {
  const [url, repo, shot] = process.argv.slice(2);
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1500, height: 900 }, deviceScaleFactor: 2 });
  const result = { url, repo };
  try {
    await page.goto(`${url}/?folder=${encodeURIComponent(repo)}`, { waitUntil: 'domcontentloaded', timeout: 120000 });
    await page.waitForSelector('.monaco-workbench', { timeout: 120000 });
    // The extension runs the folder's tests, so it is off until the folder is trusted. Trust it.
    const restricted = page.locator('.statusbar-item', { hasText: 'Restricted Mode' });
    await restricted.first().waitFor({ state: 'visible', timeout: 20000 }).catch(() => {});
    if (await restricted.count()) {
      for (let attempt = 0; attempt < 4; attempt++) {
        await page.keyboard.press('F1');
        if (await page.locator('.quick-input-widget input').isVisible().catch(() => false)) break;
        await page.waitForTimeout(1500);
      }
      await page.keyboard.type('Workspaces: Manage Workspace Trust', { delay: 10 });
      await page.waitForTimeout(1000);
      await page.keyboard.press('Enter');
      await page.locator('.workspace-trust-editor').getByText('Trust', { exact: true }).first().click({ timeout: 20000 });
      result.trusted = 'via workspace trust editor';
    }
    await page.waitForTimeout(3000);
    if (result.trusted) {                    // start from a clean window once the folder is trusted
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.waitForSelector('.monaco-workbench', { timeout: 120000 });
      await page.waitForTimeout(5000);
    }

    for (let attempt = 0; attempt < 4; attempt++) {
      await page.locator('.monaco-workbench .part.editor').click({ position: { x: 300, y: 300 } }).catch(() => {});
      await page.keyboard.press('Control+P');
      if (await page.locator('.quick-input-widget input').isVisible().catch(() => false)) break;
      await page.waitForTimeout(1500);
    }
    await page.waitForSelector('.quick-input-widget input', { state: 'visible', timeout: 20000 });
    await page.keyboard.type('src/cart/core.py', { delay: 20 });
    await page.waitForTimeout(1500);
    await page.keyboard.press('Enter');
    await page.waitForSelector('.monaco-editor .view-lines', { timeout: 30000 });

    await page.waitForFunction(
      () => [...document.querySelectorAll('.codelens-decoration')].some((e) => /evc: (?!검사 중)/.test(e.textContent)),
      null, { timeout: 120000 });
    await page.waitForFunction(
      () => ![...document.querySelectorAll('.statusbar-item')].some((e) => /evc/.test(e.textContent) && e.querySelector('.codicon-sync')),
      null, { timeout: 120000 });
    await page.waitForTimeout(1500);

    result.codelens = await page.$$eval('.codelens-decoration', (els) => els.map((e) => e.textContent.trim()).filter((t) => /evc/.test(t)));
    result.status = await page.$$eval('.statusbar-item', (els) => els.map((e) => e.textContent.trim()).filter((t) => /evc/.test(t)));
    result.squiggles = {
      error: await page.locator('.monaco-editor .squiggly-error').count(),
      warning: await page.locator('.monaco-editor .squiggly-warning').count(),
      info: await page.locator('.monaco-editor .squiggly-info').count(),
    };
    result.ok = result.codelens.length > 0 && result.status.length > 0;
  } catch (e) {
    result.ok = false;
    result.error = String(e).slice(0, 400);
  }
  if (shot) await page.screenshot({ path: shot });
  await browser.close();
  console.log(JSON.stringify(result, null, 1));
  process.exit(result.ok ? 0 : 1);
})();
