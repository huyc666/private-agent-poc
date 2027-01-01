import { test, expect, fixture, login, logout } from './fixtures';
import type { Page } from '@playwright/test';

const RUN = Date.now().toString(36);

interface DialogAnswer {
  accept: boolean;
  text?: string;
}

function installDialogs(page: Page) {
  const pending: DialogAnswer[] = [];
  const seen: string[] = [];
  page.on('dialog', async (dialog) => {
    seen.push(dialog.message());
    const next = pending.shift();
    if (!next || !next.accept) {
      await dialog.dismiss();
      return;
    }
    await dialog.accept(next.text);
  });
  return {
    seen,
    accept(text = '') {
      pending.push({ accept: true, text });
    },
    dismiss() {
      pending.push({ accept: false });
    },
  };
}

async function openMemoryTab(page: Page) {
  await page.locator('.cgroup[data-group="insights"]').click();
  await page.locator('.ctab[data-view="view-memories"]').click();
  await expect(page.locator('#view-memories')).toHaveClass(/active/);
  await expect(page.locator('#memoryApp table')).toBeVisible();
}

async function seedMemory(page: Page, content: string, category: string) {
  const response = await page.request.post('/api/memories', {
    data: { content, category },
    headers: { 'X-Requested-With': 'XMLHttpRequest' },
  });
  expect(response.status(), 'POST /api/memories').toBe(201);
  return response.json() as Promise<{ id: number }>;
}

function memoryRow(page: Page, text: string) {
  return page.locator('#memoryRows tr').filter({ hasText: text });
}

test('F6 admin 记忆管理：新建、筛选、合并建议、合并、编辑与删除', async ({ page }) => {
  const dialogs = installDialogs(page);
  await login(page, 'admin', '/console');
  await openMemoryTab(page);
  await expect(page.locator('#memoryRows tr')).toHaveCount(0);

  const tag = `F6-${RUN} 龙井茶`;
  const keepContent = `${tag} 喜欢喝`;
  const dropContent = `${tag} 爱喝`;
  const prefContent = `F6-${RUN} 偏好深色主题`;
  const editedContent = `F6-${RUN} 偏好浅色主题`;

  dialogs.accept(keepContent);
  dialogs.accept('');
  await page.getByRole('button', { name: '新建记忆' }).click();
  await expect(page.locator('#toast')).toHaveText('已创建');
  await expect(memoryRow(page, keepContent)).toHaveCount(1);
  await expect(memoryRow(page, keepContent).locator('td').nth(2)).toHaveText('fact');

  dialogs.accept(dropContent);
  dialogs.accept('fact');
  await page.getByRole('button', { name: '新建记忆' }).click();
  await expect(memoryRow(page, dropContent)).toHaveCount(1);

  dialogs.accept(prefContent);
  dialogs.accept('preference');
  await page.getByRole('button', { name: '新建记忆' }).click();
  await expect(memoryRow(page, prefContent)).toHaveCount(1);
  await expect(memoryRow(page, prefContent).locator('td').nth(2)).toHaveText('preference');

  expect(dialogs.seen.slice(0, 2)).toEqual([
    '输入记忆内容（如「我喜欢中文回复」）：',
    '输入类别（preference/fact/project/context，默认 fact）：',
  ]);

  await page.locator('#memFilterEnabled').selectOption('1');
  await page.locator('#memFilterCategory').selectOption('preference');
  const listRequest = page.waitForRequest(request =>
    request.method() === 'GET' && new URL(request.url()).pathname === '/api/memories');
  await page.getByRole('button', { name: '查询' }).click();
  const listResponse = await (await listRequest).response();
  expect(listResponse?.status()).toBe(200);
  expect(new URL((await listRequest).url()).search).toBe('?enabled=1&category=preference');
  await expect(memoryRow(page, prefContent)).toHaveCount(1);
  await expect(memoryRow(page, keepContent)).toHaveCount(0);
  await expect(memoryRow(page, dropContent)).toHaveCount(0);
  const filtered = page.locator('#memoryRows tr');
  const filteredCount = await filtered.count();
  expect(filteredCount).toBeGreaterThan(0);
  for (let index = 0; index < filteredCount; index += 1) {
    await expect(filtered.nth(index).locator('td').nth(2)).toHaveText('preference');
    await expect(filtered.nth(index).locator('td').nth(5)).toHaveText('启用');
  }

  await page.locator('#memFilterEnabled').selectOption('');
  await page.locator('#memFilterCategory').selectOption('');
  await page.getByRole('button', { name: '查询' }).click();
  await expect(memoryRow(page, keepContent)).toHaveCount(1);
  await expect(memoryRow(page, dropContent)).toHaveCount(1);

  const hints = page.locator('#mergeHints');
  await expect(hints.locator('h3')).toContainText('💡 合并建议（');
  const hint = hints.locator('.merge-hint')
    .filter({ hasText: `F6-${RUN}` })
    .filter({ hasText: '龙井茶' })
    .first();
  await expect(hint).toBeVisible();
  const mergeRequest = page.waitForRequest(request =>
    request.method() === 'POST' && new URL(request.url()).pathname === '/api/memories/merge');
  dialogs.accept();
  await hint.getByRole('button', { name: '合并' }).click();
  const mergeBody = (await mergeRequest).postDataJSON() as {
    keep_id: number;
    merge_from_ids: number[];
  };
  expect(Number.isInteger(mergeBody.keep_id)).toBe(true);
  expect(mergeBody.merge_from_ids).toHaveLength(1);
  expect(mergeBody.merge_from_ids[0]).not.toBe(mergeBody.keep_id);
  expect(dialogs.seen[dialogs.seen.length - 1]).toBe(
    `确认合并？保留记忆 ${mergeBody.keep_id}，删除 1 条。`);
  await expect(page.locator('#toast')).toHaveText('已合并');
  await expect(hints.locator('.merge-hint')
    .filter({ hasText: `F6-${RUN}` })
    .filter({ hasText: '龙井茶' })).toHaveCount(0);
  await expect.poll(async () =>
    (await memoryRow(page, keepContent).count()) + (await memoryRow(page, dropContent).count()),
  ).toBe(1);

  await expect(memoryRow(page, prefContent)).toHaveCount(1);
  const patchRequest = page.waitForRequest(request =>
    request.method() === 'PATCH' && new URL(request.url()).pathname.startsWith('/api/memories/'));
  dialogs.accept(editedContent);
  await memoryRow(page, prefContent).locator('button[data-mem-edit]').click();
  const patch = await patchRequest;
  expect(new URL(patch.url()).pathname).toMatch(/^\/api\/memories\/\d+$/);
  expect(patch.postDataJSON()).toEqual({ content: editedContent });
  expect(dialogs.seen[dialogs.seen.length - 1]).toBe('编辑记忆内容：');
  await expect(page.locator('#toast')).toHaveText('已更新');
  await expect(memoryRow(page, editedContent)).toHaveCount(1);
  await expect(memoryRow(page, prefContent)).toHaveCount(0);

  const deleteRequest = page.waitForRequest(request =>
    request.method() === 'DELETE' && new URL(request.url()).pathname.startsWith('/api/memories/'));
  dialogs.accept();
  await memoryRow(page, editedContent).locator('button[data-mem-del]').click();
  const deleted = await deleteRequest;
  expect(new URL(deleted.url()).pathname).toMatch(/^\/api\/memories\/\d+$/);
  expect(dialogs.seen[dialogs.seen.length - 1]).toBe('确认删除该记忆？');
  await expect(page.locator('#toast')).toHaveText('已删除');
  await expect(memoryRow(page, editedContent)).toHaveCount(0);
});

test('F6 普通用户默认落在记忆管理且只看到本人记忆', async ({ page }) => {
  const dialogs = installDialogs(page);
  const adminSecret = `F6-${RUN} 管理员私有记忆`;
  const userContent = `F6-${RUN} 用户自己的记忆`;

  await login(page, 'admin', '/console');
  await seedMemory(page, adminSecret, 'context');
  await page.goto('/');
  await logout(page);

  await page.goto('/console');
  await expect(page.locator('#loginMask')).toHaveClass(/open/);
  await page.locator('#loginUser').fill(fixture.users.user);
  await page.locator('#loginPass').fill(fixture.password);
  await page.locator('#loginBtn').click();
  await expect(page.locator('#loginMask')).not.toHaveClass(/open/);
  await expect(page.locator('#userBadge')).toHaveText(fixture.users.user);
  await expect(page.locator('#view-memories')).toHaveClass(/active/);
  await expect(page.locator('#memoryApp table')).toBeVisible();
  await expect(page.locator('#memoryRows')).not.toContainText(adminSecret);
  await expect(page.locator('[data-admin-only]:visible')).toHaveCount(0);

  dialogs.accept(userContent);
  dialogs.accept('');
  await page.getByRole('button', { name: '新建记忆' }).click();
  await expect(page.locator('#toast')).toHaveText('已创建');
  const row = memoryRow(page, userContent);
  await expect(row).toHaveCount(1);
  await expect(row.locator('td').nth(1)).toHaveText(fixture.users.user);
  const rows = page.locator('#memoryRows tr');
  const count = await rows.count();
  expect(count).toBeGreaterThan(0);
  for (let index = 0; index < count; index += 1) {
    await expect(rows.nth(index).locator('td').nth(1)).toHaveText(fixture.users.user);
  }
  await expect(page.locator('#memoryRows')).not.toContainText(adminSecret);
});

test('F6 记忆列表 401 时回到登录遮罩并显示凭据失效文案', async ({ page }) => {
  await login(page, 'admin', '/console');
  await seedMemory(page, `F6-${RUN} 失效探针`, 'context');
  await openMemoryTab(page);
  await expect(memoryRow(page, `F6-${RUN} 失效探针`)).toHaveCount(1);

  await page.context().clearCookies();
  const denied = page.waitForResponse(response =>
    response.request().method() === 'GET'
    && new URL(response.url()).pathname === '/api/memories');
  await page.locator('#view-memories').getByRole('button', { name: '查询' })
    .evaluate((element) => (element as HTMLButtonElement).click());
  expect((await denied).status()).toBe(401);
  await expect(page.locator('#loginMask')).toHaveClass(/open/);
  await expect(page.locator('#loginErr')).toHaveText('凭据无效，请重新登录');
  expect((await page.locator('#toast').innerText()).trim()).toBe('');
});
