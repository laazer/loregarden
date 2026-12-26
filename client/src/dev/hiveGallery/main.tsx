// used-by: client/hive-gallery.html - the dev-only gallery's module entry; `vite build` builds index.html alone
import { LazyMotion, MotionConfig, domAnimation } from "motion/react";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import "../../index.css";
import { HiveGallery } from "./HiveGallery";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <LazyMotion features={domAnimation} strict>
      <MotionConfig reducedMotion="user">
        <HiveGallery />
      </MotionConfig>
    </LazyMotion>
  </StrictMode>,
);
