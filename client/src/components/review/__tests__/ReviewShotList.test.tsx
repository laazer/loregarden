import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ReviewShotList } from "../ReviewShotList";
import type { Shot } from "../ShotGallery";

/** The live queue's largest pending gate carries 34. */
const SHOTS: Shot[] = Array.from({ length: 34 }, (_, i) => ({
  src: `/captures/${i + 1}.png`,
  caption: `Shot ${i + 1}`,
  scene: "",
}));

const gallery = () => screen.getByRole("dialog");
const pictured = () => within(gallery()).getByRole("img", { name: /^Shot / });

it("steps with the arrow keys, wrapping at both ends, and jumps from the filmstrip", async () => {
  const user = userEvent.setup();
  render(<ReviewShotList shots={SHOTS} />);
  await user.click(screen.getByRole("button", { name: "View larger: Shot 1" }));

  await user.keyboard("{ArrowLeft}");
  expect(gallery()).toHaveAccessibleName("Screenshot 34 of 34");
  await user.keyboard("{ArrowRight}{ArrowRight}");
  expect(gallery()).toHaveAccessibleName("Screenshot 2 of 34");
  await user.click(within(gallery()).getByRole("button", { name: "Show screenshot 20: Shot 20" }));
  expect(pictured()).toHaveAttribute("src", "/captures/20.png");
  await user.click(within(gallery()).getByRole("button", { name: "Next screenshot" }));
  expect(pictured()).toHaveAttribute("src", "/captures/21.png");
});

it("closes on Escape and hands focus back to the thumbnail that opened it", async () => {
  const user = userEvent.setup();
  render(<ReviewShotList shots={SHOTS} />);
  const thumbnail = screen.getByRole("button", { name: "View larger: Shot 3" });
  await user.click(thumbnail);
  await user.keyboard("{Escape}");

  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(thumbnail).toHaveFocus();
});

it("leaves the arrow keys to a picture being panned at actual size", async () => {
  const user = userEvent.setup();
  render(<ReviewShotList shots={SHOTS} />);
  await user.click(screen.getByRole("button", { name: "View larger: Shot 1" }));
  await user.click(within(gallery()).getByRole("button", { name: "Actual size" }));
  within(gallery()).getByRole("group", { name: "Screenshot" }).focus();
  await user.keyboard("{ArrowRight}");

  expect(gallery()).toHaveAccessibleName("Screenshot 1 of 34");
});

it("keeps the picture in view when a newer capture joins the set", async () => {
  const user = userEvent.setup();
  const { rerender } = render(<ReviewShotList shots={SHOTS} />);
  await user.click(screen.getByRole("button", { name: "View larger: Shot 2" }));
  rerender(<ReviewShotList shots={[{ src: "/captures/new.png", caption: "Newest", scene: "" }, ...SHOTS]} />);

  expect(pictured()).toHaveAttribute("src", "/captures/2.png");
  expect(gallery()).toHaveAccessibleName("Screenshot 3 of 35");
});

it("says a file did not load without losing the way to the next one", async () => {
  const user = userEvent.setup();
  render(<ReviewShotList shots={SHOTS} />);
  await user.click(screen.getByRole("button", { name: "View larger: Shot 1" }));
  fireEvent.error(pictured());

  expect(within(gallery()).getByRole("status")).toHaveTextContent(/did not load/);
  await user.click(within(gallery()).getByRole("button", { name: "Next screenshot" }));
  expect(pictured()).toHaveAttribute("src", "/captures/2.png");
});

it("has nothing to step through for a single shot", async () => {
  const user = userEvent.setup();
  render(<ReviewShotList shots={SHOTS.slice(0, 1)} />);
  await user.click(screen.getByRole("button", { name: "View larger: Shot 1" }));

  expect(within(gallery()).queryByRole("button", { name: "Next screenshot" })).toBeNull();
  expect(within(gallery()).queryByRole("list")).toBeNull();
});
