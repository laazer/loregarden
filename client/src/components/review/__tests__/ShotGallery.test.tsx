import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ShotGallery, type Shot } from "../ShotGallery";

const SHOTS: Shot[] = [
  { src: "/captures/1.png", caption: "Marker pulse, mid-swing", scene: "scenes/levels/latch_3d.tscn" },
  { src: "/captures/2.png", caption: "", scene: "" },
];

function open(activeSrc: string) {
  const onClose = jest.fn();
  render(<ShotGallery shots={SHOTS} activeSrc={activeSrc} onSelect={() => {}} onClose={onClose} />);
  return onClose;
}

describe("the caption, which scrolls when it is long", () => {
  it("is a tab stop between the picture's Next button and the filmstrip", async () => {
    const user = userEvent.setup();
    open("/captures/1.png");
    const caption = screen.getByRole("group", { name: "Caption" });
    expect(caption).toHaveTextContent("Marker pulse, mid-swing");

    screen.getByRole("button", { name: "Next screenshot" }).focus();
    await user.tab();
    expect(caption).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("button", { name: "Show screenshot 1: Marker pulse, mid-swing" })).toHaveFocus();
  });

  it("is no tab stop when the agent wrote none, and says so", () => {
    open("/captures/2.png");

    expect(screen.queryByRole("group", { name: "Caption" })).toBeNull();
    expect(screen.getByText("No caption was given.")).toBeInTheDocument();
  });

  it("leaves Escape to the gallery", async () => {
    const user = userEvent.setup();
    const onClose = open("/captures/1.png");
    screen.getByRole("group", { name: "Caption" }).focus();
    await user.keyboard("{Escape}");

    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

it("names the scene a capture shows", () => {
  open("/captures/1.png");
  expect(screen.getByText("latch_3d")).toBeInTheDocument();
});
