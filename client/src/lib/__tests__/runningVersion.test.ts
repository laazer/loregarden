import type { PartVersion, RunningVersion } from "../../api/versionApi";
import { clientStatus, pageCommit, serverStatus } from "../runningVersion";

const COMMIT = { sha: "495c59940d5f", short: "495c599", subject: "feat(inbox): review kit", committed_at: "" };

function version(server: Partial<PartVersion>, extra: Partial<RunningVersion> = {}): RunningVersion {
  return {
    main: COMMIT,
    main_error: "",
    server: { running: COMMIT, behind: 0, error: "", ...server },
    booted_at: "2026-12-02T13:30:52Z",
    client: null,
    follow: { state: "current", detail: "serving 495c599", at: "" },
    follow_error: "",
    ...extra,
  };
}

describe("the server's status", () => {
  it("is up to date when main has no server change since boot", () => {
    expect(serverStatus(version({ behind: 0 }))).toEqual({ tone: "ok", text: "Running main's server code" });
  });

  it("says a reload waits for runs in flight", () => {
    const status = serverStatus(
      version({ behind: 2 }, { follow: { state: "waiting_for_idle", detail: "3 runs", at: "" } }),
    );
    expect(status.tone).toBe("behind");
    expect(status.text).toBe("2 server changes on main not running yet: it reloads once the runs in flight finish");
  });

  it("names why a checkout that stopped following main is stuck", () => {
    const status = serverStatus(
      version({ behind: 1 }, { follow: { state: "refused", detail: "uncommitted server/app.py", at: "" } }),
    );
    expect(status.text).toContain("not following main (uncommitted server/app.py)");
  });

  it("says a server that does not follow main needs a manual reload", () => {
    expect(serverStatus(version({ behind: 1 }, { follow: null })).text).toContain("needs a manual reload");
  });

  it("reports an unknown build as unknown, never up to date", () => {
    const status = serverStatus(version({ running: null, behind: null, error: "could not read" }));
    expect(status).toEqual({ tone: "unknown", text: "Unknown: could not read" });
  });
});

describe("this page's status", () => {
  it("asks for a reload when client changes landed after the page loaded", () => {
    expect(clientStatus("495c599", { running: COMMIT, behind: 3, error: "" })).toEqual({
      tone: "behind",
      text: "3 client changes on main since this page loaded. Reload to pick them up.",
    });
  });

  it("is up to date with no client change since load", () => {
    expect(clientStatus("495c599", { running: COMMIT, behind: 0, error: "" }).tone).toBe("ok");
  });

  it("is unknown for a page served without a commit stamp", () => {
    expect(clientStatus("", null).tone).toBe("unknown");
  });

  it("is unknown when the server could not place the page's commit", () => {
    expect(clientStatus("495c599", { running: null, behind: null, error: "bad object" }).text).toBe(
      "Unknown: bad object",
    );
  });
});

it("reads the commit the page was served at", () => {
  const doc = document.implementation.createHTMLDocument("t");
  doc.head.innerHTML = '<meta name="loregarden-commit" content="495c59940d5f" />';
  expect(pageCommit(doc)).toBe("495c59940d5f");
  expect(pageCommit(document.implementation.createHTMLDocument("none"))).toBe("");
});
