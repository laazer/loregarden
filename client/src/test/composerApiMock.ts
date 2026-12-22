/** Stand-in for `api/composerApi` — the `@` path lookup. */
export const composerApi = {
  editorSearch: jest.fn().mockResolvedValue([]),
};
