import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Shot } from "../ShotGallery";
import { ShotStrip } from "../ShotStrip";

const shots = (count: number): Shot[] =>
  Array.from({ length: count }, (_, i) => ({ src: `/captures/${i + 1}.png`, caption: `Shot ${i + 1}`, scene: "" }));

it("keeps a large set to one row and opens the gallery at the first shot left out", async () => {
  const user = userEvent.setup();
  render(<ShotStrip shots={shots(34)} />);

  expect(screen.getAllByRole("listitem")).toHaveLength(5);
  await user.click(screen.getByRole("button", { name: "View 30 more screenshots" }));
  expect(screen.getByRole("dialog")).toHaveAccessibleName("Screenshot 5 of 34");
});

it("draws every shot, and no count, when they all fit", () => {
  render(<ShotStrip shots={shots(5)} />);

  expect(screen.getAllByRole("button", { name: /^View larger/ })).toHaveLength(5);
  expect(screen.queryByRole("button", { name: /more screenshots/ })).toBeNull();
});

it("names a file that did not load and still opens the gallery on it", async () => {
  const user = userEvent.setup();
  const { container } = render(<ShotStrip shots={shots(2)} />);
  const image = container.querySelector("img");
  if (!image) throw new Error("the strip drew no image");
  fireEvent.error(image);

  await user.click(screen.getByRole("button", { name: "Did not load: Shot 1" }));
  expect(within(screen.getByRole("dialog")).getByRole("img", { name: "Shot 1" })).toBeInTheDocument();
});
