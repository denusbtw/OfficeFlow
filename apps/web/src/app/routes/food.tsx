import { FoodList, FoodSessionPage } from "../../pages/food/Food";
import type { AppRoute } from "./types";

export const foodRoutes: AppRoute[] = [
  { path: "/food", element: <FoodList />, title: "nav.food", module: "food", nav: { label: "nav.food" } },
  { path: "/food/:id", element: <FoodSessionPage />, title: "page.foodSession", module: "food" },
];
