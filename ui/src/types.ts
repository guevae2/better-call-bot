export type DashboardTab = "morning_review" | "fleet" | "workshop" | "history";

export type WorkshopThemeId = "studio" | "skyship" | "island" | "cyber";

export type ProposalAction = "apply" | "draft_pr" | "revise" | "dismiss";

export type PreviewActionType = ProposalAction | "upsert_bot" | "update_repo_config";

export type BotStage =
  | "idle"
  | "pulling_inbox"
  | "worktree"
  | "running_tests"
  | "scoring"
  | "ready"
  | "stuck";

export type BotMode = "semi" | "auto";

export type LlmBackend = "ide" | "local_http" | "official_api";

export type TriggerType = "manual" | "schedule" | "event";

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
  stage?: BotStage;
  stage_updated_at?: string | null;
  active_task_id?: string | null;
  name?: string;
  role?: string;
  mode?: BotMode | string;
  llm_backend?: LlmBackend | string;
  llm_endpoint?: string | null;
  model_tier?: string;
  goal?: string;
  instructions?: string;
  trigger_type?: TriggerType | string;
  cron?: string | null;
  cooldown_seconds?: number;
  last_updated?: string | null;
  last_title?: string | null;
  blocked_reason?: string | null;
}

export interface RepoConfigSummary {
  default_mode: BotMode | null;
  min_oracle_score: number;
  test_command: string[];
  lint_command: string[];
}

export interface UiState {
  selected_repo: string | null;
  active_tab: string;
  expanded_id: string | null;
  filter_role: string;
  workshop_theme?: WorkshopThemeId;
}

export interface DashboardStateResponse {
  repo_path: string;
  proposals: ProposalItem[];
  exceptions: ExceptionItem[];
  bots: BotFleetItem[];
  repo_config?: RepoConfigSummary;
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
  drawerKey?: string;
  action: PreviewActionType;
  note: string;
  preview: PreviewSummary;
  submitting: boolean;
}

export interface BotFormDraft {
  createOnly: boolean;
  name: string;
  role: string;
  mode: BotMode;
  llm_backend: LlmBackend;
  llm_endpoint: string;
  model_tier: string;
  goal: string;
  instructions: string;
  trigger_type: TriggerType;
  cron: string;
  cooldown_seconds: string;
  enabled: boolean;
  autoSwitchHint: boolean;
}

export interface RepoConfigDraft {
  default_mode: "" | BotMode;
  min_oracle_score: string;
  test_command: string;
  lint_command: string;
}

export type ActiveDrawer =
  | { kind: "bot"; draft: BotFormDraft; submitting: boolean }
  | { kind: "repo_config"; draft: RepoConfigDraft; submitting: boolean };

export interface BannerNotice {
  kind: "info" | "success" | "warning" | "error";
  title: string;
  detail: string;
  path?: string | null;
}
