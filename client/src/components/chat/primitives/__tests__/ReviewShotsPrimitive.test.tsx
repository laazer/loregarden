import { render, screen } from "@testing-library/react";

import { ReviewShotsPrimitive } from "../ReviewShotsPrimitive";
import type { ReviewShotsPart } from "../types";

const CHAT = "6303545d-7d63-4a62-a376-71aac3d473c4";
const TICKET = "1ea947ed-5a75-4e26-82f9-6d79c680e720";
const CAPTURE = "9325d8f1ddf8464b9d645b2e8fc82569.png";
const ERROR_LINE = /These screenshots cannot be shown/;

function part(owners: Partial<ReviewShotsPart>): ReviewShotsPart {
  return {
    primitive: "review_shots",
    shots: [{ capture_id: CAPTURE, caption: "Needs you on the right" }],
    ...owners,
  };
}

test("a chat-stored capture renders as an image from its thread's store, with its caption", () => {
  const { container } = render(<ReviewShotsPrimitive part={part({ chat_session_id: CHAT })} />);
  const img = container.querySelector("img");
  expect(img?.getAttribute("src")).toMatch(
    new RegExp(`/api/baxter-chat/threads/${CHAT}/captures/${CAPTURE.replace(".", "\\.")}$`),
  );
  expect(screen.getAllByText("Needs you on the right").length).toBeGreaterThan(0);
  expect(screen.queryByText(ERROR_LINE)).toBeNull();
});

test("a ticket's capture still renders from the review store", () => {
  const { container } = render(<ReviewShotsPrimitive part={part({ ticket_id: TICKET })} />);
  expect(container.querySelector("img")?.getAttribute("src")).toMatch(
    new RegExp(`/api/review/captures/${TICKET}/`),
  );
});

test.each([
  ["no owner", {}],
  ["both owners", { ticket_id: TICKET, chat_session_id: CHAT }],
  ["a traversal for a chat id", { chat_session_id: "../../etc" }],
])("%s shows the error line and no image", (_label, owners) => {
  const { container } = render(<ReviewShotsPrimitive part={part(owners)} />);
  expect(screen.getByText(ERROR_LINE)).toBeTruthy();
  expect(container.querySelector("img")).toBeNull();
});

test("a capture id that is not a stored one shows the error line", () => {
  const bad = { ...part({ chat_session_id: CHAT }), shots: [{ capture_id: "../x.png" }] };
  render(<ReviewShotsPrimitive part={bad} />);
  expect(screen.getByText(ERROR_LINE)).toBeTruthy();
});
