// Account self-service and files (audit CO-11, EV-12, EV-13, FD-10, FE-08): a manager works in
// Ukrainian, changes the password, imports a menu from a spreadsheet file and closes an event.
import { expect, test } from "@playwright/test";
import { Org, browserAs, daysFromNow, eventually, items, pageErrors, PASSWORD } from "../lib/world";

const NEW_PASSWORD = "a brand new passphrase";

test("L: language, password, menu import and event archive", async ({ browser, playwright, baseURL }) => {
  const org = await Org.create("Account");
  await org.department("Office");
  const om = await org.add("om", "Oleh Office", [{ role: "office_manager" }], "Office");
  const { context, page } = await browserAs(browser, om);

  await test.step("the language picked in the browser is the language of notifications", async () => {
    await page.goto("/account");
    await page.locator("#main").getByLabel("Language").selectOption("uk");
    await expect(page.getByRole("heading", { name: "Обліковий запис" })).toBeVisible();
    const ev = await org.owner.post("events", { title: "Нарада", category: "meeting", capabilities: ["rsvp"], starts_at: daysFromNow(3, 10).toISOString(), ends_at: daysFromNow(3, 11).toISOString(), visibility: "ORGANIZATION" });
    await org.owner.post(`events/${ev.id}/invitations`, { user_ids: [om.userId] });
    await org.owner.post(`events/${ev.id}/publish`);
    const got = await eventually(async () => items(await om.get("notifications")), (n) => n.length > 0, 60_000, "notification");
    expect(got[0].title).toBe("Подію опубліковано: Нарада");
  });

  await test.step("a new password ends the other session and keeps this one", async () => {
    await page.getByLabel("Поточний пароль").fill(PASSWORD);
    await page.getByLabel("Новий пароль", { exact: true }).fill(NEW_PASSWORD);
    await page.getByLabel("Повторіть новий пароль").fill(NEW_PASSWORD);
    await page.getByRole("button", { name: "Змінити пароль" }).click();
    await expect(page.getByText("Пароль змінено")).toBeVisible();
    expect((await om.call("GET", "auth/me")).status).toBe(401);
    const fresh = await playwright.request.newContext({ baseURL });
    expect((await fresh.post("/api/v1/auth/login", { data: { email: om.email, password: PASSWORD } })).status()).toBe(401);
    expect((await fresh.post("/api/v1/auth/login", { data: { email: om.email, password: NEW_PASSWORD } })).status()).toBe(200);
    await fresh.dispose();
  });

  await test.step("a menu file is checked, then imported", async () => {
    await org.owner.post("food/vendors", { name: "Їдальня", kind: "CAFETERIA", currency: "UAH", min_order_minor: 0, delivery_fee_minor: 0 });
    await page.goto("/food/vendors");
    await page.getByRole("button", { name: "Меню", exact: true }).click();
    await page.getByRole("button", { name: "Імпорт CSV" }).click();
    const dialog = page.getByRole("dialog");
    const file = (text: string) => ({ name: "menu.csv", mimeType: "text/csv", buffer: Buffer.from(text, "utf8") });
    await dialog.getByLabel("Файл CSV").setInputFiles(file("name;price\nБорщ;85,50\nХліб;багато\n"));
    await dialog.getByRole("button", { name: "Перевірити файл" }).click();
    await expect(dialog.getByRole("alert")).toContainText("Рядок 3");
    await dialog.getByLabel("Файл CSV").setInputFiles(file("name;price\nБорщ;85,50\nХліб;5\n"));
    await dialog.getByRole("button", { name: "Перевірити файл" }).click();
    await dialog.getByRole("button", { name: "Імпортувати" }).click();
    await expect(page.getByRole("cell", { name: "Борщ" })).toBeVisible();
    await expect(page.getByRole("cell", { name: /85,50/ })).toBeVisible();
  });

  await test.step("a cancelled event goes to the archive and comes back", async () => {
    const ev = await org.owner.post("events", { title: "Стара подія", category: "meeting", capabilities: [], starts_at: daysFromNow(2, 10).toISOString(), ends_at: daysFromNow(2, 11).toISOString(), visibility: "ORGANIZATION" });
    await org.owner.post(`events/${ev.id}/cancel`);
    const owner = await browserAs(browser, org.owner);
    await owner.page.goto(`/events/${ev.id}`);
    await owner.page.getByRole("button", { name: "Archive" }).click();
    await expect(owner.page.getByRole("button", { name: "Restore from archive" })).toBeVisible();
    await owner.page.goto("/events");
    await expect(owner.page.getByRole("link", { name: "Нарада" })).toBeVisible();
    await expect(owner.page.getByRole("link", { name: "Стара подія" })).toHaveCount(0);
    await owner.page.getByLabel("Archive").check();
    await expect(owner.page.getByRole("link", { name: "Стара подія" })).toBeVisible();
    expect(pageErrors(owner.page)).toEqual([]);
    await owner.context.close();
  });

  expect(pageErrors(page)).toEqual([]);
  await context.close();
});
