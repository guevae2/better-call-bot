export type DashboardTab = "morning_review" | "fleet" | "workshop" | "history";

export type WorkshopThemeId = "studio" | "skyship" | "island" | "cyber";

export type ProposalAction = "apply" | "draft_pr" | "revise" | "dismiss";

export type PreviewActionType =
  | ProposalAction
  | "upsert_bot"
  | "update_repo_config"
  | "queue_task"
  | "clear_stuck"
  | "init_repo"
  | "test_intelligence"
  | "index_memory"
  | "clean_orphans";

export type HandoffMode = "compact" | "balanced" | "full_file";

export interface OrphanSummary {
  worktree_count: number;
  cache_count: number;
  run_dir_count: number;
  worktrees: string[];
  caches: string[];
  run_dirs: string[];
  degraded: boolean;
  error_code: string | null;
}

export type ThinkingEffort = "off" | "low" | "mid" | "high" | "xhigh" | "max";

export interface WorkspaceEntry {
  repo_path: string;
  name: string;
  source: "active" | "registered" | "recent";
  has_bots: boolean;
}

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

export interface BotStageLogEntry {
  ts: string;
  stage: BotStage | string;
  note?: string | null;
  task_id?: string | null;
}

export type BotDepartment = "command" | "research" | "build" | "audit";

export interface ActiveBotSlot {
  bot: string;
  department: BotDepartment | string;
  phase: string;
  stage: BotStage | string;
  owns: string[];
  started_at: string;
}

export interface IntelligenceConfigSummary {
  decision_enabled: boolean;
  decision_model: string;
  decision_api_key_env?: string;
  decision_api_key_detected?: boolean;
  decision_detected_env?: string | null;
  visual_qa_enabled: boolean;
  memory_enabled: boolean;
  memory_model: string;
  memory_dimensions: number;
  memory_api_key_env?: string;
  memory_api_key_detected?: boolean;
  memory_detected_env?: string | null;
  api_key_detected?: boolean;
  detected_env_var?: string | null;
}

export interface SprintHistoryEntry {
  ts: string;
  phase: string;
  bot?: string | null;
  note?: string | null;
}

export interface SprintStateSummary {
  version: number;
  sprint_id: string;
  status: "active" | "completed" | "aborted" | string;
  goal: string;
  phase: string;
  current_bot: string | null;
  active_department?: BotDepartment | string | null;
  max_parallel?: number;
  active_bots?: ActiveBotSlot[];
  participants?: string[];
  sprint_owned_globs?: Record<string, string[]>;
  shared_worktree: string | null;
  shared_branch: string | null;
  proposal_id?: string | null;
  audit_loop: number;
  max_audit_loops: number;
  started_at: string;
  updated_at: string;
  history?: SprintHistoryEntry[];
}

export interface BotFleetItem {
  bot_key: string;
  enabled: boolean;
  manifest_enabled?: boolean;
  status: string;
  runs_today: number;
  last_run_at: string | null;
  stage?: BotStage;
  stage_updated_at?: string | null;
  active_task_id?: string | null;
  stage_note?: string | null;
  name?: string;
  role?: string;
  department?: BotDepartment | string;
  mode?: BotMode | string;
  llm_backend?: LlmBackend | string;
  llm_endpoint?: string | null;
  model_tier?: string;
  model_name?: string | null;
  thinking_effort?: ThinkingEffort | string | null;
  ephemeral?: boolean;
  ephemeral_sprint_id?: string | null;
  skills?: string[];
  goal?: string;
  instructions?: string;
  trigger_type?: TriggerType | string;
  cron?: string | null;
  watch_globs?: string[];
  cooldown_seconds?: number;
  effective_model?: string;
  effective_effort?: ThinkingEffort | string;
  requested_effort?: ThinkingEffort | string;
  thinking_budget_tokens?: number;
  effort_clamped?: boolean;
  model_source?: string;
  effort_source?: string;
  effective_mode?: string;
  last_updated?: string | null;
  last_title?: string | null;
  blocked_reason?: string | null;
  last_failure_sig?: string | null;
  rescue_attempted?: boolean;
  stale_stage_seconds?: number | null;
  stage_log?: BotStageLogEntry[];
}

export interface RepoConfigSummary {
  default_mode: BotMode | null;
  default_model?: string | null;
  default_thinking_effort?: ThinkingEffort | string | null;
  min_oracle_score: number;
  test_command: string[];
  lint_command: string[];
  model_tier_map?: Record<string, string>;
  handoff_mode?: HandoffMode;
  max_diff_loc_per_submit?: number;
  max_changed_files_per_submit?: number;
}

export interface ScheduleStatusSummary {
  sidecars: Array<{
    sidecar_id: string | null;
    cron: string | null;
    tz: string | null;
    wake: string | null;
    enabled: boolean;
    covers_repo: boolean;
    valid: boolean;
  }>;
  systemd_timers: Array<{ name: string; enabled: boolean }>;
  launchd_agents: string[];
  workflows: string[];
  active_count: number;
  installed_count: number;
  summary: string;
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
  intelligence_config?: IntelligenceConfigSummary;
  schedule_status?: ScheduleStatusSummary;
  sprint_state?: SprintStateSummary | null;
  orphan_summary?: OrphanSummary;
  workspaces?: WorkspaceEntry[];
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
  probe?: Record<string, unknown>;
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

export interface RetryStrongerPrefill {
  botKey: string;
  goal: string;
  body: string;
}

export interface PendingConfirmation {
  approvalId: string;
  expiresAt: string;
  expiresAtMs: number;
  proposalId: string;
  drawerKey?: string;
  targetBotKey?: string;
  retryStronger?: RetryStrongerPrefill;
  action: PreviewActionType;
  note: string;
  preview: PreviewSummary;
  submitting: boolean;
}

export interface BotFormDraft {
  createOnly: boolean;
  name: string;
  role: string;
  department: BotDepartment;
  mode: BotMode;
  llm_backend: LlmBackend;
  llm_endpoint: string;
  model_tier: string;
  model_name: string;
  thinking_effort: "" | ThinkingEffort;
  ephemeral: boolean;
  skills: string;
  goal: string;
  instructions: string;
  trigger_type: TriggerType;
  cron: string;
  watch_globs: string;
  cooldown_seconds: string;
  enabled: boolean;
  autoSwitchHint: boolean;
  customModelMode: boolean;
  customCronMode: boolean;
  customWatchMode: boolean;
  showTriggerOptions: boolean;
  showAdvanced: boolean;
  departmentTouched: boolean;
  modelTouched: boolean;
  initialSignature: string;
  confirmDiscardClose: boolean;
}

export interface RepoConfigDraft {
  default_mode: "" | BotMode;
  default_model: string;
  customDefaultModelMode: boolean;
  default_thinking_effort: "" | ThinkingEffort;
  min_oracle_score: string;
  test_command: string;
  lint_command: string;
  tier_1_local: string;
  tier_2_balanced: string;
  tier_3_deep: string;
  customTierModes: {
    tier_1_local: boolean;
    tier_2_balanced: boolean;
    tier_3_deep: boolean;
  };
  decision_enabled: boolean;
  visual_qa_enabled: boolean;
  memory_enabled: boolean;
  handoff_mode: HandoffMode;
  max_diff_loc_per_submit: string;
  max_changed_files_per_submit: string;
  openSections: {
    defaults: boolean;
    checks: boolean;
    smart: boolean;
  };
  showAdvanced: boolean;
  initialSignature: string;
  confirmDiscardClose: boolean;
}

export interface RunTaskDraft {
  botName: string;
  botKey: string;
  backend: LlmBackend;
  mode: BotMode;
  goal: string;
  body: string;
  target_files: string;
  run_now: boolean;
}

export interface OpenRepoDraft {
  path: string;
}

export type ActiveDrawer =
  | { kind: "bot"; draft: BotFormDraft; submitting: boolean }
  | { kind: "repo_config"; draft: RepoConfigDraft; submitting: boolean }
  | { kind: "guide"; openSection: number }
  | { kind: "run_task"; draft: RunTaskDraft; submitting: boolean }
  | { kind: "open_repo"; draft: OpenRepoDraft; submitting: boolean };

export interface BannerNotice {
  kind: "info" | "success" | "warning" | "error";
  title: string;
  detail: string;
  path?: string | null;
}
