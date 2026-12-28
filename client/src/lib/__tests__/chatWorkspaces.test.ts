import { GLOBAL_CHAT_SCOPE, initiativeChatScope } from "../chatScope";
import {
  createSlugsFor,
  globalSlugsForSelection,
  scopeForSelection,
  selectionForScope,
} from "../chatWorkspaces";

test.each([
  [["loregarden"], "loregarden", []],
  [["loregarden", "blobert"], GLOBAL_CHAT_SCOPE, ["loregarden", "blobert"]],
  [[], GLOBAL_CHAT_SCOPE, []],
])("picking %j opens the %s archive focused on %j", (slugs, scope, focus) => {
  expect(scopeForSelection(slugs)).toBe(scope);
  expect(globalSlugsForSelection(slugs)).toEqual(focus);
  // And reading it back gives the picker the same selection.
  expect(selectionForScope(scope, focus)).toEqual(slugs);
  expect(createSlugsFor(scope, focus)).toEqual(focus);
});

test("an initiative's scope, or none yet, is no list of workspaces", () => {
  expect(selectionForScope(initiativeChatScope("i1"), ["a", "b"])).toBeNull();
  expect(selectionForScope("", [])).toBeNull();
});

test("a workspace thread's create never carries a focus left over from a global pick", () => {
  expect(createSlugsFor("loregarden", ["a", "b"])).toEqual([]);
});
