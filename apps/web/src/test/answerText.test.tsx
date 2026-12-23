import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { AnswerText } from "../pages/ai/AnswerText";

it("renders a small Markdown subset with semantic headings, lists and code", () => {
  render(<AnswerText text={"## Policy\n\n**Approved**: use `OfficeFlow`.\n\n- Confirm booking\n- Submit request\n\n1. First\n2. Second\n\n```\nprint('hello')\n```"} />);
  expect(screen.getByRole("heading", { level: 3, name: "Policy" })).toBeInTheDocument();
  expect(screen.getByText("Approved").tagName).toBe("STRONG");
  expect(screen.getByText("OfficeFlow").tagName).toBe("CODE");
  expect(within(screen.getAllByRole("list")[0]).getAllByRole("listitem")).toHaveLength(2);
  expect(within(screen.getAllByRole("list")[1]).getAllByRole("listitem")).toHaveLength(2);
  expect(screen.getByText("print('hello')").tagName).toBe("CODE");
});

it("keeps untrusted HTML, images and external Markdown links as inert text", () => {
  const dangerous = "<img src=x onerror=alert(1)> [external](https://example.test) ![image](https://example.test/x.png)";
  const { container } = render(<AnswerText text={dangerous} />);
  expect(screen.getByText(dangerous)).toBeInTheDocument();
  expect(container.querySelector("img, a, script, iframe")).toBeNull();
});

it("preserves a plain factual answer without adding markup", () => {
  render(<AnswerText text="Company lunch reimbursement is 250 UAH." />);
  expect(screen.getByText("Company lunch reimbursement is 250 UAH.")).toBeInTheDocument();
});