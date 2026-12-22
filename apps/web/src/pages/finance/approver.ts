import { useQuery } from "@tanstack/react-query";
import { get } from "../../api/client";
import type { Delegation, FinanceRequest, Page, Role } from "../../api/types";
import { useSession } from "../../app/session";

const INBOX = 200;

/** True for people with the approval permission and for those who stand in for one right now. */
export function useApprover(): boolean {
  const s = useSession();
  const finance = s.moduleOn("finance");
  const holder = s.can("finance.approve");
  const q = useQuery({
    queryKey: ["finance", "delegations"],
    queryFn: () => get<Delegation[]>("finance/delegations"),
    enabled: finance && !holder,
  });
  const now = new Date().getTime();
  const delegate = (q.data ?? []).some((d) => d.delegate_user_id === s.me.user.id && !d.revoked_at
    && new Date(d.starts_at).getTime() <= now && now < new Date(d.ends_at).getTime());
  return finance && (holder || delegate);
}

/** Whether the current step waits for this person. Only the server knows: it depends on the role, the department and delegations. */
export function useCanDecide(r: FinanceRequest): boolean {
  const s = useSession();
  const pending = (r.steps ?? []).some((x) => x.round === r.approval_round && x.status === "PENDING");
  const q = useQuery({
    queryKey: ["finance", "inbox", "all"],
    queryFn: () => get<Page<FinanceRequest>>("finance/requests", { awaiting_my_approval: true, limit: INBOX }),
    enabled: pending,
  });
  if (!pending) return false;
  if (q.data?.items.some((x) => x.id === r.id)) return true;
  // Without a complete answer offer the buttons to every approver; the server still checks.
  const unknown = !!q.error || (q.data?.total ?? 0) > INBOX;
  return unknown && r.requester_user_id !== s.me.user.id && s.can("finance.approve");
}

/** A department manager has no organization-wide role, so nobody could take such a step. */
export const inDepartment = (role: Role) => role === "department_manager";
export const stepScope = (role: Role, scope: string) => (inDepartment(role) ? "REQUEST_DEPARTMENT" : scope);
