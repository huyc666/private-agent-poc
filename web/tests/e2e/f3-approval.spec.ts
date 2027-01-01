import { test, expect, fixture, login, ask, watchContext } from './fixtures';

test('F3 危险操作职责分离、批准执行与拒绝恢复（Mock 同步结算）', async ({ page, browser, monitor }) => {
  await login(page, 'admin');
  await ask(page, '创建一个用于浏览器验收的领域包。');
  const card = page.locator('.approval-card').last();
  await expect(card).toBeVisible();
  await expect(card.locator('.detail').first()).toContainText('create_pack');
  const sessionId = await page.evaluate(() => localStorage.getItem('poc_session'));
  expect(sessionId).toBeTruthy();
  const approval = await page.evaluate(async () => {
    const response = await fetch('/api/approvals?limit=50', {
      headers: { 'X-Requested-With': 'XMLHttpRequest' },
    });
    return (await response.json()).approvals.find(
      (row: { status: string; tool: string; session_id: string }) =>
        row.status === 'pending' && row.tool === 'create_pack'
        && row.session_id === localStorage.getItem('poc_session'));
  });
  expect(approval.aid).toMatch(/^[0-9a-f]{12}$/);

  const selfApprove = page.waitForResponse(response =>
    response.url().endsWith('/api/approve') && response.request().method() === 'POST');
  await card.locator('.approve-btn').click();
  expect((await selfApprove).status()).toBe(403);
  await expect(card.locator('.approval-status')).toContainText('无权限决议');
  expect((await page.request.get(`/api/approvals?limit=50`).then(r => r.json()))
    .approvals.find((row: { aid: string }) => row.aid === approval.aid).status).toBe('pending');

  const approverContext = await browser.newContext({ baseURL: new URL(page.url()).origin });
  watchContext(approverContext, monitor);
  const approverPage = await approverContext.newPage();
  await login(approverPage, 'approver', '/console');
  await expect(approverPage.locator('#view-approvals')).toHaveClass(/active/);
  const row = approverPage.locator('#approvalRows tr').filter({ hasText: approval.aid });
  await expect(row).toBeVisible();
  await row.locator('[data-approve="0"]').click();
  await expect(row).toContainText('已拒绝');
  await expect(row.locator('[data-approve="0"]')).toHaveCount(0);

  await expect.poll(async () => {
    const data = await approverPage.request.get('/api/approvals?limit=50').then(r => r.json());
    return data.approvals.find((row: { aid: string }) => row.aid === approval.aid);
  }).toMatchObject({ status: 'rejected', decided_by: fixture.users.approver });
  await ask(page, '再创建一个用于批准验收的领域包。');
  await expect(page.locator('.approval-card')).toHaveCount(2);
  const second = page.locator('.approval-card').last();
  await expect(second).toBeVisible();
  let pendingAid = '';
  await expect.poll(async () => {
    const pending = await page.evaluate(async () => {
      const response = await fetch('/api/approvals?limit=50', {
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
      });
      return (await response.json()).approvals.find(
        (row: { status: string; tool: string; session_id: string }) =>
          row.status === 'pending' && row.tool === 'create_pack'
          && row.session_id === localStorage.getItem('poc_session'));
    }) as { aid: string } | undefined;
    pendingAid = pending?.aid ?? '';
    return pendingAid;
  }, { timeout: 15_000 }).toMatch(/^[0-9a-f]{12}$/);
  expect(pendingAid).not.toBe(approval.aid);
  const approvalResponse = await approverPage.request.post('/api/approve', {
    headers: { 'X-Requested-With': 'XMLHttpRequest' },
    data: { approval_id: pendingAid, approve: true },
  });
  expect(approvalResponse.status()).toBe(200);
  await expect.poll(async () => {
    const data = await approverPage.request.get('/api/approvals?limit=50').then(r => r.json());
    return data.approvals.find((row: { aid: string }) => row.aid === pendingAid);
  }).toMatchObject({ status: 'approved', resume_state: 'done', decided_by: fixture.users.approver });
  await expect(page.locator('.msg.assistant').last()).toContainText('审批已通过');
  await expect(page.locator('.msg.assistant').last()).toContainText('office-ops');
  await approverContext.close();
});
