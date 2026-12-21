import type { finance as source } from "../en/finance";

export const finance: Record<keyof typeof source, string> = {
  "finance.title": "Фінанси",
  "finance.requests": "Запити на витрати",
  "finance.myRequests": "Мої запити",
  "finance.allRequests": "Усі запити",
  "finance.inbox": "На погодження",
  "finance.budgets": "Бюджети",
  "finance.variance": "Відхилення та експорт",
  "finance.tax": "Податковий калькулятор",
  "finance.settings": "Налаштування та політики",
  "finance.new": "Новий запит",
  "finance.editDraft": "Редагувати чернетку",
  "finance.newBudget": "Новий бюджет",
  "finance.adjustment": "Додати коригування / повернення",
  "finance.conflictNotice": "Цей запит було змінено в іншому вікні під час редагування. Завантажте актуальні дані перед збереженням.",
  "finance.taxVerified": "Перевірене юридичне правило",
  "finance.taxUnverified": "Неперевірене правило",
  "finance.taxDisclaimer": "Неперевірене податкове правило: лише для внутрішнього планування. Проконсультуйтеся з бухгалтером перед офіційною подачею звітності.",
};
