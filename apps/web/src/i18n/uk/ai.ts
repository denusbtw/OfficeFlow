import type { ai as source } from "../en/ai";

export const ai: Record<keyof typeof source, string> = {
  "ai.title": "AI-асистент",
  "ai.newChat": "Нова розмова",
  "ai.placeholder": "Запитайте про правила компанії або попросіть спланувати подію…",
  "ai.send": "Надіслати",
  "ai.thinking": "Працюю…",
  "ai.sources": "Джерела",
  "ai.review": "Перевірте запропоновану операцію",
  "ai.testModel": "Тестовий режим: відповіді дає детермінована тестова реалізація, а не мовна модель.",
  "ai.unavailable": "AI-сервіс зараз недоступний.",
  "ai.cancelRun": "Скасувати запуск",
  "ai.reindex": "Переіндексувати застарілі документи",
};
