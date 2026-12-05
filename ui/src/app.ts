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
import "./styles.css";
import { createWorkshopController } from "./workshop/controller";
import type { ThemeMode, WorkshopThemeId } from "./workshop/types";
import type {
  ActiveDrawer,
  AuditLogEntry,
  AuditLogResponse,
  BannerNotice,
  BotFleetItem,
  BotFormDraft,
  BotMode,
  BotStage,
  ConfirmActionResponse,
  DashboardStateResponse,
  DashboardTab,
  ExceptionItem,
  HostCapabilityFlags,
  LlmBackend,
  PendingConfirmation,
  PreviewActionResponse,
  PreviewActionType,
  ProposalAction,
  ProposalItem,
  RepoConfigDraft,
  RepoConfigSummary,
  ToggleBotResponse,
  TriggerType,
  UiState,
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
  repoConfig: RepoConfigSummary | null;
  auditEntries: AuditLogEntry[];
  auditLoading: boolean;
  auditLoadedForRepo: string | null;
  uiState: UiState;
  capabilities: HostCapabilityFlags;
  banner: BannerNotice | null;
  pendingConfirm: PendingConfirmation | null;
  activeDrawer: ActiveDrawer | null;
  actionBusyProposalId: string | null;
  togglingBots: Set<string>;
  noteDrafts: Map<string, string>;
  fullDiffIds: Set<string>;
  initialToolArgsTab: DashboardTab | null;
  initialToolArgsRepo: string | null;
  hasLoadedOnce: boolean;
  connected: boolean;
}

const VALID_TABS: readonly DashboardTab[] = ["morning_review", "fleet", "workshop", "history"];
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
const MODEL_TIERS = ["tier_1_local", "tier_2_balanced", "tier_3_deep"] as const;
const BACKEND_DESCRIPTIONS: Record<LlmBackend, string> = {
  ide: "Host IDE Session (mode: semi only, uses active IDE quota)",
  local_http: "Loopback (127.0.0.1/::1, $0.00/mo)",
  official_api: "Metered HTTPS API (reads credential strictly from host BCB_API_KEY env var)",
};
const POLL_INTERVAL_MS = 4000;

function normalizeTab(raw: unknown): DashboardTab {
  return typeof raw === "string" && (VALID_TABS as readonly string[]).includes(raw)
    ? (raw as DashboardTab)
    : "morning_review";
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
      return "Update Workspace Settings";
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

function fld(label: string, ctrl: HTMLElement, full = false, hint?: HTMLElement): HTMLElement {
  if (!ctrl.dataset.focusKey) ctrl.dataset.focusKey = `drawer:${label}`;
  return el("label", { className: full ? "bcb-f bcb-ff" : "bcb-f" }, el("span", { className: "bcb-fl" }, label), ctrl, hint);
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

function renderStageTrack(bot: BotFleetItem): HTMLElement {
  const stage = normalizeStage(bot.stage, bot.status);
  const activeIdx = STAGE_NODES.findIndex((n) => n.key === stage);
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
      el("span", { className: `bcb-card-title-row bcb-badge ${badgeCls}` }, renderStageGlyph(stage), stage),
      bot.active_task_id ? el("span", { className: "bcb-mono bcb-confirm-detail" }, bot.active_task_id) : null,
      stage === "stuck" ? el("span", { className: "bcb-badge bcb-badge-danger" }, "stuck") : null,
    ),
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
): HTMLElement {
  const busy = drawer.submitting;
  const mono = "bcb-input bcb-mono";
  const toOpts = (xs: readonly string[]): Array<[string, string]> => xs.map((x) => [x, x]);
  let title: string;
  let fields: HTMLElement[];
  const actions: HTMLElement[] = [];

  if (drawer.kind === "bot") {
    const d = drawer.draft;
    title = d.createOnly ? "+ Add Bot (.bots/<name>.md)" : `Configure ${d.name}`;
    const syncMB = (m: BotMode, b: LlmBackend) => {
      d.mode = m;
      d.autoSwitchHint = m === "auto" && b === "ide";
      d.llm_backend = d.autoSwitchHint ? "local_http" : b;
      onDraftEdit();
      onRender();
    };
    const hint = el(
      "span",
      { className: d.autoSwitchHint ? "bcb-confirm-detail bcb-fhw" : "bcb-confirm-detail" },
      d.autoSwitchHint
        ? "Switched to local_http: auto requires local_http or official_api."
        : BACKEND_DESCRIPTIONS[d.llm_backend],
    );
    fields = [
      fld("Name", inp(d.name, !d.createOnly || busy, (v) => { d.name = v; onDraftEdit(); }, "text", mono, "bug-hunter")),
      fld("Role", sel(d.role, toOpts(Array.from(new Set([...BOT_ROLES, d.role].filter(Boolean)))), busy, (v) => { d.role = v; onDraftEdit(); })),
      fld("Mode", sel(d.mode, [["semi", "semi (Morning Review)"], ["auto", "auto (Autonomous)"]], busy, (v) => syncMB(v as BotMode, d.llm_backend))),
      fld("LLM Backend (0 UI secrets)", sel(d.llm_backend, toOpts(["ide", "local_http", "official_api"]), busy, (v) => syncMB(d.mode, v as LlmBackend)), false, hint),
      fld("LLM Endpoint", inp(d.llm_endpoint, busy, (v) => { d.llm_endpoint = v; onDraftEdit(); }, "text", mono, d.llm_backend === "official_api" ? "https://api.openai.com/v1" : "http://127.0.0.1:11434/v1")),
      fld("Model Tier", sel(d.model_tier, toOpts(Array.from(new Set([...MODEL_TIERS, d.model_tier].filter(Boolean)))), busy, (v) => { d.model_tier = v; onDraftEdit(); })),
      fld("Trigger", sel(d.trigger_type, toOpts(["manual", "schedule", "event"]), busy, (v) => { d.trigger_type = v as TriggerType; onDraftEdit(); })),
      fld("Cron", inp(d.cron, busy, (v) => { d.cron = v; onDraftEdit(); }, "text", mono, "*/15 * * * *")),
      fld("Cooldown (s)", inp(d.cooldown_seconds, busy, (v) => { d.cooldown_seconds = v; onDraftEdit(); }, "number", "bcb-input", undefined, { min: 60, step: 1 })),
      fld("Goal", inp(d.goal, busy, (v) => { d.goal = v; onDraftEdit(); }, "text", "bcb-input", "Bot goal"), true),
      fld(
        "Instructions",
        el("textarea", {
          className: "bcb-input bcb-ta",
          placeholder: "Worker instructions",
          value: d.instructions,
          disabled: busy,
          attrs: { rows: 3 },
          onInput: (e) => {
            d.instructions = (e.target as HTMLTextAreaElement).value;
            onDraftEdit();
          },
        }),
        true,
      ),
    ];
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
    );
  } else {
    const d = drawer.draft;
    title = "Workspace Settings (.bcb/config.yaml)";
    fields = [
      fld("Default Mode", sel(d.default_mode, [["", "(Inherit manifest)"], ["semi", "semi"], ["auto", "auto"]], busy, (v) => { d.default_mode = v as "" | BotMode; onDraftEdit(); })),
      fld("Min Oracle Score (0.50–1.00)", inp(d.min_oracle_score, busy, (v) => { d.min_oracle_score = v; onDraftEdit(); }, "number", "bcb-input", undefined, { min: "0.50", max: "1.00", step: "0.01" })),
      fld("Test Command", inp(d.test_command, busy, (v) => { d.test_command = v; onDraftEdit(); }, "text", mono, "pytest -q"), true),
      fld("Lint Command", inp(d.lint_command, busy, (v) => { d.lint_command = v; onDraftEdit(); }, "text", mono, "ruff check ."), true),
    ];
  }
  actions.push(
    el("button", { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", disabled: busy, onClick: onPreview }, busy ? "Previewing..." : "Preview Diff"),
  );
  return el(
    "section",
    { className: "bcb-card bcb-drawer", ariaLabel: title },
    el("div", { className: "bcb-fleet-top" }, el("strong", {}, title), el("button", { type: "button", className: "bcb-btn bcb-btn-ghost bcb-btn-sm", disabled: busy, onClick: onClose }, "Close")),
    el("div", { className: "bcb-fg" }, ...fields),
    el("div", { className: "bcb-confirm-buttons", attrs: { style: "justify-content:flex-end" } }, ...actions),
    pendingNode,
  );
}

function buildDrawerPayload(
  drawer: ActiveDrawer,
): { errorTitle: string; errorDetail: string } | { action: PreviewActionType; payload: Record<string, unknown> } {
  if (drawer.kind === "bot") {
    const d = drawer.draft;
    const name = d.name.trim();
    const cooldown = d.cooldown_seconds.trim() === "" ? 300 : Number(d.cooldown_seconds);
    if (!name || !Number.isInteger(cooldown) || cooldown < 60) {
      return {
        errorTitle: name ? "Invalid cooldown" : "Bot name required",
        errorDetail: name ? "cooldown_seconds must be >= 60." : "Provide a lowercase bot name.",
      };
    }
    return {
      action: "upsert_bot",
      payload: {
        name,
        role: d.role.trim() || "custom",
        mode: d.mode,
        llm_backend: d.llm_backend,
        llm_endpoint: d.llm_endpoint.trim() || null,
        model_tier: d.model_tier.trim() || "tier_2_balanced",
        goal: d.goal.trim(),
        instructions: d.instructions.trim(),
        trigger_type: d.trigger_type,
        cron: d.cron.trim() || null,
        cooldown_seconds: cooldown,
        enabled: d.enabled,
        create_only: d.createOnly,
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
  return {
    action: "update_repo_config",
    payload: {
      default_mode: d.default_mode || null,
      min_oracle_score: Number(score.toFixed(4)),
      test_command: testCommand,
      lint_command: parseCmd(d.lint_command),
    },
  };
}

function renderFleetGridView(
  bots: BotFleetItem[],
  togglingBots: Set<string>,
  onToggle: (bot: BotFleetItem, checked: boolean) => void,
  onConfigure: (bot: BotFleetItem) => void,
): HTMLElement {
  if (bots.length === 0) {
    return el("div", { id: "bcb-fleet-grid-wrap", className: "bcb-empty" }, el("div", { className: "bcb-empty-title" }, "No bots configured"), el("div", {}, "Click + Add Bot or add markdown worker specs under .bots/*.md."));
  }
  return el(
    "div",
    { id: "bcb-fleet-grid-wrap", className: "bcb-fleet-grid" },
    ...bots.map((bot) => {
      const statusUpper = (bot.status || "idle").toUpperCase();
      const isStuck = statusUpper === "STUCK" || statusUpper === "ERROR";
      const statusCls = isStuck ? "bcb-badge-danger" : bot.enabled ? "bcb-badge-success" : "bcb-badge-neutral";
      const cardMod = isStuck ? " bcb-fleet-card-stuck" : bot.enabled ? " bcb-fleet-card-active" : "";
      const displayName = bot.name || bot.bot_key.split("::").pop() || bot.bot_key;
      const modelBackend = [bot.model_tier, bot.llm_backend].filter(Boolean).join(" \u00b7 ");
      return el(
        "article",
        { className: `bcb-fleet-card${cardMod}` },
        el(
          "div",
          { className: "bcb-fleet-top" },
          el(
            "div",
            { className: "bcb-f bcb-fleet-id" },
            el("span", { className: "bcb-bot-name bcb-mono", title: bot.bot_key }, displayName),
            bot.role ? el("span", { className: "bcb-bot-role-sub bcb-mono" }, bot.role) : null,
          ),
          el("label", { className: "bcb-switch" }, el("input", { type: "checkbox", checked: bot.enabled, disabled: togglingBots.has(bot.bot_key), ariaLabel: `Enable ${bot.bot_key}`, dataset: { focusKey: `toggle:${bot.bot_key}` }, onChange: (e) => onToggle(bot, (e.target as HTMLInputElement).checked) }), bot.enabled ? "Enabled" : "Paused"),
        ),
        el(
          "div",
          { className: "bcb-card-metrics" },
          el("span", { className: `bcb-badge ${statusCls}` }, statusUpper),
          bot.mode ? el("span", { className: "bcb-badge bcb-badge-neutral" }, bot.mode) : null,
          modelBackend ? el("span", { className: "bcb-badge bcb-badge-info bcb-mono" }, modelBackend) : null,
          el("span", { className: "bcb-badge bcb-badge-neutral" }, `${bot.runs_today ?? 0} run${bot.runs_today === 1 ? "" : "s"} today`),
        ),
        bot.goal ? el("p", { className: "bcb-bot-goal", title: bot.goal }, bot.goal) : null,
        bot.blocked_reason ? el("span", { className: "bcb-badge bcb-badge-danger bcb-workshop-blocked-badge" }, bot.blocked_reason) : null,
        renderStageTrack(bot),
        el(
          "div",
          { className: "bcb-actions-row" },
          el("span", { className: "bcb-confirm-detail" }, `Last run: ${formatShortTime(bot.last_run_at)}`),
          el("button", { type: "button", className: "bcb-btn bcb-btn-sm", onClick: () => onConfigure(bot) }, "Configure"),
        ),
      );
    }),
  );
}

function createBotDraft(bot?: BotFleetItem): BotFormDraft {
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
  return {
    createOnly: !bot,
    name: bot?.name || (bot?.bot_key || "").split("::").pop() || "",
    role: bot?.role || "bug_hunter",
    mode,
    llm_backend: backend,
    llm_endpoint: bot?.llm_endpoint || "",
    model_tier: bot?.model_tier || "tier_2_balanced",
    goal: bot?.goal || "",
    instructions: bot?.instructions || "",
    trigger_type: trigger,
    cron: bot?.cron || "",
    cooldown_seconds: String(bot?.cooldown_seconds ?? 300),
    enabled: bot ? bot.enabled : true,
    autoSwitchHint: false,
  };
}

function createRepoConfigDraft(cfg?: RepoConfigSummary | null): RepoConfigDraft {
  return {
    default_mode: cfg?.default_mode === "semi" || cfg?.default_mode === "auto" ? cfg.default_mode : "",
    min_oracle_score: Number(cfg?.min_oracle_score ?? 0.75).toFixed(2),
    test_command: fmtCmd(cfg?.test_command ?? ["pytest", "-q"]),
    lint_command: fmtCmd(cfg?.lint_command ?? []),
  };
}

function formatCountdown(expiresAtMs: number): { text: string; expired: boolean } {
  const remainingSec = Math.floor((expiresAtMs - Date.now()) / 1000);
  if (remainingSec <= 0) return { text: "Expired", expired: true };
  return {
    text: `${Math.floor(remainingSec / 60)}:${String(remainingSec % 60).padStart(2, "0")} remaining`,
    expired: false,
  };
}

async function startDashboard(root: HTMLElement): Promise<void> {
  const app = new App({ name: "Better Call Bot", version: "1.3.0" }, {}, { autoResize: true });
  const rpc = new BoundedToolClient(app);
  let countdownTimer: number | null = null;
  let pollTimer: number | null = null;
  let refreshInFlight = false;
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

  function disposeDashboard(): void {
    if (disposed) return;
    disposed = true;
    clearPollTimer();
    clearCountdown();
    themeObserver.disconnect.call(themeObserver);
    document.removeEventListener("visibilitychange", onVisibilityChange);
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
    repoConfig: null,
    auditEntries: [],
    auditLoading: false,
    auditLoadedForRepo: null,
    uiState: {
      selected_repo: null,
      active_tab: "morning_review",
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
    pendingConfirm: null,
    activeDrawer: null,
    actionBusyProposalId: null,
    togglingBots: new Set(),
    noteDrafts: new Map(),
    fullDiffIds: new Set(),
    initialToolArgsTab: null,
    initialToolArgsRepo: null,
    hasLoadedOnce: false,
    connected: false,
  };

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
      !document.hidden &&
      s.bots.some((b) => ACTIVE_STAGES.has(normalizeStage(b.stage, b.status)))
    );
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
      }, POLL_INTERVAL_MS);
    }
  }

  function effectiveFilterRole(): string {
    const f = s.uiState.filter_role || "all";
    if (f === "all") return "all";
    return s.proposals.some((p) => p.role === f) ? f : "all";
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
    }
    s.repoPath = nextRepo;
    s.proposals = Array.isArray(payload.proposals) ? payload.proposals : [];
    s.exceptions = Array.isArray(payload.exceptions) ? payload.exceptions : [];
    const incomingBots = Array.isArray(payload.bots) ? payload.bots : [];
    if (s.togglingBots.size > 0) {
      const prevByKey = new Map(s.bots.map((b) => [b.bot_key, b]));
      s.bots = incomingBots.map((b) => {
        if (s.togglingBots.has(b.bot_key)) {
          const cur = prevByKey.get(b.bot_key);
          if (cur) return { ...b, enabled: cur.enabled };
        }
        return b;
      });
    } else {
      s.bots = incomingBots;
    }
    if (payload.repo_config) s.repoConfig = payload.repo_config;
    s.uiState.filter_role = effectiveFilterRole();
    workshop.syncSnapshot({ bots: s.bots, proposals: s.proposals, exceptions: s.exceptions });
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
        applyDashboardPayload(payload, requestedRepo);
        if (normalizeTab(s.uiState.active_tab) === "workshop") {
          document.getElementById("bcb-header-slot")?.replaceChildren(renderHeader(), renderKpiStrip());
          document.getElementById("bcb-tabs-slot")?.replaceChildren(renderTabs());
          const exNode = renderExceptionsBanner();
          document.getElementById("bcb-exceptions-slot")?.replaceChildren(...(exNode ? [exNode] : []));
        } else if (s.activeDrawer) {
          document.getElementById("bcb-header-slot")?.replaceChildren(renderHeader(), renderKpiStrip());
          document.getElementById("bcb-tabs-slot")?.replaceChildren(renderTabs());
          const exNode = renderExceptionsBanner();
          document.getElementById("bcb-exceptions-slot")?.replaceChildren(...(exNode ? [exNode] : []));
          document.getElementById("bcb-fleet-grid-wrap")?.replaceWith(
            renderFleetGridView(
              s.bots,
              s.togglingBots,
              (b, c) => { void handleToggleBot(b, c); },
              (b) => openDrawer("bot", b),
            ),
          );
        } else {
          render();
        }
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
          const resolvedTab = explicitTab ?? (userSwitchedTab ? normalizeTab(s.uiState.active_tab) : normalizeTab(serverUi?.active_tab));
          s.uiState = {
            selected_repo: explicitRepo
              ? s.repoPath || explicitRepo
              : (s.repoPath || serverUi?.selected_repo || null),
            active_tab: resolvedTab,
            expanded_id: serverUi?.expanded_id ?? null,
            filter_role: serverUi?.filter_role || "all",
            workshop_theme: nextWorkshopTheme,
          };
          s.uiState.filter_role = effectiveFilterRole();
          workshop.setWorkshopTheme(nextWorkshopTheme);
          if (explicitRepo || explicitTab || userSwitchedTab) persistUiState(true);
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

  function switchTab(tab: DashboardTab): void {
    if (s.uiState.active_tab === tab) return;
    ++pollSeq;
    userSwitchedTab = true;
    s.uiState.active_tab = tab;
    persistUiState(true);
    if (tab !== "fleet" && tab !== "workshop") clearPollTimer();
    if (tab === "history") void loadAuditLog(true);
    workshop.setVisible(tab === "workshop" && !s.loading);
    render();
    syncPolling();
  }

  async function requestPreview(
    action: PreviewActionType,
    proposalId: string,
    note: string,
    extraPayload: Record<string, unknown> | undefined,
    errorTitle: string,
    expectedActionSeq: number,
    drawerKey?: string,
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
      s.pendingConfirm = {
        approvalId: res.approval_id,
        expiresAt: res.expires_at || new Date(expiresAtMs).toISOString(),
        expiresAtMs,
        proposalId: res.proposal_id ?? proposalId,
        drawerKey,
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
      if ((pending.action === "upsert_bot" || pending.action === "update_repo_config") && mySeq === actionSeq) {
        s.activeDrawer = null;
      }
      if (s.pendingConfirm === pending) {
        s.pendingConfirm = null;
        clearCountdown();
      }
      await loadDashboard(true, true);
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

  function openDrawer(kind: "bot" | "repo_config", bot?: BotFleetItem): void {
    ++actionSeq;
    if (s.pendingConfirm && !s.pendingConfirm.proposalId && !s.pendingConfirm.submitting) {
      s.pendingConfirm = null;
      clearCountdown();
    }
    s.banner = null;
    s.activeDrawer =
      kind === "bot"
        ? { kind: "bot", draft: createBotDraft(bot), submitting: false }
        : { kind: "repo_config", draft: createRepoConfigDraft(s.repoConfig), submitting: false };
    render();
  }

  function closeDrawer(): void {
    ++actionSeq;
    if (s.pendingConfirm && !s.pendingConfirm.proposalId && !s.pendingConfirm.submitting) {
      s.pendingConfirm = null;
      clearCountdown();
    }
    s.activeDrawer = null;
    render();
  }

  async function handlePreviewDrawerAction(): Promise<void> {
    const drawer = s.activeDrawer;
    if (!drawer || drawer.submitting || s.pendingConfirm?.submitting) return;
    const mySeq = ++actionSeq;
    const drawerKey = drawer.kind === "bot" ? `bot:${drawer.draft.name.trim()}` : "repo_config";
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
    ++pollSeq;
    const prevEnabled = bot.enabled;
    bot.enabled = nextEnabled;
    s.togglingBots.add(bot.bot_key);
    workshop.syncSnapshot({ bots: s.bots, proposals: s.proposals, exceptions: s.exceptions });
    render();
    try {
      const args: Record<string, unknown> = { bot_key: bot.bot_key, enabled: nextEnabled };
      if (s.repoPath) args.repo_path = s.repoPath;
      const res = await rpc.callTool<ToggleBotResponse>("app_toggle_bot", args);
      const liveBot = s.bots.find((b) => b.bot_key === bot.bot_key) || bot;
      if (res.error) {
        liveBot.enabled = prevEnabled;
        s.banner = { kind: "error", title: `Failed to toggle ${bot.bot_key}`, detail: res.error };
      } else if (typeof res.enabled === "boolean") {
        liveBot.enabled = res.enabled;
      }
      workshop.syncSnapshot({ bots: s.bots, proposals: s.proposals, exceptions: s.exceptions });
    } catch (err) {
      const liveBot = s.bots.find((b) => b.bot_key === bot.bot_key) || bot;
      liveBot.enabled = prevEnabled;
      workshop.syncSnapshot({ bots: s.bots, proposals: s.proposals, exceptions: s.exceptions });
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

  function renderHeader(): HTMLElement {
    const repoLabel = s.repoPath ? basenameFromPath(s.repoPath) : "Workspace";
    const roles = new Set<string>();
    for (const p of s.proposals) if (p.role) roles.add(p.role);

    const activeFilter = effectiveFilterRole();
    if (s.uiState.filter_role !== activeFilter) s.uiState.filter_role = activeFilter;

    const filterSelect = el(
      "select",
      {
        className: "bcb-select",
        ariaLabel: "Filter proposals by role",
        dataset: { focusKey: "header:role-filter" },
        value: activeFilter,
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
    filterSelect.value = activeFilter;

    const controls: HTMLElement[] = [
      filterSelect,
      el(
        "button",
        { type: "button", className: "bcb-btn bcb-btn-sm", disabled: s.refreshing || s.loading, onClick: () => { void loadDashboard(true); } },
        s.refreshing ? "Refreshing..." : "Refresh",
      ),
    ];

    if (s.capabilities.hasAuxPane) {
      const targetFile = s.proposals.find((p) => p.proposal_id === s.uiState.expanded_id)?.files_touched?.[0];
      controls.push(
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-sm",
            title: targetFile ? `Open ${targetFile} in side pane` : "Toggle side pane file view",
            onClick: () => { void handleOpenAuxFile(targetFile); },
          },
          targetFile ? "Open File Pane" : "Pop Out",
        ),
      );
    }

    return el(
      "header",
      { className: "bcb-header" },
      el(
        "div",
        { className: "bcb-header-left" },
        el("div", { className: "bcb-brand" }, el("span", { className: "bcb-brand-dot" }), "Better Call Bot"),
        el("span", { className: "bcb-repo-pill", title: s.repoPath || "Active repository" }, repoLabel),
      ),
      el("div", { className: "bcb-header-controls" }, ...controls),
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
      { className: "bcb-kpi-grid", ariaLabel: "Workspace summary" },
      el(
        "button",
        { type: "button", className: "bcb-kpi-card", onClick: () => switchTab("morning_review") },
        el("span", { className: "bcb-kpi-lbl" }, "Ready"),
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
        { type: "button", className: "bcb-kpi-card", onClick: () => switchTab("fleet") },
        el("span", { className: "bcb-kpi-lbl" }, "Fleet"),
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
        { type: "button", className: "bcb-kpi-card", onClick: () => switchTab("fleet") },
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
        { type: "button", className: "bcb-kpi-card", onClick: () => switchTab("history") },
        el("span", { className: "bcb-kpi-lbl" }, "Runs"),
        el(
          "div",
          { className: "bcb-kpi-main" },
          el("span", { className: "bcb-kpi-num" }, String(runsToday)),
          el("span", { className: "bcb-kpi-sub" }, "24h"),
        ),
        el("span", { className: "bcb-kpi-sub" }, "Executed Today"),
      ),
    );
  }

  function renderPulseBar(): HTMLElement | null {
    if (s.loading || s.bots.length === 0) return null;
    const priority = (b: BotFleetItem): number => {
      const st = normalizeStage(b.stage, b.status);
      if (ACTIVE_STAGES.has(st)) return 0;
      if (st === "stuck") return 1;
      if (st === "ready") return 2;
      return b.enabled ? 3 : 4;
    };
    const stageLabels: Record<BotStage, string> = {
      idle: "Idle",
      pulling_inbox: "Inbox",
      worktree: "Worktree",
      running_tests: "Tests",
      scoring: "Scoring",
      ready: "Ready",
      stuck: "Stuck",
    };
    const featured = [...s.bots].sort((a, b) => priority(a) - priority(b)).slice(0, 3);
    return el(
      "div",
      { className: "bcb-pulse-bar", ariaLabel: "Live bot activity" },
      el(
        "div",
        { className: "bcb-pulse-list" },
        ...featured.map((bot) => {
          const st = normalizeStage(bot.stage, bot.status);
          const dotCls = st === "stuck"
            ? "bcb-dot-err"
            : ACTIVE_STAGES.has(st)
              ? "bcb-dot-act"
              : st === "ready" || bot.enabled
                ? "bcb-dot-ok"
                : "bcb-dot-idle";
          const name = bot.name || bot.bot_key.split("::").pop() || bot.bot_key;
          return el("span", { className: "bcb-pulse-node" }, el("span", { className: `bcb-dot ${dotCls}` }), el("strong", {}, name), stageLabels[st]);
        }),
      ),
      el(
        "button",
        { type: "button", className: "bcb-btn bcb-btn-ghost bcb-btn-sm", onClick: () => switchTab("workshop") },
        "Open Workshop \u2192",
      ),
    );
  }

  function renderTabs(): HTMLElement {
    const active = normalizeTab(s.uiState.active_tab);
    const tabs: Array<{ id: DashboardTab; label: string; count?: number }> = [
      { id: "morning_review", label: "Morning Review", count: s.proposals.length },
      { id: "fleet", label: "Fleet", count: s.bots.length },
      { id: "workshop", label: "Workshop", count: s.bots.length },
      { id: "history", label: "History" },
    ];
    return el(
      "nav",
      { className: "bcb-tabs", role: "tablist", ariaLabel: "Dashboard views" },
      ...tabs.map((t) => {
        const isActive = active === t.id;
        return el(
          "button",
          {
            type: "button",
            role: "tab",
            dataset: { tab: t.id },
            ariaSelected: String(isActive),
            className: `bcb-tab${isActive ? " bcb-tab-active" : ""}`,
            onClick: () => switchTab(t.id),
          },
          t.label,
          t.count !== undefined ? el("span", { className: "bcb-badge bcb-badge-neutral" }, String(t.count)) : null,
        );
      }),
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
    const isDiffPreview = pending.action === "upsert_bot" || pending.action === "update_repo_config";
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
            { className: "bcb-confirm-detail" },
            `${pending.preview.detail} (rebase: ${pending.preview.rebase_status})`,
            pending.note ? ` — Note: "${pending.note}"` : "",
          ),
    );
  }

  function renderProposalCard(proposal: ProposalItem): HTMLElement {
    const verified = isVerifiedMergeReady(proposal);
    const expanded = s.uiState.expanded_id === proposal.proposal_id;
    const busy = s.actionBusyProposalId === proposal.proposal_id || Boolean(s.pendingConfirm?.submitting);
    const pendingForThis =
      s.pendingConfirm && s.pendingConfirm.proposalId !== "" && s.pendingConfirm.proposalId === proposal.proposal_id
        ? s.pendingConfirm
        : null;
    const filesTouched = Array.isArray(proposal.files_touched) ? proposal.files_touched : [];
    const patchDiff = typeof proposal.patch_diff === "string" ? proposal.patch_diff : "";

    const fileChips = filesTouched.map((file) =>
      s.capabilities.hasAuxPane
        ? el("button", { type: "button", className: "bcb-file-chip bcb-file-chip-btn", title: `Open ${file} in side pane`, onClick: () => { void handleOpenAuxFile(file); } }, file)
        : el("span", { className: "bcb-file-chip" }, file),
    );

    const actionButtons: HTMLElement[] = [
      el("button", { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", disabled: !verified || busy, title: verified ? "Preview git apply --3way" : "Apply requires verified oracle pass (s_test == 1) and clean integrity", onClick: () => { void handlePreviewAction(proposal, "apply"); } }, "Apply"),
      el("button", { type: "button", className: "bcb-btn bcb-btn-sm", disabled: !verified || busy, title: verified ? "Preview Draft PR promotion" : "Draft PR requires verified oracle pass and clean integrity", onClick: () => { void handlePreviewAction(proposal, "draft_pr"); } }, "Draft PR"),
      el("button", { type: "button", className: "bcb-btn bcb-btn-sm", disabled: busy, onClick: () => { void handlePreviewAction(proposal, "revise"); } }, "Ask to Revise"),
      el("button", { type: "button", className: "bcb-btn bcb-btn-danger bcb-btn-sm", disabled: busy, onClick: () => { void handlePreviewAction(proposal, "dismiss"); } }, "Dismiss"),
    ];

    const secondaryActions: HTMLElement[] = [
      el(
        "button",
        {
          type: "button",
          className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
          ariaExpanded: String(expanded),
          dataset: { focusKey: `diff-toggle:${proposal.proposal_id}` },
          onClick: () => {
            s.uiState.expanded_id = s.uiState.expanded_id === proposal.proposal_id ? null : proposal.proposal_id;
            persistUiState(false);
            render();
          },
        },
        expanded ? "Hide Diff" : "View Diff",
      ),
    ];
    if (s.capabilities.hasMessage) {
      secondaryActions.push(
        el("button", { type: "button", className: "bcb-btn bcb-btn-ghost bcb-btn-sm", onClick: () => { void handleDiscussInChat(proposal); } }, "Discuss in Chat"),
      );
    }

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

    const isRebaseClean = ["CLEAN", "READY"].includes(String(proposal.rebase_status || "").toUpperCase());

    return el(
      "article",
      { className: `bcb-card ${verified ? "bcb-card-ready" : "bcb-card-unverified"}` },
      el(
        "div",
        { className: "bcb-card-header" },
        el(
          "div",
          { className: "bcb-card-left-grp" },
          renderQGauge(Number(proposal.q_score ?? 0)),
          el(
            "div",
            { className: "bcb-card-title-group" },
            el(
              "div",
              { className: "bcb-card-title-row" },
              el("span", { className: "bcb-bot-name" }, proposal.bot_name),
              el("span", { className: "bcb-badge bcb-badge-neutral" }, proposal.role),
              verified
                ? el("span", { className: "bcb-badge bcb-badge-success" }, "Verified")
                : el("span", { className: "bcb-badge bcb-badge-warning" }, "Needs Check"),
              el("span", { className: `bcb-badge ${proposal.s_test === 1 ? "bcb-badge-success" : "bcb-badge-danger"}` }, proposal.s_test === 1 ? "Tests Pass" : "Tests Fail"),
            ),
            el("p", { className: "bcb-summary" }, proposal.summary || "(No summary provided)"),
          ),
        ),
        el(
          "div",
          { className: "bcb-card-metrics" },
          el("span", { className: "bcb-badge bcb-badge-neutral" }, `${proposal.blast_radius_loc} LOC`),
          el("span", { className: `bcb-badge ${isRebaseClean ? "bcb-badge-neutral" : "bcb-badge-warning"}` }, isRebaseClean ? "Clean" : `Rebase: ${proposal.rebase_status}`),
        ),
      ),
      proposal.integrity_error
        ? el("div", { className: "bcb-banner bcb-banner-danger" }, el("strong", {}, "Integrity mismatch"), el("span", { className: "bcb-confirm-detail" }, proposal.integrity_error))
        : null,
      el(
        "div",
        { className: "bcb-meta-row" },
        el("span", { className: "bcb-mono" }, proposal.proposal_id),
        el("span", { className: "bcb-mono" }, `branch: ${proposal.branch_name}`),
        el("span", {}, `${filesTouched.length} file${filesTouched.length === 1 ? "" : "s"}`),
        el("span", {}, formatShortTime(proposal.created_at)),
      ),
      fileChips.length > 0 ? el("div", { className: "bcb-files-row" }, ...fileChips) : null,
      el("div", { className: "bcb-note-row" }, noteInput),
      el("div", { className: "bcb-actions-row" }, el("div", { className: "bcb-actions-group" }, ...actionButtons), el("div", { className: "bcb-actions-group" }, ...secondaryActions)),
      pendingForThis ? renderConfirmBar(pendingForThis) : null,
      expanded
        ? renderUnifiedDiff(patchDiff, s.fullDiffIds.has(proposal.proposal_id), () => {
            s.fullDiffIds.add(proposal.proposal_id);
            render();
          })
        : null,
    );
  }

  function renderMorningReview(): HTMLElement {
    if (s.loading) return renderSkeletons();
    const filter = effectiveFilterRole();
    const sorted = sortProposals(s.proposals).filter((p) => !filter || filter === "all" || p.role === filter);
    if (sorted.length === 0) {
      return el(
        "div",
        { className: "bcb-empty" },
        el("div", { className: "bcb-empty-title" }, "No proposals awaiting review"),
        el("div", {}, filter && filter !== "all" ? `No pending proposals match role "${filter}". Switch filter to "All roles" or run a worker.` : "Your morning review queue is clear."),
      );
    }
    return el("section", { className: "bcb-list", ariaLabel: "Pending proposals" }, ...sorted.map(renderProposalCard));
  }

  function renderFleet(): HTMLElement {
    if (s.loading) return renderSkeletons();
    const toolbar = el(
      "div",
      { className: "bcb-confirm-top" },
      el("strong", {}, `Bot Fleet (${s.bots.length})`),
      el(
        "div",
        { className: "bcb-actions-group" },
        el("button", { type: "button", className: "bcb-btn bcb-btn-primary bcb-btn-sm", onClick: () => openDrawer("bot") }, "+ Add Bot"),
        el("button", { type: "button", className: "bcb-btn bcb-btn-sm", onClick: () => openDrawer("repo_config") }, "Workspace Settings"),
      ),
    );
    const drawer = s.activeDrawer;
    const currentDrawerKey = drawer
      ? drawer.kind === "bot"
        ? `bot:${drawer.draft.name.trim()}`
        : "repo_config"
      : undefined;
    const pending =
      drawer &&
      s.pendingConfirm &&
      s.pendingConfirm.drawerKey === currentDrawerKey &&
      ((drawer.kind === "bot" && s.pendingConfirm.action === "upsert_bot") ||
        (drawer.kind === "repo_config" && s.pendingConfirm.action === "update_repo_config"))
        ? renderConfirmBar(s.pendingConfirm)
        : null;
    const invalidateDrawerConfirm = () => {
      ++actionSeq;
      if (s.pendingConfirm && !s.pendingConfirm.proposalId && !s.pendingConfirm.submitting) {
        s.pendingConfirm = null;
        clearCountdown();
        render();
      }
    };
    const drawerNode = drawer
      ? renderDrawerView(drawer, pending, render, closeDrawer, () => { void handlePreviewDrawerAction(); }, invalidateDrawerConfirm)
      : null;
    const fleetContent = renderFleetGridView(
      s.bots,
      s.togglingBots,
      (b, c) => { void handleToggleBot(b, c); },
      (b) => openDrawer("bot", b),
    );
    const exceptionsPanel = el(
      "section",
      { className: "bcb-card" },
      el("strong", {}, `Fleet Exceptions (${s.exceptions.length})`),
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
              ),
            ),
          ),
    );
    return el("div", { className: "bcb-list" }, toolbar, drawerNode, fleetContent, exceptionsPanel);
  }

  function renderHistory(): HTMLElement {
    if (s.auditLoading) return renderSkeletons();
    if (s.auditEntries.length === 0) {
      return el("div", { className: "bcb-empty" }, el("div", { className: "bcb-empty-title" }, "No audit events recorded"), el("div", {}, "Confirmed actions and bot toggles will appear here."));
    }
    return el(
      "section",
      { className: "bcb-history-table", ariaLabel: "Audit timeline" },
      ...s.auditEntries.map((entry) => {
        const ts = entry.timestamp || entry.ts || entry.created_at || "";
        const outcome = String(entry.outcome || "ok");
        const isOk = outcome.toLowerCase() === "ok" || outcome.toLowerCase() === "success";
        const target =
          entry.proposal_id ||
          entry.bot_key ||
          (typeof (entry as { bot_name?: unknown }).bot_name === "string"
            ? (entry as { bot_name: string }).bot_name
            : "");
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
            el("span", { className: "bcb-confirm-detail" }, formatShortTime(ts)),
          ),
          entry.detail ? el("div", { className: "bcb-confirm-detail" }, String(entry.detail)) : null,
          entry.path ? el("div", { className: "bcb-mono bcb-confirm-detail" }, String(entry.path)) : null,
        );
      }),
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
    const exBanner = renderExceptionsBanner();
    const pulseBar = activeTab === "morning_review" || activeTab === "fleet" ? renderPulseBar() : null;
    const children: Array<HTMLElement | null> = [
      el("div", { className: "bcb-slot", attrs: { id: "bcb-header-slot" } }, renderHeader(), renderKpiStrip()),
      el("div", { className: "bcb-slot", attrs: { id: "bcb-tabs-slot" } }, renderTabs()),
      pulseBar,
      renderNoticeBanner(),
      el("div", { className: "bcb-slot", attrs: { id: "bcb-exceptions-slot" } }, ...(exBanner ? [exBanner] : [])),
      body,
    ];
    const activeEl = document.activeElement as HTMLElement | null;
    const focusKey =
      activeEl && root.contains(activeEl)
        ? (activeEl.dataset?.focusKey || (activeEl.dataset?.tab ? `tab:${activeEl.dataset.tab}` : activeEl.id) || "")
        : "";
    const selStart =
      activeEl instanceof HTMLInputElement || activeEl instanceof HTMLTextAreaElement ? activeEl.selectionStart : null;
    const selEnd =
      activeEl instanceof HTMLInputElement || activeEl instanceof HTMLTextAreaElement ? activeEl.selectionEnd : null;
    root.replaceChildren(...children.filter((node): node is HTMLElement => node !== null));
    if (focusKey) {
      const escaped =
        typeof CSS !== "undefined" && typeof CSS.escape === "function"
          ? CSS.escape(focusKey)
          : focusKey.replace(/["\\]/g, "\\$&");
      const tabAttr = focusKey.startsWith("tab:") ? focusKey.slice(4).replace(/["\\]/g, "\\$&") : "";
      const nextEl =
        root.querySelector<HTMLElement>(`[data-focus-key="${escaped}"]`) ||
        (tabAttr ? root.querySelector<HTMLElement>(`[data-tab="${tabAttr}"]`) : null) ||
        (document.getElementById(focusKey) as HTMLElement | null);
      if (nextEl && root.contains(nextEl)) {
        nextEl.focus({ preventScroll: true });
        if (
          (nextEl instanceof HTMLInputElement || nextEl instanceof HTMLTextAreaElement) &&
          selStart !== null &&
          selEnd !== null &&
          nextEl.type !== "checkbox" &&
          nextEl.type !== "number"
        ) {
          try {
            nextEl.setSelectionRange(selStart, selEnd);
          } catch {
            /* ignore */
          }
        }
      }
    }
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
        s.initialToolArgsRepo = args.repo_path.trim();
        hasExplicitInputOverride = true;
      }
      if (typeof args.tab === "string" && (VALID_TABS as readonly string[]).includes(args.tab)) {
        s.initialToolArgsTab = args.tab as DashboardTab;
        hasExplicitInputOverride = true;
      }
    }
    if (!s.connected || !s.hasLoadedOnce || hasExplicitInputOverride) {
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
        s.initialToolArgsRepo = sc.repo_path.trim();
        hasExplicitOverride = true;
      }
      if (sc.explicit_tab === true && typeof sc.tab === "string" && (VALID_TABS as readonly string[]).includes(sc.tab)) {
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

const mount = document.getElementById("bcb-dashboard");
if (mount) void startDashboard(mount);
