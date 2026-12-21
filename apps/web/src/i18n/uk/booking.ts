import type { booking as source } from "../en/booking";

export const booking: Record<keyof typeof source, string> = {
  "resources.title": "Ресурси",
  "resources.findAndBook": "Пошук і бронювання",
  "resources.map": "Карта офісу",
  "resources.catalog": "Каталог",
  "resources.book": "Забронювати",
  "resources.free": "Вільно",
  "resources.busy": "Зайнято",
  "resources.inactive": "Неактивний",
  "resources.myBookings": "Мої бронювання",
  "resources.maintenanceBlock": "Технічне блокування",
  "resources.checkIn": "Підтвердити прибуття",
  "resources.retrySync": "Повторити синхронізацію",
  "resources.typeRoom": "Кімната",
  "resources.typeWorkstation": "Робоче місце",
  "resources.typeParking": "Паркомісце",
  "resources.typeEquipment": "Обладнання",
  "resources.typeCustom": "Інший тип",
  "resources.typeOther": "Інше",
};
