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

test("release control is read from the authoritative v0.22 endpoint", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({
    context: { api_version: "v2", system_version: "0.22.0", read_only: false },
    quality: { state: "ok", codes: [] },
    state: "explicit_eligible",
    transition_sequence: 2,
    transition_artifact_id: "00000000-0000-0000-0000-000000000022",
    default_contract: "v0.21",
    maintenance_read_only: false,
    shadow_runtime_allowed: true,
    v021_research_creation_allowed: true,
    v022_explicit_creation_allowed: true,
  }), { status: 200, headers: { "Content-Type": "application/json" } }));

  const release = await api.releaseControl();

  expect(fetch).toHaveBeenCalledWith("/api/v2/release-control", expect.any(Object));
  expect(release.state).toBe("explicit_eligible");
  expect(release.default_contract).toBe("v0.21");
  expect(release.v022_explicit_creation_allowed).toBe(true);
});
