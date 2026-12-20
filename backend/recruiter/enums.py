"""Enumerations shared by DB models, services, API and MCP."""

from __future__ import annotations

from enum import StrEnum


class CandidateStatus(StrEnum):
    NEW = "NEW"
    CONTACTED = "CONTACTED"
    INTERVIEW_SCHEDULED = "INTERVIEW_SCHEDULED"
    INTERVIEW_COMPLETED = "INTERVIEW_COMPLETED"
    REGISTRATION_PENDING = "REGISTRATION_PENDING"
    REGISTERED = "REGISTERED"
    SUPERVISOR_NOTIFIED = "SUPERVISOR_NOTIFIED"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    CLOSED = "CLOSED"


class InterviewStatus(StrEnum):
    NONE = "NONE"
    SCHEDULED = "SCHEDULED"
    COMPLETED = "COMPLETED"
    NO_SHOW = "NO_SHOW"
    CANCELLED = "CANCELLED"


class RegistrationStatus(StrEnum):
    NOT_STARTED = "NOT_STARTED"
    LINK_SENT = "LINK_SENT"
    CLAIMED_BY_CANDIDATE = "CLAIMED_BY_CANDIDATE"  # candidate says "I registered" — NOT proof
    CONFIRMED = "CONFIRMED"  # a human confirmed it


class RegistrationEvidence(StrEnum):
    NONE = "NONE"
    CANDIDATE_CLAIM = "CANDIDATE_CLAIM"
    OPERATOR_CONFIRMED = "OPERATOR_CONFIRMED"
    SUPERVISOR_CONFIRMED = "SUPERVISOR_CONFIRMED"


CONFIRMED_EVIDENCE = {RegistrationEvidence.OPERATOR_CONFIRMED, RegistrationEvidence.SUPERVISOR_CONFIRMED}


class Direction(StrEnum):
    IN = "IN"
    OUT = "OUT"


class Channel(StrEnum):
    KASPI = "KASPI"
    WHATSAPP = "WHATSAPP"
    MANUAL = "MANUAL"


class OutboxKind(StrEnum):
    GREETING_ASK_INFO = "GREETING_ASK_INFO"
    ASK_FIELD = "ASK_FIELD"
    FAQ_ANSWER = "FAQ_ANSWER"
    JOB_CONDITIONS = "JOB_CONDITIONS"
    INTERVIEW_PROPOSAL = "INTERVIEW_PROPOSAL"
    INTERVIEW_CONFIRMATION = "INTERVIEW_CONFIRMATION"
    INTERVIEW_REMINDER = "INTERVIEW_REMINDER"
    REGISTRATION_LINK = "REGISTRATION_LINK"
    REGISTRATION_HELP = "REGISTRATION_HELP"
    FOLLOW_UP = "FOLLOW_UP"
    SAFETY_NOTICE = "SAFETY_NOTICE"
    ESCALATION_ACK = "ESCALATION_ACK"
    CLOSING = "CLOSING"
    CUSTOM = "CUSTOM"
    SUPERVISOR_REPORT = "SUPERVISOR_REPORT"
    OPERATOR_ALERT = "OPERATOR_ALERT"


SUPERVISOR_CHANNEL_KINDS = {OutboxKind.SUPERVISOR_REPORT, OutboxKind.OPERATOR_ALERT}


class OutboxState(StrEnum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    SENDING = "SENDING"
    SENT = "SENT"  # provider accepted the message
    DRY_RUN_SENT = "DRY_RUN_SENT"  # simulated; nothing left the machine
    MANUAL_REQUIRED = "MANUAL_REQUIRED"  # operator must send by hand (Kaspi chat / wa.me link)
    DELIVERED = "DELIVERED"
    READ = "READ"
    FAILED = "FAILED"  # definitively NOT sent; may be retried
    UNKNOWN = "UNKNOWN"  # may or may not have been sent; NEVER auto-retried
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    BLOCKED = "BLOCKED"  # policy refused (reason in last_error)


# states that mean "the message went out (or is considered handled)"
SENT_STATES = {
    OutboxState.SENT,
    OutboxState.DELIVERED,
    OutboxState.READ,
}
TERMINAL_OUTBOX_STATES = {
    OutboxState.SENT,
    OutboxState.DRY_RUN_SENT,
    OutboxState.DELIVERED,
    OutboxState.READ,
    OutboxState.REJECTED,
    OutboxState.CANCELLED,
    OutboxState.BLOCKED,
}


class Mode(StrEnum):
    MANUAL = "MANUAL"
    SEMI_AUTO = "SEMI_AUTO"
    AUTO = "AUTO"


class SystemState(StrEnum):
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"  # ingestion continues, no agent processing / sending
    STOPPED = "STOPPED"  # nothing runs except heartbeat


class KBStatus(StrEnum):
    DRAFT = "DRAFT"
    VERIFIED = "VERIFIED"
    DEPRECATED = "DEPRECATED"


class KBCategory(StrEnum):
    WORKING_CONDITIONS = "working_conditions"
    SCHEDULE = "schedule"
    DUTIES = "duties"
    PAYMENT = "payment"
    THERMOBAG = "thermobag"
    VEHICLES = "vehicles"
    REGISTRATION = "registration"
    FAQ = "faq"
    OFFICE = "office"
    REPORTING = "reporting"
    SCRIPTS = "scripts"  # message templates used by the interview flow


class TaskState(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    DONE = "DONE"
    FAILED = "FAILED"  # will be retried
    DEAD = "DEAD"  # out of retries — needs attention


class InterviewKind(StrEnum):
    OFFICE = "OFFICE"
    ONLINE = "ONLINE"
    PHONE = "PHONE"


class Decision(StrEnum):
    AUTO_SEND = "AUTO_SEND"
    NEEDS_APPROVAL = "NEEDS_APPROVAL"
    BLOCK = "BLOCK"


class RiskFlag(StrEnum):
    UNVERIFIED_NUMBER = "UNVERIFIED_NUMBER"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    INJECTION_SUSPECTED = "INJECTION_SUSPECTED"
    PAYMENT_REQUEST = "PAYMENT_REQUEST"
    SENSITIVE_DATA = "SENSITIVE_DATA"
    DUPLICATE_CONTENT = "DUPLICATE_CONTENT"
    UNKNOWN_RECIPIENT = "UNKNOWN_RECIPIENT"
    NO_VERIFIED_SOURCE = "NO_VERIFIED_SOURCE"
    REGISTRATION_NOT_CONFIRMED = "REGISTRATION_NOT_CONFIRMED"
    EDITED_BY_HUMAN = "EDITED_BY_HUMAN"
