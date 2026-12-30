import { ApiError } from "../../api/http";
import { failureReason } from "../failureReason";
import { filteredEmptyTitle, type WorkItemFilters } from "../filteredEmptyTitle";

const NONE: WorkItemFilters = { search: "", types: [], states: [], blockedOn: [], workspaceName: null };

it.each<[Partial<WorkItemFilters>, string]>([
  [{ search: " zzz " }, "No work item matches “zzz”"],
  [{ search: "zzz", types: ["bug"], workspaceName: "Blobert" }, "No bug in Blobert matches “zzz”"],
  [{ types: ["capability"] }, "No capabilities"],
  [{ states: ["blocked"] }, "No work item is blocked"],
  [{ types: ["bug"], blockedOn: ["person"] }, "No bug is waiting on you"],
  [{ states: ["blocked"], blockedOn: ["agent"] }, "No work item matches these filters"],
  [{ types: ["bug", "task"] }, "No work item matches these filters"],
])("%j reads %s", (filters, sentence) => {
  expect(filteredEmptyTitle({ ...NONE, ...filters })).toBe(sentence);
});

it.each([
  [new TypeError("Failed to fetch"), "The server isn’t answering."],
  [new ApiError(404, "x"), "The server has no record of it."],
  [new ApiError(503, "x"), "The server isn’t ready yet."],
  [new ApiError(500, "x"), "The server hit an error."],
  [new ApiError(422, "x"), "The server refused the request."],
  [new Error("x"), "Something went wrong."],
  // A crash in the page is a TypeError too; it is not the server's silence.
  [new TypeError("Cannot read properties of undefined"), "Something went wrong."],
])("%s is told in a sentence", (error, sentence) => {
  expect(failureReason(error)).toBe(sentence);
});
