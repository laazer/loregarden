import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { isInitiativeDrivePath } from "../../../lib/appNavigation";
import { useTicketRefStore } from "../../../state/ticketRefStore";
import { InitiativeViewSwitch } from "../InitiativeViewSwitch";

const UUID = "6402cb6c-1d41-459f-af5e-8ad1c4dab5fb";

describe("InitiativeViewSwitch", () => {
  beforeEach(() =>
    useTicketRefStore.setState({ uuidByRef: { "init-x-1": UUID }, refByUuid: { [UUID]: "init-x-1" } }),
  );
  afterEach(() => useTicketRefStore.setState({ uuidByRef: {}, refByUuid: {} }));

  it("links Plan and Baxter by the shareable id and marks the current one", () => {
    render(
      <MemoryRouter>
        <InitiativeViewSwitch initiativeId={UUID} current="drive" />
      </MemoryRouter>,
    );

    expect(screen.getByRole("link", { name: "Plan" })).toHaveAttribute("href", "/initiatives/init-x-1");
    const drive = screen.getByRole("link", { name: "Baxter" });
    expect(drive).toHaveAttribute("href", "/initiatives/init-x-1/drive");
    expect(drive).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Plan" })).not.toHaveAttribute("aria-current");
  });
});

describe("isInitiativeDrivePath", () => {
  it.each([
    ["/initiatives/init-x-1/drive", true],
    ["/initiatives/init-x-1/drive/", true],
    ["/initiatives/init-x-1/drive/0b6e-sess", true],
    ["/initiatives/init-x-1/drive/0b6e-sess/extra", false],
    ["/initiatives/init-x-1", false],
    ["/initiatives/suggest", false],
    ["/chat", false],
  ])("%s → %s", (path, expected) => {
    expect(isInitiativeDrivePath(path)).toBe(expected);
  });
});
