import "@testing-library/jest-dom";
import { configure } from "@testing-library/react";
import { TextDecoder, TextEncoder } from "node:util";

import { __resetHiveClocksForTest } from "../components/dashboard/hive/HiveClock";
import { __resetSheetSizesForTest } from "../lib/hive/spriteBundle/sheetSize";

Object.defineProperty(globalThis, "TextEncoder", { value: TextEncoder });
Object.defineProperty(globalThis, "TextDecoder", { value: TextDecoder });

// waitFor/findBy give up after 1 s by default. Under a loaded pre-push (0.4 of
// 2 granted cpus) BaxterChatPage's handoff test was still drawing its loading
// state at 1 s and failed a push whose diff it cannot import, while passing
// twice on the same tree in 3-4 min runs. Same reasoning as testTimeout in
// jest.config.cjs: four tests had already raised it by hand (4000, 10_000).
// A condition that never becomes true still fails, 4 s later.
configure({ asyncUtilTimeout: 5_000 });

// The sprite-sheet size cache is module-level by design — fifteen bodies on one
// sheet is one decode, not fifteen (lg-hive-office-2783, plan decision 5). That
// makes it state a suite carries between cases: a probe left in flight by one
// case is handed to the next, which is how a deliberately-failing probe never
// fails. Cleared here rather than in each suite, because the hazard is the
// cache's, not any one test's.
// The Hive scene timelines are module-level for the same kind of reason, and carry the
// same hazard. A timeline and its motion ledger are keyed by `timelineKey` and outlive
// the provider that reads them, so that leaving the Machine page mid-walk and coming
// back resumes the walk (lg-hive-office-3540, criterion 11). Across two TESTS that is a
// second case inheriting the first's scene time and its ledger of bodies.
afterEach(() => {
  __resetSheetSizesForTest();
  __resetHiveClocksForTest();
});
