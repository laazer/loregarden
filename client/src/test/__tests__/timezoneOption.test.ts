/**
 * The test environment's `timezone` option (slowTestEnvironment.cjs): a file
 * names the zone it must run in, and a name the runtime does not know fails
 * the file rather than running it silently in the machine's zone.
 */

interface TimezoneModule {
  requestedTimezone: (options: Record<string, unknown> | undefined) => string | null;
}

// require: a CommonJS jest environment, not an app module with types.
const environment = require("../slowTestEnvironment.cjs") as TimezoneModule;

it("is null when the file asks for no zone", () => {
  expect(environment.requestedTimezone(undefined)).toBeNull();
  expect(environment.requestedTimezone({})).toBeNull();
});

it("returns a zone the runtime knows", () => {
  expect(environment.requestedTimezone({ timezone: "America/Los_Angeles" })).toBe(
    "America/Los_Angeles",
  );
});

it.each([[""], ["  "], [42]])("refuses %p, which names no zone", (timezone) => {
  expect(() => environment.requestedTimezone({ timezone })).toThrow(/must be a zone name/);
});

it("refuses a zone the runtime does not know, rather than running as UTC", () => {
  expect(() => environment.requestedTimezone({ timezone: "America/Atlantis" })).toThrow(
    /not a time zone this runtime knows/,
  );
});
