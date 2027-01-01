import { test as base, expect, type BrowserContext, type Page } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

export interface E2EFixture {
  root: string;
  password: string;
  users: { admin: string; approver: string; user: string };
  kb: string;
  doc: string;
}

export interface Monitor {
  pageErrors: string[];
  consoleErrors: string[];
  externalRequests: string[];
  serverErrors: string[];
}

export const fixture: E2EFixture = JSON.parse(
  readFileSync(join(process.env.PAP_E2E_ROOT!, 'fixture.json'), 'utf8'));

const baseOrigin = `http://127.0.0.1:${process.env.PAP_E2E_PORT || 8765}`;

function watchPage(page: Page, monitor: Monitor) {
  page.on('pageerror', error => monitor.pageErrors.push(`${error.name}: ${error.message}`));
  page.on('console', message => {
    if (message.type() === 'error' && !message.text().startsWith('Failed to load resource')) {
      monitor.consoleErrors.push(message.text());
    }
  });
  page.on('request', request => {
    const url = new URL(request.url());
    if ((url.protocol === 'http:' || url.protocol === 'https:') && url.origin !== baseOrigin) {
      monitor.externalRequests.push(request.url());
    }
  });
  page.on('response', response => {
    if (response.url().startsWith(`${baseOrigin}/`) && response.status() >= 500) {
      monitor.serverErrors.push(`${response.status()} ${response.url()}`);
    }
  });
}

export function watchContext(context: BrowserContext, monitor: Monitor) {
  context.on('page', page => watchPage(page, monitor));
  for (const page of context.pages()) watchPage(page, monitor);
}

export const test = base.extend<{ monitor: Monitor }>({
  monitor: [async ({ context }, use) => {
    const monitor: Monitor = {
      pageErrors: [],
      consoleErrors: [],
      externalRequests: [],
      serverErrors: [],
    };
    watchContext(context, monitor);
    await use(monitor);
    expect(monitor.externalRequests, '外部 HTTP(S) 请求').toEqual([]);
    expect(monitor.serverErrors, '同源 5xx 响应').toEqual([]);
    expect(monitor.pageErrors, '未捕获 pageerror').toEqual([]);
    expect(monitor.consoleErrors, 'console error').toEqual([]);
  }, { auto: true }],
});
export { expect };

export async function login(page: Page, role: 'admin' | 'approver' | 'user',
                           destination: '/' | '/console' = '/') {
  await page.goto(destination);
  await expect(page.locator('#loginMask')).toHaveClass(/open/);
  await expect(page.locator('#loginUser')).toBeFocused();
  await page.locator('#loginUser').fill(fixture.users[role]);
  await page.locator('#loginPass').fill(fixture.password);
  await page.locator('#loginBtn').click();
  await expect(page.locator('#loginMask')).not.toHaveClass(/open/);
  await expect(page.locator('#userBadge')).toContainText(fixture.users[role]);
  if (destination === '/') await expect(page.locator('#send')).toBeEnabled();
  else await expect(page.locator('#denyBox')).toBeHidden();
}

export async function logout(page: Page) {
  const badge = page.locator('#userBadge');
  const menu = page.locator('#userMenu');
  await expect(async () => {
    if (!(await menu.evaluate(element => element.classList.contains('open')))) {
      await badge.click();
    }
    expect(await menu.evaluate(element => element.classList.contains('open'))).toBe(true);
  }).toPass({ timeout: 10_000 });
  await menu.locator('#umLogout').click();
  await expect(page.locator('#loginMask')).toHaveClass(/open/);
}

export async function ask(page: Page, message: string) {
  await page.locator('#input').fill(message);
  await page.locator('#send').click();
}
