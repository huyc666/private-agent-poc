import { test, expect, fixture, login, logout } from './fixtures';

test('F1 登录恢复登出：HttpOnly Cookie，刷新恢复，退出后拒绝', async ({ page }) => {
  const anonymous = await page.request.get('/api/sessions');
  expect(anonymous.status()).toBe(401);
  await page.goto('/');
  await expect(page.locator('#loginMask')).toHaveClass(/open/);
  await login(page, 'admin');
  const cookies = await page.context().cookies();
  const session = cookies.find(cookie => cookie.name === 'pap_token');
  expect(session).toMatchObject({ httpOnly: true, sameSite: 'Lax', path: '/' });
  const storage = await page.evaluate(() => ({ ...localStorage }));
  expect(JSON.stringify(storage)).not.toContain(session!.value);
  expect(JSON.stringify(storage)).not.toMatch(/pat-|pak-/);

  await page.reload();
  await expect(page.locator('#loginMask')).not.toHaveClass(/open/);
  await expect(page.locator('#userBadge')).toContainText(fixture.users.admin);
  await expect(page.locator('#send')).toBeEnabled();

  await logout(page);
  const denied = await page.request.get('/api/sessions');
  expect(denied.status()).toBe(401);
  const after = await page.request.get('/api/health');
  expect(after.status()).toBe(200);
  expect((await after.json()).identity).toBeUndefined();
  await page.reload();
  await expect(page.locator('#loginMask')).toHaveClass(/open/);
  await expect(page.locator('#userBadge')).toContainText('anonymous');
  await expect(page.locator('#userBadge')).not.toContainText(fixture.users.admin);
  expect(await page.evaluate(() => document.cookie)).not.toContain('pap_token');
});
