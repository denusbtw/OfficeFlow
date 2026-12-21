import type { food as source } from "../en/food";

export const food: Record<keyof typeof source, string> = {
  "food.title": "Замовлення їжі",
  "food.orders": "Замовлення",
  "food.vendorsMenus": "Постачальники та меню",
  "food.myOrder": "Моє замовлення",
  "food.deadline": "Прийом замовлень до",
  "food.deliveryAt": "Час доставки",
  "food.allergenFilter": "Виключити алерген",
  "food.allergens": "Алергени",
  "food.dietary": "Дієтичні позначки",
  "food.addVendor": "Додати постачальника",
  "food.addMenuItem": "Додати позицію меню",
};
