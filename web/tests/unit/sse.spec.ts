import { describe, expect, it } from "vitest";
import { sseEvents } from "../../ui/sse.js";

function bytes(value: string): Uint8Array {
  return new TextEncoder().encode(value);
}

function streamOf(chunks: Uint8Array[]): ReadableStream<Uint8Array> {
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(chunk);
      controller.close();
    },
  });
}

async function collect(body: ReadableStream<Uint8Array>) {
  const events = [];
  for await (const event of sseEvents(body)) events.push(event);
  return events;
}

describe("legacy SSE characterization", () => {
  it("decodes split UTF-8, CRLF and several events", async () => {
    const encoded = bytes(
      'event: message\r\ndata: {"type":"token","content":"你好"}\r\n\r\n'
      + 'data: {"type":"done","run":null}\r\n\r\n');
    const split = encoded.slice(18, 23);
    const stream = streamOf([encoded.slice(0, 18), split, encoded.slice(23)]);
    await expect(collect(stream)).resolves.toEqual([
      { type: "token", content: "你好" },
      { type: "done", run: null },
    ]);
    expect(stream.locked).toBe(false);
  });

  it("ignores comments, event lines and non-data input", async () => {
    const stream = streamOf([
      bytes(': keepalive\n\nevent: message\nnot-data: {"type":"token"}\n'
        + 'data: {"type":"session","session_id":"s-1"}\n\n'),
    ]);
    await expect(collect(stream)).resolves.toEqual([
      { type: "session", session_id: "s-1" },
    ]);
  });

  it("preserves legacy malformed-JSON rejection and lock cleanup", async () => {
    const stream = streamOf([
      bytes('data: {"type":"token","content":"before"}\n\n'
        + 'data: {broken}\n\ndata: {"type":"token","content":"after"}\n\n'),
    ]);
    await expect(collect(stream)).rejects.toThrow(SyntaxError);
    expect(stream.locked).toBe(false);
  });

  it("rejects blank data payloads like the legacy parser", async () => {
    const stream = streamOf([bytes("data: \n\n")]);
    await expect(collect(stream)).rejects.toThrow(SyntaxError);
    expect(stream.locked).toBe(false);
  });
});
