import { test, expect, login, ask } from './fixtures';
import { spawnSync } from 'node:child_process';

test('F2 真实 FastAPI 流式问答与 11 类事件契约', async ({ page }) => {
  const events: unknown[] = [];
  page.on('response', async response => {
    if (!response.url().endsWith('/api/chat') || response.request().method() !== 'POST') return;
    expect(response.headers()['content-type']).toContain('text/event-stream');
    const text = await response.text();
    for (const line of text.split(/\r?\n/)) {
      if (line.startsWith('data:')) events.push(JSON.parse(line.slice(5)));
    }
  });
  await login(page, 'user');
  await ask(page, '请用一句话回答：今天适合验收吗？');
  const reply = page.locator('.msg.assistant').last();
  await expect(reply).toContainText('当前运行在 **Mock 模式**');
  await expect(page.locator('#send')).toBeEnabled();
  const rendered = await reply.innerText();
  expect(rendered.split('当前运行在 **Mock 模式**').length - 1).toBe(1);
  expect(events.map(event => (event as { type: string }).type)).toEqual(
    expect.arrayContaining(['session', 'token', 'done']));

  const script = [
    'import json, sys',
    'from server.contracts.chat import CHAT_EVENT_MODELS, validate_event_json',
    'events = json.load(sys.stdin)',
    'validated = [validate_event_json(json.dumps(event)) for event in events]',
    'print(json.dumps({"valid": len(validated), "invalid": 0, "kinds": len(CHAT_EVENT_MODELS)}))',
  ].join('; ');
  const result = spawnSync('python', ['-c', script], {
    encoding: 'utf8', input: JSON.stringify(events),
  });
  expect(result.status, result.stderr || result.stdout).toBe(0);
  expect(JSON.parse(result.stdout)).toEqual({ valid: events.length, invalid: 0, kinds: 11 });

  await page.reload();
  const replayed = page.locator('.msg.assistant').last();
  await expect(replayed).toContainText('当前运行在 **Mock 模式**');
  expect(await replayed.innerText()).toBe(rendered);
});
