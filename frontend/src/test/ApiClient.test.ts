import { beforeEach, expect, test, vi } from "vitest";

import { api } from "../api/client";

beforeEach(() => {
  vi.restoreAllMocks();
});

test("mutation actor claims come from the trusted session and are cached", async () => {
  const requests: Array<{ url: string; body: Record<string, unknown> | null }> = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    requests.push({
      url,
      body: init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : null,
    });
    if (url.endsWith("/api/v2/session")) {
      return new Response(JSON.stringify({
        context: { api_version: "v2", system_version: "0.22.0", read_only: false },
        quality: { state: "ok", codes: [] },
        actor_key: "trusted-researcher",
        roles: ["researcher"],
        authentication_source: "test",
      }), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    return new Response(JSON.stringify({}), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });

  await api.applyGraphDraftEvent("draft-1", {
    expectedRevision: 1,
    eventType: "select_feature_occurrence",
    event: { feature_key: "feature-1", stage_no: 3 },
  });
  await api.submitWorkspaceSuite(1);

  expect(requests.filter(({ url }) => url.endsWith("/api/v2/session"))).toHaveLength(1);
  expect(requests.find(({ url }) => url.endsWith("/events"))?.body?.actor_key)
    .toBe("trusted-researcher");
  expect(requests.find(({ url }) => url.endsWith("/workspace/suites"))?.body?.researcher_id)
    .toBe("trusted-researcher");
});
