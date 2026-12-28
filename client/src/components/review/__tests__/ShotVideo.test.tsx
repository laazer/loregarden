import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ShotStrip } from "../ShotStrip";

const WIN = { src: "/captures/win.mp4", caption: "Bot wins seed 777", scene: "" };
const STILL = { src: "/captures/1.png", caption: "Marker pulse", scene: "" };
const gallery = () => screen.getByRole("dialog");

async function openWin() {
  const user = userEvent.setup();
  render(<ShotStrip shots={[WIN, STILL]} />);
  await user.click(screen.getByRole("button", { name: "Play: Bot wins seed 777" }));
  return user;
}

it("plays a video in the gallery, with controls and no picture-only button", async () => {
  await openWin();

  expect(gallery()).toHaveAccessibleName("Video 1 of 2");
  const player = within(gallery()).getByLabelText("Bot wins seed 777", { selector: "video" });
  expect(player).toHaveAttribute("src", "/captures/win.mp4");
  expect(player).toHaveAttribute("controls");
  expect(within(gallery()).queryByRole("button", { name: "Actual size" })).toBeNull();
});

it("leaves the arrow keys to a focused video, and steps with them from anywhere else", async () => {
  await openWin();
  const player = within(gallery()).getByLabelText("Bot wins seed 777", { selector: "video" });

  fireEvent.keyDown(player, { key: "ArrowRight" });
  expect(gallery()).toHaveAccessibleName("Video 1 of 2");
  fireEvent.keyDown(gallery(), { key: "ArrowRight" });
  expect(gallery()).toHaveAccessibleName("Screenshot 2 of 2");
});

it("says a video's file did not load, and offers another try", async () => {
  await openWin();
  fireEvent.error(within(gallery()).getByLabelText("Bot wins seed 777", { selector: "video" }));

  expect(within(gallery()).getByRole("status")).toHaveTextContent("The video’s file did not load");
  expect(within(gallery()).getByRole("button", { name: "Try again" })).toBeInTheDocument();
});
