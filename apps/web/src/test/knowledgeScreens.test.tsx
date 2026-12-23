import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { checkContract, contractServer, uuid } from "./contract";
import { ADMIN, OTHER_ID, USER_ID, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  checkContract();
});

const DOC = uuid(1);
const SALES = uuid(2);
const T = "2026-12-01T10:00:00Z";
const version = {
  id: uuid(10), version_no: 1, filename: "policy.pdf", content_type: "application/pdf", size_bytes: 10, sha256: "x", status: "READY", error: null,
  embedding_model: "m", embedding_dimension: 3, chunking_version: "1", chunk_count: 7, indexed_at: T, created_at: T,
};
const document = (over: object = {}) => ({
  id: DOC, title: "Travel policy", kind: "POLICY", approved: false, status: "ACTIVE", visibility: "ORGANIZATION", allowed_roles: [], department_ids: [],
  active_version_id: version.id, created_by: USER_ID, created_at: T, updated_at: T, active_version: version, versions: [version], ...over,
});
const MANAGER = [...ADMIN, "knowledge.upload", "knowledge.manage_acl"];
const start = (perms = MANAGER, doc = document()) => signedIn(contractServer(), perms).on("GET /knowledge/documents", [doc])
  .on(`GET /knowledge/documents/${DOC}`, doc).on("GET /ai/conversations", [])
  .on("GET /ai/status", { model: { provider: "ollama", model: "m" }, embedding: {}, can_use_tools: true }).on("GET /departments", [{ id: SALES, name: "Sales", parent_id: null }]);
const open = async () => {
  renderApp("/assistant");
  await userEvent.click(await screen.findByRole("tab", { name: /knowledge/i }));
};
const manage = async () => {
  await open();
  await userEvent.click(await screen.findByRole("button", { name: "Manage Travel policy" }));
  return within(await screen.findByRole("dialog"));
};
const file = new File(["text"], "guide.md", { type: "text/markdown" });

describe("knowledge base", () => {
  it("uploads a document for chosen roles and starts the next one unapproved", async () => {
    const server = start().on("POST /knowledge/documents", document());
    await open();
    const upload = await screen.findByRole("button", { name: "Upload" });
    await userEvent.upload(screen.getByLabelText(/^File/), file);
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Guide" } });
    await userEvent.selectOptions(screen.getByLabelText("Who can see it"), "ROLES");
    expect(upload).toBeDisabled();
    await userEvent.click(within(screen.getByRole("group", { name: "Allowed roles" })).getAllByRole("checkbox")[0]);
    await userEvent.click(screen.getByLabelText("Approved source"));
    await userEvent.click(upload);
    expect(await screen.findByText("Uploaded and indexed")).toBeInTheDocument();
    const form = server.called("POST", "/knowledge/documents")[0].body as FormData;
    expect([form.get("title"), form.get("kind"), form.get("visibility"), form.get("approved")]).toEqual(["Guide", "POLICY", "ROLES", "true"]);
    expect(form.get("allowed_roles")).toBeTruthy();
    expect(screen.getByLabelText("Title")).toHaveValue("");
    expect(screen.getByLabelText("Approved source")).not.toBeChecked();
  });

  it("restricts access to a department, adds a version and reindexes", async () => {
    const server = start().on(`PATCH /knowledge/documents/${DOC}`, document()).on(`POST /knowledge/documents/${DOC}/versions`, document())
      .on(`POST /knowledge/documents/${DOC}/reindex`, error(503, "embedding_unavailable", "x"));
    const d = await manage();
    await userEvent.selectOptions(d.getByLabelText("Who can see it"), "DEPARTMENTS");
    expect(d.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.click(await d.findByLabelText("Sales"));
    await userEvent.click(d.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Document saved")).toBeInTheDocument();
    expect(server.called("PATCH", /documents/)[0].body).toEqual({ visibility: "DEPARTMENTS", approved: false, allowed_roles: [], department_ids: [SALES] });
    await userEvent.upload(d.getByLabelText("Upload a new version"), file);
    expect(await screen.findByText("New version indexed")).toBeInTheDocument();
    await userEvent.click(d.getByRole("button", { name: "Reindex" }));
    await waitFor(() => expect(server.called("POST", /reindex/)).toHaveLength(1));
    expect(screen.queryByText("Document reindexed")).not.toBeInTheDocument();
  });

  it("offers no reindexing when there is nothing to index", async () => {
    const server = start(MANAGER, document({ status: "INACTIVE" })).on(`PATCH /knowledge/documents/${DOC}`, document());
    const d = await manage();
    expect(await d.findByRole("button", { name: "Activate" })).toBeInTheDocument();
    expect(d.queryByRole("button", { name: "Reindex" })).not.toBeInTheDocument();
    await userEvent.click(d.getByRole("button", { name: "Activate" }));
    await waitFor(() => expect(server.called("PATCH", /documents/)[0]?.body).toEqual({ status: "ACTIVE" }));
  });

  it("reports how many stale documents were reindexed", async () => {
    start().on("POST /knowledge/reindex", { reindexed: 2, failed: 1 });
    await open();
    await userEvent.click(await screen.findByRole("button", { name: "Reindex stale documents" }));
    expect((await screen.findByText("Reindexed: 2, failed: 1")).closest(".toast")).toHaveClass("toast-bad");
  });

  it("lets an uploader see but not change the document of somebody else", async () => {
    start(["ai.use_tools", "knowledge.upload"], document({ created_by: OTHER_ID }));
    const d = await manage();
    expect(await d.findByText("policy.pdf", { exact: false })).toBeInTheDocument();
    expect(d.queryByRole("button", { name: /Deactivate|Delete document|Save/ })).not.toBeInTheDocument();
  });
});
