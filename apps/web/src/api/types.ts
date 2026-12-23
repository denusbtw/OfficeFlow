import type { components as P } from "./platform";
import type { components as A } from "./ai";

type PS = P["schemas"];
export type User = PS["UserOut"];
export type Me = PS["MeOut"];
export type Membership = PS["MembershipSummary"];
export type Organization = PS["OrganizationOut"];
export type Access = PS["MyAccessOut"];
export type Department = PS["DepartmentOut"];
export type Member = PS["MemberOut"];
export type Invitation = PS["InvitationOut"];
export type Module = PS["ModuleOut"];
export type AuditEvent = PS["AuditEventOut"];
export type Notification = PS["NotificationOut"];
export type EventT = PS["EventOut"];
export type EventCreate = PS["EventCreate"];
export type Template = PS["TemplateOut"];
export type Participant = PS["ParticipantOut"];
export type ParticipantsPage = PS["ParticipantsPage"];
export type AttendanceReport = PS["AttendanceReport"];
export type EventReport = PS["EventReport"];
export type CsvImportOut = PS["CsvImportOut"];
export type Preferences = PS["PreferencesOut"];
export type AttendanceOut = PS["AttendanceOut"];
export type EventSession = PS["app__modules__events__extras__SessionOut"];
export type EventGuest = PS["GuestOut"];
export type Resource = PS["ResourceOut"];
export type WaitEntry = PS["WaitlistOut"];
export type Availability = PS["AvailabilityOut"];
export type Booking = PS["BookingOut"];
export type FoodSession = PS["app__modules__food__schemas__SessionOut"];
export type Vendor = PS["VendorOut"];
export type MenuItem = PS["MenuItemOut"];
export type MyOrder = PS["MyOrderOut"];
export type FoodSummary = PS["SummaryOut"];
export type FinanceRequest = PS["RequestOut"];
export type Adjustment = PS["AdjustmentOut"];
export type Category = PS["CategoryOut"];
export type Budget = PS["BudgetOut"];
export type BudgetUtilization = PS["BudgetUtilizationOut"];
export type Policy = PS["PolicyOut"];
export type Delegation = PS["DelegationOut"];
export type VarianceRow = PS["VarianceRow"];
export type TaxRule = PS["TaxRuleOut"];
export type TaxCalculateOut = PS["TaxCalculateOut"];
export type SummaryRow = PS["SummaryRow"];
export type Subscription = PS["SubscriptionOut"];
export type WebhookDelivery = PS["app__core__api_webhooks__DeliveryOut"];
export type OutboxDelivery = PS["app__core__api_outbox__DeliveryOut"];
export type ApiToken = PS["TokenOut"];
export type CalendarConnection = PS["CalendarConnectionOut"] & {
  /** Older calendar APIs omit these computed fields. */
  readonly provider_mode?: "LIVE" | "MOCK" | "DISCONNECTED";
  readonly check_status?: "NOT_CHECKED" | "SUCCEEDED" | "FAILED" | "REVOKED";
};
export type SyncIssue = PS["SyncIssueOut"];
export type TelegramDestination = PS["DestinationOut"];
export type TelegramStatus = PS["TelegramStatusOut"];
export type Job = PS["JobOut"];
export type Role = PS["Role"];
export type OrgUnit = PS["OrgUnitOut"];
export type OrgUnitMember = PS["OrgUnitMemberOut"];
export type CheckInCodeOut = PS["QrCheckInCodeOut"];
export type DepartmentQuota = PS["DepartmentQuotaOut"];
export type CostCenter = PS["CostCenterOut"];
export type Project = PS["ProjectOut"];
export type Invoice = PS["InvoiceOut"];
export type ExchangeRate = PS["ExchangeRateOut"];

/** Module manifest: the server's typed contract, so a plugin page cannot drift from it. */
export type FrontendRouteManifest = PS["FrontendRoute"];
export type ModuleManifestEntry = PS["ModuleManifestOut"];
export type ModuleManifest = PS["ManifestOut"];
export interface RolePermissions {
  role: Role;
  permissions: string[];
}

type AS = A["schemas"];
export type Conversation = AS["ConversationOut"];
export type ConversationDetail = AS["ConversationDetail"];
export type ChatMessage = AS["MessageOut"];
export type KnowledgeDocument = AS["DocumentOut"];

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

/** Run view returned by the AI service (free-form JSON in its OpenAPI). */
export interface AiRun {
  id: string;
  conversation_id: string;
  kind: "ASSISTANT" | "AGENT";
  status: string;
  intent: Record<string, unknown> | null;
  result: { data?: Record<string, unknown>; proposal?: Proposal | ToolProposal; results?: StepResult[] };
  error_code: string | null;
  error: string | null;
  model: { provider: string; model: string; test_implementation: boolean };
  action: null | {
    id: string;
    status: string;
    proposal: Proposal | ToolProposal;
    /** Confirmed, but the steps did not finish. */
    resumable?: boolean;
    proposal_hash: string;
    expires_at: string;
    decided_at: string | null;
    results: { steps?: StepResult[] };
  };
  tool_calls?: ToolCall[];
}

export interface ToolCall {
  tool: string;
  side_effect: "read" | "write";
  status: string;
  result_summary: string | null;
  error: string | null;
  duration_ms: number;
  at: string;
}

export interface StepResult {
  step: string;
  status: string;
  id?: string;
  platform_status?: string;
  code?: string;
  error?: string;
}

export interface Proposal {
  kind: "plan_event";
  title: string;
  starts_at: string;
  ends_at: string;
  timezone: string;
  attendees: number;
  visibility: string;
  room: { id: string; name: string; capacity: number | null };
  food: null | {
    vendor_name: string;
    per_person_minor: number;
    delivery_fee_minor: number;
    estimated_total_minor: number;
    deadline_at: string;
    basis: string;
  };
  expense: null | { category_name: string; estimated_amount_minor: number; currency: string };
  budget_minor: number | null;
  currency: string;
  steps: string[];
  warnings: string[];
  policy_references: { title: string; section: string; version_no: number }[];
  template: { key: string; requires_approval: boolean };
}

/** One write tool of an installed module, waiting for the person's confirmation. */
export interface ToolProposal {
  kind: "module_tool";
  tool: string;
  module: string;
  description: string;
  arguments: Record<string, string | number | boolean>;
  /** Description of every parameter that has a value. */
  parameters: Record<string, string>;
}

export interface Citation {
  ref: string;
  document_id: string;
  title: string;
  version_no: number;
  section: string;
  snippet: string;
  /** The passage the answer rests on, found word for word in the source. */
  quote?: string | null;
  kind: string;
  approved: boolean;
}

export interface Answer {
  answer: string;
  grounded: boolean;
  abstained: boolean;
  /** Null for answers saved before the check existed and for abstentions. */
  grounding?: { status: "SUPPORTED" | "PARTIAL" | "FIGURES_ONLY" | "REJECTED" } | null;
  citations: Citation[];
  conflict: boolean;
  conflict_note: string | null;
}
