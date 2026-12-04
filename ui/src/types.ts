export type DashboardTab = "morning_review" | "fleet" | "history";

export type ProposalAction = "apply" | "draft_pr" | "revise" | "dismiss";

export interface ProposalItem {
  proposal_id: string;
  bot_name: string;
  role: string;
  q_score: number;
  s_test: number;
  rebase_status: string;
  merge_ready: boolean;
  integrity_error: string | null;
  files_touched: string[];
  blast_radius_loc: number;
  summary: string;
  patch_diff: string;
  branch_name: string;
  created_at: string;
}

export interface ExceptionItem {
  kind: "STUCK" | "source_unavailable" | "integrity";
  source: string;
  detail: string;
}

export interface BotFleetItem {
  bot_key: string;
  enabled: boolean;
  status: string;
  runs_today: number;
  last_run_at: string | null;
}

export interface UiState {
  selected_repo: string | null;
  active_tab: string;
  expanded_id: string | null;
  filter_role: string;
}

export interface DashboardStateResponse {
  repo_path: string;
  proposals: ProposalItem[];
  exceptions: ExceptionItem[];
  bots: BotFleetItem[];
  ui_state: UiState;
  error?: string;
}

export interface PreviewSummary {
  merge_ready: boolean;
  rebase_status: string;
  dry_run_ok: boolean;
  detail: string;
}

export interface PreviewActionResponse {
  approval_id?: string;
  expires_at?: string;
  proposal_id?: string;
  action?: ProposalAction | string;
  preview?: PreviewSummary;
  error?: string;
}

export interface ConfirmActionResponse {
  outcome?: "ok" | "error";
  action?: string;
  proposal_id?: string;
  path?: string | null;
  detail?: string;
  error?: string;
}

export interface ToggleBotResponse {
  bot_key?: string;
  enabled?: boolean;
  error?: string;
}

export interface SaveUiStateResponse {
  saved?: boolean;
  error?: string;
}

export interface AuditLogEntry {
  timestamp?: string;
  ts?: string;
  created_at?: string;
  action?: string;
  proposal_id?: string;
  bot_key?: string;
  outcome?: string;
  path?: string | null;
  detail?: string;
  [key: string]: unknown;
}

export interface AuditLogResponse {
  entries: AuditLogEntry[];
  error?: string;
}

export interface HostCapabilityFlags {
  hasMessage: boolean;
  hasUpdateModelContext: boolean;
  hasAuxPane: boolean;
  hasServerTools: boolean;
}

export interface PendingConfirmation {
  approvalId: string;
  expiresAt: string;
  expiresAtMs: number;
  proposalId: string;
  action: ProposalAction;
  note: string;
  preview: PreviewSummary;
  submitting: boolean;
}

export interface BannerNotice {
  kind: "info" | "success" | "warning" | "error";
  title: string;
  detail: string;
  path?: string | null;
}
