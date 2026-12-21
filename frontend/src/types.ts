// Shapes returned by the backend (see backend/recruiter/services/ops.py and api.py).

export type CandidateStatus =
  | "NEW" | "CONTACTED" | "INTERVIEW_SCHEDULED" | "INTERVIEW_COMPLETED" | "REGISTRATION_PENDING"
  | "REGISTERED" | "SUPERVISOR_NOTIFIED" | "NEEDS_HUMAN_REVIEW" | "CLOSED";

export const CANDIDATE_STATUSES: CandidateStatus[] = [
  "NEW", "CONTACTED", "INTERVIEW_SCHEDULED", "INTERVIEW_COMPLETED", "REGISTRATION_PENDING",
  "REGISTERED", "SUPERVISOR_NOTIFIED", "NEEDS_HUMAN_REVIEW", "CLOSED",
];

export type OutboxState =
  | "PENDING_APPROVAL" | "APPROVED" | "SENDING" | "SENT" | "DRY_RUN_SENT" | "MANUAL_REQUIRED" | "DELIVERED"
  | "READ" | "FAILED" | "UNKNOWN" | "REJECTED" | "CANCELLED" | "BLOCKED";

export type Mode = "MANUAL" | "SEMI_AUTO" | "AUTO";
export type SystemState = "RUNNING" | "PAUSED" | "STOPPED";
export type Channel = "KASPI" | "WHATSAPP" | "MANUAL";

/** Estimated Kaspi "reply within N hours" timer (Kaspi has no API to read the real one). */
export type DeadlineLevel = "ok" | "soon" | "urgent" | "overdue";

export interface ReplyDeadline {
  started_at: string;
  due_at: string;
  hours_left: number;
  level: DeadlineLevel;
  /** received = first message we saw, event = Kaspi timestamp, operator = synced with the Kaspi app. */
  source: "received" | "event" | "operator";
}

export interface Candidate {
  candidate_id: string;
  full_name: string | null;
  city: string | null;
  vehicle_type: string | null;
  language: string | null;
  status: CandidateStatus;
  needs_human_reason: string | null;
  interview_status: string;
  registration_status: string;
  registration_evidence: string | null;
  registration_confirmed_by: string | null;
  registered_at: string | null;
  phone: string | null;
  kaspi_external_id: string | null;
  last_message_at: string | null;
  last_inbound_at: string | null;
  last_outbound_at: string | null;
  next_action: string | null;
  supervisor_notified: boolean;
  supervisor_notified_at: string | null;
  notes: string | null;
  followup_count: number;
  created_at: string | null;
  updated_at: string | null;
  reply_deadline?: ReplyDeadline | null;
}

export interface Message {
  id: number;
  direction: "IN" | "OUT";
  channel: string;
  text: string;
  language: string | null;
  flags: string[];
  created_at: string | null;
  processed: boolean;
}

export interface OutboxRow {
  id: number;
  candidate_id: string | null;
  channel: Channel;
  recipient: string | null;
  kind: string;
  body: string;
  original_body: string | null;
  state: OutboxState;
  decision_reason: string | null;
  risk_flags: string[];
  confidence: number | null;
  kb_entry_ids: number[];
  approved_by: string | null;
  approved_at: string | null;
  edited_by_human: boolean;
  attempts: number;
  last_error: string | null;
  provider: string | null;
  manual_link: string | null;
  dry_run: boolean;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  sent_at: string | null;
  reply_deadline?: ReplyDeadline | null;
}

export interface Interview {
  id: number;
  candidate_id: string;
  scheduled_at: string | null;
  kind: string;
  location: string | null;
  status: string;
  notes: string | null;
}

export interface DuplicateFlag {
  id: number;
  candidate_id: string;
  other_candidate_id: string;
  reason: string;
  score: number;
  status: string;
}

export interface CandidateDetail {
  candidate: Candidate;
  messages: Message[];
  outbox: OutboxRow[];
  interviews: Interview[];
  duplicates: DuplicateFlag[];
  dialog_state: Record<string, unknown>;
}

export interface CandidateList {
  total: number;
  items: Candidate[];
}

export interface Overview {
  stats: Record<string, number>;
  agents: { component: string; status: string; age_seconds: number; detail: Record<string, unknown> | null }[];
  queue: Record<string, number>;
  system: {
    mode: Mode;
    state: SystemState;
    emergency_stop: boolean;
    live_armed: boolean;
    live_env_key: boolean;
    worker_alive: boolean;
    worker_age: number | null;
    kaspi: string;
    whatsapp: string;
    whatsapp_transmits_externally: boolean;
  };
  pending: PendingItem[];
  deadlines?: DeadlineSummary;
  alerts: { id: number; key: string; level: string; message: string; created_at: string | null }[];
}

export interface DeadlineItem extends ReplyDeadline {
  candidate_id: string;
  full_name: string | null;
  city: string | null;
  status: CandidateStatus;
}

export interface DeadlineSummary {
  window_hours: number;
  counts: Record<DeadlineLevel, number>;
  items: DeadlineItem[];
}

export interface PendingItem {
  type: string;
  priority: number;
  level?: DeadlineLevel;
  hours_left?: number;
  title: string;
  created_at: string | null;
  candidate_id?: string;
  outbox_id?: number;
  gap_id?: number;
  task_id?: number;
}

export interface AuditRow {
  id: number;
  ts: string | null;
  actor: string;
  action: string;
  entity_type: string | null;
  entity_id: string | null;
  details: Record<string, unknown> | null;
}

export interface KBEntry {
  id: number;
  category: string;
  language: string;
  title: string;
  answer: string;
  keywords: string | null;
  key: string | null;
  status: "DRAFT" | "VERIFIED" | "DEPRECATED";
  volatile: boolean;
  valid_until: string | null;
  source: string | null;
  source_excerpt: string | null;
  verified_by: string | null;
  verified_at: string | null;
  version: number;
  updated_at: string | null;
}

export interface KBGap {
  id: number;
  question: string;
  language: string | null;
  count: number;
  updated_at: string | null;
}

export interface KBStats {
  DRAFT: number;
  VERIFIED: number;
  DEPRECATED: number;
  expired_or_expiring_7d: number;
  expiring: KBEntry[];
}

export interface ImportReport {
  messages: number;
  authors: Record<string, number>;
  candidates: number;
  created: number;
  skipped_duplicate: number;
  skipped_injection: number;
  skipped_short: number;
  secrets_redacted: number;
  dry_run: boolean;
}

export interface SlotsConfig {
  days: number[];
  times: string[];
  location: string;
  horizon_days: number;
  capacity: number;
  max_offers: number;
  min_lead_hours: number;
}

export interface SettingsView {
  mode: Mode;
  state: SystemState;
  emergency_stop: boolean;
  live_armed: boolean;
  live_env_key: boolean;
  auto_kinds: Record<Mode, string[]>;
  all_kinds: string[];
  interview_slots: SlotsConfig | null;
  registration_link: string | null;
  supervisors: { id: number; name: string; phone: string; city: string | null; active: boolean }[];
  env_supervisors: string[];
  config: Record<string, unknown>;
  llm: { name: string; external: boolean; configured: boolean; state: string; failures: number; last_error: string; calls: number; skipped_pii: number }[];
}

export interface DuplicatePair {
  id: number;
  reason: string;
  score: number;
  a: Candidate | null;
  b: Candidate | null;
}

export interface DailyStats {
  [k: string]: unknown;
}
