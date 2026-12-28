import "./zod-jitless";
import {
  App,
  applyDocumentTheme,
  applyHostFonts,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import type {
  McpUiHostContext,
  McpUiMessageRequest,
} from "@modelcontextprotocol/ext-apps";
import { z } from "zod/v4";
import {
  basenameFromPath,
  buildFileUri,
  el,
  formatShortTime,
  parseCmd,
  renderUnifiedDiff,
} from "./dom";
import { BoundedToolClient } from "./rpc";
import {
  OPTIMISTIC_BOOT_TTL_MS,
  applyOptimisticSummonOverlay,
  type OptimisticBootEntry,
} from "./optimistic";
import {
  BCB_USER_GUIDE_SECTIONS,
  BOT_DEPARTMENTS,
  BOT_QUICK_TEMPLATES,
  CUSTOM_MODEL_SENTINEL,
  CUSTOM_PRESET_SENTINEL,
  DEFAULT_HYDROGEN_MODEL,
  DEFAULT_NEON_MODEL,
  DEFAULT_THINKING_EFFORT,
  DEPARTMENT_LABELS,
  FIELD_HELP_TIPS,
  GEMINI_MODEL_PRESETS,
  MODEL_EFFORT_CEILINGS,
  READ_ONLY_DEPARTMENTS,
  READ_ONLY_ROLES,
  SCHEDULE_PRESETS,
  THINKING_EFFORT_BUDGETS,
  THINKING_EFFORT_LEVELS,
  THINKING_EFFORT_OPTIONS,
  WATCH_FILE_PRESETS,
  buildTeamTriggerPrompt,
  canonicalWatchPresetValue,
  countBotsByDepartment,
  countEnabledBotsByDepartment,
  filterFleetBots,
  formatEffortShortLabel,
  formatModelShortLabel,
  formatPlainMode,
  formatPlainTrigger,
  formatRelativeTime,
  formatSprintSquadLabel,
  formatThinkingEffort,
  inferDepartmentUi,
  isBotDraftDirty,
  isCustomModelValue,
  isCustomScheduleValue,
  isCustomWatchValue,
  isRepoConfigDraftDirty,
  parseSkillsInput,
  resolveBotDepartment,
  resolveEffectiveBotConfigUi,
  resolveModelAndEffortUi,
  serializeBotDraft,
  serializeRepoConfigDraft,
  splitLegacyModelEffort,
} from "./departments";
import "./styles.css";
import { createWorkshopController } from "./workshop/controller";
import type { ThemeMode, WorkshopThemeId } from "./workshop/types";
import type {
  ActiveDrawer,
  AuditLogEntry,
  AuditLogResponse,
  BannerNotice,
  BotDepartment,
  BotFleetItem,
  BotFormDraft,
  BotMode,
  BotStage,
  ConfirmActionResponse,
  DashboardStateResponse,
  DashboardTab,
  ExceptionItem,
  HostCapabilityFlags,
  IntelligenceConfigSummary,
  LlmBackend,
  OrphanSummary,
  PendingConfirmation,
  PreviewActionResponse,
  PreviewActionType,
  ProposalAction,
  ProposalItem,
  RepoConfigDraft,
  RepoConfigSummary,
  RetryStrongerPrefill,
  RunTaskDraft,
  ScheduleStatusSummary,
  SprintStateSummary,
  ThinkingEffort,
  ToggleBotResponse,
  TriggerType,
  UiState,
  WorkspaceEntry,
} from "./types";

const ToggleAuxPaneResultSchema = z
  .object({
    isError: z.boolean().optional(),
  })
  .passthrough();

interface AppStore {
  loading: boolean;
  refreshing: boolean;
  repoPath: string;
  proposals: ProposalItem[];
  exceptions: ExceptionItem[];
  bots: BotFleetItem[];
  rawBots: BotFleetItem[];
  repoConfig: RepoConfigSummary | null;
  intelligenceConfig: IntelligenceConfigSummary | null;
  scheduleStatus: ScheduleStatusSummary | null;
  sprintState: SprintStateSummary | null;
  orphanSummary: OrphanSummary | null;
  workspaces: WorkspaceEntry[];
  auditEntries: AuditLogEntry[];
  auditLoading: boolean;
  auditLoadedForRepo: string | null;
  uiState: UiState;
  capabilities: HostCapabilityFlags;
  banner: BannerNotice | null;
  savedToast: { text: string; untilMs: number } | null;
  pendingConfirm: PendingConfirmation | null;
  activeDrawer: ActiveDrawer | null;
  actionBusyProposalId: string | null;
  togglingBots: Set<string>;
  noteDrafts: Map<string, string>;
  fullDiffIds: Set<string>;
  selectedProposalId: string | null;
  fleetDeptFilter: "all" | BotDepartment;
  collapsedPods: Set<BotDepartment>;
  summonedThreads: Record<string, { conversationId: string; startedAtMs: number }>;
  optimisticBooting: Record<string, OptimisticBootEntry>;
  metricsCollapsed: boolean;
  exceptionsCollapsed: boolean | null;
  expandedBotKeys: Set<string>;
  expandedAuditRows: Set<string>;
  openTipKey: string | null;
  intelTesting: boolean;
  intelTestResult: { ok: boolean; detail: string } | null;
  initialToolArgsTab: DashboardTab | null;
  initialToolArgsRepo: string | null;
  hasLoadedOnce: boolean;
  connected: boolean;
}

const VALID_TABS: readonly DashboardTab[] = ["workshop", "morning_review", "fleet", "history"];
const ACTIVE_STAGES = new Set<BotStage>(["pulling_inbox", "worktree", "running_tests", "scoring"]);
const VALID_STAGES = new Set<BotStage>([
  "idle",
  "pulling_inbox",
  "worktree",
  "running_tests",
  "scoring",
  "ready",
  "stuck",
]);
const STAGE_NODES: ReadonlyArray<{ key: BotStage; label: string }> = [
  { key: "idle", label: "idle" },
  { key: "pulling_inbox", label: "inbox" },
  { key: "worktree", label: "worktree" },
  { key: "running_tests", label: "tests" },
  { key: "scoring", label: "score" },
  { key: "ready", label: "ready" },
];
const BOT_ROLES = [
  "bug_hunter",
  "security_hunter",
  "project_researcher",
  "recursive_improver",
  "custom",
] as const;
const BACKEND_DESCRIPTIONS: Record<LlmBackend, string> = {
  ide: "Antigravity IDE (uses active IDE chat session — Review First mode only)",
  local_http: "Local AI Server (loopback 127.0.0.1 / ::1 — $0.00/mo)",
  official_api: "Cloud API (reads secret strictly from host BCB_API_KEY env var — 0 UI secrets)",
};
const POLL_ACTIVE_MS = 2500;
const POLL_IDLE_MS = 6000;
export { OPTIMISTIC_BOOT_TTL_MS, applyOptimisticSummonOverlay };

export function computeElapsedLabel(
  stageUpdatedAt?: string | null,
  fallbackStartedMs?: number,
  nowMs: number = Date.now(),
): string | null {
  let startMs = Number.NaN;
  if (typeof stageUpdatedAt === "string" && stageUpdatedAt.trim()) {
    startMs = Date.parse(stageUpdatedAt);
  }
  if (!Number.isFinite(startMs) && typeof fallbackStartedMs === "number") {
    startMs = fallbackStartedMs;
  }
  if (!Number.isFinite(startMs)) return null;
  const secs = Math.max(0, Math.floor((nowMs - startMs) / 1000));
  if (secs < 60) return `${secs}s`;
  const mins = Math.floor(secs / 60);
  const rem = secs % 60;
  return `${mins}m ${String(rem).padStart(2, "0")}s`;
}

function normalizeTab(raw: unknown): DashboardTab {
  return typeof raw === "string" && (VALID_TABS as readonly string[]).includes(raw)
    ? (raw as DashboardTab)
    : "workshop";
}

function normalizeWorkshopTheme(raw: unknown): WorkshopThemeId {
  return raw === "studio" || raw === "skyship" || raw === "island" || raw === "cyber"
    ? raw
    : "studio";
}

function isVerifiedMergeReady(p: ProposalItem): boolean {
  return p.merge_ready === true && p.s_test === 1 && !p.integrity_error;
}

function sortProposals(proposals: ProposalItem[]): ProposalItem[] {
  return [...proposals].sort((a, b) => {
    const readyDiff = Number(isVerifiedMergeReady(b)) - Number(isVerifiedMergeReady(a));
    if (readyDiff !== 0) return readyDiff;
    const scoreDiff = (b.q_score ?? 0) - (a.q_score ?? 0);
    if (scoreDiff !== 0) return scoreDiff;
    return String(b.created_at ?? "").localeCompare(String(a.created_at ?? ""));
  });
}

function readThemeMode(): ThemeMode {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

function applyHostContext(ctx: McpUiHostContext | undefined): void {
  if (!ctx) return;
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  if (ctx.styles?.css?.fonts) applyHostFonts(ctx.styles.css.fonts);
  if (ctx.safeAreaInsets) {
    const root = document.documentElement;
    root.style.setProperty("--bcb-safe-top", `${ctx.safeAreaInsets.top ?? 0}px`);
    root.style.setProperty("--bcb-safe-right", `${ctx.safeAreaInsets.right ?? 0}px`);
    root.style.setProperty("--bcb-safe-bottom", `${ctx.safeAreaInsets.bottom ?? 0}px`);
    root.style.setProperty("--bcb-safe-left", `${ctx.safeAreaInsets.left ?? 0}px`);
  }
}

function detectCapabilities(app: App): HostCapabilityFlags {
  const caps = app.getHostCapabilities() as
    | (Record<string, unknown> & {
        message?: unknown;
        updateModelContext?: unknown;
        serverTools?: unknown;
        experimental?: Record<string, unknown>;
      })
    | undefined;
  const hasMessage = Boolean(caps?.message);
  const hasUpdateModelContext = Boolean(caps?.updateModelContext);
  const explicitAuxPane = Boolean(
    caps?.["com.google.antigravity/toggle-aux-pane"] ||
      caps?.experimental?.["com.google.antigravity/toggle-aux-pane"],
  );
  return {
    hasMessage,
    hasUpdateModelContext,
    hasAuxPane: explicitAuxPane || hasMessage,
    hasServerTools: caps ? Boolean(caps.serverTools ?? true) : true,
  };
}

function formatActionLabel(action: string): string {
  switch (action) {
    case "apply":
      return "Apply Patch";
    case "draft_pr":
      return "Promote to Draft PR";
    case "revise":
      return "Ask to Revise";
    case "dismiss":
      return "Dismiss Proposal";
    case "upsert_bot":
      return "Save Bot Spec";
    case "update_repo_config":
      return "Update Settings";
    case "queue_task":
      return "Queue Worker Task";
    case "clear_stuck":
      return "Clear STUCK State";
    case "init_repo":
      return "Initialize BCB in Repo";
    case "test_intelligence":
      return "Test Connection";
    case "index_memory":
      return "Index Memory";
    case "clean_orphans":
      return "Clean Abandoned Sandboxes";
    default:
      return action;
  }
}

function normalizeStage(raw: unknown, status: string): BotStage {
  if (typeof raw === "string" && VALID_STAGES.has(raw as BotStage)) return raw as BotStage;
  return status.toUpperCase() === "STUCK" ? "stuck" : "idle";
}

function svgEl<K extends keyof SVGElementTagNameMap>(
  tag: K,
  attrs: Record<string, string | number>,
  ...children: SVGElement[]
): SVGElementTagNameMap[K] {
  const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
  for (const c of children) n.appendChild(c);
  return n;
}

function renderStageGlyph(stage: BotStage): SVGSVGElement {
  const active = ACTIVE_STAGES.has(stage);
  const ring = svgEl("circle", {
    cx: 8,
    cy: 8,
    r: stage === "idle" ? 5.5 : 6,
    fill: "none",
    stroke: "currentColor",
    "stroke-width": 1.5,
    ...(active ? { class: "bcb-ring" } : stage === "idle" ? { opacity: 0.65 } : {}),
  });
  const inner =
    stage === "ready"
      ? svgEl("path", {
          d: "M5 8.2 7.1 10.3 11.2 5.8",
          fill: "none",
          stroke: "currentColor",
          "stroke-width": 1.6,
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
        })
      : stage === "stuck"
        ? svgEl("path", {
            d: "M8 4.4v4.4M8 11.3v.2",
            stroke: "currentColor",
            "stroke-width": 1.7,
            "stroke-linecap": "round",
          })
        : svgEl("circle", {
            cx: 8,
            cy: 8,
            r: active ? 2.5 : 2,
            fill: "currentColor",
            ...(stage === "idle" ? { opacity: 0.65 } : {}),
          });
  return svgEl("svg", { viewBox: "0 0 16 16", class: "bcb-svg", "aria-hidden": "true" }, ring, inner);
}

function buildBackdropSvg(mode: ThemeMode): SVGSVGElement {
  if (mode === "light") {
    return svgEl(
      "svg",
      { "aria-hidden": "true" },
      svgEl("defs", {}, svgEl("filter", { id: "bcb-g" }, svgEl("feTurbulence", { type: "fractalNoise", baseFrequency: "0.75", numOctaves: "3", stitchTiles: "stitch" }))),
      svgEl("rect", { width: "100%", height: "100%", filter: "url(#bcb-g)", opacity: "0.04" }),
    );
  }
  const grads: Array<[string, number, number, number, number, string, string]> = [
    ["a", 0, 0, 100, 100, "#141922", "#07090d"],
    ["b", 100, 0, 0, 100, "#11161f", "#06070a"],
    ["c", 0, 100, 100, 0, "#090b0f", "#161b24"],
  ];
  const polys: Array<[string, string, string]> = [
    ["0,0 440,0 260,290 0,210", "a", "#0b0f16"],
    ["440,0 600,0 600,380 350,450 260,290", "b", "#0c111a"],
    ["0,210 260,290 190,620 0,540", "c", "#0a0e14"],
    ["260,290 350,450 600,380 600,840 240,840 190,620", "a", "#0b0f16"],
    ["0,540 190,620 240,840 0,840", "b", "#0c1119"],
  ];
  const conduits: Array<[string, string, string, string]> = [
    ["0,142 136,142 204,210 472,210 534,148 600,148", "#3b9eff", "1.35", "0.62"],
    ["448,0 448,128 340,236 340,468 418,546 600,546", "#3b9eff", "1.25", "0.52"],
    ["0,492 148,492 224,568 224,732 296,804 600,804", "#5e8f76", "1.25", "0.48"],
  ];
  const nodes: Array<[number, number, string, string, string]> = [
    [204, 210, "3.2", "#7cc0ff", "0.85"],
    [340, 468, "3", "#7cc0ff", "0.8"],
    [224, 568, "3", "#8bb59f", "0.8"],
  ];
  return svgEl(
    "svg",
    { viewBox: "0 0 600 840", preserveAspectRatio: "xMidYMid slice", "aria-hidden": "true" },
    svgEl(
      "defs",
      {},
      ...grads.map(([id, x1, y1, x2, y2, s0, s1]) =>
        svgEl("linearGradient", { id: `bcb-f-${id}`, x1: `${x1}%`, y1: `${y1}%`, x2: `${x2}%`, y2: `${y2}%` }, svgEl("stop", { offset: "0%", "stop-color": s0 }), svgEl("stop", { offset: "100%", "stop-color": s1 })),
      ),
      svgEl("filter", { id: "bcb-gl", x: "-20%", y: "-20%", width: "140%", height: "140%" }, svgEl("feGaussianBlur", { stdDeviation: "3.6", result: "blur" }), svgEl("feMerge", {}, svgEl("feMergeNode", { in: "blur" }), svgEl("feMergeNode", { in: "SourceGraphic" }))),
      svgEl("pattern", { id: "bcb-mg", width: "28", height: "28", patternUnits: "userSpaceOnUse" }, svgEl("path", { d: "M 28 0 L 0 0 0 28", fill: "none", stroke: "rgba(148,178,214,0.04)", "stroke-width": "1" })),
    ),
    svgEl("rect", { width: "600", height: "840", fill: "#040507" }),
    ...polys.map(([points, f, stroke]) => svgEl("polygon", { points, fill: `url(#bcb-f-${f})`, stroke, "stroke-width": "1.2" })),
    svgEl("rect", { width: "600", height: "840", fill: "url(#bcb-mg)" }),
    svgEl(
      "g",
      { filter: "url(#bcb-gl)" },
      ...conduits.map(([points, stroke, w, opacity]) => svgEl("polyline", { points, fill: "none", stroke, "stroke-width": w, opacity })),
      ...nodes.map(([cx, cy, r, fill, opacity]) => svgEl("circle", { cx, cy, r, fill, opacity })),
    ),
  );
}

function renderQGauge(rawQ: number): HTMLElement {
  const q = Math.max(0, Math.min(1, Number.isFinite(rawQ) ? rawQ : 0));
  const r = 16;
  const c = 2 * Math.PI * r;
  const off = c * (1 - q);
  return el(
    "div",
    { className: "bcb-q-gauge", title: `Oracle Q-Score ${q.toFixed(2)}` },
    svgEl(
      "svg",
      { width: 40, height: 40, viewBox: "0 0 40 40", "aria-hidden": "true" },
      svgEl("circle", { cx: 20, cy: 20, r, fill: "none", stroke: "var(--b1)", "stroke-width": 3 }),
      svgEl("circle", {
        cx: 20,
        cy: 20,
        r,
        fill: "none",
        stroke: "var(--ac)",
        "stroke-width": 3,
        "stroke-dasharray": c.toFixed(2),
        "stroke-dashoffset": off.toFixed(2),
        "stroke-linecap": "round",
      }),
    ),
    el("span", { className: "bcb-q-gauge-val" }, q.toFixed(2)),
  );
}

const fmtCmd = (a?: readonly string[]) =>
  Array.isArray(a) ? a.map((t) => (/[\s]/.test(t) ? JSON.stringify(t) : t)).join(" ") : "";

interface HelpTipContext {
  openKey: string | null;
  onToggle: (nextKey: string | null) => void;
}

function renderHelpTip(tipKey?: string, fieldLabel?: string, helpCtx?: HelpTipContext): HTMLElement[] {
  const tipText = tipKey && Object.hasOwn(FIELD_HELP_TIPS, tipKey) ? FIELD_HELP_TIPS[tipKey] : "";
  if (!tipText || !tipKey) return [];
  const tipId = `bcb-tip-${tipKey}`;
  const isOpen = helpCtx ? helpCtx.openKey === tipKey : false;
  const btn = el(
    "button",
    {
      type: "button",
      className: "bcb-tip-btn",
      ariaLabel: fieldLabel ? `Help for ${fieldLabel}` : `Help for ${tipKey}`,
      dataset: { focusKey: `tip:${tipKey}` },
      attrs: { "aria-describedby": tipId, "aria-expanded": String(isOpen) },
      onClick: (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        if (helpCtx) {
          helpCtx.onToggle(isOpen ? null : tipKey);
        }
      },
    },
    "?",
  );
  const pop = el("span", { id: tipId, role: "tooltip", className: "bcb-tip-pop" }, tipText);
  return [btn, pop];
}

function fld(
  label: string,
  ctrl: HTMLElement,
  full = false,
  hint?: HTMLElement,
  tipKey?: string,
  focusKey?: string,
  helpCtx?: HelpTipContext,
): HTMLElement {
  const resolvedFocusKey = focusKey || ctrl.dataset.focusKey || `drawer:${label}`;
  if (!ctrl.dataset.focusKey) ctrl.dataset.focusKey = resolvedFocusKey;
  if (
    (ctrl instanceof HTMLInputElement ||
      ctrl instanceof HTMLSelectElement ||
      ctrl instanceof HTMLTextAreaElement) &&
    !ctrl.getAttribute("aria-label")
  ) {
    ctrl.setAttribute("aria-label", label);
  }
  const tipNodes = renderHelpTip(tipKey, label, helpCtx);
  return el(
    "div",
    { className: full ? "bcb-f bcb-ff" : "bcb-f" },
    el("div", { className: "bcb-fl-row" }, el("span", { className: "bcb-fl" }, label), ...tipNodes),
    ctrl,
    hint,
  );
}

function sel(
  val: string,
  opts: ReadonlyArray<[string, string]>,
  disabled: boolean,
  onChg: (v: string) => void,
): HTMLSelectElement {
  const s = el(
    "select",
    { className: "bcb-select", disabled, value: val, onChange: (e) => onChg((e.target as HTMLSelectElement).value) },
    ...opts.map(([v, t]) => el("option", { value: v }, t)),
  );
  s.value = val;
  return s;
}

function inp(
  val: string,
  disabled: boolean,
  onInp: (v: string) => void,
  type = "text",
  cls = "bcb-input",
  placeholder?: string,
  attrs?: Record<string, string | number>,
): HTMLInputElement {
  return el("input", {
    type,
    className: cls,
    placeholder,
    value: val,
    disabled,
    attrs,
    onInput: (e) => onInp((e.target as HTMLInputElement).value),
  });
}

function renderStageTrack(
  bot: BotFleetItem,
  summonedThread?: { conversationId: string; startedAtMs: number },
  onCopyThread?: (convId: string) => void,
): HTMLElement {
  const stage = normalizeStage(bot.stage, bot.status);
  const activeIdx = STAGE_NODES.findIndex((n) => n.key === stage);
  const elapsed = ACTIVE_STAGES.has(stage)
    ? computeElapsedLabel(bot.stage_updated_at, summonedThread?.startedAtMs)
    : null;
  const stageBadgeLabel = elapsed ? `${stage} · ${elapsed}` : stage;
  const badgeCls =
    stage === "stuck"
      ? "bcb-badge-danger"
      : stage === "ready"
        ? "bcb-badge-success"
        : ACTIVE_STAGES.has(stage)
          ? "bcb-badge-info"
          : "bcb-badge-neutral";
  const nodes = STAGE_NODES.map((node, idx) => {
    const cls =
      stage === "stuck"
        ? idx === 0
          ? "err"
          : ""
        : stage === "ready"
          ? "ok"
          : stage === "idle"
            ? idx === 0
              ? "ok"
              : ""
            : idx < activeIdx
              ? "ok"
              : idx === activeIdx
                ? "act"
                : "";
    return el(
      "div",
      { className: cls ? `bcb-sn ${cls}` : "bcb-sn", title: node.key, dataset: { stage: node.key } },
      el("div", { className: "bcb-sb" }),
      el("span", { className: "bcb-sl" }, node.label),
    );
  });
  return el(
    "div",
    { className: "bcb-sbox" },
    el(
      "div",
      { className: "bcb-confirm-top" },
      el("span", { className: `bcb-card-title-row bcb-badge ${badgeCls}` }, renderStageGlyph(stage), stageBadgeLabel),
      el(
        "div",
        { className: "bcb-actions-group" },
        summonedThread && onCopyThread
          ? el(
              "button",
              {
                type: "button",
                className: "bcb-thread-chip",
                dataset: { focusKey: `bot:thread:${bot.bot_key}` },
                title: `Copy thread ID ${summonedThread.conversationId}`,
                onClick: () => onCopyThread(summonedThread.conversationId),
              },
              `Thread ${summonedThread.conversationId.slice(0, 8)} · Copy`,
            )
          : null,
        bot.active_task_id ? el("span", { className: "bcb-mono bcb-confirm-detail" }, bot.active_task_id) : null,
        stage === "stuck" ? el("span", { className: "bcb-badge bcb-badge-danger" }, "stuck") : null,
      ),
    ),
    bot.stage_note
      ? el("div", { className: "bcb-stage-note", title: bot.stage_note }, bot.stage_note)
      : null,
    el("div", { className: "bcb-stage-track" }, ...nodes),
  );
}

function renderDrawerView(
  drawer: ActiveDrawer,
  pendingNode: HTMLElement | null,
  onRender: () => void,
  onClose: () => void,
  onPreview: () => void,
  onDraftEdit: () => void,
  onSummonChat?: () => void,
  onOpenRepoPath?: (repoPath: string) => void,
  canSummonChat = true,
  intelligenceConfig?: IntelligenceConfigSummary | null,
  onForceClose?: () => void,
  extra?: {
    repoConfig?: RepoConfigSummary | null;
    helpCtx?: HelpTipContext;
    intelUi?: {
      testing: boolean;
      result: { ok: boolean; detail: string } | null;
      onTest: () => void;
      onIndexMemory: () => void;
    };
    onJumpCreateBot?: () => void;
  },
): HTMLElement {
  const busy = "submitting" in drawer ? drawer.submitting : false;
  const mono = "bcb-input bcb-mono";
  const helpCtx = extra?.helpCtx;
  const toOpts = (xs: readonly string[]): Array<[string, string]> => xs.map((x) => [x, x]);
  let title: string;
  let fields: HTMLElement[];
  const actions: HTMLElement[] = [];
  let unsavedBar: HTMLElement | null = null;

  const renderEffortBarField = (
    labelText: string,
    focusPrefix: string,
    currentVal: "" | ThinkingEffort,
    defaultLabel: string,
    effectiveBaseModel: string,
    effectiveFallbackEffort: ThinkingEffort,
    tipKey: string,
    onSelectEffort: (next: "" | ThinkingEffort) => void,
  ): HTMLElement => {
    const chosenEffort: ThinkingEffort = currentVal || effectiveFallbackEffort;
    const resolved = resolveModelAndEffortUi(effectiveBaseModel, chosenEffort);
    const barBtns: HTMLElement[] = [
      el(
        "button",
        {
          type: "button",
          className: `bcb-effort-pill${currentVal === "" ? " is-active" : ""}`,
          disabled: busy,
          dataset: { focusKey: `drawer:${focusPrefix}:default` },
          attrs: { "aria-pressed": String(currentVal === "") },
          onClick: () => {
            onSelectEffort("");
            onDraftEdit();
            onRender();
          },
        },
        defaultLabel,
      ),
      ...THINKING_EFFORT_OPTIONS.map(([lvl]) =>
        el(
          "button",
          {
            type: "button",
            className: `bcb-effort-pill${currentVal === lvl ? " is-active" : ""}`,
            disabled: busy,
            title: `${formatThinkingEffort(lvl)} (${THINKING_EFFORT_BUDGETS[lvl]} tokens)`,
            dataset: { focusKey: `drawer:${focusPrefix}:${lvl}` },
            attrs: { "aria-pressed": String(currentVal === lvl) },
            onClick: () => {
              onSelectEffort(lvl);
              onDraftEdit();
              onRender();
            },
          },
          formatEffortShortLabel(lvl),
        ),
      ),
    ];
    const clampNote = resolved.clamped
      ? el(
          "span",
          { className: "bcb-clamp-pill" },
          `Auto-routed: ${formatThinkingEffort(resolved.requestedEffort)} \u2192 ${formatThinkingEffort(resolved.effectiveEffort)} (${formatModelShortLabel(resolved.baseModel)} ceiling: ${formatEffortShortLabel(resolved.ceiling)})`,
        )
      : el(
          "span",
          { className: "bcb-confirm-detail" },
          `Effective budget: ${formatThinkingEffort(resolved.effectiveEffort)} (${resolved.budgetTokens.toLocaleString()} tokens)`,
        );
    return el(
      "div",
      { className: "bcb-f bcb-ff" },
      el("div", { className: "bcb-fl-row" }, el("span", { className: "bcb-fl" }, labelText), ...renderHelpTip(tipKey, labelText, helpCtx)),
      el("div", { className: "bcb-effort-bar", role: "group", ariaLabel: labelText }, ...barBtns),
      clampNote,
    );
  };

  if (drawer.kind === "guide") {
    title = "Better Call Bot Guide";
    fields = [
      el(
        "div",
        { className: "bcb-f bcb-ff bcb-guide-list" },
        ...BCB_USER_GUIDE_SECTIONS.map((sec, idx) => {
          const isOpen = drawer.openSection === idx;
          return el(
            "div",
            { className: "bcb-accordion" },
            el(
              "button",
              {
                type: "button",
                className: "bcb-accordion-head",
                ariaExpanded: String(isOpen),
                dataset: { focusKey: `guide:sec:${sec.id}` },
                onClick: () => {
                  drawer.openSection = isOpen ? -1 : idx;
                  onRender();
                },
              },
              el("span", {}, sec.title),
              el("span", { className: "bcb-confirm-detail" }, isOpen ? "\u25be" : "\u25b8"),
            ),
            isOpen
              ? el(
                  "div",
                  { className: "bcb-accordion-body" },
                  el(
                    "ul",
                    { className: "bcb-guide-step" },
                    ...sec.bullets.map((line) => el("li", {}, line)),
                  ),
                )
              : null,
          );
        }),
      ),
    ];
    if (extra?.onJumpCreateBot) {
      actions.push(
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-primary bcb-btn-sm",
            dataset: { focusKey: "guide:create-bot" },
            onClick: () => extra.onJumpCreateBot?.(),
          },
          "+ Create New Bot",
        ),
      );
    }
  } else if (drawer.kind === "bot") {
    const d = drawer.draft;
    title = d.createOnly ? "+ Create New Bot" : `Configure ${d.name}`;
    const syncMB = (m: BotMode, b: LlmBackend) => {
      d.mode = m;
      d.autoSwitchHint = m === "auto" && b === "ide";
      d.llm_backend = d.autoSwitchHint ? "local_http" : b;
      if (d.llm_backend === "ide") {
        d.llm_endpoint = "";
      } else {
        d.showAdvanced = true;
      }
      onDraftEdit();
      onRender();
    };
    const isReadOnlyBlockedAuto =
      d.mode === "auto" && (READ_ONLY_ROLES.has(d.role) || READ_ONLY_DEPARTMENTS.has(d.department));
    const hint = el(
      "span",
      { className: d.autoSwitchHint ? "bcb-confirm-detail bcb-fhw" : "bcb-confirm-detail" },
      d.autoSwitchHint
        ? "Switched to Local AI Server: Full Auto requires local_http or official_api."
        : BACKEND_DESCRIPTIONS[d.llm_backend],
    );
    const endpointPlaceholder =
      d.llm_backend === "ide"
        ? "(Unused for Antigravity IDE)"
        : d.llm_backend === "official_api"
          ? "https://api.openai.com/v1/chat/completions"
          : "http://127.0.0.1:11434/v1/chat/completions";
    const renderModelField = (
      labelText: string,
      fieldId: string,
      val: string,
      customMode: boolean,
      defaultOptLabel: string,
      placeholder: string,
      onUpdate: (nextVal: string, nextCustomMode: boolean) => void,
      fullWidth = false,
      tipKey?: string,
      hintEl?: HTMLElement,
    ): HTMLElement => {
      const selectVal = customMode ? CUSTOM_MODEL_SENTINEL : val.trim();
      const opts: Array<[string, string]> = [
        ["", defaultOptLabel],
        ...GEMINI_MODEL_PRESETS,
        [CUSTOM_MODEL_SENTINEL, "Custom / Local model..."],
      ];
      const picker = sel(selectVal, opts, busy, (nextSel) => {
        if (nextSel === CUSTOM_MODEL_SENTINEL) {
          onUpdate(customMode ? val : "", true);
        } else {
          onUpdate(nextSel, false);
        }
        onDraftEdit();
        onRender();
      });
      picker.dataset.focusKey = `drawer:${fieldId}:select`;
      picker.setAttribute("aria-label", labelText);

      const customInp = customMode
        ? inp(val, busy, (v) => { onUpdate(v, true); onDraftEdit(); onRender(); }, "text", mono, placeholder)
        : null;
      if (customInp) {
        customInp.dataset.focusKey = `drawer:${fieldId}:custom`;
        customInp.setAttribute("aria-label", `${labelText} custom ID`);
      }

      return el(
        "div",
        { className: fullWidth ? "bcb-f bcb-ff" : "bcb-f" },
        el("div", { className: "bcb-fl-row" }, el("span", { className: "bcb-fl" }, labelText), ...renderHelpTip(tipKey, labelText, helpCtx)),
        el(
          "div",
          { className: "bcb-f", attrs: { style: "flex-direction:column;align-items:stretch;gap:6px" } },
          picker,
          customInp,
        ),
        hintEl,
      );
    };

    const deptOpts: Array<[string, string]> = BOT_DEPARTMENTS.map((dept) => [
      dept,
      DEPARTMENT_LABELS[dept],
    ]);
    const roleOptions = toOpts(Array.from(new Set([...BOT_ROLES, d.role].filter(Boolean))));
    const legacyTierOptions: Array<[string, string]> = [
      ["tier_1_local", "tier_1_local"],
      ["tier_2_balanced", "tier_2_balanced"],
      ["tier_3_deep", "tier_3_deep"],
    ];
    if (d.model_tier && !legacyTierOptions.some(([k]) => k === d.model_tier)) {
      legacyTierOptions.push([d.model_tier, d.model_tier]);
    }
    const repoCfg = extra?.repoConfig;
    const resolvedEffective = resolveEffectiveBotConfigUi(
      {
        bot_key: d.name,
        name: d.name,
        model_name: d.model_name.trim() || null,
        thinking_effort: d.thinking_effort.trim() || null,
        model_tier: d.model_tier,
      },
      repoCfg,
    );
    const inheritedModel = resolvedEffective.baseModel;
    const inheritedEffort = resolvedEffective.requestedEffort;

    fields = [];
    if (d.createOnly) {
      fields.push(
        el(
          "div",
          { className: "bcb-f bcb-ff bcb-tpl-bar" },
          el("span", { className: "bcb-fl" }, "Quick-Start Templates"),
          el(
            "div",
            { className: "bcb-actions-group" },
            ...BOT_QUICK_TEMPLATES.map((tpl) =>
              el(
                "button",
                {
                  type: "button",
                  className: `bcb-btn bcb-btn-sm bcb-tpl-chip${d.name.trim() === tpl.name ? " bcb-btn-primary" : ""}`,
                  disabled: busy,
                  dataset: { focusKey: `drawer:tpl:${tpl.id}` },
                  onClick: () => {
                    d.name = tpl.name;
                    d.department = tpl.department;
                    d.role = tpl.role;
                    d.model_name = tpl.model_name;
                    d.thinking_effort = tpl.thinking_effort;
                    d.model_tier = tpl.model_tier;
                    d.goal = tpl.goal;
                    d.instructions = tpl.instructions;
                    d.customModelMode = false;
                    d.departmentTouched = true;
                    d.modelTouched = true;
                    d.confirmDiscardClose = false;
                    onDraftEdit();
                    onRender();
                  },
                },
                tpl.label,
              ),
            ),
          ),
        ),
      );
    }

    fields.push(
      fld("Bot Name", inp(d.name, !d.createOnly || busy, (v) => {
        const prevBase = resolvedEffective.baseModel;
        d.name = v;
        let syncedSelects = false;
        if (d.createOnly && !d.departmentTouched) {
          const nextDept = inferDepartmentUi(v, d.role);
          if (nextDept !== d.department) {
            d.department = nextDept;
            syncedSelects = true;
          }
        }
        onDraftEdit();
        const nextBase = resolveEffectiveBotConfigUi(
          {
            bot_key: v,
            name: v,
            model_name: d.model_name.trim() || null,
            thinking_effort: d.thinking_effort.trim() || null,
            model_tier: d.model_tier,
          },
          repoCfg,
        ).baseModel;
        if (syncedSelects || nextBase !== prevBase) onRender();
      }, "text", mono, "ui-designer"), false, undefined, "name", "drawer:Name", helpCtx),
      fld("Team", sel(d.department, deptOpts, busy, (v) => {
        d.department = v as BotDepartment;
        d.departmentTouched = true;
        onDraftEdit();
        onRender();
      }), false, undefined, "department", "drawer:Department", helpCtx),
      fld(
        "Approval Mode",
        sel(d.mode, [["semi", "Review First (For Review)"], ["auto", "Full Auto (Beta \u2014 apply if checks pass)"]], busy, (v) => syncMB(v as BotMode, d.llm_backend)),
        false,
        el(
          "span",
          { className: isReadOnlyBlockedAuto ? "bcb-confirm-detail bcb-fhw" : "bcb-confirm-detail" },
          isReadOnlyBlockedAuto
            ? "Full Auto is blocked for read-only roles or Research/Audit teams. Choose Review First or Build team."
            : d.mode === "semi"
              ? "Safe: proposes changes for For Review approval first."
              : "Applies automatically when all safety gates pass.",
        ),
        "mode",
        "drawer:Mode",
        helpCtx,
      ),
      renderModelField(
        "AI Model",
        "bot-model",
        d.model_name,
        d.customModelMode,
        "(Use Workspace Default)",
        "e.g. local-coder:32b",
        (nextVal, nextCustom) => {
          d.model_name = nextVal;
          d.customModelMode = nextCustom;
          d.modelTouched = true;
        },
        false,
        "model_name",
        el(
          "span",
          { className: "bcb-confirm-detail" },
          resolvedEffective.modelSource === "bot_profile"
            ? `Explicit Bot-Profile choice (${formatModelShortLabel(resolvedEffective.baseModel)}).`
            : resolvedEffective.modelSource === "workspace_default"
              ? `Inherits Workspace Default: ${formatModelShortLabel(resolvedEffective.baseModel)}.`
              : resolvedEffective.modelSource === "model_tier_map"
                ? `Inherits legacy tier map (${d.model_tier || "tier_2_balanced"}): ${formatModelShortLabel(resolvedEffective.baseModel)}.`
                : `Role fallback: ${formatModelShortLabel(resolvedEffective.baseModel)}.`,
        ),
      ),
      renderEffortBarField(
        "Thinking Effort",
        "bot-effort",
        d.thinking_effort,
        repoCfg?.default_thinking_effort
          ? `(Use Workspace Default: ${formatEffortShortLabel(repoCfg.default_thinking_effort)})`
          : "(Use Workspace Default)",
        inheritedModel,
        inheritedEffort,
        "thinking_effort",
        (nextEff) => {
          d.thinking_effort = nextEff;
        },
      ),
      fld(
        "Goal",
        inp(d.goal, busy, (v) => { d.goal = v; onDraftEdit(); }, "text", "bcb-input", "What should this bot do?"),
        true,
        undefined,
        "goal",
        "drawer:Goal",
        helpCtx,
      ),
      fld(
        "Instructions",
        el("textarea", {
          className: "bcb-input bcb-ta",
          placeholder: "Rules or style notes for this bot",
          value: d.instructions,
          disabled: busy,
          attrs: { rows: 3 },
          onInput: (e) => {
            d.instructions = (e.target as HTMLTextAreaElement).value;
            onDraftEdit();
          },
        }),
        true,
        undefined,
        "instructions",
        "drawer:Instructions",
        helpCtx,
      ),
      fld(
        "Assigned Skills (optional)",
        inp(d.skills, busy, (v) => { d.skills = v; onDraftEdit(); }, "text", mono, "a11y-debugging, security-audit"),
        false,
        undefined,
        "skills",
        "drawer:Skills",
        helpCtx,
      ),
      el(
        "div",
        { className: "bcb-f" },
        el("div", { className: "bcb-fl-row" }, el("span", { className: "bcb-fl" }, "Lifecycle"), ...renderHelpTip("ephemeral", "Lifecycle", helpCtx)),
        el(
          "label",
          { className: "bcb-switch" },
          el("input", {
            type: "checkbox",
            checked: d.ephemeral,
            disabled: busy || (!d.createOnly && !d.ephemeral),
            ariaLabel: "Temporary sprint specialist",
            dataset: { focusKey: "drawer:ephemeral" },
            onChange: (ev) => {
              d.ephemeral = (ev.target as HTMLInputElement).checked;
              onDraftEdit();
              onRender();
            },
          }),
          d.ephemeral ? "Temporary Specialist (auto-retires on sprint end)" : "Permanent Bot (.bots/)",
        ),
      ),
      el(
        "button",
        {
          type: "button",
          className: "bcb-btn bcb-btn-ghost bcb-btn-sm bcb-ff bcb-adv-toggle",
          ariaExpanded: String(d.showTriggerOptions),
          dataset: { focusKey: "drawer:trigger-toggle" },
          onClick: () => {
            d.showTriggerOptions = !d.showTriggerOptions;
            onRender();
          },
        },
        d.showTriggerOptions
          ? "\u25be Hide Schedule & File Triggers"
          : "\u25b8 When to Run (Manual / Schedule / File Watch)",
      ),
    );

    if (d.showTriggerOptions) {
      fields.push(
        fld(
          "When to Run",
          sel(
            d.trigger_type,
            [
              ["manual", "Manual (only when I ask)"],
              ["schedule", "On a Schedule (timer)"],
              ["event", "When Files Change"],
            ],
            busy,
            (v) => {
              const nextTrig = v as TriggerType;
              d.trigger_type = nextTrig;
              if (nextTrig === "manual") {
                d.cron = "";
                d.watch_globs = "";
                d.customCronMode = false;
                d.customWatchMode = false;
              } else if (nextTrig === "schedule") {
                d.watch_globs = "";
                d.customWatchMode = false;
                if (!d.cron.trim() && !d.customCronMode) {
                  d.cron = "0 * * * *";
                }
              } else if (nextTrig === "event") {
                d.cron = "";
                d.customCronMode = false;
                if (!d.watch_globs.trim() && !d.customWatchMode) {
                  d.watch_globs = "src/**, tests/**";
                }
              }
              onDraftEdit();
              onRender();
            },
          ),
          false,
          undefined,
          "trigger_type",
          "drawer:Trigger",
          helpCtx,
        ),
      );
      if (d.trigger_type === "schedule") {
        const schedCustomActive = d.customCronMode || isCustomScheduleValue(d.cron);
        const schedOpts: Array<[string, string]> = [
          ...(!d.cron.trim() && !schedCustomActive ? [["", "Choose a schedule..."] as [string, string]] : []),
          ...SCHEDULE_PRESETS,
          [CUSTOM_PRESET_SENTINEL, "Custom schedule..."],
        ];
        const schedSelectVal = schedCustomActive ? CUSTOM_PRESET_SENTINEL : d.cron.trim();
        const schedSelect = sel(schedSelectVal, schedOpts, busy, (nextSel) => {
          if (nextSel === CUSTOM_PRESET_SENTINEL) {
            d.customCronMode = true;
          } else {
            d.customCronMode = false;
            d.cron = nextSel;
          }
          onDraftEdit();
          onRender();
        });
        schedSelect.dataset.focusKey = "drawer:cron-select";
        schedSelect.setAttribute("aria-label", "Schedule");
        const schedCustom = schedCustomActive
          ? inp(d.cron, busy, (v) => { d.cron = v; onDraftEdit(); }, "text", mono, "*/15 * * * *")
          : null;
        if (schedCustom) {
          schedCustom.dataset.focusKey = "drawer:cron-custom";
          schedCustom.setAttribute("aria-label", "Custom cron schedule");
        }
        fields.push(
          el(
            "div",
            { className: "bcb-f" },
            el("div", { className: "bcb-fl-row" }, el("span", { className: "bcb-fl" }, "Schedule"), ...renderHelpTip("cron", "Schedule", helpCtx)),
            el(
              "div",
              { className: "bcb-f", attrs: { style: "flex-direction:column;align-items:stretch;gap:6px" } },
              schedSelect,
              schedCustom,
            ),
          ),
        );
      }
      if (d.trigger_type === "event") {
        const canonicalWatch = canonicalWatchPresetValue(d.watch_globs);
        const watchCustomActive = d.customWatchMode || isCustomWatchValue(d.watch_globs);
        const watchOpts: Array<[string, string]> = [
          ...(!canonicalWatch && !watchCustomActive ? [["", "Choose files to watch..."] as [string, string]] : []),
          ...WATCH_FILE_PRESETS,
          [CUSTOM_PRESET_SENTINEL, "Custom file patterns..."],
        ];
        const watchSelectVal = watchCustomActive ? CUSTOM_PRESET_SENTINEL : canonicalWatch;
        const watchSelect = sel(watchSelectVal, watchOpts, busy, (nextSel) => {
          if (nextSel === CUSTOM_PRESET_SENTINEL) {
            d.customWatchMode = true;
          } else {
            d.customWatchMode = false;
            d.watch_globs = nextSel;
          }
          onDraftEdit();
          onRender();
        });
        watchSelect.dataset.focusKey = "drawer:watch-select";
        watchSelect.setAttribute("aria-label", "Watch Files");
        const watchCustom = watchCustomActive
          ? inp(d.watch_globs, busy, (v) => { d.watch_globs = v; onDraftEdit(); }, "text", mono, "src/**/*.py, tests/**/*.py")
          : null;
        if (watchCustom) {
          watchCustom.dataset.focusKey = "drawer:watch-custom";
          watchCustom.setAttribute("aria-label", "Custom watch file patterns");
        }
        fields.push(
          el(
            "div",
            { className: "bcb-f bcb-ff" },
            el("div", { className: "bcb-fl-row" }, el("span", { className: "bcb-fl" }, "Watch Files"), ...renderHelpTip("watch_globs", "Watch Files", helpCtx)),
            el(
              "div",
              { className: "bcb-f", attrs: { style: "flex-direction:column;align-items:stretch;gap:6px" } },
              watchSelect,
              watchCustom,
            ),
          ),
        );
      }
    }

    fields.push(
      el(
        "button",
        {
          type: "button",
          className: "bcb-btn bcb-btn-ghost bcb-btn-sm bcb-ff bcb-adv-toggle",
          ariaExpanded: String(d.showAdvanced),
          dataset: { focusKey: "drawer:adv-toggle" },
          onClick: () => {
            d.showAdvanced = !d.showAdvanced;
            onRender();
          },
        },
        d.showAdvanced
          ? "\u25be Hide Advanced Options"
          : "\u25b8 Show Advanced Options (Where it runs, Role, Legacy Tier)",
      ),
    );

    if (d.showAdvanced) {
      fields.push(
        fld(
          "Where It Runs (0 UI secrets)",
          sel(
            d.llm_backend,
            [
              ["ide", "Antigravity IDE (Current session)"],
              ["local_http", "Local AI Server ($0 local)"],
              ["official_api", "Cloud API (BCB_API_KEY env)"],
            ],
            busy,
            (v) => syncMB(d.mode, v as LlmBackend),
          ),
          false,
          hint,
          "llm_backend",
          "drawer:LLM Backend",
          helpCtx,
        ),
        ...(d.llm_backend !== "ide"
          ? [fld("Server URL", inp(d.llm_endpoint, busy, (v) => { d.llm_endpoint = v; onDraftEdit(); }, "text", mono, endpointPlaceholder), false, undefined, "llm_endpoint", "drawer:LLM Endpoint", helpCtx)]
          : []),
        fld("Role Template", sel(d.role, roleOptions, busy, (v) => {
          d.role = v;
          if (d.createOnly && !d.departmentTouched) {
            const nextDept = inferDepartmentUi(d.name, v);
            if (nextDept !== d.department) {
              d.department = nextDept;
            }
          }
          onDraftEdit();
          onRender();
        }), false, undefined, "role", "drawer:Role", helpCtx),
        fld("Rest Time (seconds)", inp(d.cooldown_seconds, busy, (v) => { d.cooldown_seconds = v; onDraftEdit(); }, "number", "bcb-input", undefined, { min: 60, step: 1 }), false, undefined, "cooldown_seconds", "drawer:Cooldown (s)", helpCtx),
        fld("Legacy Tier Fallback", sel(d.model_tier, legacyTierOptions, busy, (v) => { d.model_tier = v; onDraftEdit(); onRender(); }), false, undefined, "model_tier", "drawer:Model Tier", helpCtx),
      );
    }

    if (d.confirmDiscardClose) {
      unsavedBar = el(
        "div",
        { className: "bcb-unsaved-bar", role: "alert" },
        el("span", {}, "You have unsaved changes. Discard them?"),
        el(
          "div",
          { className: "bcb-actions-group" },
          el(
            "button",
            {
              type: "button",
              className: "bcb-btn bcb-btn-sm",
              dataset: { focusKey: "drawer:close-keep" },
              onClick: () => {
                d.confirmDiscardClose = false;
                onRender();
              },
            },
            "Keep Editing",
          ),
          el(
            "button",
            {
              type: "button",
              className: "bcb-btn bcb-btn-danger bcb-btn-sm",
              dataset: { focusKey: "drawer:close-discard" },
              onClick: () => (onForceClose ? onForceClose() : onClose()),
            },
            "Discard Changes",
          ),
        ),
      );
    }

    actions.push(
      el(
        "label",
        { className: "bcb-switch" },
        el("input", {
          type: "checkbox",
          checked: d.enabled,
          disabled: busy,
          dataset: { focusKey: "drawer:enabled" },
          onChange: (e) => {
            d.enabled = (e.target as HTMLInputElement).checked;
            onDraftEdit();
          },
        }),
        "Enabled",
      ),
      el("button", { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", disabled: busy, onClick: onPreview }, busy ? "Previewing..." : "Preview Changes"),
    );
  } else if (drawer.kind === "run_task") {
    const d = drawer.draft;
    const isIde = d.backend === "ide";
    title = isIde ? `Summon ${d.botName} in Antigravity Chat` : `Run ${d.botName}`;
    const infoHint = el(
      "span",
      { className: "bcb-confirm-detail bcb-ff" },
      isIde
        ? canSummonChat
          ? `IDE worker (${d.mode}): Summon launches a background Antigravity chat (~15\u201345s to boot; check left sidebar Chats to watch live) or Queue writes an inbox task.`
          : `Global Sidebar has no attached chat surface. Click Copy Summon Prompt to paste into any project chat, or open BCB from a project chat side pane for 1-click Summon.`
        : `HTTP worker (${d.backend}, ${d.mode}): Previews an inbox task and optionally spawns detached execution.`,
    );
    fields = [
      infoHint,
      fld("Task Goal", inp(d.goal, busy, (v) => { d.goal = v; onDraftEdit(); }, "text", "bcb-input", `Scoped goal for ${d.botName}`), true),
      fld("Target Files (optional)", inp(d.target_files, busy, (v) => { d.target_files = v; onDraftEdit(); }, "text", mono, "src/app.py, tests/test_app.py"), true),
      fld(
        "Task Details / Prompt",
        el("textarea", {
          className: "bcb-input bcb-ta",
          placeholder: "Describe the scoped bug fix, audit, or improvement task",
          value: d.body,
          disabled: busy,
          attrs: { rows: 3 },
          onInput: (e) => {
            d.body = (e.target as HTMLTextAreaElement).value;
            onDraftEdit();
          },
        }),
        true,
      ),
    ];
    if (!isIde) {
      actions.push(
        el(
          "label",
          { className: "bcb-switch" },
          el("input", {
            type: "checkbox",
            checked: d.run_now,
            disabled: busy,
            dataset: { focusKey: "drawer:run_now" },
            onChange: (e) => {
              d.run_now = (e.target as HTMLInputElement).checked;
              onDraftEdit();
            },
          }),
          "Run immediately",
        ),
        el("button", { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", disabled: busy, onClick: onPreview }, busy ? "Previewing..." : "Preview Task Run"),
      );
    } else {
      actions.push(
        el("button", { type: "button", className: "bcb-btn bcb-btn-sm", disabled: busy, onClick: onPreview }, busy ? "Previewing..." : "Preview Inbox Queue"),
        ...(onSummonChat
          ? [el("button", { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", disabled: busy, onClick: onSummonChat }, canSummonChat ? "Summon in New Chat" : "Copy Summon Prompt")]
          : []),
      );
    }
  } else if (drawer.kind === "open_repo") {
    const d = drawer.draft;
    title = "Switch Workspace Repository";
    const openBtn = el(
      "button",
      {
        type: "button",
        className: "bcb-btn bcb-btn-primary bcb-btn-sm",
        disabled: busy || !d.path.trim(),
        onClick: () => {
          onOpenRepoPath?.(d.path.trim());
        },
      },
      busy ? "Opening..." : "Open Workspace",
    );
    const pathInp = inp(d.path, busy, (v) => {
      d.path = v;
      openBtn.disabled = busy || !v.trim();
    }, "text", mono, "/path/to/your-repo");
    fields = [
      fld(
        "Repository Path",
        pathInp,
        true,
        el("span", { className: "bcb-confirm-detail" }, "Enter the absolute local path to any git repository."),
      ),
    ];
    actions.push(openBtn);
  } else {
    const d = drawer.draft;
    title = "Settings";
    const detectedEnv =
      intelligenceConfig?.detected_env_var ||
      intelligenceConfig?.decision_detected_env ||
      intelligenceConfig?.decision_api_key_env ||
      "BCB_GEMINI_API_KEY";
    const dReady = Boolean(intelligenceConfig?.decision_api_key_detected);
    const mReady = Boolean(intelligenceConfig?.memory_api_key_detected);
    const keyDetected = Boolean(intelligenceConfig?.api_key_detected) || (dReady && mReady);
    const keyBadgeLabel = keyDetected ? `${detectedEnv} ready` : `${detectedEnv} / GEMINI_API_KEY not set`;
    const keyBadgeTitle = keyDetected
      ? `${detectedEnv} is detected in host environment (0 secret values shown).`
      : "Export BCB_GEMINI_API_KEY or GEMINI_API_KEY in ~/.config/environment.d/ or shell to enable cloud calls.";

    const renderTierModelField = (
      labelText: string,
      tierKey: "tier_1_local" | "tier_2_balanced" | "tier_3_deep",
      placeholder: string,
      fullWidth = false,
    ): HTMLElement => {
      const val = d[tierKey];
      const customMode = d.customTierModes[tierKey];
      const selectVal = customMode ? CUSTOM_MODEL_SENTINEL : val.trim();
      const opts: Array<[string, string]> = [
        ["", "(Use built-in effort default)"],
        ...GEMINI_MODEL_PRESETS,
        [CUSTOM_MODEL_SENTINEL, "Custom / Local model..."],
      ];
      const picker = sel(selectVal, opts, busy, (nextSel) => {
        if (nextSel === CUSTOM_MODEL_SENTINEL) {
          d.customTierModes[tierKey] = true;
          if (!customMode) d[tierKey] = "";
        } else {
          d.customTierModes[tierKey] = false;
          d[tierKey] = nextSel;
        }
        onDraftEdit();
        onRender();
      });
      picker.dataset.focusKey = `drawer:${tierKey}:select`;
      picker.setAttribute("aria-label", labelText);

      const customInp = customMode
        ? inp(val, busy, (v) => { d[tierKey] = v; onDraftEdit(); }, "text", mono, placeholder)
        : null;
      if (customInp) {
        customInp.dataset.focusKey = `drawer:${tierKey}:custom`;
        customInp.setAttribute("aria-label", `${labelText} custom ID`);
      }

      return el(
        "div",
        { className: fullWidth ? "bcb-f bcb-ff" : "bcb-f" },
        el("span", { className: "bcb-fl" }, labelText),
        el(
          "div",
          { className: "bcb-f", attrs: { style: "flex-direction:column;align-items:stretch;gap:6px" } },
          picker,
          customInp,
        ),
      );
    };

    const renderIntelSwitchRow = (
      labelText: string,
      tipKey: "decision_enabled" | "visual_qa_enabled" | "memory_enabled",
      checked: boolean,
      focusKey: string,
      subText: string,
      onToggle: (nextVal: boolean) => void,
    ): HTMLElement =>
      el(
        "div",
        { className: "bcb-intel-row" },
        el(
          "div",
          { className: "bcb-intel-meta" },
          el("div", { className: "bcb-fl-row" }, el("strong", {}, labelText), ...renderHelpTip(tipKey, labelText, helpCtx)),
          el("span", { className: "bcb-confirm-detail" }, subText),
        ),
        el(
          "label",
          { className: "bcb-switch" },
          el("input", {
            type: "checkbox",
            checked,
            disabled: busy,
            ariaLabel: labelText,
            dataset: { focusKey },
            onChange: (ev) => {
              onToggle((ev.target as HTMLInputElement).checked);
              onDraftEdit();
              onRender();
            },
          }),
          checked ? "ON" : "OFF",
        ),
      );

    const defModelSelectVal = d.customDefaultModelMode ? CUSTOM_MODEL_SENTINEL : d.default_model.trim();
    const defModelOpts: Array<[string, string]> = [
      ["", "(Use built-in role fallback)"],
      ...GEMINI_MODEL_PRESETS,
      [CUSTOM_MODEL_SENTINEL, "Custom / Local model..."],
    ];
    const defModelPicker = sel(defModelSelectVal, defModelOpts, busy, (nextSel) => {
      const wasCustom = d.customDefaultModelMode;
      if (nextSel === CUSTOM_MODEL_SENTINEL) {
        d.customDefaultModelMode = true;
        if (!wasCustom) d.default_model = "";
      } else {
        d.customDefaultModelMode = false;
        d.default_model = nextSel;
      }
      onDraftEdit();
      onRender();
    });
    defModelPicker.dataset.focusKey = "drawer:default_model:select";
    defModelPicker.setAttribute("aria-label", "Default AI Model");
    const defModelCustom = d.customDefaultModelMode
      ? inp(d.default_model, busy, (v) => { d.default_model = v; onDraftEdit(); onRender(); }, "text", mono, "e.g. local-coder:32b")
      : null;
    if (defModelCustom) {
      defModelCustom.dataset.focusKey = "drawer:default_model:custom";
      defModelCustom.setAttribute("aria-label", "Custom Default AI Model ID");
    }

    const defEffectiveBase = d.default_model.trim() || DEFAULT_HYDROGEN_MODEL;
    const defaultsSection = el(
      "div",
      { className: "bcb-f bcb-ff bcb-accordion" },
      el(
        "button",
        {
          type: "button",
          className: "bcb-accordion-head",
          ariaExpanded: String(d.openSections.defaults),
          dataset: { focusKey: "drawer:sec-defaults" },
          onClick: () => {
            d.openSections.defaults = !d.openSections.defaults;
            onRender();
          },
        },
        el("span", {}, "1. Defaults (Model & Thinking Effort)"),
        el("span", { className: "bcb-confirm-detail" }, d.openSections.defaults ? "\u25be" : "\u25b8"),
      ),
      d.openSections.defaults
        ? el(
            "div",
            { className: "bcb-accordion-body" },
            el(
              "div",
              { className: "bcb-hierarchy-note" },
              "Priority Order: 1) Bot-Profile custom choice \u2192 2) Workspace 1. Defaults (applies ONLY when a bot keeps Use Workspace Default) \u2192 3) Role Fallback. Never overrides custom bots.",
            ),
            el(
              "div",
              { className: "bcb-fg" },
              el(
                "div",
                { className: "bcb-f bcb-ff" },
                el("div", { className: "bcb-fl-row" }, el("span", { className: "bcb-fl" }, "Default AI Model"), ...renderHelpTip("default_model", "Default AI Model", helpCtx)),
                defModelPicker,
                defModelCustom,
              ),
              renderEffortBarField(
                "Default Thinking Effort",
                "def-effort",
                d.default_thinking_effort,
                "(Role Fallback)",
                defEffectiveBase,
                DEFAULT_THINKING_EFFORT,
                "default_thinking_effort",
                (nextEff) => {
                  d.default_thinking_effort = nextEff;
                },
              ),
              (() => {
                const handoffSel = sel(
                  d.handoff_mode,
                  [
                    ["full_file", "Full File (Default \u2014 uncut .bcb/runs/)"],
                    ["balanced", "Balanced (standard inline caps)"],
                    ["compact", "Compact (tightest inline caps)"],
                  ],
                  busy,
                  (v) => {
                    d.handoff_mode = (v === "compact" || v === "balanced" ? v : "full_file");
                    onDraftEdit();
                  },
                );
                handoffSel.dataset.focusKey = "drawer:handoff_mode";
                handoffSel.setAttribute("aria-label", "Handoff Context Mode");
                return el(
                  "div",
                  { className: "bcb-f bcb-ff" },
                  el("div", { className: "bcb-fl-row" }, el("span", { className: "bcb-fl" }, "Handoff Context Mode"), ...renderHelpTip("handoff_mode", "Handoff Context Mode", helpCtx)),
                  handoffSel,
                );
              })(),
              el(
                "button",
                {
                  type: "button",
                  className: "bcb-btn bcb-btn-ghost bcb-btn-sm bcb-ff bcb-adv-toggle",
                  ariaExpanded: String(d.showAdvanced),
                  dataset: { focusKey: "drawer:cfg-adv-toggle" },
                  onClick: () => {
                    d.showAdvanced = !d.showAdvanced;
                    onRender();
                  },
                },
                d.showAdvanced ? "\u25be Hide Legacy Tier Map" : "\u25b8 Legacy Tier Overrides (compatibility)",
              ),
              ...(d.showAdvanced
                ? [
                    renderTierModelField("Low (tier_1_local)", "tier_1_local", "local-fast:8b"),
                    renderTierModelField("Mid (tier_2_balanced)", "tier_2_balanced", "local-coder:32b"),
                    renderTierModelField("High (tier_3_deep)", "tier_3_deep", "api-reasoning-model", true),
                  ]
                : []),
            ),
          )
        : null,
    );

    const checksSection = el(
      "div",
      { className: "bcb-f bcb-ff bcb-accordion" },
      el(
        "button",
        {
          type: "button",
          className: "bcb-accordion-head",
          ariaExpanded: String(d.openSections.checks),
          dataset: { focusKey: "drawer:sec-checks" },
          onClick: () => {
            d.openSections.checks = !d.openSections.checks;
            onRender();
          },
        },
        el("span", {}, "2. Tests & Checks"),
        el("span", { className: "bcb-confirm-detail" }, d.openSections.checks ? "\u25be" : "\u25b8"),
      ),
      d.openSections.checks
        ? el(
            "div",
            { className: "bcb-accordion-body" },
            el(
              "div",
              { className: "bcb-fg" },
              fld(
                "Approval Style",
                sel(
                  d.default_mode,
                  [["", "(Let each bot decide)"], ["semi", "Review First (Recommended)"], ["auto", "Full Auto"]],
                  busy,
                  (v) => { d.default_mode = v as "" | BotMode; onDraftEdit(); },
                ),
                false,
                undefined,
                "default_mode",
                "drawer:Default Mode",
                helpCtx,
              ),
              fld(
                "Minimum Pass Score (0.50\u20131.00)",
                inp(d.min_oracle_score, busy, (v) => { d.min_oracle_score = v; onDraftEdit(); }, "number", "bcb-input", undefined, { min: "0.50", max: "1.00", step: "0.01" }),
                false,
                undefined,
                "min_oracle_score",
                "drawer:Min Oracle Score",
                helpCtx,
              ),
              fld("Test Command", inp(d.test_command, busy, (v) => { d.test_command = v; onDraftEdit(); }, "text", mono, "pytest -q"), true, undefined, "test_command", "drawer:Test Command", helpCtx),
              fld("Lint Command", inp(d.lint_command, busy, (v) => { d.lint_command = v; onDraftEdit(); }, "text", mono, "ruff check ."), true, undefined, "lint_command", "drawer:Lint Command", helpCtx),
              fld(
                "Max Diff Size per Submit (lines)",
                inp(d.max_diff_loc_per_submit, busy, (v) => { d.max_diff_loc_per_submit = v; onDraftEdit(); }, "number", "bcb-input", "3000", { min: "50", max: "50000", step: "50" }),
                false,
                undefined,
                "max_diff_loc_per_submit",
                "drawer:max_diff_loc",
                helpCtx,
              ),
              fld(
                "Max Changed Files per Submit",
                inp(d.max_changed_files_per_submit, busy, (v) => { d.max_changed_files_per_submit = v; onDraftEdit(); }, "number", "bcb-input", "50", { min: "1", max: "500", step: "1" }),
                false,
                undefined,
                "max_changed_files_per_submit",
                "drawer:max_changed_files",
                helpCtx,
              ),
            ),
          )
        : null,
    );

    const intelUi = extra?.intelUi;
    const smartSection = el(
      "div",
      { className: "bcb-f bcb-ff bcb-accordion" },
      el(
        "button",
        {
          type: "button",
          className: "bcb-accordion-head",
          ariaExpanded: String(d.openSections.smart),
          dataset: { focusKey: "drawer:sec-smart" },
          onClick: () => {
            d.openSections.smart = !d.openSections.smart;
            onRender();
          },
        },
        el("span", {}, "3. Smart Features ($0 when OFF)"),
        el("span", { className: "bcb-confirm-detail" }, d.openSections.smart ? "\u25be" : "\u25b8"),
      ),
      d.openSections.smart
        ? el(
            "div",
            { className: "bcb-accordion-body" },
            el(
              "div",
              { className: "bcb-fleet-top" },
              el("strong", {}, "Optional Cloud AI Helpers"),
              el(
                "span",
                {
                  className: `bcb-badge ${keyDetected ? "bcb-badge-success" : "bcb-badge-neutral"}`,
                  title: keyBadgeTitle,
                },
                keyBadgeLabel,
              ),
            ),
            renderIntelSwitchRow(
              "Smart Routing (gemini-decision-1)",
              "decision_enabled",
              d.decision_enabled,
              "drawer:intel-decision",
              "Picks the best bot for a task and ranks proposals.",
              (v) => { d.decision_enabled = v; },
            ),
            renderIntelSwitchRow(
              "Visual Screenshot QA",
              "visual_qa_enabled",
              d.visual_qa_enabled,
              "drawer:intel-visual",
              "Inspects UI screenshots alongside Smart Routing.",
              (v) => { d.visual_qa_enabled = v; },
            ),
            renderIntelSwitchRow(
              "Project Memory (gemini-embedding-2)",
              "memory_enabled",
              d.memory_enabled,
              "drawer:intel-memory",
              "Saves lessons locally in SQLite so bots recall past fixes.",
              (v) => { d.memory_enabled = v; },
            ),
            el(
              "div",
              { className: "bcb-intel-actions" },
              el(
                "button",
                {
                  type: "button",
                  className: "bcb-btn bcb-btn-sm",
                  disabled: busy || Boolean(intelUi?.testing),
                  dataset: { focusKey: "drawer:intel-test" },
                  onClick: () => intelUi?.onTest(),
                },
                intelUi?.testing ? "Testing Connection..." : "Test Connection",
              ),
              el(
                "button",
                {
                  type: "button",
                  className: "bcb-btn bcb-btn-sm",
                  disabled: busy || Boolean(intelUi?.testing),
                  dataset: { focusKey: "drawer:intel-index" },
                  onClick: () => intelUi?.onIndexMemory(),
                },
                "Index Memory",
              ),
            ),
            intelUi?.result
              ? el(
                  "div",
                  {
                    className: `bcb-intel-verdict ${intelUi.result.ok ? "bcb-banner-success" : "bcb-banner-warning"}`,
                    role: "status",
                  },
                  intelUi.result.detail,
                )
              : null,
          )
        : null,
    );

    fields = [defaultsSection, checksSection, smartSection];

    if (d.confirmDiscardClose) {
      unsavedBar = el(
        "div",
        { className: "bcb-unsaved-bar", role: "alert" },
        el("span", {}, "You have unsaved settings changes. Discard them?"),
        el(
          "div",
          { className: "bcb-actions-group" },
          el(
            "button",
            {
              type: "button",
              className: "bcb-btn bcb-btn-sm",
              dataset: { focusKey: "drawer:close-keep" },
              onClick: () => {
                d.confirmDiscardClose = false;
                onRender();
              },
            },
            "Keep Editing",
          ),
          el(
            "button",
            {
              type: "button",
              className: "bcb-btn bcb-btn-danger bcb-btn-sm",
              dataset: { focusKey: "drawer:close-discard" },
              onClick: () => (onForceClose ? onForceClose() : onClose()),
            },
            "Discard Changes",
          ),
        ),
      );
    }
    actions.push(
      el("button", { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", disabled: busy, onClick: onPreview }, busy ? "Previewing..." : "Preview Changes"),
    );
  }
  return el(
    "section",
    { className: "bcb-card bcb-drawer", ariaLabel: title },
    el("div", { className: "bcb-fleet-top" }, el("strong", {}, title), el("button", { type: "button", className: "bcb-btn bcb-btn-ghost bcb-btn-sm", disabled: busy, dataset: { focusKey: "drawer:close" }, onClick: () => onClose() }, "Close")),
    unsavedBar,
    el("div", { className: "bcb-fg" }, ...fields),
    actions.length > 0 ? el("div", { className: "bcb-confirm-buttons", attrs: { style: "justify-content:flex-end" } }, ...actions) : null,
    pendingNode,
  );
}

function parseWatchGlobsInput(raw: string): string[] {
  return raw
    .split(/[,\n]+/)
    .map((x) => x.trim())
    .filter(Boolean);
}

function buildDrawerPayload(
  drawer: ActiveDrawer,
): { errorTitle: string; errorDetail: string } | { action: PreviewActionType; payload: Record<string, unknown> } {
  if (drawer.kind === "open_repo") {
    return { errorTitle: "Direct navigation", errorDetail: "Submit path with Open Workspace." };
  }
  if (drawer.kind === "guide") {
    return { errorTitle: "User guide", errorDetail: "Close guide or click + Create New Bot." };
  }
  if (drawer.kind === "bot") {
    const d = drawer.draft;
    const name = d.name.trim();
    const roleClean = d.role.trim() || "custom";
    const cooldown = d.cooldown_seconds.trim() === "" ? 300 : Number(d.cooldown_seconds);
    const watchGlobs = parseWatchGlobsInput(canonicalWatchPresetValue(d.watch_globs));
    if (!name || !Number.isInteger(cooldown) || cooldown < 60) {
      return {
        errorTitle: name ? "Invalid cooldown" : "Bot name required",
        errorDetail: name ? "Rest time must be >= 60 seconds." : "Provide a lowercase bot name (e.g. ui-designer).",
      };
    }
    if (d.mode === "auto" && (READ_ONLY_ROLES.has(roleClean) || READ_ONLY_DEPARTMENTS.has(d.department))) {
      return {
        errorTitle: "Invalid Auto Mode for Read-Only Bot",
        errorDetail: "Full Auto mode requires a Build/Command write role; switch Approval Mode to Review First or Team to Build.",
      };
    }
    if (d.trigger_type === "schedule" && !d.cron.trim()) {
      return {
        errorTitle: "Schedule required",
        errorDetail: "Choose a schedule preset or enter a 5-field cron expression (e.g. */15 * * * *).",
      };
    }
    if (d.trigger_type === "event" && watchGlobs.length === 0) {
      return {
        errorTitle: "Watch files required",
        errorDetail: "When Files Change requires at least one file pattern (or choose a Watch Files preset).",
      };
    }
    return {
      action: "upsert_bot",
      payload: {
        name,
        role: roleClean,
        department: d.department,
        mode: d.mode,
        llm_backend: d.llm_backend,
        llm_endpoint: d.llm_backend === "ide" ? null : (d.llm_endpoint.trim() || null),
        model_tier: d.model_tier.trim() || "tier_2_balanced",
        model_name: d.model_name.trim() || null,
        thinking_effort: d.thinking_effort.trim() || null,
        ephemeral: Boolean(d.ephemeral),
        skills: parseSkillsInput(d.skills),
        goal: d.goal.trim(),
        instructions: d.instructions.trim(),
        trigger_type: d.trigger_type,
        cron: d.trigger_type === "schedule" ? (d.cron.trim() || null) : null,
        cooldown_seconds: cooldown,
        watch_globs: d.trigger_type === "event" ? watchGlobs : [],
        enabled: d.enabled,
        create_only: d.createOnly,
      },
    };
  }
  if (drawer.kind === "run_task") {
    const d = drawer.draft;
    const goal = d.goal.trim();
    const body = d.body.trim();
    if (!goal && !body) {
      return {
        errorTitle: "Task goal required",
        errorDetail: "Provide a task goal or details before queuing a worker run.",
      };
    }
    const resolvedGoal = goal || body.split(/\r?\n/, 1)[0].slice(0, 120);
    const targetFiles = parseWatchGlobsInput(d.target_files);
    return {
      action: "queue_task",
      payload: {
        bot_name: d.botName,
        goal: resolvedGoal,
        body: body || resolvedGoal,
        target_files: targetFiles,
        run_now: d.backend !== "ide" && d.run_now,
      },
    };
  }
  const d = drawer.draft;
  const score = Number(d.min_oracle_score.trim());
  const testCommand = parseCmd(d.test_command);
  if (!Number.isFinite(score) || score < 0.5 || score > 1.0 || testCommand.length === 0) {
    return {
      errorTitle: testCommand.length ? "Invalid min_oracle_score" : "Test command required",
      errorDetail: testCommand.length ? "min_oracle_score must be in [0.50, 1.00]." : "Provide at least one token.",
    };
  }
  const maxLoc = Number(d.max_diff_loc_per_submit.trim());
  if (!Number.isInteger(maxLoc) || maxLoc < 50 || maxLoc > 50000) {
    return {
      errorTitle: "Invalid Max Diff Size",
      errorDetail: "Max Diff Size per Submit must be an integer between 50 and 50000.",
    };
  }
  const maxFiles = Number(d.max_changed_files_per_submit.trim());
  if (!Number.isInteger(maxFiles) || maxFiles < 1 || maxFiles > 500) {
    return {
      errorTitle: "Invalid Max Changed Files",
      errorDetail: "Max Changed Files per Submit must be an integer between 1 and 500.",
    };
  }
  const modelTierMap: Record<string, string> = {};
  if (d.tier_1_local.trim()) modelTierMap.tier_1_local = d.tier_1_local.trim();
  if (d.tier_2_balanced.trim()) modelTierMap.tier_2_balanced = d.tier_2_balanced.trim();
  if (d.tier_3_deep.trim()) modelTierMap.tier_3_deep = d.tier_3_deep.trim();
  return {
    action: "update_repo_config",
    payload: {
      default_mode: d.default_mode || null,
      default_model: d.default_model.trim() || null,
      default_thinking_effort: d.default_thinking_effort.trim() || null,
      min_oracle_score: Number(score.toFixed(4)),
      test_command: testCommand,
      lint_command: parseCmd(d.lint_command),
      model_tier_map: modelTierMap,
      handoff: {
        mode: d.handoff_mode,
      },
      watchdog: {
        max_diff_loc_per_submit: maxLoc,
        max_changed_files_per_submit: maxFiles,
      },
      intelligence: {
        decision_enabled: Boolean(d.decision_enabled),
        visual_qa_enabled: Boolean(d.visual_qa_enabled),
        memory_enabled: Boolean(d.memory_enabled),
      },
    },
  };
}

function renderFleetGridView(
  bots: BotFleetItem[],
  togglingBots: Set<string>,
  onToggle: (bot: BotFleetItem, checked: boolean) => void,
  onConfigure: (bot: BotFleetItem) => void,
  onRun: (bot: BotFleetItem) => void,
  onClearStuck: (bot: BotFleetItem) => void,
  onInitRepo?: () => void,
  summonedThreads?: Record<string, { conversationId: string; startedAtMs: number }>,
  onCopyThread?: (convId: string) => void,
  bootingBotKeys?: ReadonlySet<string>,
  totalBotCount?: number,
  activeDeptFilter?: "all" | BotDepartment,
  onResetFilter?: () => void,
  repoConfig?: RepoConfigSummary | null,
  expandedBotKeys?: ReadonlySet<string>,
  onToggleDetails?: (botKey: string) => void,
  collapsedPods?: ReadonlySet<BotDepartment>,
  onTogglePod?: (dept: BotDepartment) => void,
): HTMLElement {
  if (bots.length === 0) {
    const hasConfiguredBots = typeof totalBotCount === "number" && totalBotCount > 0;
    if (hasConfiguredBots && activeDeptFilter && activeDeptFilter !== "all") {
      return el(
        "div",
        { id: "bcb-fleet-grid-wrap", className: "bcb-empty" },
        el("div", { className: "bcb-empty-title" }, `No bots in the ${activeDeptFilter} team`),
        el("div", {}, "Switch to All or click + Create New Bot to add a specialist for this team."),
        onResetFilter
          ? el(
              "div",
              { className: "bcb-actions-group", attrs: { style: "justify-content:center;margin-top:10px" } },
              el(
                "button",
                { type: "button", className: "bcb-btn bcb-btn-sm", dataset: { focusKey: "fleet:show-all" }, onClick: onResetFilter },
                "Show All Bots",
              ),
            )
          : null,
      );
    }
    return el(
      "div",
      { id: "bcb-fleet-grid-wrap", className: "bcb-empty" },
      el("div", { className: "bcb-empty-title" }, "No bots configured"),
      el("div", {}, "Initialize BCB starter workers (.bots/*.md) or click + Create New Bot."),
      onInitRepo
        ? el(
            "div",
            { className: "bcb-actions-group", attrs: { style: "justify-content:center;margin-top:10px" } },
            el(
              "button",
              { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", dataset: { focusKey: "fleet:init-repo" }, onClick: onInitRepo },
              "Initialize BCB in this repo",
            ),
          )
        : null,
    );
  }
  const renderBotCard = (bot: BotFleetItem): HTMLElement => {
      const statusUpper = (bot.status || "idle").toUpperCase();
      const stage = normalizeStage(bot.stage, bot.status);
      const canClearStuck = statusUpper === "STUCK" || stage === "stuck";
      const isStuck = canClearStuck || statusUpper === "ERROR";
      const statusCls = isStuck ? "bcb-badge-danger" : bot.enabled ? "bcb-badge-success" : "bcb-badge-neutral";
      const dotCls = isStuck ? "bcb-dot-err" : ACTIVE_STAGES.has(stage) ? "bcb-dot-act" : bot.enabled ? "bcb-dot-ok" : "bcb-dot-idle";
      const cardMod = isStuck ? " bcb-fleet-card-stuck" : bot.enabled ? " bcb-fleet-card-active" : "";
      const displayName = bot.name || bot.bot_key.split("::").pop() || bot.bot_key;
      const modeLabel = formatPlainMode(bot.mode);
      const resolvedCfg = resolveEffectiveBotConfigUi(bot, repoConfig);
      const modelChip = formatModelShortLabel(resolvedCfg.baseModel);
      const effortChip = formatThinkingEffort(resolvedCfg.effectiveEffort);
      const globs = Array.isArray(bot.watch_globs) ? bot.watch_globs : [];
      const triggerBadge = formatPlainTrigger(bot.trigger_type, bot.cron, globs);
      const skillsList = Array.isArray(bot.skills) ? bot.skills : [];
      const detailsOpen = Boolean(expandedBotKeys?.has(bot.bot_key));
      const triggerTip =
        bot.trigger_type === "event" && globs.length > 0
          ? globs.join(", ")
          : bot.trigger_type === "schedule" && bot.cron
            ? bot.cron
            : undefined;
      return el(
        "article",
        { className: `bcb-fleet-card${cardMod}` },
        el(
          "div",
          { className: "bcb-fleet-top" },
          el(
            "div",
            { className: "bcb-card-title-row" },
            el("span", { className: `bcb-dot ${dotCls}`, attrs: { "aria-hidden": "true" } }),
            el("span", { className: "bcb-bot-name bcb-mono", title: bot.bot_key }, displayName),
            bot.ephemeral ? el("span", { className: "bcb-badge bcb-badge-warning" }, "Temporary") : null,
          ),
          el("label", { className: "bcb-switch" }, el("input", { type: "checkbox", checked: bot.enabled, disabled: togglingBots.has(bot.bot_key), ariaLabel: `Enable ${bot.bot_key}`, dataset: { focusKey: `toggle:${bot.bot_key}` }, onChange: (e) => onToggle(bot, (e.target as HTMLInputElement).checked) }), bot.enabled ? "On" : "Off"),
        ),
        bot.goal
          ? el("p", { className: "bcb-bot-goal", title: bot.goal }, bot.goal)
          : el("p", { className: "bcb-bot-goal" }, isStuck ? "Needs attention" : bot.enabled ? "Ready for tasks" : "Paused"),
        bot.blocked_reason ? el("span", { className: "bcb-badge bcb-badge-danger bcb-workshop-blocked-badge" }, bot.blocked_reason) : null,
        el(
          "div",
          { className: "bcb-card-metrics" },
          el("span", { className: `bcb-badge ${statusCls}` }, statusUpper === "STUCK" || statusUpper === "ERROR" ? "Needs Attention" : bot.enabled ? "Ready" : "Paused"),
          el("span", { className: "bcb-badge bcb-badge-info" }, modelChip),
          el(
            "span",
            {
              className: `bcb-badge ${resolvedCfg.clamped ? "bcb-badge-warning" : "bcb-badge-neutral"}`,
              title: resolvedCfg.clamped ? `Auto-routed from ${resolvedCfg.requestedEffort} to ${resolvedCfg.effectiveEffort}` : `Source: ${resolvedCfg.effortSource}`,
            },
            resolvedCfg.clamped ? `${effortChip} (Auto-routed)` : effortChip,
          ),
        ),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-ghost bcb-btn-sm bcb-adv-toggle",
            ariaExpanded: String(detailsOpen),
            dataset: { focusKey: `bot:details:${bot.bot_key}` },
            onClick: () => onToggleDetails?.(bot.bot_key),
          },
          detailsOpen ? "\u25be Hide Details" : "\u25b8 Details",
        ),
        detailsOpen
          ? el(
              "div",
              { className: "bcb-collapse-panel" },
              el(
                "div",
                { className: "bcb-card-metrics" },
                el("span", { className: "bcb-badge bcb-badge-neutral" }, modeLabel),
                bot.role && bot.role !== "custom" ? el("span", { className: "bcb-badge bcb-badge-neutral bcb-mono" }, bot.role) : null,
                triggerBadge ? el("span", { className: "bcb-badge bcb-badge-neutral", title: triggerTip }, triggerBadge) : null,
                el("span", { className: "bcb-badge bcb-badge-neutral" }, `${bot.runs_today ?? 0} run${bot.runs_today === 1 ? "" : "s"} today`),
                skillsList.length > 0 ? el("span", { className: "bcb-badge bcb-badge-info", title: skillsList.join(", ") }, `Skills: ${skillsList.join(", ")}`) : null,
              ),
              renderStageTrack(
                bot,
                summonedThreads && Object.hasOwn(summonedThreads, bot.bot_key) ? summonedThreads[bot.bot_key] : undefined,
                onCopyThread,
              ),
            )
          : null,
        el(
          "div",
          { className: "bcb-actions-row" },
          el("span", { className: "bcb-confirm-detail", title: formatShortTime(bot.last_run_at) }, formatRelativeTime(bot.last_run_at)),
          el(
            "div",
            { className: "bcb-actions-group" },
            canClearStuck
              ? el("button", { type: "button", className: "bcb-btn bcb-btn-danger bcb-btn-sm", dataset: { focusKey: `bot:clear-stuck:${bot.bot_key}` }, onClick: () => onClearStuck(bot) }, "Clear STUCK")
              : null,
            (() => {
              const isWorking = ACTIVE_STAGES.has(stage) || Boolean(bootingBotKeys?.has(bot.bot_key));
              return el(
                "button",
                {
                  type: "button",
                  className: "bcb-btn bcb-btn-primary bcb-btn-sm",
                  dataset: { focusKey: `bot:run:${bot.bot_key}` },
                  disabled: !bot.enabled || isStuck || isWorking,
                  title: isWorking
                    ? "Worker is already running in background"
                    : isStuck
                      ? canClearStuck
                        ? "Clear STUCK before running this worker"
                        : "Resolve worker error before running"
                      : !bot.enabled
                        ? "Enable bot before running"
                        : bot.llm_backend === "ide"
                          ? "Summon in Antigravity chat or inbox"
                          : "Queue/run task on worker",
                  onClick: () => onRun(bot),
                },
                isWorking ? "Working..." : bot.llm_backend === "ide" ? "Summon" : "Run",
              );
            })(),
            el("button", { type: "button", className: "bcb-btn bcb-btn-sm", dataset: { focusKey: `bot:config:${bot.bot_key}` }, onClick: () => onConfigure(bot) }, "Configure"),
          ),
        ),
      );
  };

  if (activeDeptFilter && activeDeptFilter !== "all") {
    return el("div", { id: "bcb-fleet-grid-wrap", className: "bcb-fleet-grid" }, ...bots.map(renderBotCard));
  }

  const podOrder: readonly BotDepartment[] = ["command", "build", "audit", "research"];
  const grouped = new Map<BotDepartment, BotFleetItem[]>();
  for (const dept of podOrder) grouped.set(dept, []);
  for (const bot of bots) {
    const dept = resolveBotDepartment(bot);
    grouped.get(dept)?.push(bot);
  }
  return el(
    "div",
    { id: "bcb-fleet-grid-wrap", className: "bcb-pod-list" },
    ...podOrder.map((dept) => {
      const members = grouped.get(dept) ?? [];
      const isCollapsed = Boolean(collapsedPods?.has(dept)) || members.length === 0;
      const enabledCount = members.filter((b) => b.enabled).length;
      return el(
        "section",
        { className: "bcb-accordion bcb-pod", dataset: { pod: dept }, ariaLabel: `${DEPARTMENT_LABELS[dept]} pod` },
        el(
          "button",
          {
            type: "button",
            className: "bcb-accordion-head",
            disabled: members.length === 0,
            ariaExpanded: String(!isCollapsed),
            dataset: { focusKey: `fleet:pod:${dept}` },
            onClick: () => { if (members.length > 0) onTogglePod?.(dept); },
          },
          el(
            "span",
            { className: "bcb-card-title-row" },
            el("strong", {}, `${DEPARTMENT_LABELS[dept]} Pod`),
            el("span", { className: "bcb-badge bcb-badge-neutral" }, `${enabledCount}/${members.length}`),
          ),
          el("span", { className: "bcb-confirm-detail" }, isCollapsed ? "\u25b8" : "\u25be"),
        ),
        isCollapsed
          ? null
          : el("div", { className: "bcb-accordion-body" }, el("div", { className: "bcb-fleet-grid" }, ...members.map(renderBotCard))),
      );
    }),
  );
}

function createBotDraft(bot?: BotFleetItem, overrideEnabled?: boolean): BotFormDraft {
  const mode: BotMode = bot?.mode === "auto" ? "auto" : "semi";
  let backend: LlmBackend =
    bot?.llm_backend === "local_http" || bot?.llm_backend === "official_api" || bot?.llm_backend === "ide"
      ? bot.llm_backend
      : mode === "auto"
        ? "local_http"
        : "ide";
  if (mode === "auto" && backend === "ide") backend = "local_http";
  const trigger: TriggerType =
    bot?.trigger_type === "schedule" || bot?.trigger_type === "event" ? bot.trigger_type : "manual";
  const initName = bot?.name || (bot?.bot_key || "").split("::").pop() || "";
  const initRole = bot?.role || "custom";
  const rawDept = String(bot?.department || "").toLowerCase();
  const initDept: BotDepartment =
    rawDept === "command" || rawDept === "research" || rawDept === "build" || rawDept === "audit"
      ? (rawDept as BotDepartment)
      : inferDepartmentUi(initName, initRole);
  const { baseModel, legacyEffort } = splitLegacyModelEffort(bot?.model_name);
  const initModelName = bot ? baseModel : "";
  const rawBotEff = typeof bot?.thinking_effort === "string" ? bot.thinking_effort.trim().toLowerCase() : "";
  const initEffort: "" | ThinkingEffort =
    (THINKING_EFFORT_LEVELS as readonly string[]).includes(rawBotEff)
      ? (rawBotEff as ThinkingEffort)
      : legacyEffort ?? "";
  const initCron = bot?.cron || "";
  const initWatch = Array.isArray(bot?.watch_globs) ? bot.watch_globs.join(", ") : "";
  const initSkills = Array.isArray(bot?.skills) ? bot.skills.join(", ") : "";
  const showAdvanced = Boolean(bot && (backend !== "ide" || (bot.llm_endpoint && bot.llm_endpoint.trim())));
  const draft: BotFormDraft = {
    createOnly: !bot,
    name: initName,
    role: initRole,
    department: initDept,
    mode,
    llm_backend: backend,
    llm_endpoint: backend === "ide" ? "" : (bot?.llm_endpoint || ""),
    model_tier: bot?.model_tier || "tier_2_balanced",
    model_name: initModelName,
    thinking_effort: initEffort,
    ephemeral: Boolean(bot?.ephemeral),
    skills: initSkills,
    goal: bot?.goal || "",
    instructions: bot?.instructions || "",
    trigger_type: trigger,
    cron: initCron,
    cooldown_seconds: String(bot?.cooldown_seconds ?? 300),
    watch_globs: initWatch,
    enabled: typeof overrideEnabled === "boolean" ? overrideEnabled : (bot ? bot.enabled : true),
    autoSwitchHint: false,
    customModelMode: isCustomModelValue(initModelName),
    customCronMode: isCustomScheduleValue(initCron),
    customWatchMode: isCustomWatchValue(initWatch),
    showTriggerOptions: trigger !== "manual",
    showAdvanced,
    departmentTouched: Boolean(bot),
    modelTouched: Boolean(bot),
    initialSignature: "",
    confirmDiscardClose: false,
  };
  draft.initialSignature = serializeBotDraft(draft);
  return draft;
}

function redactClientDiagnostics(raw: string): string {
  return raw
    .replace(/\bAIza[0-9A-Za-z_-]{16,}/g, "[REDACTED]")
    .replace(/\bAQ\.[0-9A-Za-z._-]{12,}/g, "[REDACTED]")
    .replace(/\bsk-[0-9A-Za-z_-]{12,}/g, "[REDACTED]")
    .replace(/\bgh[pousr]_[0-9A-Za-z]{16,}/g, "[REDACTED]")
    .replace(/\bgithub_pat_[0-9A-Za-z_]{16,}/g, "[REDACTED]")
    .replace(/\bBearer\s+[0-9A-Za-z._~+/=-]{8,}/gi, "Bearer [REDACTED]");
}

function formatVendorNeutralTierLabel(modelId: string): string {
  const norm = modelId.trim().toLowerCase();
  if (norm === "gemini-4-neon") return "Deep Planning tier";
  if (norm === "gemini-4-hydrogen") return "Standard Build tier";
  if (norm === "gemini-4-argon" || norm === "gemini-4-carbon") return "Fast Balanced tier";
  return "Escalated tier";
}

export function computeRetryStrongerPrefill(
  bot: BotFleetItem,
  repoConfig?: RepoConfigSummary | null,
): { targetModel: string; targetEffort: ThinkingEffort; strategy: string; goal: string; body: string } {
  const name = bot.name || bot.bot_key.split("::").pop() || bot.bot_key;
  const resolved = resolveEffectiveBotConfigUi(bot, repoConfig);
  const baseModel = resolved.baseModel || DEFAULT_HYDROGEN_MODEL;
  const currentEffort = resolved.effectiveEffort;
  const ceiling = Object.hasOwn(MODEL_EFFORT_CEILINGS, baseModel) ? MODEL_EFFORT_CEILINGS[baseModel] : null;

  let targetModel = baseModel;
  let targetEffort: ThinkingEffort = currentEffort;
  let strategy = "effort_bump";

  const curIdx = THINKING_EFFORT_LEVELS.indexOf(currentEffort);
  const ceilIdx = ceiling ? THINKING_EFFORT_LEVELS.indexOf(ceiling) : -1;

  if (ceilIdx >= 0 && curIdx >= 0 && curIdx < ceilIdx) {
    targetEffort = curIdx < THINKING_EFFORT_LEVELS.indexOf("high") ? "high" : THINKING_EFFORT_LEVELS[Math.min(ceilIdx, curIdx + 1)];
    strategy = "effort_bump";
  } else if (
    baseModel === "gemini-4-hydrogen" ||
    baseModel === "gemini-4-argon" ||
    baseModel === "gemini-4-carbon"
  ) {
    targetModel = DEFAULT_NEON_MODEL;
    targetEffort = currentEffort === "xhigh" || currentEffort === "max" ? "xhigh" : "high";
    strategy = "model_upgrade_neon";
  } else {
    targetModel = baseModel;
    targetEffort = currentEffort;
    strategy = "diagnostic_retry";
  }

  const targetLabel = `${formatVendorNeutralTierLabel(targetModel)} (${formatEffortShortLabel(targetEffort)})`;
  const strategyLabel = strategy === "model_upgrade_neon" ? "tier_upgrade" : strategy;
  const blockedClean = redactClientDiagnostics(String(bot.blocked_reason || "Previous pass reported STUCK.")).slice(0, 400);
  const sigClean = bot.last_failure_sig ? redactClientDiagnostics(String(bot.last_failure_sig)).slice(0, 120) : "";
  const noteClean = bot.stage_note ? redactClientDiagnostics(String(bot.stage_note)).slice(0, 240) : "";
  const goal = `Retry stronger (${targetLabel}): recover ${name} from prior failure`;
  const lines = [
    `Recommended escalation: ${targetLabel} [${strategyLabel}]`,
    `Previous blocked reason: ${blockedClean}`,
    ...(sigClean ? [`Failure signature: ${sigClean}`] : []),
    ...(noteClean ? [`Last stage note: ${noteClean}`] : []),
    `Prior auto-rescue attempted: ${bot.rescue_attempted ? "Yes" : "No"}`,
    ...(bot.goal ? [`Original bot goal: ${redactClientDiagnostics(bot.goal).slice(0, 300)}`] : []),
    "Diagnose the root cause cleanly inside an isolated worktree and verify all checks before submitting.",
  ];
  return {
    targetModel,
    targetEffort,
    strategy,
    goal,
    body: lines.join("\n"),
  };
}

function createRunTaskDraft(bot: BotFleetItem, prefill?: { goal?: string; body?: string }): RunTaskDraft {
  const name = bot.name || bot.bot_key.split("::").pop() || bot.bot_key;
  const backend: LlmBackend =
    bot.llm_backend === "local_http" || bot.llm_backend === "official_api" || bot.llm_backend === "ide"
      ? bot.llm_backend
      : "ide";
  return {
    botName: name,
    botKey: bot.bot_key,
    backend,
    mode: bot.mode === "auto" ? "auto" : "semi",
    goal: prefill?.goal ?? "",
    body: prefill?.body ?? bot.goal ?? "",
    target_files: "",
    run_now: backend !== "ide",
  };
}

function createRepoConfigDraft(
  cfg?: RepoConfigSummary | null,
  intel?: IntelligenceConfigSummary | null,
): RepoConfigDraft {
  const tierMap = cfg?.model_tier_map ?? {};
  const t1 = tierMap.tier_1_local ?? "";
  const t2 = tierMap.tier_2_balanced ?? "";
  const t3 = tierMap.tier_3_deep ?? "";
  const { baseModel: defBase, legacyEffort: defLegacyEff } = splitLegacyModelEffort(cfg?.default_model);
  const rawDefEff =
    typeof cfg?.default_thinking_effort === "string"
      ? cfg.default_thinking_effort.trim().toLowerCase()
      : "";
  const defEffort: "" | ThinkingEffort =
    (THINKING_EFFORT_LEVELS as readonly string[]).includes(rawDefEff)
      ? (rawDefEff as ThinkingEffort)
      : defLegacyEff ?? "";
  const draft: RepoConfigDraft = {
    default_mode: cfg?.default_mode === "semi" || cfg?.default_mode === "auto" ? cfg.default_mode : "",
    default_model: defBase,
    customDefaultModelMode: isCustomModelValue(defBase),
    default_thinking_effort: defEffort,
    min_oracle_score: Number(cfg?.min_oracle_score ?? 0.75).toFixed(2),
    test_command: fmtCmd(cfg?.test_command ?? ["pytest", "-q"]),
    lint_command: fmtCmd(cfg?.lint_command ?? []),
    tier_1_local: t1,
    tier_2_balanced: t2,
    tier_3_deep: t3,
    customTierModes: {
      tier_1_local: isCustomModelValue(t1),
      tier_2_balanced: isCustomModelValue(t2),
      tier_3_deep: isCustomModelValue(t3),
    },
    decision_enabled: Boolean(intel?.decision_enabled),
    visual_qa_enabled: Boolean(intel?.visual_qa_enabled),
    memory_enabled: Boolean(intel?.memory_enabled),
    handoff_mode:
      cfg?.handoff_mode === "compact" || cfg?.handoff_mode === "balanced" || cfg?.handoff_mode === "full_file"
        ? cfg.handoff_mode
        : "full_file",
    max_diff_loc_per_submit: String(cfg?.max_diff_loc_per_submit ?? 3000),
    max_changed_files_per_submit: String(cfg?.max_changed_files_per_submit ?? 50),
    openSections: {
      defaults: true,
      checks: false,
      smart: false,
    },
    showAdvanced: Boolean(t1 || t2 || t3),
    initialSignature: "",
    confirmDiscardClose: false,
  };
  draft.initialSignature = serializeRepoConfigDraft(draft);
  return draft;
}

function formatCountdown(expiresAtMs: number): { text: string; expired: boolean } {
  const remainingSec = Math.floor((expiresAtMs - Date.now()) / 1000);
  if (remainingSec <= 0) return { text: "Expired", expired: true };
  return {
    text: `${Math.floor(remainingSec / 60)}:${String(remainingSec % 60).padStart(2, "0")} remaining`,
    expired: false,
  };
}

export async function startDashboard(root: HTMLElement, testOverrides?: { app?: App }): Promise<void> {
  const app = testOverrides?.app ?? new App({ name: "Better Call Bot", version: "1.12.1" }, {}, { autoResize: true });
  const rpc = new BoundedToolClient(app);
  let countdownTimer: number | null = null;
  let pollTimer: number | null = null;
  let savedToastTimer: number | null = null;
  let refreshInFlight = false;
  let triggerTeamInFlight = false;
  let activeLoad: Promise<void> | null = null;
  let queuedForceIsRefresh: boolean | null = null;
  let loadSeq = 0;
  let pollSeq = 0;
  let auditSeq = 0;
  let actionSeq = 0;
  let busyPreviewSeq = 0;
  let userSwitchedTab = false;
  let disposed = false;

  const workshop = createWorkshopController({
    initialTheme: readThemeMode(),
    initialWorkshopTheme: "studio",
    onWorkshopThemeChange: (nextTheme) => {
      s.uiState.workshop_theme = nextTheme;
      persistUiState(true);
    },
    onOpenMorningReview: () => switchTab("morning_review"),
    onOpenFleet: () => switchTab("fleet"),
    onAddBotInFleet: () => {
      switchTab("fleet");
      openDrawer("bot");
    },
    onRunBot: (botKey) => {
      const bot = s.bots.find((b) => b.bot_key === botKey);
      if (bot) {
        openDrawer("run_task", bot);
      }
    },
    onToggleBot: (botKey, nextEnabled) => {
      const bot = s.bots.find((b) => b.bot_key === botKey);
      if (bot) {
        void handleToggleBot(bot, nextEnabled);
      }
    },
    onClearStuck: (botKey) => {
      void handlePreviewClearStuck(botKey);
    },
    onRetryStronger: (botKey) => {
      if (!botKey || s.pendingConfirm?.submitting) return;
      const bot = s.rawBots.find((b) => b.bot_key === botKey) || s.bots.find((b) => b.bot_key === botKey);
      if (!bot) return;
      const statusUpper = String(bot.status || "").trim().toUpperCase();
      const stageLower = String(bot.stage || "").trim().toLowerCase();
      const canClear = statusUpper === "STUCK" || stageLower === "stuck";
      if (!canClear || !bot.enabled) {
        s.banner = {
          kind: "warning",
          title: `Cannot retry ${bot.name || botKey}`,
          detail: !canClear
            ? "Only STUCK workers can be cleared and retried stronger."
            : "Enable bot before retrying.",
        };
        render();
        return;
      }
      const prefill = computeRetryStrongerPrefill(bot, s.repoConfig);
      void handlePreviewClearStuck(botKey, { botKey, goal: prefill.goal, body: prefill.body });
    },
    onCopyThread: (convId) => {
      void handleCopyThreadId(convId);
    },
  });
  workshop.setHidden(document.hidden);

  let lastBackdropTheme: ThemeMode | null = null;
  const texHost =
    (document.getElementById("bcb-tex-host") as HTMLElement | null) ||
    el("div", { id: "bcb-tex-host", className: "bcb-tex", attrs: { "aria-hidden": "true" } });
  if (!texHost.parentNode && document.body) {
    document.body.insertBefore(texHost, document.body.firstChild);
  }
  function syncBackdrop(): void {
    const mode = readThemeMode();
    if (mode === lastBackdropTheme && texHost.firstChild) return;
    lastBackdropTheme = mode;
    texHost.replaceChildren(buildBackdropSvg(mode));
  }
  const themeObserver = new MutationObserver(() => {
    if (!disposed) {
      syncBackdrop();
      workshop.setTheme(readThemeMode());
    }
  });
  themeObserver.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-theme"],
  });

  function clearSavedToast(): void {
    if (savedToastTimer !== null) {
      window.clearTimeout(savedToastTimer);
      savedToastTimer = null;
    }
    s.savedToast = null;
  }

  function showSavedToast(text: string): void {
    clearSavedToast();
    s.savedToast = { text, untilMs: Date.now() + 4500 };
    savedToastTimer = window.setTimeout(() => {
      savedToastTimer = null;
      s.savedToast = null;
      if (disposed) return;
      const toolbarEl = document.getElementById("bcb-fleet-toolbar");
      if (toolbarEl) {
        const hadToolbarFocus = Boolean(document.activeElement && toolbarEl.contains(document.activeElement));
        const savedFocus = hadToolbarFocus ? captureFocusState() : null;
        toolbarEl.replaceWith(renderFleetToolbar());
        if (savedFocus) restoreFocusState(savedFocus);
      }
    }, 4500);
  }

  function hasUnsavedDrawerEdits(): boolean {
    if (!s.activeDrawer) return false;
    if (s.activeDrawer.kind === "bot") return isBotDraftDirty(s.activeDrawer.draft);
    if (s.activeDrawer.kind === "repo_config") return isRepoConfigDraftDirty(s.activeDrawer.draft);
    return false;
  }

  function promptUnsavedDrawerGuard(reason: string): void {
    if (s.activeDrawer && (s.activeDrawer.kind === "bot" || s.activeDrawer.kind === "repo_config")) {
      s.activeDrawer.draft.confirmDiscardClose = true;
    }
    s.banner = {
      kind: "warning",
      title: "Unsaved changes in open form",
      detail: reason,
    };
    render();
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => {
        const bar = root.querySelector<HTMLElement>(".bcb-unsaved-bar") || root.querySelector<HTMLElement>(".bcb-drawer");
        if (bar && typeof bar.scrollIntoView === "function") {
          bar.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      });
    }
  }

  function onDocumentPointerDown(ev: Event): void {
    if (s.openTipKey === null) return;
    const t = ev.target;
    if (!(t instanceof Element) || (!t.closest(".bcb-tip-btn") && !t.closest(".bcb-tip-pop"))) {
      s.openTipKey = null;
      render();
    }
  }

  function onDocumentKeyDown(ev: KeyboardEvent): void {
    if (disposed) return;
    if (ev.key === "Escape") {
      if (s.openTipKey !== null) {
        s.openTipKey = null;
        render();
        return;
      }
      if (s.activeDrawer && !(("submitting" in s.activeDrawer) && s.activeDrawer.submitting) && !s.pendingConfirm?.submitting) {
        closeDrawer(false);
      }
      return;
    }
    if ((ev.key === "j" || ev.key === "k") && normalizeTab(s.uiState.active_tab) === "morning_review" && !s.activeDrawer) {
      if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
      const target = ev.target as HTMLElement | null;
      const tag = (target?.tagName || "").toUpperCase();
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || Boolean(target?.isContentEditable)) return;
      const filter = effectiveFilterRole();
      const sorted = sortProposals(s.proposals).filter((p) => !filter || filter === "all" || p.role === filter);
      if (sorted.length < 2) return;
      const wasInboxFocused = Boolean(
        document.activeElement &&
          (document.activeElement as HTMLElement).dataset?.focusKey?.startsWith("inbox:"),
      );
      const curIdx = Math.max(0, sorted.findIndex((p) => p.proposal_id === s.selectedProposalId));
      const nextIdx = ev.key === "j" ? Math.min(sorted.length - 1, curIdx + 1) : Math.max(0, curIdx - 1);
      if (nextIdx !== curIdx) {
        const nextId = sorted[nextIdx].proposal_id;
        s.selectedProposalId = nextId;
        render();
        if (wasInboxFocused) {
          (root.querySelector(`[data-focus-key="inbox:${nextId}"]`) as HTMLElement | null)?.focus?.({ preventScroll: true });
        }
      }
    }
  }
  document.addEventListener("pointerdown", onDocumentPointerDown);
  document.addEventListener("keydown", onDocumentKeyDown);

  function disposeDashboard(): void {
    if (disposed) return;
    disposed = true;
    clearPollTimer();
    clearCountdown();
    clearSavedToast();
    s.openTipKey = null;
    themeObserver.disconnect.call(themeObserver);
    document.removeEventListener("visibilitychange", onVisibilityChange);
    document.removeEventListener("pointerdown", onDocumentPointerDown);
    document.removeEventListener("keydown", onDocumentKeyDown);
    rpc.flushPendingUiState();
    workshop.dispose();
  }
  window.addEventListener("pagehide", disposeDashboard, { once: true });

  const s: AppStore = {
    loading: true,
    refreshing: false,
    repoPath: "",
    proposals: [],
    exceptions: [],
    bots: [],
    rawBots: [],
    repoConfig: null,
    intelligenceConfig: null,
    scheduleStatus: null,
    sprintState: null,
    orphanSummary: null,
    workspaces: [],
    auditEntries: [],
    auditLoading: false,
    auditLoadedForRepo: null,
    uiState: {
      selected_repo: null,
      active_tab: "workshop",
      expanded_id: null,
      filter_role: "all",
      workshop_theme: "studio",
    },
    capabilities: {
      hasMessage: false,
      hasUpdateModelContext: false,
      hasAuxPane: false,
      hasServerTools: true,
    },
    banner: null,
    savedToast: null,
    pendingConfirm: null,
    activeDrawer: null,
    actionBusyProposalId: null,
    togglingBots: new Set(),
    noteDrafts: new Map(),
    fullDiffIds: new Set(),
    selectedProposalId: null,
    fleetDeptFilter: "all",
    collapsedPods: new Set(),
    summonedThreads: Object.create(null),
    optimisticBooting: Object.create(null),
    metricsCollapsed: false,
    exceptionsCollapsed: null,
    expandedBotKeys: new Set(),
    expandedAuditRows: new Set(),
    openTipKey: null,
    intelTesting: false,
    intelTestResult: null,
    initialToolArgsTab: null,
    initialToolArgsRepo: null,
    hasLoadedOnce: false,
    connected: false,
  };

  function getHelpCtx(): HelpTipContext {
    return {
      openKey: s.openTipKey,
      onToggle: (nextKey) => {
        s.openTipKey = nextKey;
        render();
      },
    };
  }
  let bootFollowedSavedRepo = false;
  let bootPendingExplicitTab: DashboardTab | null = null;

  function clearPollTimer(): void {
    if (pollTimer !== null) {
      window.clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function shouldPoll(): boolean {
    const activeTab = normalizeTab(s.uiState.active_tab);
    return (
      !disposed &&
      s.connected &&
      s.hasLoadedOnce &&
      (activeTab === "fleet" || activeTab === "workshop") &&
      !document.hidden
    );
  }

  function currentPollIntervalMs(): number {
    const hasBooting = Object.keys(s.optimisticBooting).length > 0;
    return hasBooting || s.bots.some((b) => ACTIVE_STAGES.has(normalizeStage(b.stage, b.status)))
      ? POLL_ACTIVE_MS
      : POLL_IDLE_MS;
  }

  function syncPolling(): void {
    if (!shouldPoll()) {
      clearPollTimer();
      return;
    }
    if (pollTimer === null && !refreshInFlight && !activeLoad) {
      pollTimer = window.setTimeout(() => {
        pollTimer = null;
        void pollFleetOnce();
      }, currentPollIntervalMs());
    }
  }

  function effectiveFilterRole(): string {
    const f = s.uiState.filter_role || "all";
    if (f === "all") return "all";
    return s.proposals.some((p) => p.role === f) ? f : "all";
  }

  let lastBannerSig = "";
  let lastSprintSig = "";
  let lastExceptionsSig = "";
  let openSprintGoalId: string | null = null;
  function exceptionsSignature(items: readonly ExceptionItem[]): string {
    return JSON.stringify(items.map((e) => [e.kind, e.source, e.detail]));
  }

  function bannerSignature(b: BannerNotice | null): string {
    return b ? `${b.kind}|${b.title}|${b.detail}` : "";
  }
  function sprintStripSignature(sp: SprintStateSummary | null): string {
    if (!sp) return "";
    const activeBotsSig = Array.isArray(sp.active_bots)
      ? sp.active_bots.map((b) => `${b.bot}:${b.stage}:${b.department}`).join(",")
      : "";
    const partsSig = Array.isArray(sp.participants) ? sp.participants.join(",") : "";
    return [
      sp.sprint_id,
      sp.status,
      sp.phase,
      sp.active_department ?? "",
      sp.current_bot ?? "",
      sp.goal ?? "",
      String(sp.audit_loop),
      String(sp.max_audit_loops),
      sp.shared_worktree ?? "",
      sp.proposal_id ?? "",
      partsSig,
      activeBotsSig,
    ].join("\x1f");
  }

  function captureFocusState(): { focusKey: string; selStart: number | null; selEnd: number | null } {
    const activeEl = document.activeElement as HTMLElement | null;
    const focusKey =
      activeEl && root.contains(activeEl)
        ? (activeEl.dataset?.focusKey || (activeEl.dataset?.tab ? `tab:${activeEl.dataset.tab}` : activeEl.id) || "")
        : "";
    const selStart =
      activeEl instanceof HTMLInputElement || activeEl instanceof HTMLTextAreaElement ? activeEl.selectionStart : null;
    const selEnd =
      activeEl instanceof HTMLInputElement || activeEl instanceof HTMLTextAreaElement ? activeEl.selectionEnd : null;
    return { focusKey, selStart, selEnd };
  }

  function restoreFocusState(st: { focusKey: string; selStart: number | null; selEnd: number | null }): void {
    if (!st.focusKey) return;
    const escaped =
      typeof CSS !== "undefined" && typeof CSS.escape === "function"
        ? CSS.escape(st.focusKey)
        : st.focusKey.replace(/["\\]/g, "\\$&");
    const tabAttr = st.focusKey.startsWith("tab:") ? st.focusKey.slice(4).replace(/["\\]/g, "\\$&") : "";
    const nextEl =
      root.querySelector<HTMLElement>(`[data-focus-key="${escaped}"]`) ||
      (tabAttr ? root.querySelector<HTMLElement>(`[data-tab="${tabAttr}"]`) : null) ||
      (document.getElementById(st.focusKey) as HTMLElement | null);
    if (nextEl && root.contains(nextEl)) {
      nextEl.focus({ preventScroll: true });
      if (
        (nextEl instanceof HTMLInputElement || nextEl instanceof HTMLTextAreaElement) &&
        st.selStart !== null &&
        st.selEnd !== null &&
        nextEl.type !== "checkbox" &&
        nextEl.type !== "number"
      ) {
        try {
          nextEl.setSelectionRange(st.selStart, st.selEnd);
        } catch {
          /* ignore */
        }
      }
    }
  }

  function recomputeOptimisticBots(nowMs: number = Date.now()): { activeBootKeys: Set<string>; expiredKeys: string[] } {
    const overlaid = applyOptimisticSummonOverlay(s.rawBots, s.optimisticBooting, nowMs);
    for (const k of Object.keys(s.optimisticBooting)) {
      if (!overlaid.activeBootKeys.has(k)) {
        delete s.optimisticBooting[k];
      }
    }
    s.bots = overlaid.bots;
    return { activeBootKeys: overlaid.activeBootKeys, expiredKeys: overlaid.expiredKeys };
  }

  function syncWorkshop(bootKeys?: ReadonlySet<string>): void {
    workshop.syncSnapshot({
      bots: s.bots,
      proposals: s.proposals,
      exceptions: s.exceptions,
      sprintState: s.sprintState,
      bootingBotKeys: bootKeys ?? new Set(Object.keys(s.optimisticBooting)),
      summonedThreads: s.summonedThreads,
    });
  }

  function applyDashboardPayload(payload: DashboardStateResponse, requestedRepo?: string): void {
    const prevRepo = s.repoPath;
    const nextRepo = payload.repo_path || requestedRepo || "";
    if (prevRepo && nextRepo && prevRepo !== nextRepo) {
      ++actionSeq;
      ++busyPreviewSeq;
      s.actionBusyProposalId = null;
      s.activeDrawer = null;
      if (s.pendingConfirm && !s.pendingConfirm.submitting) {
        s.pendingConfirm = null;
        clearCountdown();
      }
      s.auditEntries = [];
      s.auditLoadedForRepo = null;
      s.summonedThreads = Object.create(null);
      s.optimisticBooting = Object.create(null);
      s.noteDrafts.clear();
      s.fullDiffIds.clear();
      s.selectedProposalId = null;
      s.fleetDeptFilter = "all";
      openSprintGoalId = null;
      clearSavedToast();
    }
    s.repoPath = nextRepo;
    s.proposals = Array.isArray(payload.proposals) ? payload.proposals : [];
    s.exceptions = Array.isArray(payload.exceptions) ? payload.exceptions : [];
    const incomingBots = Array.isArray(payload.bots) ? payload.bots : [];
    if (s.togglingBots.size > 0) {
      const prevByKey = new Map(s.rawBots.map((b) => [b.bot_key, b]));
      s.rawBots = incomingBots.map((b) => {
        if (s.togglingBots.has(b.bot_key)) {
          const cur = prevByKey.get(b.bot_key);
          if (cur) return { ...b, enabled: cur.enabled };
        }
        return b;
      });
    } else {
      s.rawBots = incomingBots;
    }
    if (payload.repo_config) s.repoConfig = payload.repo_config;
    if (payload.intelligence_config) s.intelligenceConfig = payload.intelligence_config;
    s.scheduleStatus = payload.schedule_status ?? null;
    s.sprintState = payload.sprint_state ?? null;
    s.orphanSummary = payload.orphan_summary ?? null;
    if (Array.isArray(payload.workspaces)) s.workspaces = payload.workspaces;
    s.uiState.filter_role = effectiveFilterRole();
    const { activeBootKeys, expiredKeys } = recomputeOptimisticBots(Date.now());
    if (expiredKeys.length > 0) {
      const firstKey = expiredKeys[0];
      const threadId = Object.hasOwn(s.summonedThreads, firstKey) ? s.summonedThreads[firstKey]?.conversationId : undefined;
      s.banner = {
        kind: "warning",
        title: `Summoned worker boot timed out (${firstKey.split("::").pop() || firstKey})`,
        detail: threadId
          ? `No stage update received within 90s for thread ${threadId}. Open the background chat in the left sidebar to check status.`
          : "No stage update received within 90s. Check background chats or run bcb stage.",
      };
    }
    syncWorkshop(activeBootKeys);
  }

  function renderWorkshopEmptyInitBanner(): HTMLElement | null {
    const isWorkshop = normalizeTab(s.uiState.active_tab) === "workshop";
    if (!isWorkshop || s.loading || s.bots.length > 0) return null;
    return el(
      "div",
      { className: "bcb-banner bcb-banner-info bcb-banner-row" },
      el("div", {}, el("strong", {}, "No BCB bots initialized here yet"), el("div", { className: "bcb-confirm-detail" }, "Scaffold starter workers (.bots/*.md) and test config in one click.")),
      el("button", { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", dataset: { focusKey: "workshop:init-repo" }, onClick: () => { void handlePreviewInitRepo(); } }, "Initialize BCB in this repo"),
    );
  }

  async function pollFleetOnce(): Promise<void> {
    if (!shouldPoll() || refreshInFlight || activeLoad) {
      syncPolling();
      return;
    }
    const seq = ++pollSeq;
    refreshInFlight = true;
    try {
      const requestedRepo = s.uiState.selected_repo || s.repoPath || undefined;
      const args: Record<string, unknown> = { run_conflict_tagger: false };
      if (requestedRepo) args.repo_path = requestedRepo;
      const payload = await rpc.callTool<DashboardStateResponse>("app_get_dashboard_state", args);
      if (seq !== pollSeq || !shouldPoll() || disposed) return;
      if (!payload.error) {
        const savedFocus = captureFocusState();
        applyDashboardPayload(payload, requestedRepo);
        const nextBannerSig = bannerSignature(s.banner);
        if (nextBannerSig !== lastBannerSig) {
          lastBannerSig = nextBannerSig;
          const noticeNode = renderNoticeBanner();
          document.getElementById("bcb-notice-slot")?.replaceChildren(...(noticeNode ? [noticeNode] : []));
        }
        const headerBar = document.getElementById("bcb-rail-slot");
        const headerFocused = Boolean(headerBar && document.activeElement && headerBar.contains(document.activeElement));
        if (!headerFocused) headerBar?.replaceChildren(renderRail());
        document.getElementById("bcb-kpi-slot")?.replaceChildren(renderKpiStrip());
        const orphanNode = renderOrphanBanner();
        document.getElementById("bcb-orphan-slot")?.replaceChildren(...(orphanNode ? [orphanNode] : []));
        const nextSprintSig = sprintStripSignature(s.sprintState);
        if (nextSprintSig !== lastSprintSig) {
          lastSprintSig = nextSprintSig;
          const sprintNode = renderSprintStrip();
          document.getElementById("bcb-sprint-slot")?.replaceChildren(...(sprintNode ? [sprintNode] : []));
        }
        const nextExceptionsSig = exceptionsSignature(s.exceptions);
        if (nextExceptionsSig !== lastExceptionsSig) {
          lastExceptionsSig = nextExceptionsSig;
          const exNode = renderExceptionsBanner();
          document.getElementById("bcb-exceptions-slot")?.replaceChildren(...(exNode ? [exNode] : []));
        }
        if (normalizeTab(s.uiState.active_tab) === "workshop") {
          const emptyInitNode = renderWorkshopEmptyInitBanner();
          document.getElementById("bcb-workshop-empty-slot")?.replaceChildren(...(emptyInitNode ? [emptyInitNode] : []));
        } else {
          document.getElementById("bcb-workshop-empty-slot")?.replaceChildren();
          document.getElementById("bcb-fleet-toolbar")?.replaceWith(renderFleetToolbar());
          document.getElementById("bcb-fleet-dept-bar")?.replaceWith(renderFleetDeptBar());
          document.getElementById("bcb-fleet-grid-wrap")?.replaceWith(renderCurrentFleetGrid());
          document.getElementById("bcb-fleet-exceptions")?.replaceWith(renderFleetExceptionsPanel());
        }
        if (!headerFocused) restoreFocusState(savedFocus);
      }
    } catch {
      // Transient poll errors retry on next tick while active.
    } finally {
      refreshInFlight = false;
      if (!disposed) syncPolling();
    }
  }

  function persistUiState(immediate = false): void {
    rpc.scheduleSaveUiState(s.uiState, immediate);
  }

  function clearCountdown(): void {
    if (countdownTimer !== null) {
      window.clearInterval(countdownTimer);
      countdownTimer = null;
    }
  }

  function startCountdown(): void {
    clearCountdown();
    countdownTimer = window.setInterval(() => {
      if (!s.pendingConfirm) {
        clearCountdown();
        return;
      }
      const badge = document.getElementById("bcb-confirm-countdown");
      const confirmBtn = document.getElementById("bcb-confirm-submit") as HTMLButtonElement | null;
      const { text, expired } = formatCountdown(s.pendingConfirm.expiresAtMs);
      if (badge) {
        badge.textContent = text;
        badge.className = expired ? "bcb-badge bcb-badge-danger" : "bcb-badge bcb-badge-info";
      }
      if (expired) {
        if (confirmBtn) confirmBtn.disabled = true;
        clearCountdown();
      }
    }, 1000);
  }

  async function loadAuditLog(force = false): Promise<void> {
    if (!force && s.auditLoadedForRepo === s.repoPath && s.auditEntries.length > 0) return;
    const myAuditSeq = ++auditSeq;
    const targetRepo = s.repoPath;
    s.auditLoading = true;
    render();
    try {
      const args: Record<string, unknown> = { limit: 50 };
      if (targetRepo) args.repo_path = targetRepo;
      const res = await rpc.callTool<AuditLogResponse>("app_get_audit_log", args);
      if (myAuditSeq !== auditSeq || disposed || s.repoPath !== targetRepo) return;
      if (res.error) {
        s.banner = { kind: "error", title: "Failed to load audit history", detail: res.error };
      } else {
        s.auditEntries = Array.isArray(res.entries) ? res.entries : [];
        s.auditLoadedForRepo = targetRepo;
      }
    } catch (err) {
      if (myAuditSeq !== auditSeq || disposed) return;
      s.banner = {
        kind: "error",
        title: "Failed to load audit history",
        detail: err instanceof Error ? err.message : String(err),
      };
    } finally {
      if (myAuditSeq === auditSeq) {
        s.auditLoading = false;
        render();
      }
    }
  }

  function loadDashboard(isRefresh: boolean, forceReload = false): Promise<void> {
    if (activeLoad) {
      if (forceReload) {
        queuedForceIsRefresh = queuedForceIsRefresh === null ? isRefresh : (queuedForceIsRefresh && isRefresh);
      }
      return activeLoad;
    }
    const myLoadSeq = ++loadSeq;
    ++pollSeq;
    const task = (async () => {
      if (isRefresh) s.refreshing = true;
      else s.loading = true;
      render();
      try {
        const explicitRepo = s.initialToolArgsRepo;
        const explicitTab = s.initialToolArgsTab;
        const requestedRepo = explicitRepo || s.uiState.selected_repo || s.repoPath || undefined;
        const args: Record<string, unknown> = {};
        if (requestedRepo) args.repo_path = requestedRepo;

        const payload = await rpc.callTool<DashboardStateResponse>("app_get_dashboard_state", args);
        if (myLoadSeq !== loadSeq || disposed) return;
        if (payload.error) {
          s.uiState.selected_repo = s.repoPath || null;
          s.banner = { kind: "error", title: "Unable to load dashboard state", detail: payload.error };
          return;
        }
        applyDashboardPayload(payload, requestedRepo);
        s.hasLoadedOnce = true;

        const arrivedNewerRepo = s.initialToolArgsRepo !== explicitRepo && Boolean(s.initialToolArgsRepo);
        const arrivedNewerTab = s.initialToolArgsTab !== explicitTab && Boolean(s.initialToolArgsTab);
        if (s.initialToolArgsRepo === explicitRepo) s.initialToolArgsRepo = null;
        if (s.initialToolArgsTab === explicitTab) s.initialToolArgsTab = null;

        if (!isRefresh && !arrivedNewerRepo && !arrivedNewerTab) {
          const serverUi = payload.ui_state;
          const nextWorkshopTheme = normalizeWorkshopTheme(serverUi?.workshop_theme);
          const effectiveExplicitTab = explicitTab ?? bootPendingExplicitTab;
          bootPendingExplicitTab = null;
          const resolvedTab = effectiveExplicitTab ?? (userSwitchedTab ? normalizeTab(s.uiState.active_tab) : normalizeTab(serverUi?.active_tab));
          const savedRepo =
            typeof serverUi?.selected_repo === "string" && serverUi.selected_repo.trim()
              ? serverUi.selected_repo.trim()
              : null;
          const shouldFollowSavedRepo =
            !explicitRepo &&
            !bootFollowedSavedRepo &&
            savedRepo !== null &&
            savedRepo !== s.repoPath;
          if (shouldFollowSavedRepo) {
            bootFollowedSavedRepo = true;
            bootPendingExplicitTab = effectiveExplicitTab;
            queuedForceIsRefresh = false;
          }
          s.uiState = {
            selected_repo: shouldFollowSavedRepo
              ? savedRepo
              : explicitRepo
                ? s.repoPath || explicitRepo
                : (s.repoPath || savedRepo || null),
            active_tab: resolvedTab,
            expanded_id: serverUi?.expanded_id ?? null,
            filter_role: serverUi?.filter_role || "all",
            workshop_theme: nextWorkshopTheme,
          };
          s.uiState.filter_role = effectiveFilterRole();
          workshop.setWorkshopTheme(nextWorkshopTheme);
          if (!shouldFollowSavedRepo && (explicitRepo || explicitTab || userSwitchedTab)) persistUiState(true);
        }
        if (s.uiState.active_tab === "history") void loadAuditLog(true);
      } catch (err) {
        if (myLoadSeq !== loadSeq || disposed) return;
        s.banner = {
          kind: "error",
          title: "Dashboard sync failed",
          detail: err instanceof Error ? err.message : String(err),
        };
      } finally {
        s.loading = false;
        s.refreshing = false;
        activeLoad = null;
        if (!disposed) {
          render();
          syncPolling();
          if (queuedForceIsRefresh !== null) {
            const nextIsRefresh = queuedForceIsRefresh;
            queuedForceIsRefresh = null;
            void loadDashboard(nextIsRefresh, true);
          }
        } else {
          queuedForceIsRefresh = null;
        }
      }
    })();
    activeLoad = task;
    return task;
  }

  function switchTab(tab: DashboardTab): boolean {
    if (s.uiState.active_tab === tab) return true;
    if (hasUnsavedDrawerEdits()) {
      promptUnsavedDrawerGuard("Save, keep editing, or discard your open form edits before switching tabs.");
      return false;
    }
    s.openTipKey = null;
    if (s.activeDrawer && s.activeDrawer.kind !== "guide") {
      s.activeDrawer = null;
    }
    ++pollSeq;
    userSwitchedTab = true;
    s.uiState.active_tab = tab;
    persistUiState(true);
    if (tab !== "fleet" && tab !== "workshop") clearPollTimer();
    if (tab === "history") void loadAuditLog(true);
    workshop.setVisible(tab === "workshop" && !s.loading);
    render();
    syncPolling();
    return true;
  }

  async function requestPreview(
    action: PreviewActionType,
    proposalId: string,
    note: string,
    extraPayload: Record<string, unknown> | undefined,
    errorTitle: string,
    expectedActionSeq: number,
    drawerKey?: string,
    meta?: { targetBotKey?: string; retryStronger?: RetryStrongerPrefill },
  ): Promise<void> {
    try {
      const args: Record<string, unknown> = { proposal_id: proposalId, action };
      if (note) args.note = note;
      if (extraPayload) args.payload = extraPayload;
      if (s.repoPath) args.repo_path = s.repoPath;

      const res = await rpc.callTool<PreviewActionResponse>("app_preview_action", args);
      if (expectedActionSeq !== actionSeq || disposed) return;
      if (res.error || !res.approval_id || !res.preview) {
        s.banner = { kind: "error", title: errorTitle, detail: res.error || "Server did not issue an approval token." };
        return;
      }
      const parsedExp = res.expires_at ? Date.parse(res.expires_at) : Number.NaN;
      const expiresAtMs = Number.isNaN(parsedExp) ? Date.now() + 300_000 : parsedExp;
      const boundRetry =
        action === "clear_stuck" &&
        meta?.retryStronger &&
        meta.targetBotKey &&
        meta.retryStronger.botKey === meta.targetBotKey
          ? meta.retryStronger
          : undefined;
      s.pendingConfirm = {
        approvalId: res.approval_id,
        expiresAt: res.expires_at || new Date(expiresAtMs).toISOString(),
        expiresAtMs,
        proposalId: res.proposal_id ?? proposalId,
        drawerKey,
        ...(meta?.targetBotKey ? { targetBotKey: meta.targetBotKey } : {}),
        ...(boundRetry ? { retryStronger: boundRetry } : {}),
        action,
        note,
        preview: res.preview,
        submitting: false,
      };
      startCountdown();
    } catch (err) {
      if (expectedActionSeq === actionSeq && !disposed) {
        s.banner = { kind: "error", title: errorTitle, detail: err instanceof Error ? err.message : String(err) };
      }
    }
  }

  async function handlePreviewAction(proposal: ProposalItem, action: ProposalAction): Promise<void> {
    if (s.pendingConfirm?.submitting) return;
    const mySeq = ++actionSeq;
    const myBusySeq = ++busyPreviewSeq;
    const note = (s.noteDrafts.get(proposal.proposal_id) ?? "").trim();
    s.actionBusyProposalId = proposal.proposal_id;
    s.banner = null;
    render();
    try {
      await requestPreview(
        action,
        proposal.proposal_id,
        note,
        undefined,
        `Preview failed for ${proposal.proposal_id}`,
        mySeq,
      );
    } finally {
      if (s.actionBusyProposalId === proposal.proposal_id && myBusySeq === busyPreviewSeq) {
        s.actionBusyProposalId = null;
      }
      render();
    }
  }

  async function handleConfirmAction(): Promise<void> {
    const pending = s.pendingConfirm;
    if (!pending || pending.submitting) return;
    const mySeq = ++actionSeq;
    if (Date.now() >= pending.expiresAtMs) {
      s.banner = {
        kind: "warning",
        title: "Approval token expired",
        detail: "This preview exceeded the 300s window. Click the action button again to generate a fresh preview.",
      };
      s.pendingConfirm = null;
      clearCountdown();
      render();
      return;
    }
    pending.submitting = true;
    render();
    try {
      const args: Record<string, unknown> = { approval_id: pending.approvalId };
      if (s.repoPath) args.repo_path = s.repoPath;
      const res = await rpc.callTool<ConfirmActionResponse>("app_confirm_action", args);
      if (res.error || res.outcome === "error") {
        s.banner = {
          kind: "error",
          title: `${formatActionLabel(pending.action)} failed`,
          detail: res.error || res.detail || "Action could not be confirmed.",
          path: res.path,
        };
        if (s.pendingConfirm === pending) {
          s.pendingConfirm = null;
          clearCountdown();
        }
        await loadDashboard(true, true);
        return;
      }
      s.banner = {
        kind: "success",
        title: `${formatActionLabel(res.action || pending.action)} completed`,
        detail: res.detail || `Processed proposal ${res.proposal_id || pending.proposalId}.`,
        path: res.path,
      };
      if (pending.proposalId) s.noteDrafts.delete(pending.proposalId);
      if (
        (pending.action === "upsert_bot" ||
          pending.action === "update_repo_config" ||
          pending.action === "queue_task") &&
        mySeq === actionSeq
      ) {
        s.activeDrawer = null;
      }
      if (pending.action === "upsert_bot") {
        const botTarget = pending.drawerKey?.startsWith("bot:") ? pending.drawerKey.slice(4) : "";
        showSavedToast(botTarget ? `Saved ${botTarget} \u2713` : "Saved bot \u2713");
      } else if (pending.action === "update_repo_config") {
        showSavedToast("Saved settings \u2713");
      } else if (pending.action === "index_memory") {
        s.intelTestResult = { ok: true, detail: res.detail || "Workspace memory indexed." };
        showSavedToast("Indexed memory \u2713");
      } else if (pending.action === "clean_orphans") {
        showSavedToast("Cleaned sandboxes \u2713");
      }
      const retryPlan =
        pending.action === "clear_stuck" &&
        pending.retryStronger &&
        pending.targetBotKey &&
        pending.retryStronger.botKey === pending.targetBotKey
          ? pending.retryStronger
          : null;
      if (s.pendingConfirm === pending) {
        s.pendingConfirm = null;
        clearCountdown();
      }
      while (activeLoad) {
        await activeLoad;
      }
      await loadDashboard(true, true);
      if (retryPlan && !disposed && mySeq === actionSeq) {
        const refreshedBot =
          s.bots.find((b) => b.bot_key === retryPlan.botKey) ||
          s.rawBots.find((b) => b.bot_key === retryPlan.botKey);
        if (refreshedBot && refreshedBot.enabled) {
          openDrawer("run_task", refreshedBot, undefined, { goal: retryPlan.goal, body: retryPlan.body });
        }
      }
      if (s.uiState.active_tab === "history") await loadAuditLog(true);
      else s.auditLoadedForRepo = null;
    } catch (err) {
      s.banner = { kind: "error", title: "Confirm action failed", detail: err instanceof Error ? err.message : String(err) };
      if (s.pendingConfirm === pending) {
        s.pendingConfirm = null;
        clearCountdown();
      }
    } finally {
      render();
    }
  }

  function openDrawer(
    kind: "bot" | "repo_config" | "guide" | "run_task" | "open_repo",
    bot?: BotFleetItem,
    overrideEnabled?: boolean,
    runTaskPrefill?: { goal?: string; body?: string },
  ): boolean {
    if (kind === "guide" && s.activeDrawer?.kind === "guide") {
      closeDrawer(true);
      return false;
    }
    if (kind === "repo_config" && s.activeDrawer?.kind === "repo_config") {
      closeDrawer(false);
      return false;
    }
    if (hasUnsavedDrawerEdits()) {
      promptUnsavedDrawerGuard("Save, keep editing, or discard your current edits before opening another form.");
      return false;
    }
    s.openTipKey = null;
    ++actionSeq;
    if (s.pendingConfirm && !s.pendingConfirm.proposalId && !s.pendingConfirm.submitting) {
      s.pendingConfirm = null;
      clearCountdown();
    }
    s.banner = null;
    if (kind === "guide") {
      s.activeDrawer = { kind: "guide", openSection: 0 };
    } else if (kind === "run_task" && bot) {
      s.activeDrawer = { kind: "run_task", draft: createRunTaskDraft(bot, runTaskPrefill), submitting: false };
    } else if (kind === "bot") {
      const draft = createBotDraft(bot, overrideEnabled);
      s.activeDrawer = { kind: "bot", draft, submitting: false };
    } else if (kind === "open_repo") {
      s.activeDrawer = { kind: "open_repo", draft: { path: s.repoPath || "" }, submitting: false };
    } else {
      s.intelTestResult = null;
      s.activeDrawer = { kind: "repo_config", draft: createRepoConfigDraft(s.repoConfig, s.intelligenceConfig), submitting: false };
    }
    render();
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => {
        const elDrawer = root.querySelector<HTMLElement>(".bcb-drawer");
        if (elDrawer && typeof elDrawer.scrollIntoView === "function") {
          elDrawer.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      });
    }
    return true;
  }

  function closeDrawer(force = false): void {
    s.openTipKey = null;
    if (!force && s.activeDrawer) {
      if (s.activeDrawer.kind === "bot" && isBotDraftDirty(s.activeDrawer.draft) && !s.activeDrawer.draft.confirmDiscardClose) {
        s.activeDrawer.draft.confirmDiscardClose = true;
        render();
        return;
      }
      if (s.activeDrawer.kind === "repo_config" && isRepoConfigDraftDirty(s.activeDrawer.draft) && !s.activeDrawer.draft.confirmDiscardClose) {
        s.activeDrawer.draft.confirmDiscardClose = true;
        render();
        return;
      }
    }
    ++actionSeq;
    if (s.pendingConfirm && !s.pendingConfirm.proposalId && !s.pendingConfirm.submitting) {
      s.pendingConfirm = null;
      clearCountdown();
    }
    s.activeDrawer = null;
    render();
  }

  async function handleTestIntelligence(): Promise<void> {
    if (s.intelTesting || s.pendingConfirm?.submitting) return;
    s.intelTesting = true;
    s.intelTestResult = null;
    render();
    try {
      const args: Record<string, unknown> = { proposal_id: "", action: "test_intelligence" };
      if (s.repoPath) args.repo_path = s.repoPath;
      const res = await rpc.callTool<PreviewActionResponse>("app_preview_action", args);
      if (disposed) return;
      if (res.error) {
        s.intelTestResult = { ok: false, detail: res.error };
        s.banner = { kind: "warning", title: "Connection Test Failed", detail: res.error };
      } else {
        const ok = Boolean(res.probe?.ok ?? res.preview?.dry_run_ok);
        const detail =
          (typeof res.probe?.detail === "string" && res.probe.detail) ||
          res.preview?.detail ||
          "Intelligence probe completed.";
        s.intelTestResult = { ok, detail };
        s.banner = { kind: ok ? "success" : "warning", title: ok ? "Smart Features Connected" : "Smart Features Fallback Active", detail };
      }
    } catch (err) {
      if (!disposed) {
        const msg = err instanceof Error ? err.message : String(err);
        s.intelTestResult = { ok: false, detail: msg };
        s.banner = { kind: "error", title: "Connection Test Error", detail: msg };
      }
    } finally {
      if (!disposed) {
        s.intelTesting = false;
        render();
      }
    }
  }

  async function handlePreviewIndexMemory(): Promise<void> {
    if (s.pendingConfirm?.submitting || s.activeDrawer?.kind !== "repo_config") return;
    const mySeq = ++actionSeq;
    s.activeDrawer.submitting = true;
    s.banner = null;
    render();
    try {
      await requestPreview(
        "index_memory",
        "",
        "",
        { all_repos: false },
        "Memory indexing preview failed",
        mySeq,
        "repo_config",
      );
    } finally {
      if (s.activeDrawer?.kind === "repo_config") s.activeDrawer.submitting = false;
      render();
    }
  }

  async function handlePreviewClearStuck(
    botKey: string,
    retryStronger?: RetryStrongerPrefill,
  ): Promise<void> {
    if (!botKey || s.pendingConfirm?.submitting) return;
    const mySeq = ++actionSeq;
    s.banner = null;
    render();
    const boundRetry =
      retryStronger && retryStronger.botKey === botKey ? retryStronger : undefined;
    await requestPreview(
      "clear_stuck",
      "",
      "",
      { bot_key: botKey },
      `Clear STUCK preview failed for ${botKey}`,
      mySeq,
      undefined,
      { targetBotKey: botKey, retryStronger: boundRetry },
    );
    render();
    if (s.pendingConfirm?.action === "clear_stuck") {
      (root.querySelector(".bcb-confirm-bar") as HTMLElement | null)?.scrollIntoView?.({ block: "nearest" });
    }
  }

  async function handlePreviewInitRepo(): Promise<void> {
    if (s.pendingConfirm?.submitting) return;
    const mySeq = ++actionSeq;
    s.banner = null;
    render();
    await requestPreview(
      "init_repo",
      "",
      "",
      { include_starter_bots: true },
      "Initialize BCB preview failed",
      mySeq,
    );
    render();
  }

  async function handlePreviewCleanOrphans(): Promise<void> {
    if (s.pendingConfirm?.submitting) return;
    const mySeq = ++actionSeq;
    s.banner = null;
    render();
    await requestPreview(
      "clean_orphans",
      "",
      "",
      {},
      "Cleanup preview failed",
      mySeq,
    );
    render();
  }

  function renderOrphanBanner(): HTMLElement | null {
    const os = s.orphanSummary;
    if (!os || os.degraded) return null;
    const wtCount = Math.max(0, Number(os.worktree_count || 0) || 0);
    const cacheCount = Math.max(0, Number(os.cache_count || 0) || 0);
    const runCount = Math.max(0, Number(os.run_dir_count || 0) || 0);
    const total = wtCount + cacheCount + runCount;
    if (total <= 0) return null;
    return el(
      "div",
      { className: "bcb-banner bcb-banner-warning bcb-orphan-bar", role: "status" },
      el(
        "div",
        { className: "bcb-banner-row" },
        el(
          "span",
          {},
          `${total} abandoned sandbox artifact${total === 1 ? "" : "s"} from stopped runs (${wtCount} worktree${wtCount === 1 ? "" : "s"}, ${cacheCount} cache${cacheCount === 1 ? "" : "s"}, ${runCount} run dir${runCount === 1 ? "" : "s"}).`,
        ),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-sm",
            disabled: Boolean(s.pendingConfirm?.submitting),
            dataset: { focusKey: "orphan:clean-now" },
            onClick: () => { void handlePreviewCleanOrphans(); },
          },
          "Clean Now",
        ),
      ),
    );
  }

  async function switchWorkspace(nextRepoRaw: string): Promise<void> {
    if (hasUnsavedDrawerEdits()) {
      promptUnsavedDrawerGuard("Discard or save your open form edits before switching repositories.");
      return;
    }
    const nextRepo = nextRepoRaw.trim();
    if (!nextRepo || /\x00/.test(nextRepo) || nextRepo.replace(/\\/g, "/").split("/").includes("..")) {
      s.banner = {
        kind: "warning",
        title: "Invalid workspace path",
        detail: "Provide a valid local path without '..' traversal.",
      };
      render();
      return;
    }
    const prevSelected = s.uiState.selected_repo;
    s.activeDrawer = null;
    s.banner = null;
    openSprintGoalId = null;
    s.uiState.selected_repo = nextRepo;
    s.uiState.expanded_id = null;
    await loadDashboard(true, true);
    if (activeLoad) {
      await activeLoad;
    }
    const afterBanner = s.banner as BannerNotice | null;
    const repoUnavailable = s.exceptions.some(
      (e) =>
        e.kind === "source_unavailable" &&
        e.source === s.repoPath &&
        /does not exist/i.test(e.detail || ""),
    );
    if (s.repoPath && afterBanner?.kind !== "error" && !repoUnavailable) {
      s.uiState.selected_repo = s.repoPath;
      persistUiState(true);
    } else {
      const errBanner = afterBanner?.kind === "error"
        ? afterBanner
        : {
            kind: "warning" as const,
            title: "Workspace not found",
            detail: `Could not open ${nextRepo}; restored ${prevSelected || "previous workspace"}.`,
          };
      s.uiState.selected_repo = prevSelected;
      if (prevSelected && prevSelected !== s.repoPath) {
        s.initialToolArgsRepo = prevSelected;
        await loadDashboard(true, true);
        if (activeLoad) {
          await activeLoad;
        }
      }
      s.banner = errBanner;
      render();
    }
  }

  async function handleCopyThreadId(convId: string): Promise<void> {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(convId);
        s.banner = {
          kind: "info",
          title: "Copied thread ID",
          detail: `Conversation ID ${convId} copied to clipboard.`,
        };
        render();
        return;
      }
    } catch {
      /* Clipboard permission unavailable; fall back to banner display below */
    }
    s.banner = {
      kind: "info",
      title: "Worker Thread ID",
      detail: convId,
    };
    render();
  }

  async function handleSummonBotInChat(): Promise<void> {
    const drawer = s.activeDrawer;
    if (!drawer || drawer.kind !== "run_task" || drawer.submitting || s.pendingConfirm?.submitting) return;
    const d = drawer.draft;
    const botMeta = s.rawBots.find((b) => b.bot_key === d.botKey) || s.bots.find((b) => b.bot_key === d.botKey);
    const rawStatusUpper = (botMeta?.status || "").toUpperCase();
    const botStuck =
      botMeta !== undefined &&
      (rawStatusUpper === "STUCK" ||
        rawStatusUpper === "ERROR" ||
        normalizeStage(botMeta.stage, botMeta.status) === "stuck");
    const botWorking =
      Object.hasOwn(s.optimisticBooting, d.botKey) ||
      (botMeta !== undefined && ACTIVE_STAGES.has(normalizeStage(botMeta.stage, botMeta.status)));
    if (botWorking) {
      s.banner = {
        kind: "info",
        title: `${d.botName} is already running`,
        detail: "Wait for the active background chat to report completion before summoning again.",
      };
      render();
      return;
    }
    if (botMeta && (!botMeta.enabled || botStuck)) {
      s.banner = {
        kind: "warning",
        title: `Cannot summon ${d.botName}`,
        detail: botStuck ? "Clear STUCK before summoning this worker." : "Enable this worker before summoning.",
      };
      render();
      return;
    }
    const botRole = botMeta?.role || "custom";
    const repoArg = s.repoPath || ".";
    const goal = (d.goal.trim() || `Scoped ${botRole} pass`).slice(0, 1024);
    const targetSummary = parseWatchGlobsInput(d.target_files).join(", ").slice(0, 1024);
    const body = (d.body.trim() || `Execute .bots/${d.botName}.md safely in an isolated worktree.`).slice(0, 8192);
    const cliCmd = `bcb run ${d.botName} --repo "${repoArg}"`;
    const isResearcher = botRole === "project_researcher";
    const bridgeSteps = isResearcher
      ? [
          `1. Report start: \`bcb stage ${d.botName} pulling_inbox --repo "${repoArg}" --note "Reading repo"\``,
          `2. Inspect files read-only (never modify repo files), write your markdown digest to a temp file, and publish:`,
          `   \`bcb submit ${d.botName} --repo "${repoArg}" --digest-file <digest.md> --summary "${goal}" --json\``,
        ]
      : [
          `1. Report start: \`bcb stage ${d.botName} pulling_inbox --repo "${repoArg}" --note "Inspecting scope"\``,
          `2. Provision isolated worktree: \`bcb worktree ${d.botName} --repo "${repoArg}" --json\``,
          `3. Edit ONLY inside that worktree (never touch main or existing test files), then verify & bundle cleanly:`,
          `   \`bcb submit ${d.botName} --repo "${repoArg}" --worktree "<worktree_path>" --summary "<summary>" --json\` (pass \`--regression-test <path>\` when proving a bug fix).`,
        ];
    const promptText = [
      `Use the better-call-bot skill to run BCB worker \`${d.botName}\` (${botRole}, mode: ${d.mode}) in repo \`${repoArg}\`.`,
      `Goal: ${goal}`,
      targetSummary ? `Focus files: ${targetSummary}` : "",
      `Instructions: ${body}`,
      `Read .bots/${d.botName}.md and use the IDE Swarm Bridge CLI so Workshop updates live:`,
      ...bridgeSteps,
    ]
      .filter(Boolean)
      .join("\n");
    if (!s.capabilities.hasMessage) {
      let copied = false;
      try {
        if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
          await navigator.clipboard.writeText(promptText);
          copied = true;
        }
      } catch {
        copied = false;
      }
      s.activeDrawer = null;
      s.banner = {
        kind: "info",
        title: copied ? `Copied summon prompt for ${d.botName}` : `Manual summon prompt for ${d.botName}`,
        detail: copied
          ? `Paste into any Antigravity chat or run CLI (${cliCmd}).`
          : `Global view has no chat bridge. Run CLI (${cliCmd}) or paste: ${promptText}`,
      };
      render();
      return;
    }
    const mySeq = ++actionSeq;
    const summonRepo = s.repoPath;
    const prevServerUpdatedAt = botMeta?.stage_updated_at ?? null;
    const prevStage = botMeta ? normalizeStage(botMeta.stage, botMeta.status) : "idle";
    const startedAtMs = Date.now();
    drawer.submitting = true;
    s.optimisticBooting[d.botKey] = {
      startedAtMs,
      prevStageUpdatedAt: prevServerUpdatedAt,
      prevStage,
    };
    const { activeBootKeys: preBootKeys } = recomputeOptimisticBots(startedAtMs);
    syncWorkshop(preBootKeys);
    render();
    try {
      const result = await app.sendMessage({
        role: "user",
        content: [{ type: "text", text: promptText }],
        _meta: { "com.google.antigravity/message": { target: "new" } },
      } as McpUiMessageRequest["params"]);
      if (disposed) return;
      if (result.isError) {
        if (s.repoPath === summonRepo) {
          delete s.optimisticBooting[d.botKey];
          const { activeBootKeys } = recomputeOptimisticBots(Date.now());
          syncWorkshop(activeBootKeys);
        }
        if (mySeq !== actionSeq || s.activeDrawer !== drawer) return;
        s.banner = {
          kind: "warning",
          title: `Host declined summon for ${d.botName}`,
          detail: `Fallback CLI: ${cliCmd} — or Queue to Inbox below.`,
        };
      } else {
        const meta = result._meta as Record<string, { conversationId?: string }> | undefined;
        const convId = meta?.["com.google.antigravity/message"]?.conversationId;
        if (s.repoPath === summonRepo) {
          if (convId) {
            s.summonedThreads[d.botKey] = { conversationId: convId, startedAtMs };
          }
          syncWorkshop();
          syncPolling();
          void pollFleetOnce();
        }
        if (mySeq !== actionSeq || s.activeDrawer !== drawer) return;
        if (s.pendingConfirm && !s.pendingConfirm.submitting && s.pendingConfirm.action === "queue_task") {
          s.pendingConfirm = null;
          clearCountdown();
        }
        s.activeDrawer = null;
        s.banner = {
          kind: "success",
          title: `Summoned ${d.botName} in background chat`,
          detail: convId
            ? `Thread ${convId.slice(0, 8)} is booting (~15\u201345s). Check the left sidebar Chats list to watch live, or inspect the Workshop Stream panel.`
            : `Background worker thread started (~15\u201345s to boot). Watch live progress in the Workshop Stream panel.`,
        };
      }
    } catch (err) {
      if (!disposed && s.repoPath === summonRepo) {
        delete s.optimisticBooting[d.botKey];
        const { activeBootKeys } = recomputeOptimisticBots(Date.now());
        syncWorkshop(activeBootKeys);
      }
      if (disposed || mySeq !== actionSeq || s.activeDrawer !== drawer) return;
      s.banner = {
        kind: "error",
        title: `Summon failed for ${d.botName}`,
        detail: `${err instanceof Error ? err.message : String(err)} (Fallback: ${cliCmd})`,
      };
    } finally {
      if (s.activeDrawer === drawer) drawer.submitting = false;
      if (!disposed) {
        render();
        if (typeof requestAnimationFrame === "function") {
          requestAnimationFrame(() => {
            const b = root.querySelector<HTMLElement>(".bcb-banner");
            if (b && typeof b.scrollIntoView === "function") {
              b.scrollIntoView({ behavior: "smooth", block: "nearest" });
            }
          });
        }
      }
    }
  }

  async function handlePreviewDrawerAction(): Promise<void> {
    const drawer = s.activeDrawer;
    if (!drawer || drawer.kind === "guide" || drawer.submitting || s.pendingConfirm?.submitting) return;
    if (drawer.kind === "bot" || drawer.kind === "repo_config") {
      drawer.draft.confirmDiscardClose = false;
    }
    const mySeq = ++actionSeq;
    const drawerKey =
      drawer.kind === "bot"
        ? `bot:${drawer.draft.name.trim()}`
        : drawer.kind === "run_task"
          ? `run_task:${drawer.draft.botKey}`
          : "repo_config";
    const built = buildDrawerPayload(drawer);
    if ("errorTitle" in built) {
      s.banner = { kind: "warning", title: built.errorTitle, detail: built.errorDetail };
      render();
      return;
    }
    drawer.submitting = true;
    s.banner = null;
    render();
    try {
      await requestPreview(
        built.action,
        "",
        "",
        built.payload,
        `${formatActionLabel(built.action)} preview failed`,
        mySeq,
        drawerKey,
      );
    } finally {
      if (s.activeDrawer === drawer) drawer.submitting = false;
      render();
    }
  }

  async function handleToggleBot(bot: BotFleetItem, nextEnabled: boolean): Promise<void> {
    if (s.togglingBots.has(bot.bot_key)) return;
    if (nextEnabled && bot.manifest_enabled === false) {
      const botLabel = bot.name || bot.bot_key.split("::").pop() || bot.bot_key;
      if (openDrawer("bot", bot, true)) {
        s.banner = {
          kind: "info",
          title: `Confirm enabling ${botLabel}`,
          detail: `Manifest .bots/${botLabel}.md has enabled: false. Enabled is pre-checked in draft — click Preview Changes then Confirm to activate.`,
        };
        render();
      }
      return;
    }
    ++pollSeq;
    const prevEnabled = bot.enabled;
    const setBotEnabled = (val: boolean): void => {
      const rb = s.rawBots.find((b) => b.bot_key === bot.bot_key);
      if (rb) rb.enabled = val;
      const lb = s.bots.find((b) => b.bot_key === bot.bot_key) || bot;
      lb.enabled = val;
    };
    setBotEnabled(nextEnabled);
    s.togglingBots.add(bot.bot_key);
    syncWorkshop();
    render();
    try {
      const args: Record<string, unknown> = { bot_key: bot.bot_key, enabled: nextEnabled };
      if (s.repoPath) args.repo_path = s.repoPath;
      const res = await rpc.callTool<ToggleBotResponse>("app_toggle_bot", args);
      if (res.error) {
        setBotEnabled(prevEnabled);
        s.banner = { kind: "error", title: `Failed to toggle ${bot.bot_key}`, detail: res.error };
      } else if (typeof res.enabled === "boolean") {
        setBotEnabled(res.enabled);
      }
      syncWorkshop();
    } catch (err) {
      setBotEnabled(prevEnabled);
      syncWorkshop();
      s.banner = {
        kind: "error",
        title: `Failed to toggle ${bot.bot_key}`,
        detail: err instanceof Error ? err.message : String(err),
      };
    } finally {
      s.togglingBots.delete(bot.bot_key);
      render();
    }
  }

  async function handleDiscussInChat(proposal: ProposalItem): Promise<void> {
    if (!s.capabilities.hasMessage) return;
    const files = Array.isArray(proposal.files_touched) ? proposal.files_touched : [];
    const diffText = typeof proposal.patch_diff === "string" ? proposal.patch_diff : "";
    const contextSummary = [
      `Proposal: ${proposal.proposal_id}`,
      `Bot: ${proposal.bot_name} (${proposal.role})`,
      `Repo: ${s.repoPath || "active workspace"}`,
      `Branch: ${proposal.branch_name || ""}`,
      `Score: Q=${Number(proposal.q_score ?? 0).toFixed(2)}, S_test=${proposal.s_test}, Rebase=${proposal.rebase_status}, MergeReady=${String(isVerifiedMergeReady(proposal))}`,
      proposal.integrity_error ? `IntegrityError: ${proposal.integrity_error}` : "",
      `Files: ${files.join(", ") || "(none)"}`,
      `Summary: ${proposal.summary || ""}`,
      "",
      "Patch Diff:",
      diffText.slice(0, 12000),
    ]
      .filter(Boolean)
      .join("\n");

    try {
      if (s.capabilities.hasUpdateModelContext) {
        await app.updateModelContext({ content: [{ type: "text", text: contextSummary }] });
      }
      const result = await app.sendMessage({
        role: "user",
        content: [
          {
            type: "text",
            text: `Review BCB proposal ${proposal.proposal_id} (${proposal.bot_name} / ${proposal.role}): ${proposal.summary}. Evaluate risk, blast radius (${proposal.blast_radius_loc} LOC), and whether I should Apply, Draft PR, Revise, or Dismiss.`,
          },
        ],
        _meta: { "com.google.antigravity/message": { target: "new" } },
      } as McpUiMessageRequest["params"]);
      if (result.isError) {
        s.banner = { kind: "warning", title: "Chat handoff rejected by host", detail: "The host declined the follow-up message request." };
      } else {
        const meta = result._meta as Record<string, { conversationId?: string }> | undefined;
        const convId = meta?.["com.google.antigravity/message"]?.conversationId;
        s.banner = {
          kind: "info",
          title: "Started isolated chat diagnosis",
          detail: convId
            ? `Opened new conversation thread (${convId}) for ${proposal.proposal_id}.`
            : `Opened new conversation thread for ${proposal.proposal_id}.`,
        };
      }
    } catch (err) {
      s.banner = { kind: "error", title: "Discuss in Chat failed", detail: err instanceof Error ? err.message : String(err) };
    }
    render();
  }

  async function handleOpenAuxFile(relPath?: string): Promise<void> {
    if (!s.capabilities.hasAuxPane) return;
    const uri = buildFileUri(s.repoPath, relPath);
    if (!uri) {
      s.banner = { kind: "warning", title: "Cannot open in side pane", detail: "Repository path is unavailable or invalid for file URI." };
      render();
      return;
    }
    try {
      const result = await app.request(
        { method: "com.google.antigravity/toggle-aux-pane", params: { tabType: "fileView", uri } } as unknown as Parameters<App["request"]>[0],
        ToggleAuxPaneResultSchema,
      );
      if (result.isError) {
        s.banner = { kind: "info", title: "Side pane unavailable", detail: "This view surface does not expose a secondary file pane." };
        render();
      }
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      if (message.includes("-32601")) s.capabilities.hasAuxPane = false;
      s.banner = { kind: "info", title: "Pop-out pane unsupported on this host", detail: message };
      render();
    }
  }

  function renderRail(): HTMLElement {
    const repoLabel = s.repoPath ? basenameFromPath(s.repoPath) : "Workspace";
    const workspaceList: WorkspaceEntry[] =
      s.workspaces.length > 0
        ? s.workspaces
        : s.repoPath
          ? [{ repo_path: s.repoPath, name: repoLabel, source: "active", has_bots: s.bots.length > 0 }]
          : [];
    const hasCurrentInList = workspaceList.some((w) => w.repo_path === s.repoPath);
    const mergedWorkspaces =
      !hasCurrentInList && s.repoPath
        ? [{ repo_path: s.repoPath, name: repoLabel, source: "active" as const, has_bots: s.bots.length > 0 }, ...workspaceList]
        : workspaceList;

    const repoSelect = el(
      "select",
      {
        className: "bcb-select bcb-repo-select",
        ariaLabel: "Switch workspace repository",
        title: s.repoPath || "Active workspace repository",
        dataset: { focusKey: "header:repo-switcher" },
        value: s.repoPath || "",
        onChange: (event) => {
          const selectEl = event.target as HTMLSelectElement;
          const val = selectEl.value;
          if (val === "__open_path__") {
            selectEl.value = s.repoPath || "";
            openDrawer("open_repo");
            return;
          }
          if (val && val !== s.repoPath) {
            void switchWorkspace(val);
          }
        },
      },
      ...mergedWorkspaces.map((w) =>
        el(
          "option",
          { value: w.repo_path },
          w.has_bots ? w.name : `${w.name} (setup)`,
        ),
      ),
      el("option", { value: "__open_path__" }, "Open path..."),
    );
    if (s.repoPath) repoSelect.value = s.repoPath;

    const active = normalizeTab(s.uiState.active_tab);
    const tabs: Array<{ id: DashboardTab; label: string; ariaLabel?: string; count?: number }> = [
      { id: "workshop", label: "Workshop", count: s.bots.length },
      { id: "morning_review", label: "For Review", count: s.proposals.length },
      { id: "fleet", label: "Bots", ariaLabel: "Bots-Profile", count: s.bots.length },
      { id: "history", label: "History" },
    ];
    const tablist = el(
      "nav",
      { className: "bcb-tabs bcb-c-nav", role: "tablist", ariaLabel: "Dashboard views" },
      ...tabs.map((t) => {
        const isActive = active === t.id;
        return el(
          "button",
          {
            type: "button",
            role: "tab",
            dataset: { tab: t.id, focusKey: `tab:${t.id}` },
            ariaLabel: t.ariaLabel,
            ariaSelected: String(isActive),
            attrs: { tabindex: isActive ? "0" : "-1" },
            className: `bcb-tab bcb-c-nav-item${isActive ? " bcb-tab-active" : ""}`,
            onClick: () => { void switchTab(t.id); },
          },
          el("span", {}, t.label),
          t.count !== undefined ? el("span", { className: "bcb-badge bcb-badge-neutral" }, String(t.count)) : null,
        );
      }),
    );
    tablist.addEventListener("keydown", (ev: KeyboardEvent) => {
      const idx = tabs.findIndex((t) => t.id === active);
      let nextIdx = idx;
      if (ev.key === "ArrowRight" || ev.key === "ArrowDown") nextIdx = (idx + 1) % tabs.length;
      else if (ev.key === "ArrowLeft" || ev.key === "ArrowUp") nextIdx = (idx - 1 + tabs.length) % tabs.length;
      else if (ev.key === "Home") nextIdx = 0;
      else if (ev.key === "End") nextIdx = tabs.length - 1;
      else return;
      ev.preventDefault();
      const targetTab = tabs[nextIdx].id;
      if (switchTab(targetTab)) {
        const btn = root.querySelector<HTMLElement>(`[data-tab="${targetTab}"]`);
        btn?.focus();
      }
    });

    const guideActive = s.activeDrawer?.kind === "guide";
    const settingsActive = s.activeDrawer?.kind === "repo_config";
    const utils: HTMLElement[] = [
      el(
        "button",
        {
          type: "button",
          className: `bcb-btn bcb-btn-sm bcb-c-util-btn${settingsActive ? " bcb-btn-primary" : ""}`,
          ariaExpanded: String(settingsActive),
          dataset: { focusKey: "header:settings" },
          ariaLabel: "Settings",
          title: "Open workspace Settings",
          onClick: () => openDrawer("repo_config"),
        },
        "\u2699 Settings",
      ),
      el(
        "button",
        {
          type: "button",
          className: `bcb-btn bcb-btn-sm bcb-c-util-btn${guideActive ? " bcb-btn-primary" : ""}`,
          ariaExpanded: String(guideActive),
          dataset: { focusKey: "header:guide" },
          title: "Open BCB quick user guide",
          onClick: () => openDrawer("guide"),
        },
        "? User Guide",
      ),
      el(
        "button",
        {
          type: "button",
          className: "bcb-btn bcb-btn-sm bcb-c-util-btn",
          disabled: s.refreshing || s.loading,
          dataset: { focusKey: "header:refresh" },
          onClick: () => { void loadDashboard(true); },
        },
        s.refreshing ? "Refreshing..." : "Refresh",
      ),
    ];
    if (s.capabilities.hasAuxPane) {
      const targetFile = s.proposals.find((p) => p.proposal_id === s.uiState.expanded_id)?.files_touched?.[0];
      utils.push(
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-sm bcb-c-util-btn",
            dataset: { focusKey: "header:popout" },
            title: targetFile ? `Open ${targetFile} in side pane` : "Toggle side pane file view",
            onClick: () => { void handleOpenAuxFile(targetFile); },
          },
          targetFile ? "Open File" : "Pop Out",
        ),
      );
    }

    return el(
      "div",
      { className: "bcb-c-rail-inner" },
      el(
        "div",
        { className: "bcb-c-brand-row" },
        el("div", { className: "bcb-brand" }, el("span", { className: "bcb-brand-dot" }), "Better Call Bot"),
        el("span", { className: "bcb-badge bcb-badge-neutral bcb-mono" }, "v1.12.1"),
      ),
      el(
        "div",
        { className: "bcb-c-ws" },
        mergedWorkspaces.length > 0
          ? repoSelect
          : el("span", { className: "bcb-repo-pill", title: s.repoPath || "Active repository" }, repoLabel),
      ),
      tablist,
      el("div", { className: "bcb-c-rail-utils" }, ...utils),
    );
  }

  function renderKpiStrip(): HTMLElement {
    const activeBots = s.bots.filter((b) => b.enabled).length;
    const stuckCount = s.exceptions.filter((e) => e.kind === "STUCK").length;
    const alertCount = s.exceptions.length;
    const runsToday = s.bots.reduce((sum, b) => sum + Number(b.runs_today ?? 0), 0);
    const avgQ = s.proposals.length > 0
      ? s.proposals.reduce((sum, p) => sum + Number(p.q_score ?? 0), 0) / s.proposals.length
      : 0;
    const readyCount = s.proposals.filter(isVerifiedMergeReady).length;

    return el(
      "section",
      { className: "bcb-metrics-card", ariaLabel: "Executive Metrics" },
      el(
        "div",
        { className: "bcb-metrics-head" },
        el(
          "div",
          { className: "bcb-metrics-bar" },
          el("span", { className: "bcb-metrics-title" }, "Executive Metrics"),
          s.metricsCollapsed
            ? el("span", { className: "bcb-badge bcb-badge-info" }, `For Review: ${s.proposals.length}`)
            : null,
          s.metricsCollapsed
            ? el("span", { className: `bcb-badge ${activeBots > 0 ? "bcb-badge-success" : "bcb-badge-neutral"}` }, `Bots-Profile: ${activeBots}/${s.bots.length}`)
            : null,
          s.metricsCollapsed
            ? el("span", { className: `bcb-badge ${alertCount > 0 ? "bcb-badge-danger" : "bcb-badge-success"}` }, `Alerts: ${alertCount}`)
            : null,
          s.metricsCollapsed
            ? el("span", { className: "bcb-badge bcb-badge-neutral" }, `Runs: ${runsToday}`)
            : null,
        ),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
            ariaExpanded: String(!s.metricsCollapsed),
            dataset: { focusKey: "kpi:toggle" },
            onClick: () => {
              s.metricsCollapsed = !s.metricsCollapsed;
              render();
            },
          },
          s.metricsCollapsed ? "Expand Metrics \u25be" : "Collapse \u25b4",
        ),
      ),
      s.metricsCollapsed
        ? null
        : el(
            "div",
            { className: "bcb-kpi-grid" },
            el(
              "button",
              { type: "button", className: "bcb-kpi-card", dataset: { focusKey: "kpi:morning_review" }, onClick: () => switchTab("morning_review") },
              el("span", { className: "bcb-kpi-lbl" }, "For Review"),
              el(
                "div",
                { className: "bcb-kpi-main" },
                el("span", { className: "bcb-kpi-num bcb-kpi-num-accent" }, String(s.proposals.length)),
                renderQGauge(avgQ),
              ),
              el("span", { className: "bcb-kpi-sub" }, s.proposals.length > 0 ? `Avg Q ${avgQ.toFixed(2)} \u00b7 ${readyCount} Verified` : "Queue clear"),
            ),
            el(
              "button",
              { type: "button", className: "bcb-kpi-card", dataset: { focusKey: "kpi:fleet" }, onClick: () => switchTab("fleet") },
              el("span", { className: "bcb-kpi-lbl" }, "Bots-Profile"),
              el(
                "div",
                { className: "bcb-kpi-main" },
                el("span", { className: `bcb-kpi-num ${activeBots > 0 ? "bcb-kpi-num-ok" : ""}` }, `${activeBots}/${s.bots.length}`),
                el("span", { className: `bcb-badge ${activeBots > 0 ? "bcb-badge-success" : "bcb-badge-neutral"}` }, activeBots > 0 ? "Online" : "Paused"),
              ),
              el("span", { className: "bcb-kpi-sub" }, "Active Workers"),
            ),
            el(
              "button",
              { type: "button", className: "bcb-kpi-card", dataset: { focusKey: "kpi:alerts" }, onClick: () => switchTab("fleet") },
              el("span", { className: "bcb-kpi-lbl" }, "Alerts"),
              el(
                "div",
                { className: "bcb-kpi-main" },
                el("span", { className: `bcb-kpi-num ${alertCount > 0 ? "bcb-kpi-num-err" : "bcb-kpi-num-ok"}` }, String(alertCount)),
                el("span", { className: `bcb-badge ${stuckCount > 0 ? "bcb-badge-danger" : alertCount > 0 ? "bcb-badge-warning" : "bcb-badge-success"}` }, stuckCount > 0 ? "STUCK" : alertCount > 0 ? "Review" : "OK"),
              ),
              el("span", { className: "bcb-kpi-sub" }, stuckCount > 0 ? `${stuckCount} worker blocked` : alertCount > 0 ? "Check exceptions" : "No blocks"),
            ),
            el(
              "button",
              { type: "button", className: "bcb-kpi-card", dataset: { focusKey: "kpi:history" }, onClick: () => switchTab("history") },
              el("span", { className: "bcb-kpi-lbl" }, "Runs"),
              el(
                "div",
                { className: "bcb-kpi-main" },
                el("span", { className: "bcb-kpi-num" }, String(runsToday)),
                el("span", { className: "bcb-kpi-sub" }, "24h"),
              ),
              el("span", { className: "bcb-kpi-sub" }, "Executed Today"),
            ),
          ),
    );
  }

  function renderNoticeBanner(): HTMLElement | null {
    const b = s.banner;
    if (!b) return null;
    const clsMap: Record<BannerNotice["kind"], string> = {
      info: "bcb-banner bcb-banner-info",
      success: "bcb-banner bcb-banner-success",
      warning: "bcb-banner bcb-banner-warning",
      error: "bcb-banner bcb-banner-danger",
    };
    return el(
      "div",
      { className: clsMap[b.kind], role: "status" },
      el(
        "div",
        { className: "bcb-banner-row" },
        el(
          "div",
          {},
          el("strong", {}, b.title),
          el("div", { className: "bcb-confirm-detail" }, b.detail),
          b.path ? el("div", { className: "bcb-mono bcb-confirm-detail" }, b.path) : null,
        ),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
            ariaLabel: "Dismiss notice",
            dataset: { focusKey: "notice:dismiss" },
            onClick: () => {
              s.banner = null;
              render();
            },
          },
          "Dismiss",
        ),
      ),
    );
  }

  function renderExceptionsBanner(): HTMLElement | null {
    if (s.exceptions.length === 0) return null;
    const hasStuckOrIntegrity = s.exceptions.some((e) => e.kind === "STUCK" || e.kind === "integrity");
    return el(
      "section",
      {
        className: `bcb-banner ${hasStuckOrIntegrity ? "bcb-banner-danger" : "bcb-banner-warning"}`,
        ariaLabel: "Active exceptions",
      },
      el("strong", {}, `Attention Required (${s.exceptions.length} exception${s.exceptions.length === 1 ? "" : "s"})`),
      el(
        "div",
        { className: "bcb-exception-list" },
        ...s.exceptions.map((ex) =>
          el(
            "div",
            { className: "bcb-exception-item" },
            el("span", { className: `bcb-badge ${ex.kind === "STUCK" || ex.kind === "integrity" ? "bcb-badge-danger" : "bcb-badge-warning"}` }, ex.kind),
            el("span", { className: "bcb-mono" }, ex.source),
            el("span", {}, ex.detail),
            ex.kind === "STUCK"
              ? el("button", { type: "button", className: "bcb-btn bcb-btn-danger bcb-btn-sm", dataset: { focusKey: `ex-banner:clear-stuck:${ex.source}` }, onClick: () => { void handlePreviewClearStuck(ex.source); } }, "Clear STUCK")
              : null,
          ),
        ),
      ),
    );
  }

  function renderSkeletons(): HTMLElement {
    return el(
      "div",
      { className: "bcb-list", ariaLabel: "Loading proposals" },
      ...[0, 1, 2].map(() =>
        el(
          "div",
          { className: "bcb-skeleton-card" },
          el("div", { className: "bcb-skeleton-line bcb-skeleton-w40" }),
          el("div", { className: "bcb-skeleton-line bcb-skeleton-w90" }),
          el("div", { className: "bcb-skeleton-line bcb-skeleton-w70" }),
        ),
      ),
    );
  }

  function renderConfirmBar(pending: PendingConfirmation): HTMLElement {
    const { text: countdownText, expired } = formatCountdown(pending.expiresAtMs);
    const isDestructive = pending.action === "dismiss";
    const isDiffPreview =
      pending.action === "upsert_bot" ||
      pending.action === "update_repo_config" ||
      pending.action === "queue_task";
    return el(
      "div",
      { className: "bcb-confirm-bar", role: "alertdialog", ariaLabel: "Confirm action" },
      el(
        "div",
        { className: "bcb-confirm-top" },
        el(
          "div",
          { className: "bcb-card-title-row" },
          el("strong", {}, `Confirm ${formatActionLabel(pending.action)}`),
          el("span", { id: "bcb-confirm-countdown", className: expired ? "bcb-badge bcb-badge-danger" : "bcb-badge bcb-badge-info" }, countdownText),
          el("span", { className: `bcb-badge ${pending.preview.dry_run_ok ? "bcb-badge-success" : "bcb-badge-warning"}` }, pending.preview.dry_run_ok ? "Dry-run OK" : "Check Warning"),
        ),
        el(
          "div",
          { className: "bcb-confirm-buttons" },
          el(
            "button",
            {
              id: "bcb-confirm-submit",
              type: "button",
              className: `bcb-btn bcb-btn-sm ${isDestructive ? "bcb-btn-danger-solid" : "bcb-btn-success"}`,
              disabled: pending.submitting || expired,
              onClick: () => { void handleConfirmAction(); },
            },
            pending.submitting ? "Executing..." : `Confirm ${formatActionLabel(pending.action)}`,
          ),
          el(
            "button",
            {
              type: "button",
              className: "bcb-btn bcb-btn-sm",
              disabled: pending.submitting,
              onClick: () => {
                s.pendingConfirm = null;
                clearCountdown();
                render();
              },
            },
            "Cancel",
          ),
        ),
      ),
      isDiffPreview
        ? renderUnifiedDiff(pending.preview.detail, s.fullDiffIds.has(pending.approvalId), () => {
            s.fullDiffIds.add(pending.approvalId);
            render();
          })
        : el(
            "div",
            {
              className: "bcb-confirm-detail",
              ...(pending.action === "init_repo" ? { attrs: { style: "white-space:pre-wrap" } } : {}),
            },
            pending.action === "clear_stuck" ||
              pending.action === "init_repo" ||
              pending.action === "test_intelligence" ||
              pending.action === "index_memory" ||
              pending.action === "clean_orphans"
              ? pending.preview.detail
              : `${pending.preview.detail} (rebase: ${pending.preview.rebase_status})`,
            pending.action === "clear_stuck" && pending.retryStronger
              ? " \u2014 Confirming will clear STUCK and open Run Task pre-filled for Retry Stronger."
              : "",
            pending.note ? ` — Note: "${pending.note}"` : "",
          ),
    );
  }

  function renderProposalDetailCard(proposal: ProposalItem): HTMLElement {
    const verified = isVerifiedMergeReady(proposal);
    const busy = s.actionBusyProposalId === proposal.proposal_id || Boolean(s.pendingConfirm?.submitting);
    const pendingForThis =
      s.pendingConfirm && s.pendingConfirm.proposalId !== "" && s.pendingConfirm.proposalId === proposal.proposal_id
        ? s.pendingConfirm
        : null;
    const filesTouched = Array.isArray(proposal.files_touched) ? proposal.files_touched : [];
    const patchDiff = typeof proposal.patch_diff === "string" ? proposal.patch_diff : "";
    const qPct = Math.round(Math.max(0, Math.min(1, Number(proposal.q_score ?? 0))) * 100);
    const isRebaseClean = ["CLEAN", "READY"].includes(String(proposal.rebase_status || "").toUpperCase());

    const bullets: string[] = [];
    if (proposal.summary) bullets.push(proposal.summary);
    bullets.push(`Touches ${filesTouched.length} file${filesTouched.length === 1 ? "" : "s"} (${proposal.blast_radius_loc} lines changed).`);
    if (proposal.integrity_error) {
      bullets.push(`Integrity check flagged: ${proposal.integrity_error}`);
    } else {
      bullets.push(isRebaseClean ? "Merge status: clean and ready." : `Merge status: needs rebase (${proposal.rebase_status}).`);
    }

    const fileChips = filesTouched.map((file) =>
      s.capabilities.hasAuxPane
        ? el("button", { type: "button", className: "bcb-file-chip bcb-file-chip-btn", title: `Open ${file} in side pane`, onClick: () => { void handleOpenAuxFile(file); } }, file)
        : el("span", { className: "bcb-file-chip" }, file),
    );

    const noteInput = el("input", {
      type: "text",
      className: "bcb-input bcb-note-input",
      placeholder: "Optional revision note or dismissal reason...",
      ariaLabel: `Note for ${proposal.proposal_id}`,
      dataset: { focusKey: `note:${proposal.proposal_id}` },
      value: s.noteDrafts.get(proposal.proposal_id) ?? "",
      onInput: (event) => {
        s.noteDrafts.set(proposal.proposal_id, (event.target as HTMLInputElement).value);
        if (s.actionBusyProposalId === proposal.proposal_id) ++actionSeq;
        if (s.pendingConfirm && s.pendingConfirm.proposalId === proposal.proposal_id && !s.pendingConfirm.submitting) {
          ++actionSeq;
          s.pendingConfirm = null;
          clearCountdown();
          render();
        }
      },
    });

    const diffExpanded = s.uiState.expanded_id === proposal.proposal_id;
    const diffHost = el("div", { className: "bcb-diff-host" });
    if (diffExpanded) {
      diffHost.replaceChildren(
        renderUnifiedDiff(patchDiff, s.fullDiffIds.has(proposal.proposal_id), () => {
          s.fullDiffIds.add(proposal.proposal_id);
          render();
        }),
      );
    }
    const changesDetails = el(
      "details",
      {
        className: "bcb-disclosure",
        attrs: diffExpanded ? { open: "" } : undefined,
      },
      el("summary", { dataset: { focusKey: `diff-toggle:${proposal.proposal_id}` } }, "View Changes"),
      fileChips.length > 0 ? el("div", { className: "bcb-files-row" }, ...fileChips) : null,
      diffHost,
    );
    changesDetails.addEventListener("toggle", () => {
      const nextExpanded = changesDetails.open ? proposal.proposal_id : null;
      if (changesDetails.open && diffHost.childElementCount === 0) {
        diffHost.replaceChildren(
          renderUnifiedDiff(patchDiff, s.fullDiffIds.has(proposal.proposal_id), () => {
            s.fullDiffIds.add(proposal.proposal_id);
            render();
          }),
        );
      }
      if (s.uiState.expanded_id !== nextExpanded && (changesDetails.open || s.uiState.expanded_id === proposal.proposal_id)) {
        s.uiState.expanded_id = nextExpanded;
        persistUiState(false);
      }
    });

    const qualityDetails = el(
      "details",
      { className: "bcb-disclosure" },
      el("summary", { dataset: { focusKey: `q-toggle:${proposal.proposal_id}` } }, "Quality Breakdown"),
      el(
        "div",
        { className: "bcb-card-header" },
        renderQGauge(Number(proposal.q_score ?? 0)),
        el(
          "div",
          { className: "bcb-meta-row" },
          el("span", { className: "bcb-mono" }, proposal.proposal_id),
          el("span", { className: "bcb-mono" }, `branch: ${proposal.branch_name}`),
          el("span", {}, `Role: ${proposal.role}`),
          el("span", {}, formatShortTime(proposal.created_at)),
        ),
      ),
    );

    return el(
      "article",
      { className: `bcb-card bcb-review-detail ${verified ? "bcb-card-ready" : "bcb-card-unverified"}` },
      el(
        "div",
        { className: "bcb-card-header" },
        el(
          "div",
          { className: "bcb-card-title-group" },
          el(
            "div",
            { className: "bcb-card-title-row" },
            el("span", { className: `bcb-badge ${verified ? "bcb-badge-success" : "bcb-badge-warning"}` }, verified ? "Ready to Merge" : "Needs Quick Check"),
            el("span", { className: "bcb-badge bcb-badge-info" }, `Quality ${qPct}%`),
            el("span", { className: `bcb-badge ${proposal.s_test === 1 ? "bcb-badge-success" : "bcb-badge-danger"}` }, proposal.s_test === 1 ? "Tests: Pass" : "Tests: Fail"),
          ),
          el("strong", { className: "bcb-bot-name" }, proposal.bot_name),
        ),
      ),
      proposal.integrity_error
        ? el("div", { className: "bcb-banner bcb-banner-danger" }, el("strong", {}, "Integrity mismatch"), el("span", { className: "bcb-confirm-detail" }, proposal.integrity_error))
        : null,
      el("ul", { className: "bcb-review-bullets" }, ...bullets.slice(0, 3).map((b) => el("li", {}, b))),
      el("div", { className: "bcb-note-row" }, noteInput),
      el(
        "div",
        { className: "bcb-actions-row" },
        el(
          "div",
          { className: "bcb-actions-group" },
          el("button", { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", disabled: !verified || busy, title: verified ? "Preview git apply --3way" : "Apply requires passing tests and clean integrity", onClick: () => { void handlePreviewAction(proposal, "apply"); } }, "Approve & Merge"),
          el("button", { type: "button", className: "bcb-btn bcb-btn-sm", disabled: !verified || busy, onClick: () => { void handlePreviewAction(proposal, "draft_pr"); } }, "Draft PR"),
          el("button", { type: "button", className: "bcb-btn bcb-btn-sm", disabled: busy, onClick: () => { void handlePreviewAction(proposal, "revise"); } }, "Ask to Revise"),
          el("button", { type: "button", className: "bcb-btn bcb-btn-danger bcb-btn-sm", disabled: busy, onClick: () => { void handlePreviewAction(proposal, "dismiss"); } }, "Discard"),
        ),
        s.capabilities.hasMessage
          ? el("button", { type: "button", className: "bcb-btn bcb-btn-ghost bcb-btn-sm", onClick: () => { void handleDiscussInChat(proposal); } }, "Discuss in Chat")
          : null,
      ),
      pendingForThis ? renderConfirmBar(pendingForThis) : null,
      changesDetails,
      qualityDetails,
    );
  }

  function renderMorningReview(): HTMLElement {
    if (s.loading) return renderSkeletons();
    const roles = new Set<string>();
    for (const p of s.proposals) if (p.role) roles.add(p.role);
    const filter = effectiveFilterRole();
    if (s.uiState.filter_role !== filter) s.uiState.filter_role = filter;
    const sorted = sortProposals(s.proposals).filter((p) => !filter || filter === "all" || p.role === filter);

    const roleSelect = el(
      "select",
      {
        className: "bcb-select",
        ariaLabel: "Filter proposals by role",
        dataset: { focusKey: "review:role-filter" },
        value: filter,
        onChange: (event) => {
          s.uiState.filter_role = (event.target as HTMLSelectElement).value || "all";
          persistUiState(false);
          render();
        },
      },
      el("option", { value: "all" }, "All roles"),
      ...Array.from(roles)
        .sort()
        .map((role) => el("option", { value: role }, role)),
    );
    roleSelect.value = filter;

    const reviewBar = el(
      "div",
      { className: "bcb-review-toolbar" },
      el("strong", {}, `For Review (${sorted.length}/${s.proposals.length})`),
      roleSelect,
    );

    if (sorted.length === 0) {
      return el(
        "div",
        { className: "bcb-list" },
        reviewBar,
        el(
          "div",
          { className: "bcb-empty" },
          el("div", { className: "bcb-empty-title" }, "No proposals awaiting review"),
          el("div", {}, filter && filter !== "all" ? `No pending proposals match role "${filter}". Switch filter to "All roles" or run a worker.` : "Your For Review queue is clear. Wake a team from Bots-Profile or watch bots work in the Workshop."),
          el(
            "div",
            { className: "bcb-actions-group", attrs: { style: "justify-content:center;margin-top:10px" } },
            el("button", { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", onClick: () => switchTab("fleet") }, "Open Bots-Profile"),
            el("button", { type: "button", className: "bcb-btn bcb-btn-sm", onClick: () => switchTab("workshop") }, "Open Workshop"),
          ),
        ),
      );
    }

    const activeProposal =
      sorted.find((p) => p.proposal_id === s.selectedProposalId) ?? sorted[0];
    s.selectedProposalId = activeProposal.proposal_id;

    const inbox = el(
      "div",
      { className: "bcb-review-inbox", role: "listbox", ariaLabel: "Proposals inbox" },
      ...sorted.map((p) => {
        const isSel = p.proposal_id === activeProposal.proposal_id;
        const verified = isVerifiedMergeReady(p);
        const qPct = Math.round(Math.max(0, Math.min(1, Number(p.q_score ?? 0))) * 100);
        return el(
          "button",
          {
            type: "button",
            role: "option",
            ariaSelected: String(isSel),
            dataset: { focusKey: `inbox:${p.proposal_id}` },
            className: `bcb-inbox-item${isSel ? " is-active" : ""}`,
            onClick: () => {
              s.selectedProposalId = p.proposal_id;
              render();
            },
          },
          el(
            "div",
            { className: "bcb-fleet-top" },
            el("span", { className: "bcb-bot-name" }, p.bot_name),
            el("span", { className: `bcb-badge ${verified ? "bcb-badge-success" : "bcb-badge-warning"}` }, `${qPct}%`),
          ),
          el("div", { className: "bcb-confirm-detail" }, p.summary || p.proposal_id),
        );
      }),
    );

    return el(
      "section",
      { className: "bcb-list", ariaLabel: "For Review proposals" },
      reviewBar,
      el("div", { className: "bcb-review-split" }, inbox, renderProposalDetailCard(activeProposal)),
    );
  }

  function renderScheduleStatusBadge(): HTMLElement | null {
    const st = s.scheduleStatus;
    if (!st) return null;
    const hasScheduleBots = s.bots.some((b) => b.enabled && b.trigger_type === "schedule");
    const active = st.active_count > 0;
    const hasWarn = hasScheduleBots && !active;
    const cls = hasWarn ? "bcb-badge-warning" : active ? "bcb-badge-success" : "bcb-badge-neutral";
    const label = active
      ? `Sched: ${st.active_count} active`
      : hasScheduleBots
        ? "Sched: needs setup"
        : st.installed_count > 0
          ? "Sched: paused"
          : "Sched: manual";
    const tip = hasWarn
      ? `${st.summary} — Scheduled bots exist without an active OS cron/launchd or Antigravity /schedule trigger.`
      : st.summary;
    return el("span", { className: `bcb-badge ${cls}`, title: tip }, label);
  }

  function renderFleetToolbar(): HTMLElement {
    const showSaved = s.savedToast && s.savedToast.untilMs > Date.now() ? s.savedToast.text : null;
    return el(
      "div",
      { id: "bcb-fleet-toolbar", className: "bcb-confirm-top" },
      el(
        "div",
        { className: "bcb-card-title-row" },
        el("strong", {}, `Bots-Profile (${s.bots.length})`),
        renderScheduleStatusBadge(),
        showSaved ? el("span", { className: "bcb-badge bcb-badge-success bcb-saved-pill", role: "status" }, showSaved) : null,
      ),
      el(
        "div",
        { className: "bcb-actions-group" },
        el("button", { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", dataset: { focusKey: "fleet:add-bot" }, onClick: () => openDrawer("bot") }, "+ Create New Bot"),
      ),
    );
  }

  function renderFleetExceptionsPanel(): HTMLElement {
    const collapsed = s.exceptionsCollapsed ?? (s.exceptions.length === 0);
    return el(
      "section",
      { id: "bcb-fleet-exceptions", className: "bcb-accordion" },
      el(
        "button",
        {
          type: "button",
          className: "bcb-accordion-head",
          ariaExpanded: String(!collapsed),
          dataset: { focusKey: "fleet:exceptions-toggle" },
          onClick: () => {
            s.exceptionsCollapsed = !collapsed;
            render();
          },
        },
        el("span", {}, `Exceptions (${s.exceptions.length})`),
        el("span", { className: "bcb-confirm-detail" }, collapsed ? "\u25b8" : "\u25be"),
      ),
      collapsed
        ? null
        : el(
            "div",
            { className: "bcb-accordion-body" },
            s.exceptions.length === 0
              ? el("div", { className: "bcb-confirm-detail" }, "No STUCK workers, unavailable sources, or integrity errors detected.")
              : el(
                  "div",
                  { className: "bcb-exception-list" },
                  ...s.exceptions.map((ex) =>
                    el(
                      "div",
                      { className: "bcb-exception-item" },
                      el("span", { className: `bcb-badge ${ex.kind === "STUCK" || ex.kind === "integrity" ? "bcb-badge-danger" : "bcb-badge-warning"}` }, ex.kind),
                      el("span", { className: "bcb-mono" }, ex.source),
                      el("span", {}, ex.detail),
                      ex.kind === "STUCK"
                        ? el("button", { type: "button", className: "bcb-btn bcb-btn-danger bcb-btn-sm", dataset: { focusKey: `ex:clear-stuck:${ex.source}` }, onClick: () => { void handlePreviewClearStuck(ex.source); } }, "Clear STUCK")
                        : null,
                    ),
                  ),
                ),
          ),
    );
  }

  async function handleTriggerTeam(dept: BotDepartment): Promise<void> {
    if (triggerTeamInFlight) return;
    triggerTeamInFlight = true;
    const expectedRepo = s.repoPath;
    render();
    try {
      const promptText = buildTeamTriggerPrompt(dept, s.repoPath, s.bots);
      const label = DEPARTMENT_LABELS[dept] ?? dept;
      if (!s.capabilities.hasMessage) {
        let copied = false;
        try {
          if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
            await navigator.clipboard.writeText(promptText);
            copied = true;
          }
        } catch {
          copied = false;
        }
        if (disposed || s.repoPath !== expectedRepo) return;
        s.banner = {
          kind: "info",
          title: copied ? `Copied ${label} Team trigger prompt` : `${label} Team trigger prompt`,
          detail: copied
            ? `Paste into any Antigravity chat to run the ${label} team.`
            : `Paste into Antigravity chat: ${promptText}`,
        };
        return;
      }
      const result = await app.sendMessage({
        role: "user",
        content: [{ type: "text", text: promptText }],
        _meta: { "com.google.antigravity/message": { target: "new" } },
      } as McpUiMessageRequest["params"]);
      if (disposed || s.repoPath !== expectedRepo) return;
      if (result.isError) {
        s.banner = {
          kind: "warning",
          title: `Host declined ${label} Team trigger`,
          detail: `Fallback CLI: bcb sprint fanout <sprint_id> --repo "${s.repoPath || "."}" --department ${dept} --auto-stage`,
        };
      } else {
        const meta = result._meta as Record<string, { conversationId?: string }> | undefined;
        const convId = meta?.["com.google.antigravity/message"]?.conversationId;
        s.banner = {
          kind: "success",
          title: `Triggered ${label} Team in new chat`,
          detail: convId
            ? `Thread ${convId.slice(0, 8)} is running your ${label} squad. Watch progress in the Workshop tab.`
            : `Background squad thread started for the ${label} team.`,
        };
      }
    } catch (err) {
      if (!disposed && s.repoPath === expectedRepo) {
        s.banner = {
          kind: "error",
          title: `Failed to trigger ${DEPARTMENT_LABELS[dept] ?? dept} Team`,
          detail: err instanceof Error ? err.message : String(err),
        };
      }
    } finally {
      triggerTeamInFlight = false;
      if (!disposed) render();
    }
  }

  function renderFleetDeptBar(): HTMLElement {
    const deptCounts = countBotsByDepartment(s.bots);
    const enabledCounts = countEnabledBotsByDepartment(s.bots);
    const activeDept = s.fleetDeptFilter !== "all" ? s.fleetDeptFilter : null;
    const enabledCount = activeDept ? (enabledCounts[activeDept] ?? 0) : 0;
    return el(
      "div",
      { id: "bcb-fleet-dept-bar", className: "bcb-actions-row", attrs: { role: "group", "aria-label": "Filter bots by department" } },
      el(
        "div",
        { className: "bcb-actions-group" },
        ...(["all", ...BOT_DEPARTMENTS] as const).map((dept) =>
          el(
            "button",
            {
              type: "button",
              className: `bcb-btn bcb-btn-sm ${s.fleetDeptFilter === dept ? "bcb-btn-primary" : "bcb-btn-ghost"}`,
              dataset: { focusKey: `fleet:dept:${dept}` },
              attrs: { "aria-pressed": String(s.fleetDeptFilter === dept) },
              onClick: () => {
                s.fleetDeptFilter = dept;
                render();
              },
            },
            `${dept === "all" ? "All" : DEPARTMENT_LABELS[dept]} (${deptCounts[dept] ?? 0})`,
          ),
        ),
      ),
      activeDept && enabledCount > 0
        ? el(
            "button",
            {
              type: "button",
              className: "bcb-btn bcb-btn-primary bcb-btn-sm",
              disabled: triggerTeamInFlight,
              dataset: { focusKey: "fleet:trigger-team" },
              onClick: () => { void handleTriggerTeam(activeDept); },
            },
            triggerTeamInFlight ? "Triggering..." : `Trigger ${DEPARTMENT_LABELS[activeDept]} Team`,
          )
        : null,
    );
  }

  function renderCurrentFleetGrid(): HTMLElement {
    const filteredBots = filterFleetBots(s.bots, s.fleetDeptFilter);
    return renderFleetGridView(
      filteredBots,
      s.togglingBots,
      (b, c) => { void handleToggleBot(b, c); },
      (b) => openDrawer("bot", b),
      (b) => openDrawer("run_task", b),
      (b) => { void handlePreviewClearStuck(b.bot_key); },
      () => { void handlePreviewInitRepo(); },
      s.summonedThreads,
      (convId) => { void handleCopyThreadId(convId); },
      new Set(Object.keys(s.optimisticBooting)),
      s.bots.length,
      s.fleetDeptFilter,
      () => {
        s.fleetDeptFilter = "all";
        render();
      },
      s.repoConfig,
      s.expandedBotKeys,
      (botKey) => {
        if (s.expandedBotKeys.has(botKey)) s.expandedBotKeys.delete(botKey);
        else s.expandedBotKeys.add(botKey);
        render();
      },
      s.collapsedPods,
      (dept) => {
        if (s.collapsedPods.has(dept)) s.collapsedPods.delete(dept);
        else s.collapsedPods.add(dept);
        render();
      },
    );
  }

  function renderFleet(): HTMLElement {
    if (s.loading) return renderSkeletons();
    const toolbar = renderFleetToolbar();
    const drawer = s.activeDrawer;
    const currentDrawerKey = drawer?.kind === "bot" ? `bot:${drawer.draft.name.trim()}` : undefined;
    const pending =
      drawer?.kind === "bot" &&
      s.pendingConfirm &&
      s.pendingConfirm.drawerKey === currentDrawerKey &&
      s.pendingConfirm.action === "upsert_bot"
        ? renderConfirmBar(s.pendingConfirm)
        : null;
    const invalidateDrawerConfirm = () => {
      ++actionSeq;
      const hadConfirmDiscard = drawer?.kind === "bot" && drawer.draft.confirmDiscardClose;
      if (drawer?.kind === "bot") {
        drawer.draft.confirmDiscardClose = false;
      }
      if (s.pendingConfirm && !s.pendingConfirm.proposalId && !s.pendingConfirm.submitting) {
        s.pendingConfirm = null;
        clearCountdown();
        render();
      } else if (hadConfirmDiscard) {
        render();
      }
    };
    const drawerNode =
      drawer && drawer.kind === "bot"
        ? renderDrawerView(
            drawer,
            pending,
            render,
            () => closeDrawer(false),
            () => { void handlePreviewDrawerAction(); },
            invalidateDrawerConfirm,
            () => { void handleSummonBotInChat(); },
            undefined,
            s.capabilities.hasMessage,
            s.intelligenceConfig,
            () => closeDrawer(true),
            {
              repoConfig: s.repoConfig,
              helpCtx: getHelpCtx(),
            },
          )
        : null;
    const deptFilterBar = renderFleetDeptBar();
    const fleetContent = renderCurrentFleetGrid();
    const exceptionsPanel = renderFleetExceptionsPanel();
    return el("div", { className: "bcb-list" }, toolbar, deptFilterBar, drawerNode, fleetContent, exceptionsPanel);
  }

  function renderHistory(): HTMLElement {
    if (s.auditLoading) return renderSkeletons();
    if (s.auditEntries.length === 0) {
      return el(
        "div",
        { className: "bcb-empty" },
        el("div", { className: "bcb-empty-title" }, "No audit events recorded"),
        el("div", {}, "Confirmed actions, proposals, and bot toggles will appear here."),
        el(
          "div",
          { className: "bcb-actions-group", attrs: { style: "justify-content:center;margin-top:10px" } },
          el("button", { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", onClick: () => switchTab("fleet") }, "Open Bots-Profile"),
        ),
      );
    }
    return el(
      "section",
      { className: "bcb-history-table", ariaLabel: "Audit timeline" },
      ...s.auditEntries.map((entry, idx) => {
        const ts = entry.timestamp || entry.ts || entry.created_at || "";
        const outcome = String(entry.outcome || "ok");
        const isOk = ["ok", "success", "bundled"].includes(outcome.toLowerCase());
        const target =
          entry.proposal_id ||
          entry.bot_key ||
          (typeof (entry as { bot_name?: unknown }).bot_name === "string"
            ? (entry as { bot_name: string }).bot_name
            : "");
        const rowKey = `${ts}:${entry.action || ""}:${target}:${idx}`;
        const hasDetails = Boolean(entry.detail || entry.path);
        const isOpen = s.expandedAuditRows.has(rowKey);
        return el(
          "article",
          { className: `bcb-history-row ${isOk ? "bcb-history-ok" : "bcb-history-err"}` },
          el(
            "div",
            { className: "bcb-history-top" },
            el(
              "div",
              { className: "bcb-card-title-row" },
              el("span", { className: "bcb-badge bcb-badge-info" }, String(entry.action || "event")),
              target ? el("span", { className: "bcb-mono" }, String(target)) : null,
              el("span", { className: `bcb-badge ${isOk ? "bcb-badge-success" : "bcb-badge-danger"}` }, outcome),
            ),
            el(
              "div",
              { className: "bcb-actions-group" },
              el("span", { className: "bcb-confirm-detail" }, formatShortTime(ts)),
              hasDetails
                ? el(
                    "button",
                    {
                      type: "button",
                      className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
                      ariaExpanded: String(isOpen),
                      dataset: { focusKey: `history:row:${idx}` },
                      onClick: () => {
                        if (isOpen) s.expandedAuditRows.delete(rowKey);
                        else s.expandedAuditRows.add(rowKey);
                        render();
                      },
                    },
                    isOpen ? "Hide" : "Details",
                  )
                : null,
            ),
          ),
          isOpen && entry.detail ? el("div", { className: "bcb-confirm-detail" }, String(entry.detail)) : null,
          isOpen && entry.path ? el("div", { className: "bcb-mono bcb-confirm-detail" }, String(entry.path)) : null,
        );
      }),
    );
  }

  function computeSprintStepperState(sp: SprintStateSummary): {
    activeStep: number;
    completedSteps: Set<number>;
    aborted: boolean;
    completedAll: boolean;
  } {
    const status = String(sp.status || "").toLowerCase();
    const phase = String(sp.phase || "").toUpperCase();
    if (status === "completed") {
      return { activeStep: 0, completedSteps: new Set([1, 2, 3, 4]), aborted: false, completedAll: true };
    }
    if (status === "aborted" || phase === "ABORT") {
      return { activeStep: 0, completedSteps: new Set(), aborted: true, completedAll: false };
    }
    if (phase === "SUBMIT") {
      return { activeStep: 4, completedSteps: new Set([1, 2, 3]), aborted: false, completedAll: false };
    }
    if (phase === "AUDIT" || phase === "TEST" || phase === "VALIDATE") {
      return { activeStep: 3, completedSteps: new Set([1, 2]), aborted: false, completedAll: false };
    }
    if (phase === "BUILD" || phase === "FIX") {
      return { activeStep: 2, completedSteps: new Set([1]), aborted: false, completedAll: false };
    }
    return { activeStep: 1, completedSteps: new Set(), aborted: false, completedAll: false };
  }

  function renderSprintStrip(): HTMLElement | null {
    const sp = s.sprintState;
    if (!sp) return null;
    const isCompletedWithProposal = sp.status === "completed" && Boolean(sp.proposal_id);
    const isAborted = sp.status === "aborted" || String(sp.phase || "").toUpperCase() === "ABORT";
    if (sp.status !== "active" && !isCompletedWithProposal && !isAborted) return null;
    const wtBase = sp.shared_worktree ? basenameFromPath(sp.shared_worktree) : null;
    const squadLabel = formatSprintSquadLabel(sp, isCompletedWithProposal);
    const st = computeSprintStepperState(sp);
    const steps: ReadonlyArray<[number, string]> = [
      [1, "Plan"],
      [2, "Build"],
      [3, "Audit"],
      [4, "Merge"],
    ];
    const goalDisplay = (() => {
      if (!sp.goal) return "";
      const cps = Array.from(sp.goal);
      if (cps.length <= 220) return sp.goal;
      return `${cps.slice(0, 217).join("").trimEnd()}\u2026`;
    })();
    return el(
      "div",
      {
        className: `bcb-sprint-strip${isCompletedWithProposal ? " is-completed" : ""}${isAborted ? " is-aborted" : ""}`,
        role: "region",
        ariaLabel: isCompletedWithProposal ? "Completed sprint pipeline" : isAborted ? "Aborted sprint pipeline" : "Active sprint pipeline",
      },
      el(
        "div",
        { className: "bcb-stepper", role: "list", ariaLabel: "Sprint progress" },
        ...steps.map(([num, label]) => {
          const done = st.completedSteps.has(num);
          const act = st.activeStep === num;
          const cls = done ? "is-done" : act ? "is-active" : "";
          return el(
            "span",
            {
              className: `bcb-step ${cls}`,
              role: "listitem",
              dataset: { step: String(num) },
              attrs: act ? { "aria-current": "step" } : undefined,
            },
            done ? `\u2713 ${num}. ${label}` : `${num}. ${label}`,
          );
        }),
        isAborted ? el("span", { className: "bcb-badge bcb-badge-danger" }, "Aborted") : null,
      ),
      el(
        "div",
        { className: "bcb-sprint-meta" },
        el("span", { className: `bcb-badge ${isCompletedWithProposal ? "bcb-badge-success" : isAborted ? "bcb-badge-danger" : "bcb-badge-info"}` }, `Sprint: ${sp.sprint_id}`),
        squadLabel ? el("span", { className: "bcb-mono" }, squadLabel) : null,
        el("span", { className: "bcb-confirm-detail" }, `Loop ${sp.audit_loop}/${sp.max_audit_loops}`),
        wtBase ? el("span", { className: "bcb-mono bcb-confirm-detail" }, wtBase) : null,
        sp.proposal_id ? el("span", { className: "bcb-badge bcb-badge-success bcb-mono" }, sp.proposal_id) : null,
      ),
      goalDisplay
        ? goalDisplay !== sp.goal
          ? (() => {
              const detailsEl = el(
                "details",
                {
                  className: "bcb-sprint-goal-details",
                  attrs: openSprintGoalId === sp.sprint_id ? { open: "" } : undefined,
                },
                el(
                  "summary",
                  {
                    className: "bcb-confirm-detail bcb-sprint-goal",
                    title: sp.goal,
                    dataset: { focusKey: `sprint-goal:${sp.sprint_id}` },
                  },
                  goalDisplay,
                ),
                el("div", { className: "bcb-confirm-detail bcb-sprint-goal" }, sp.goal),
              );
              detailsEl.addEventListener("toggle", () => {
                if (detailsEl.open) openSprintGoalId = sp.sprint_id;
                else if (openSprintGoalId === sp.sprint_id) openSprintGoalId = null;
              });
              return detailsEl;
            })()
          : el("span", { className: "bcb-confirm-detail bcb-sprint-goal" }, goalDisplay)
        : null,
    );
  }

  function render(): void {
    if (disposed) return;
    syncBackdrop();
    const activeTab = normalizeTab(s.uiState.active_tab);
    const isWorkshop = activeTab === "workshop";
    workshop.setTheme(readThemeMode());
    workshop.setVisible(isWorkshop && !s.loading);
    const body =
      activeTab === "fleet"
        ? renderFleet()
        : isWorkshop
          ? (s.loading ? renderSkeletons() : workshop.element)
          : activeTab === "history"
            ? renderHistory()
            : renderMorningReview();
    const topDrawer =
      s.activeDrawer && s.activeDrawer.kind !== "bot"
        ? (() => {
            const dr = s.activeDrawer;
            const drKey = dr.kind === "run_task" ? `run_task:${dr.draft.botKey}` : dr.kind === "repo_config" ? "repo_config" : undefined;
            const drPending =
              s.pendingConfirm &&
              s.pendingConfirm.drawerKey === drKey &&
              ((dr.kind === "run_task" && s.pendingConfirm.action === "queue_task") ||
                (dr.kind === "repo_config" &&
                  (s.pendingConfirm.action === "update_repo_config" || s.pendingConfirm.action === "index_memory")))
                ? renderConfirmBar(s.pendingConfirm)
                : null;
            const invConfirm = () => {
              ++actionSeq;
              const hadConfirmDiscard = dr.kind === "repo_config" && dr.draft.confirmDiscardClose;
              if (dr.kind === "repo_config") {
                dr.draft.confirmDiscardClose = false;
              }
              if (s.pendingConfirm && !s.pendingConfirm.proposalId && !s.pendingConfirm.submitting) {
                s.pendingConfirm = null;
                clearCountdown();
                render();
              } else if (hadConfirmDiscard) {
                render();
              }
            };
            return renderDrawerView(
              dr,
              drPending,
              render,
              () => closeDrawer(false),
              () => { void handlePreviewDrawerAction(); },
              invConfirm,
              () => { void handleSummonBotInChat(); },
              (nextRepoPath) => { void switchWorkspace(nextRepoPath); },
              s.capabilities.hasMessage,
              s.intelligenceConfig,
              () => closeDrawer(true),
              {
                repoConfig: s.repoConfig,
                helpCtx: getHelpCtx(),
                intelUi: {
                  testing: s.intelTesting,
                  result: s.intelTestResult,
                  onTest: () => { void handleTestIntelligence(); },
                  onIndexMemory: () => { void handlePreviewIndexMemory(); },
                },
                onJumpCreateBot: () => {
                  if (switchTab("fleet")) {
                    openDrawer("bot");
                  }
                },
              },
            );
          })()
        : null;
    const sprintStrip = renderSprintStrip();
    const orphanBanner = renderOrphanBanner();
    const workshopEmptyInit = renderWorkshopEmptyInitBanner();
    const exBanner = renderExceptionsBanner();
    const globalConfirm =
      s.pendingConfirm &&
      (s.pendingConfirm.action === "clear_stuck" ||
        s.pendingConfirm.action === "init_repo" ||
        s.pendingConfirm.action === "clean_orphans")
        ? renderConfirmBar(s.pendingConfirm)
        : null;
    const noticeBanner = renderNoticeBanner();
    lastBannerSig = bannerSignature(s.banner);
    lastSprintSig = sprintStripSignature(s.sprintState);
    lastExceptionsSig = exceptionsSignature(s.exceptions);
    const shell = el(
      "div",
      { className: "bcb-c-shell" },
      el("aside", { className: "bcb-c-rail", attrs: { id: "bcb-rail-slot" }, ariaLabel: "Primary navigation" }, renderRail()),
      el(
        "main",
        { className: "bcb-c-main" },
        el("div", { className: "bcb-slot", attrs: { id: "bcb-orphan-slot" } }, ...(orphanBanner ? [orphanBanner] : [])),
        el("div", { className: "bcb-slot", attrs: { id: "bcb-kpi-slot" } }, renderKpiStrip()),
        el("div", { className: "bcb-slot", attrs: { id: "bcb-sprint-slot" } }, ...(sprintStrip ? [sprintStrip] : [])),
        el("div", { className: "bcb-slot", attrs: { id: "bcb-notice-slot" } }, ...(noticeBanner ? [noticeBanner] : [])),
        topDrawer,
        el("div", { className: "bcb-slot", attrs: { id: "bcb-workshop-empty-slot" } }, ...(workshopEmptyInit ? [workshopEmptyInit] : [])),
        el("div", { className: "bcb-slot", attrs: { id: "bcb-exceptions-slot" } }, ...(exBanner ? [exBanner] : [])),
        globalConfirm,
        body,
      ),
    );
    const savedFocus = captureFocusState();
    root.replaceChildren(shell);
    restoreFocusState(savedFocus);
  }

  function onVisibilityChange(): void {
    workshop.setHidden(document.hidden);
    if (document.hidden) {
      clearPollTimer();
    } else {
      syncPolling();
      if (shouldPoll() && !refreshInFlight && !activeLoad) void pollFleetOnce();
    }
  }
  document.addEventListener("visibilitychange", onVisibilityChange);

  app.ontoolinput = ({ arguments: args }) => {
    let hasExplicitInputOverride = false;
    if (args && typeof args === "object") {
      if (typeof args.repo_path === "string" && args.repo_path.trim()) {
        if (s.hasLoadedOnce && hasUnsavedDrawerEdits()) {
          promptUnsavedDrawerGuard("Save, keep editing, or discard your open form edits before switching repositories.");
          return;
        }
        s.initialToolArgsRepo = args.repo_path.trim();
        hasExplicitInputOverride = true;
      }
      if (typeof args.tab === "string" && (VALID_TABS as readonly string[]).includes(args.tab)) {
        if (s.hasLoadedOnce && hasUnsavedDrawerEdits()) {
          promptUnsavedDrawerGuard("Save, keep editing, or discard your open form edits before switching tabs.");
          return;
        }
        s.initialToolArgsTab = args.tab as DashboardTab;
        hasExplicitInputOverride = true;
      }
    }
    if ((!s.connected || !s.hasLoadedOnce || hasExplicitInputOverride) && !hasUnsavedDrawerEdits()) {
      s.loading = true;
      render();
    }
  };

  app.ontoolinputpartial = () => {
    if (!s.connected && s.loading) render();
  };

  app.ontoolresult = (result) => {
    const sc = result.structuredContent as Record<string, unknown> | undefined;
    let hasExplicitOverride = false;
    if (sc && typeof sc === "object") {
      if (sc.explicit_repo === true && typeof sc.repo_path === "string" && sc.repo_path.trim()) {
        if (s.hasLoadedOnce && hasUnsavedDrawerEdits()) {
          promptUnsavedDrawerGuard("Save, keep editing, or discard your open form edits before loading another repository.");
          return;
        }
        s.initialToolArgsRepo = sc.repo_path.trim();
        hasExplicitOverride = true;
      }
      if (sc.explicit_tab === true && typeof sc.tab === "string" && (VALID_TABS as readonly string[]).includes(sc.tab)) {
        if (s.hasLoadedOnce && hasUnsavedDrawerEdits()) {
          promptUnsavedDrawerGuard("Save, keep editing, or discard your open form edits before switching tabs.");
          return;
        }
        s.initialToolArgsTab = sc.tab as DashboardTab;
        s.uiState.active_tab = s.initialToolArgsTab;
        hasExplicitOverride = true;
      }
    }
    if (s.connected && (hasExplicitOverride || !s.hasLoadedOnce)) {
      if (activeLoad && hasExplicitOverride) void activeLoad.then(() => loadDashboard(false, true));
      else void loadDashboard(false, hasExplicitOverride);
    } else if (!hasExplicitOverride) {
      s.initialToolArgsRepo = null;
      s.initialToolArgsTab = null;
      if (s.loading && s.hasLoadedOnce) {
        s.loading = false;
        render();
      }
    }
  };

  app.ontoolcancelled = ({ reason }) => {
    s.loading = false;
    s.banner = { kind: "warning", title: "Tool execution cancelled", detail: reason || "Host cancelled the dashboard tool call." };
    render();
  };

  app.onhostcontextchanged = (ctx) => {
    applyHostContext(ctx);
    syncBackdrop();
    workshop.setTheme(readThemeMode());
  };

  render();

  try {
    await app.connect();
    s.connected = true;
    applyHostContext(app.getHostContext());
    syncBackdrop();
    workshop.setTheme(readThemeMode());
    s.capabilities = detectCapabilities(app);
    await loadDashboard(false);
  } catch (err) {
    s.loading = false;
    s.banner = { kind: "error", title: "Failed to connect to MCP host", detail: err instanceof Error ? err.message : String(err) };
    render();
  }
}

if (typeof document !== "undefined") {
  const mount = document.getElementById("bcb-dashboard");
  if (mount) void startDashboard(mount);
}
