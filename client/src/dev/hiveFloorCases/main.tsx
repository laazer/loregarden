// used-by: client/hive-floor-cases.html - the dev-only floor case page's module entry; `vite build` builds index.html alone
import { LazyMotion, MotionConfig, domAnimation } from "motion/react";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import "../../index.css";
import { HiveFloorCases } from "./HiveFloorCases";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <LazyMotion features={domAnimation} strict>
      <MotionConfig reducedMotion="user">
        <HiveFloorCases />
      </MotionConfig>
    </LazyMotion>
  </StrictMode>,
);
