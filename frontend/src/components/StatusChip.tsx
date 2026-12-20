import { Chip } from "./ui";
import { useI18n } from "../i18n";
import type { CandidateStatus, OutboxState } from "../types";

const CAND_TONE: Record<CandidateStatus, "neutral" | "good" | "warn" | "accent"> = {
  NEW: "accent", CONTACTED: "neutral", INTERVIEW_SCHEDULED: "neutral", INTERVIEW_COMPLETED: "neutral",
  REGISTRATION_PENDING: "neutral", REGISTERED: "good", SUPERVISOR_NOTIFIED: "good", NEEDS_HUMAN_REVIEW: "warn", CLOSED: "neutral",
};

export function CandidateStatusChip({ status }: { status: CandidateStatus }) {
  const { label } = useI18n();
  return <Chip tone={CAND_TONE[status] ?? "neutral"}>{label("status", status)}</Chip>;
}

const OUT_TONE: Record<OutboxState, "neutral" | "good" | "warn" | "serious" | "crit" | "accent"> = {
  PENDING_APPROVAL: "warn", APPROVED: "accent", SENDING: "accent", SENT: "good", DRY_RUN_SENT: "neutral", MANUAL_REQUIRED: "warn",
  DELIVERED: "good", READ: "good", FAILED: "crit", UNKNOWN: "serious", REJECTED: "neutral", CANCELLED: "neutral", BLOCKED: "crit",
};

export function OutboxStateChip({ state }: { state: OutboxState }) {
  const { label } = useI18n();
  return <Chip tone={OUT_TONE[state] ?? "neutral"}>{label("outbox", state)}</Chip>;
}
