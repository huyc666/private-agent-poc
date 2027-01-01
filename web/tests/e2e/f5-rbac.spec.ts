import { test, expect, fixture, login } from './fixtures';

test('F5 控制台 UI 与服务端 RBAC 双重拒绝', async ({ page }) => {
  await login(page, 'admin', '/console');
  await expect(page.locator('#view-users')).toHaveClass(/active/);
  await expect(page.locator('[data-view="view-users"]')).toBeVisible();
  const allowed = await page.request.get('/api/admin/users');
  expect(allowed.status()).toBe(200);
  await page.context().clearCookies();
  await page.reload();
  await expect(page.locator('#loginMask')).toHaveClass(/open/);
  await expect(page.locator('#loginUser')).toBeFocused();
  await page.locator('#loginUser').fill('e2e-user');
  await page.locator('#loginPass').fill(fixture.password);
  await page.locator('#loginBtn').click();
  await expect(page.locator('#loginMask')).not.toHaveClass(/open/);
  await expect(page.locator('#userBadge')).toHaveText(fixture.users.user);
  await expect(page.locator('#view-memories')).toHaveClass(/active/);
  await expect(page.locator('#view-users')).not.toHaveClass(/active/);
  await expect(page.locator('[data-view="view-users"]')).toBeHidden();
  await expect(page.locator('[data-admin-only]:visible')).toHaveCount(0);
  const denied = await page.request.get('/api/admin/users');
  expect(denied.status()).toBe(403);
  expect((await denied.json()).error).toBe('需要管理员角色');
});
