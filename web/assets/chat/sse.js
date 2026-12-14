// SSE 帧解析：将 data: JSON 行解析为事件对象（v0.68）
export async function* sseEvents(body) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop();
      for (const line of lines) {
        if (!line.startsWith('data: ')) continue;
        yield JSON.parse(line.slice(6));
      }
    }
  } finally {
    reader.releaseLock();
  }
}
