import type { StudioAgentVersion } from "../../api/types";
import { addedTools, versionReason } from "../promptVersions";

function version(extra: Partial<StudioAgentVersion>): StudioAgentVersion {
  return {
    version: 2,
    created_by: "migration",
    change_note: "",
    created_at: "2026-11-08T10:00:00",
    by_person: false,
    change: "prompt",
    changed_settings: [],
    added_tools: [],
    ...extra,
  };
}

describe("why a version was saved", () => {
  it.each([
    ["20261108_gatekeeper_rejects_on_criteria: role body refreshed from seed (## Verdict)", "Gatekeeper rejects on criteria"],
    ["20261021_tickets_block_kind_in_roles: `tickets` blocks", "`tickets` blocks"],
    ["Dedupe: the prompt was stored three times", "Dedupe: the prompt was stored three times"],
    ["", "No reason given"],
  ])("reads %j as %j", (change_note, reason) => {
    expect(versionReason(version({ change_note }))).toBe(reason);
  });

  it("names the settings when nobody wrote why", () => {
    const changed_settings = ["name", "timeout", "default_model"];
    expect(versionReason(version({ change: "settings", changed_settings }))).toBe("Changed name, timeout and model");
  });
});

it("names the first added tool and counts the rest", () => {
  expect(addedTools(version({ added_tools: ["loregarden_search_memory", "a", "b"] }))).toBe("+ search memory and 2 more");
});
