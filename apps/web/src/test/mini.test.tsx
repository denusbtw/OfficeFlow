import { screen, waitFor } from "@testing-library/react";
import { MiniApp } from "../mini/Mini";
import { signedIn } from "./fixtures";
import { renderWith } from "./render";
import { error, mockServer } from "./server";

describe("Telegram Mini App", () => {
  it("asks to open it from Telegram when there is no initData", () => {
    mockServer();
    renderWith(<MiniApp initData={null} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Open this app from the OfficeFlow bot");
  });

  it("signs in with initData and shows the sections", async () => {
    const server = signedIn(mockServer())
      .on("POST /auth/telegram/mini-app", { user: {}, csrf_token: "x", expires_at: "2030-01-01T00:00:00Z" })
      .on("GET /events", { items: [], total: 0, limit: 30, offset: 0 });
    renderWith(<MiniApp initData="query_id=1&hash=abc" />);
    expect(await screen.findByRole("navigation", { name: "Sections" })).toBeInTheDocument();
    expect(server.called("POST", "/auth/telegram/mini-app")[0].body).toEqual({ init_data: "query_id=1&hash=abc" });
    await waitFor(() => expect(screen.getByRole("heading", { name: "Upcoming events" })).toBeInTheDocument());
  });

  it("explains an unlinked Telegram account", async () => {
    mockServer().on("POST /auth/telegram/mini-app", error(401, "telegram_not_linked"));
    renderWith(<MiniApp initData="query_id=1&hash=abc" />);
    expect(await screen.findByRole("alert")).toHaveTextContent(/not linked to OfficeFlow/);
  });
});
