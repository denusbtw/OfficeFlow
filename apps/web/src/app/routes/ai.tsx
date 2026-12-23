import { Assistant } from "../../pages/ai/Assistant";
import type { AppRoute } from "./types";

export const aiRoutes: AppRoute[] = [
  { path: "/assistant", element: <Assistant />, title: "nav.ai", nav: { label: "nav.ai" } },
];
