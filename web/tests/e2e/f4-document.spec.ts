import { test, expect, fixture, login } from './fixtures';

test('F4 恶意 DOCX 预览保持逐请求 CSP，脚本不执行', async ({ page }) => {
  await login(page, 'admin', '/console');
  const csp: string[] = [];
  const errors: string[] = [];
  const nonceCspXfo: Array<string | undefined> = [];
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
  page.on('pageerror', error => errors.push(error.message));
  page.context().on('response', response => {
    const headers = response.headers();
    if ((headers['content-security-policy'] || '').includes('nonce-')) {
      nonceCspXfo.push(headers['x-frame-options']);
    }
  });
  page.on('response', response => {
    const value = response.headers()['content-security-policy'];
    if (value) csp.push(value);
  });
  page.context().on('page', child => {
    child.on('pageerror', error => errors.push(error.message));
    child.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
  });
  page.context().on('page', child => child.on('response', response => {
    const value = response.headers()['content-security-policy'];
    if (value) csp.push(value);
  }));
  const sourceResponsePromise = page.context().waitForEvent('response', response =>
    response.url().includes('/api/kb/source?') && !response.url().includes('raw=1'));
  await page.locator('.cgroup[data-group="knowledge"]').click();
  await page.locator('[data-view="view-kb"]').click();
  await page.locator(`[data-kbdocs="${fixture.kb}"]`).click();
  const popupPromise = page.waitForEvent('popup');
  await page.locator(`[data-kbpreview="${fixture.doc}"]`).click();
  const preview = await popupPromise;
  csp.push((await sourceResponsePromise).headers()['content-security-policy'] || '');
  await expect(preview.locator('body')).toContainText('费用报销验收条款');
  await expect(preview.locator('body')).toContainText('<img src=x onerror=alert(document.domain)>');
  expect(await preview.locator('script').evaluateAll(nodes =>
    nodes.filter(node => (node.textContent || '').includes('__docxXss')).length)).toBe(0);
  expect(await preview.locator('img[onerror]').count()).toBe(0);
  expect(await preview.evaluate(() => (window as unknown as { __docxXss?: string }).__docxXss))
    .toBeUndefined();
  expect(csp.some(value => value.includes("default-src 'none'") && value.includes('nonce-'))).toBe(true);
  expect(nonceCspXfo.length).toBeGreaterThan(0);
  expect(nonceCspXfo.every(value => value === 'SAMEORIGIN')).toBe(true);
  expect(errors.filter(message => !message.includes('Failed to load resource'))).toEqual([]);
});
