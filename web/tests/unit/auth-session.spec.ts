import { beforeEach, describe, expect, it, vi } from "vitest";
import { auth, authHdr } from "../../assets/chat/auth.js";
import { normalizeSessionId } from "../../assets/chat/sessions.js";

describe("legacy auth and session characterization", () => {
  beforeEach(() => {
    auth.apiKey = "";
    vi.stubGlobal("location", { origin: "http://127.0.0.1:7100" });
  });

  it("keeps CSRF and optional Bearer headers without storing credentials", () => {
    expect(authHdr({ "Content-Type": "application/json" })).toEqual({
      "Content-Type": "application/json",
      "X-Requested-With": "XMLHttpRequest",
    });
    auth.apiKey = "pak-test-placeholder";
    expect(authHdr()).toEqual({
      Authorization: "Bearer pak-test-placeholder",
      "X-Requested-With": "XMLHttpRequest",
    });
  });

  it("normalizes IDs, links and query forms", () => {
    expect(normalizeSessionId("s-1")).toBe("s-1");
    expect(normalizeSessionId("/?session=s-2")).toBe("s-2");
    expect(normalizeSessionId(
      "http://127.0.0.1:7100/?session_id=s-3#history")).toBe("s-3");
    expect(normalizeSessionId("/sessions/s-4?full=1")).toBe("s-4");
    expect(normalizeSessionId("")).toBe("");
  });
});
