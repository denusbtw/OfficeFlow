import { FoodList, FoodSessionPage, FoodVendors } from "../pages";
import type { AppRoute } from "./types";

export const foodRoutes: AppRoute[] = [
  { path: "/food", element: <FoodList />, title: "nav.food", module: "food", nav: { label: "nav.food" } },
  { path: "/food/vendors", element: <FoodVendors />, title: "food.vendorsMenus", module: "food" },
  { path: "/food/:id", element: <FoodSessionPage />, title: "page.foodSession", module: "food" },
];
