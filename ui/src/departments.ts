import { formatShortTime } from "./dom.ts";
import type {
  BotDepartment,
  BotFleetItem,
  BotFormDraft,
  RepoConfigDraft,
  RepoConfigSummary,
  SprintStateSummary,
  ThinkingEffort,
} from "./types.ts";

export const BOT_DEPARTMENTS: readonly BotDepartment[] = ["command", "research", "build", "audit"];
export const DEPARTMENT_LABELS: Record<BotDepartment, string> = {
  command: "Command",
  research: "Research",
  build: "Build",
  audit: "Audit",
};

export const NEON_DEFAULT_BOTS = new Set(["project-manager", "planner", "tester", "game-tester"]);
export const DEFAULT_HYDROGEN_MODEL = "gemini-4-hydrogen";
export const DEFAULT_NEON_MODEL = "gemini-4-neon";
export const DEFAULT_THINKING_EFFORT: ThinkingEffort = "high";
export const CUSTOM_MODEL_SENTINEL = "__custom__";
export const CUSTOM_PRESET_SENTINEL = "__custom__";

export const THINKING_EFFORT_LEVELS: readonly ThinkingEffort[] = [
  "off",
  "low",
  "mid",
  "high",
  "xhigh",
  "max",
];

export const THINKING_EFFORT_BUDGETS: Record<ThinkingEffort, number> = {
  off: 0,
  low: 2048,
  mid: 8192,
  high: 16384,
  xhigh: 32768,
  max: 65536,
};

export const THINKING_EFFORT_OPTIONS: ReadonlyArray<[ThinkingEffort, string]> = [
  ["off", "Off (0 tokens)"],
  ["low", "Low (2k tokens)"],
  ["mid", "Mid (8k tokens)"],
  ["high", "High (16k tokens)"],
  ["xhigh", "XHigh (32k tokens)"],
  ["max", "Max (64k tokens)"],
];

export const MODEL_EFFORT_SUPPORT: Record<string, readonly ThinkingEffort[]> = {
  "gemini-4-hydrogen": ["off", "low", "mid", "high", "xhigh"],
  "gemini-4-neon": ["off", "low", "mid", "high", "xhigh"],
  "gemini-4-carbon": ["off", "low", "mid", "high", "xhigh", "max"],
  "gemini-4-argon": ["off", "low", "mid", "high"],
};

export const MODEL_EFFORT_CEILINGS: Record<string, ThinkingEffort> = {
  "gemini-4-hydrogen": "xhigh",
  "gemini-4-neon": "xhigh",
  "gemini-4-carbon": "max",
  "gemini-4-argon": "high",
};

export const READ_ONLY_ROLES = new Set(["security_hunter", "project_researcher"]);
export const READ_ONLY_DEPARTMENTS = new Set<BotDepartment>(["research", "audit"]);

export const GEMINI_MODEL_PRESETS: ReadonlyArray<[string, string]> = [
  ["gemini-4-hydrogen", "Fast & Everyday \u2014 Gemini 4 Hydrogen"],
  ["gemini-4-neon", "Deep Planning & QA \u2014 Gemini 4 Neon"],
  ["gemini-4-carbon", "Heavyweight / Complex \u2014 Gemini 4 Carbon"],
  ["gemini-4-argon", "Ultra-Light \u2014 Gemini 4 Argon"],
];

export const SCHEDULE_PRESETS: ReadonlyArray<[string, string]> = [
  ["*/15 * * * *", "Every 15 minutes"],
  ["*/30 * * * *", "Every 30 minutes"],
  ["0 * * * *", "Every hour"],
  ["0 9 * * *", "Daily at 9:00 AM"],
  ["0 9 * * 1-5", "Weekdays at 9:00 AM"],
];

export const WATCH_FILE_PRESETS: ReadonlyArray<[string, string]> = [
  ["src/**, tests/**", "All code & tests"],
  ["ui/**, src/**/*.ts, src/**/*.tsx, src/**/*.css", "Frontend / UI files"],
  ["src/**/*.py, src/**/*.js, src/**/*.ts", "Backend & logic files"],
  ["tests/**, **/*.test.*", "Tests only"],
  ["docs/**, *.md", "Docs & Markdown"],
];

export interface BotQuickTemplate {
  id: string;
  label: string;
  name: string;
  department: BotDepartment;
  role: string;
  model_name: string;
  thinking_effort: "" | ThinkingEffort;
  model_tier: string;
  goal: string;
  instructions: string;
}

export const BOT_QUICK_TEMPLATES: readonly BotQuickTemplate[] = [
  {
    id: "ui-designer",
    label: "UI Designer",
    name: "ui-designer",
    department: "build",
    role: "custom",
    model_name: "",
    thinking_effort: "",
    model_tier: "tier_2_balanced",
    goal: "Design and refine clean, responsive UI layouts and visual hierarchy.",
    instructions:
      "Focus on layout polish, narrow-pane responsiveness, clear labels, and accessibility inside an isolated worktree.",
  },
  {
    id: "code-auditor",
    label: "Code Auditor",
    name: "code-auditor",
    department: "audit",
    role: "security_hunter",
    model_name: "",
    thinking_effort: "",
    model_tier: "tier_3_deep",
    goal: "Review diffs and code paths read-only for bugs, regressions, and security issues.",
    instructions:
      "Inspect input boundaries, state safety, and test coverage read-only; never mutate repository files directly.",
  },
  {
    id: "researcher",
    label: "Researcher",
    name: "researcher",
    department: "research",
    role: "project_researcher",
    model_name: "",
    thinking_effort: "",
    model_tier: "tier_2_balanced",
    goal: "Explore the codebase and summarize options, risks, and architecture in plain English.",
    instructions:
      "Operate strictly read-only. Produce concise, evidence-backed digests for For Review or the sprint planner.",
  },
  {
    id: "bug-fixer",
    label: "Bug Fixer",
    name: "bug-fixer",
    department: "build",
    role: "bug_hunter",
    model_name: "",
    thinking_effort: "",
    model_tier: "tier_2_balanced",
    goal: "Find root causes of bugs and prepare minimal, tested fixes for For Review.",
    instructions:
      "Work inside an isolated BCB worktree, verify every fix against the project oracle, and leave existing tests untouched.",
  },
];

export const FIELD_HELP_TIPS: Record<string, string> = {
  name: "Short lowercase ID used in commands and Workshop badges. Example: ui-designer or security-auditor.",
  department:
    "Which team this bot belongs to: Command plans, Research reads, Build codes, Audit checks. Example: Audit for reviewers and testers.",
  mode: "Review First sends changes to For Review so you approve first. Full Auto applies directly when all safety checks pass.",
  model_name:
    "Base AI model for this bot. Choose (Use Workspace Default) to follow Workspace 1. Defaults automatically.",
  thinking_effort:
    "Standardized Hermes thinking budget from Off (0) to Max (64k). Exceeding a model ceiling routes safely to its highest supported level.",
  skills:
    "Comma-separated skill names (from ./skills or Antigravity skills) attached when this bot joins a sprint.",
  ephemeral:
    "Temporary Sprint Specialist: auto-retires cleanly to .bots/retired/ when its sprint ends instead of cluttering permanent bots.",
  trigger_type:
    "When this bot wakes up: Manual waits for you, On a Schedule runs on a timer, and When Files Change reacts to matching edits.",
  cron: "How often a scheduled bot runs. Pick a plain preset like Every hour, or choose Custom cron for advanced schedules.",
  watch_globs:
    "Which files wake up an event bot when edited. Example: Frontend / UI files.",
  goal: "One short sentence telling the bot what good work looks like. Example: Improve narrow-pane responsiveness without breaking layout.",
  instructions:
    "Extra rules or checklist the bot should follow on every task. Example: Always run tests and explain changes in simple bullet points.",
  model_tier:
    "Legacy fallback tier preserved for compatibility with older .bots/*.md manifests.",
  llm_backend:
    "Where the bot runs: Antigravity IDE uses your active chat session, Local AI Server runs offline at $0, Cloud API uses BCB_API_KEY.",
  llm_endpoint:
    "Web address of your Local AI Server or Cloud API. Cleared automatically when switching back to Antigravity IDE.",
  role: "Safety tool template for this bot. Research and Audit templates block direct code edits automatically.",
  cooldown_seconds:
    "Minimum wait time (in seconds, min 60) before a timer or file trigger can wake the same bot again. Example: 300 = 5 minutes.",
  default_mode:
    "Approval Style: Review First sends every finished bundle to For Review before code merges. Full Auto applies directly when checks pass.",
  default_model:
    "Applies ONLY when a bot profile leaves AI Model on (Use Workspace Default). Explicit settings inside Bots-Profile always win.",
  default_thinking_effort:
    "Applies ONLY when a bot profile leaves Thinking Effort on (Use Workspace Default). Never overrides an explicit bot setting.",
  min_oracle_score:
    "Minimum Pass Score from 0.50 to 1.00 required before a bundle counts as Verified. Example: 0.75.",
  test_command:
    "Command BCB runs to verify every proposed fix passes tests. Example: uv run pytest -q or node --test.",
  lint_command:
    "Optional code style or type check command run during verification. Example: ruff check .",
  decision_enabled:
    "Opt-in Smart Routing (gemini-decision-1) picks the best bot and ranks finished proposals. Leave OFF for $0 offline rules.",
  visual_qa_enabled:
    "Lets Smart Routing inspect screenshots during reviews (only active when Smart Routing and your API key are set).",
  memory_enabled:
    "Opt-in Cross-Project Memory (gemini-embedding-2) saves lessons into a local SQLite index so bots recall past fixes.",
  handoff_mode:
    "How much sprint text passes between bots. Full File saves uncut redacted notes in .bcb/runs/<sprint_id>/; Balanced and Compact stay inline.",
  max_diff_loc_per_submit:
    "Watchdog limit for changed lines per bot submit (50 to 50000). Default 3000 suits multi-file features.",
  max_changed_files_per_submit:
    "Watchdog limit for touched files per bot submit (1 to 500). Default 50 blocks runaway edits.",
};

export const WORKSHOP_ROOM_GUIDE: ReadonlyArray<{ station: string; plain: string }> = [
  { station: "Team Pods", plain: "Idle at Department Desk" },
  { station: "Inbox", plain: "Reading Task" },
  { station: "Work Terminal", plain: "Writing Code" },
  { station: "Test Lab", plain: "Running Checks" },
  { station: "Judge", plain: "Scoring Quality" },
  { station: "For Review", plain: "Ready to Apply" },
  { station: "Alert", plain: "STUCK / Retry Stronger" },
];

export interface UserGuideSection {
  id: string;
  title: string;
  bullets: readonly string[];
}

export const BCB_USER_GUIDE_SECTIONS: readonly UserGuideSection[] = [
  {
    id: "create",
    title: "1. Quick Start: Run Your First Sprint",
    bullets: [
      "Enable at least 1 bot in Bots (Bots-Profile), or click + Create New Bot using a Quick-Start Template.",
      "Run /bcb <your goal> in chat to launch a concurrent multi-bot sprint with Watchdog checks and delta Wave 2 re-audits, or click Run Task on a single bot.",
      "Inspect verified diffs in For Review (use j / k keys to navigate) and approve before anything merges into your branch.",
    ],
  },
  {
    id: "hierarchy",
    title: "2. Defaults, Thinking Effort & Handoff Mode",
    bullets: [
      "Priority Order: 1) Bot-Profile custom choice always wins -> 2) Settings 1. Defaults applies ONLY when a bot keeps (Use Workspace Default) -> 3) Role Fallback handles unset fields.",
      "Auto-Clamping: Standardized Thinking Effort (Off through Max) safely clamps to each model's supported ceiling and displays an inline routing pill.",
      "Handoff Context Mode (Settings -> 1. Defaults): Full File (default) writes uncut redacted handoffs under .bcb/runs/ so bots never lose context; switch to Balanced or Compact for tighter inline caps.",
    ],
  },
  {
    id: "teams",
    title: "3. Department Pods, Skills & Safe Retirement",
    bullets: [
      "Bots-Profile organizes your fleet into collapsible department pod accordions (Command, Build, Audit, Research) with 1-click team triggers.",
      "Progressive Skills: BCB scans SKILL.md metadata first and loads full instructions only when matched; temporary sprint specialists (--ephemeral) archive cleanly to .bots/retired/ on completion.",
      "Safety Modes: Review First (For Review) is production-verified for IDE squads; unattended Full Auto (Beta) applies only after all 3 governance gates and G4 test-immutability checks pass.",
    ],
  },
  {
    id: "office",
    title: "4. Open-Plan Workshop, Sprint Stepper & Watchdog",
    bullets: [
      "Open-Plan 8x8 Studio: Watch bots walk across Inbox -> Work Terminal -> Test Lab -> Judge -> For Review and 3 Department Team Pods; use Squad / All Bots, Spotlight, and 5-second staggered Simulate.",
      "Guided Command Rail: Track live phases in the Sprint Stepper, clean stale sandboxes with Clean Now, and click any bot or the Alert beacon for slide-over inspection, Clear STUCK, and Retry Stronger.",
      "2-Layer Watchdog & Auto Visual Check: Enforces file ownership, read-only audits, diff churn limits, and automatic browser checks when .html files change (failing open safely if no browser runtime is installed).",
    ],
  },
];

export const GEMINI_PRESET_IDS = new Set(GEMINI_MODEL_PRESETS.map(([id]) => id));
const SCHEDULE_PRESET_SET = new Set(SCHEDULE_PRESETS.map(([cron]) => cron));
const SCHEDULE_LABEL_BY_CRON = new Map(SCHEDULE_PRESETS);
const WATCH_PRESET_MAP = new Map<string, string>(
  WATCH_FILE_PRESETS.map(([pattern, label]) => [normalizeWatchPresetKey(pattern), label]),
);
const WATCH_CANONICAL_BY_NORMALIZED = new Map<string, string>(
  WATCH_FILE_PRESETS.map(([pattern]) => [normalizeWatchPresetKey(pattern), pattern]),
);
const VALID_DEPT_SET = new Set<string>(BOT_DEPARTMENTS);
const LEGACY_TIER_TO_EFFORT: Record<string, ThinkingEffort> = {
  tier_1_local: "low",
  tier_2_balanced: "mid",
  tier_3_deep: "high",
};
const VALID_EFFORT_SET = new Set<string>(THINKING_EFFORT_LEVELS);

export function defaultModelForBotName(name: string): string {
  return NEON_DEFAULT_BOTS.has(name.trim().toLowerCase()) ? DEFAULT_NEON_MODEL : DEFAULT_HYDROGEN_MODEL;
}

export function defaultThinkingEffortForBotName(_name: string): ThinkingEffort {
  return DEFAULT_THINKING_EFFORT;
}

export function splitLegacyModelEffort(
  rawModel?: string | null,
): { baseModel: string; legacyEffort: ThinkingEffort | null } {
  const cleaned = typeof rawModel === "string" ? rawModel.trim() : "";
  if (!cleaned) return { baseModel: "", legacyEffort: null };
  const lower = cleaned.toLowerCase();
  for (const base of Object.keys(MODEL_EFFORT_SUPPORT)) {
    if (lower === base) return { baseModel: base, legacyEffort: null };
    for (const eff of THINKING_EFFORT_LEVELS) {
      if (lower === `${base}-${eff}`) {
        return { baseModel: base, legacyEffort: eff };
      }
    }
  }
  return { baseModel: cleaned, legacyEffort: null };
}

export function resolveModelAndEffortUi(
  modelName?: string | null,
  thinkingEffort?: string | null,
  modelTier = "tier_2_balanced",
): {
  baseModel: string;
  requestedEffort: ThinkingEffort;
  effectiveEffort: ThinkingEffort;
  budgetTokens: number;
  clamped: boolean;
  ceiling: ThinkingEffort | null;
} {
  const { baseModel, legacyEffort } = splitLegacyModelEffort(modelName);
  const rawEff = typeof thinkingEffort === "string" ? thinkingEffort.trim().toLowerCase() : "";
  const requestedEffort: ThinkingEffort = VALID_EFFORT_SET.has(rawEff)
    ? (rawEff as ThinkingEffort)
    : legacyEffort ?? (Object.hasOwn(LEGACY_TIER_TO_EFFORT, modelTier) ? LEGACY_TIER_TO_EFFORT[modelTier] : "mid");

  const supported = Object.hasOwn(MODEL_EFFORT_SUPPORT, baseModel)
    ? MODEL_EFFORT_SUPPORT[baseModel]
    : null;
  const ceiling = Object.hasOwn(MODEL_EFFORT_CEILINGS, baseModel)
    ? MODEL_EFFORT_CEILINGS[baseModel]
    : null;
  let effectiveEffort: ThinkingEffort = requestedEffort;
  let clamped = false;
  if (supported && !supported.includes(requestedEffort)) {
    clamped = true;
    const reqIdx = THINKING_EFFORT_LEVELS.indexOf(requestedEffort);
    const allowedIndices = supported.map((lvl) => THINKING_EFFORT_LEVELS.indexOf(lvl));
    const eligible = allowedIndices.filter((idx) => idx <= reqIdx);
    const bestIdx = eligible.length > 0 ? Math.max(...eligible) : allowedIndices[0];
    effectiveEffort = THINKING_EFFORT_LEVELS[bestIdx];
  }
  return {
    baseModel,
    requestedEffort,
    effectiveEffort,
    budgetTokens: THINKING_EFFORT_BUDGETS[effectiveEffort],
    clamped,
    ceiling,
  };
}

export function resolveEffectiveBotConfigUi(
  bot: Pick<BotFleetItem, "bot_key" | "name" | "model_name" | "thinking_effort" | "model_tier">,
  repoConfig?: Partial<
    Pick<RepoConfigSummary, "default_model" | "default_thinking_effort" | "model_tier_map">
  > | null,
): {
  baseModel: string;
  modelSource: "bot_profile" | "workspace_default" | "model_tier_map" | "role_fallback";
  requestedEffort: ThinkingEffort;
  effectiveEffort: ThinkingEffort;
  effortSource: "bot_profile" | "workspace_default" | "model_tier_map" | "role_fallback";
  budgetTokens: number;
  clamped: boolean;
  ceiling: ThinkingEffort | null;
} {
  const displayName = bot.name || bot.bot_key.split("::").pop() || bot.bot_key;
  const effectiveTier =
    typeof bot.model_tier === "string" && Object.hasOwn(LEGACY_TIER_TO_EFFORT, bot.model_tier)
      ? bot.model_tier
      : "tier_2_balanced";
  const tierMap = repoConfig?.model_tier_map;
  const mappedTierModel =
    tierMap &&
    Object.hasOwn(tierMap, effectiveTier) &&
    typeof tierMap[effectiveTier] === "string" &&
    tierMap[effectiveTier].trim()
      ? tierMap[effectiveTier].trim()
      : "";

  let rawModel = "";
  let modelSource: "bot_profile" | "workspace_default" | "model_tier_map" | "role_fallback" =
    "role_fallback";
  if (typeof bot.model_name === "string" && bot.model_name.trim()) {
    rawModel = bot.model_name.trim();
    modelSource = "bot_profile";
  } else if (typeof repoConfig?.default_model === "string" && repoConfig.default_model.trim()) {
    rawModel = repoConfig.default_model.trim();
    modelSource = "workspace_default";
  } else if (mappedTierModel) {
    rawModel = mappedTierModel;
    modelSource = "model_tier_map";
  } else {
    rawModel = defaultModelForBotName(displayName);
    modelSource = "role_fallback";
  }

  const { baseModel, legacyEffort: legacyModelEffort } = splitLegacyModelEffort(rawModel);
  const botEffortRaw = typeof bot.thinking_effort === "string" ? bot.thinking_effort.trim().toLowerCase() : "";
  const wsEffortRaw =
    typeof repoConfig?.default_thinking_effort === "string"
      ? repoConfig.default_thinking_effort.trim().toLowerCase()
      : "";

  let rawEffort: ThinkingEffort;
  let effortSource: "bot_profile" | "workspace_default" | "model_tier_map" | "role_fallback" =
    "role_fallback";
  if (VALID_EFFORT_SET.has(botEffortRaw)) {
    rawEffort = botEffortRaw as ThinkingEffort;
    effortSource = "bot_profile";
  } else if (typeof bot.model_name === "string" && bot.model_name.trim() && legacyModelEffort) {
    rawEffort = legacyModelEffort;
    effortSource = "bot_profile";
  } else if (VALID_EFFORT_SET.has(wsEffortRaw)) {
    rawEffort = wsEffortRaw as ThinkingEffort;
    effortSource = "workspace_default";
  } else if (
    typeof repoConfig?.default_model === "string" &&
    repoConfig.default_model.trim() &&
    legacyModelEffort &&
    modelSource === "workspace_default"
  ) {
    rawEffort = legacyModelEffort;
    effortSource = "workspace_default";
  } else if (modelSource === "model_tier_map" && legacyModelEffort) {
    rawEffort = legacyModelEffort;
    effortSource = "model_tier_map";
  } else if (modelSource === "model_tier_map") {
    rawEffort = LEGACY_TIER_TO_EFFORT[effectiveTier];
    effortSource = "model_tier_map";
  } else if (modelSource === "role_fallback") {
    rawEffort = defaultThinkingEffortForBotName(displayName);
    effortSource = "role_fallback";
  } else {
    rawEffort = LEGACY_TIER_TO_EFFORT[effectiveTier];
    effortSource = "role_fallback";
  }

  const resolved = resolveModelAndEffortUi(baseModel, rawEffort, effectiveTier);
  return {
    ...resolved,
    modelSource,
    effortSource,
  };
}

export function formatModelShortLabel(modelId?: string | null): string {
  const { baseModel } = splitLegacyModelEffort(modelId);
  switch (baseModel.toLowerCase()) {
    case "gemini-4-hydrogen":
      return "Gemini 4 Hydrogen";
    case "gemini-4-neon":
      return "Gemini 4 Neon";
    case "gemini-4-carbon":
      return "Gemini 4 Carbon";
    case "gemini-4-argon":
      return "Gemini 4 Argon";
    default:
      return baseModel || "Default";
  }
}

export function isCustomModelValue(val: string): boolean {
  const trimmed = val.trim();
  if (!trimmed) return false;
  const { baseModel } = splitLegacyModelEffort(trimmed);
  return !GEMINI_PRESET_IDS.has(baseModel);
}

export function isCustomScheduleValue(cron: string): boolean {
  const trimmed = cron.trim();
  return Boolean(trimmed) && !SCHEDULE_PRESET_SET.has(trimmed);
}

export function normalizeWatchPresetKey(raw: string): string {
  return raw
    .split(/[,\n]+/)
    .map((part) => part.trim())
    .filter(Boolean)
    .join(", ");
}

export function canonicalWatchPresetValue(raw: string): string {
  const norm = normalizeWatchPresetKey(raw);
  return WATCH_CANONICAL_BY_NORMALIZED.get(norm) ?? norm;
}

export function isCustomWatchValue(raw: string): boolean {
  const norm = normalizeWatchPresetKey(raw);
  return Boolean(norm) && !WATCH_PRESET_MAP.has(norm);
}

export function formatRelativeTime(iso: string | null | undefined, nowMs: number = Date.now()): string {
  if (!iso || !String(iso).trim()) return "Never";
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) return String(iso);
  const diffSec = Math.floor((nowMs - parsed) / 1000);
  if (diffSec < 0) return formatShortTime(iso);
  if (diffSec < 45) return "Just now";
  if (diffSec < 3600) return `${Math.max(1, Math.floor(diffSec / 60))}m ago`;
  if (diffSec < 86_400) return `${Math.floor(diffSec / 3600)}h ago`;
  const days = Math.floor(diffSec / 86_400);
  if (days === 1) return "Yesterday";
  if (days < 14) return `${days}d ago`;
  return formatShortTime(iso);
}

export function formatPlainMode(mode?: string | null): string {
  return String(mode || "").toLowerCase() === "auto" ? "Full Auto" : "Review First";
}

export function formatThinkingEffort(tier?: string | null): string {
  switch (String(tier || "").trim().toLowerCase()) {
    case "off":
      return "Off (0)";
    case "low":
      return "Low (2k)";
    case "mid":
      return "Mid (8k)";
    case "high":
      return "High (16k)";
    case "xhigh":
      return "XHigh (32k)";
    case "max":
      return "Max (64k)";
    case "tier_1_local":
      return "Low (Fast)";
    case "tier_3_deep":
      return "High (Deep)";
    case "tier_2_balanced":
      return "Medium (Balanced)";
    default:
      return tier ? String(tier) : "Balanced";
  }
}

export function formatEffortShortLabel(effort?: string | null): string {
  switch (String(effort || "").trim().toLowerCase()) {
    case "off":
      return "Off";
    case "low":
      return "Low";
    case "mid":
      return "Mid";
    case "high":
      return "High";
    case "xhigh":
      return "XHigh";
    case "max":
      return "Max";
    default:
      return effort ? String(effort) : "High";
  }
}

export function formatPlainTrigger(
  triggerType?: string | null,
  cron?: string | null,
  watchGlobs?: readonly string[] | null,
): string {
  const kind = String(triggerType || "manual").trim().toLowerCase();
  if (kind === "schedule") {
    const cleanCron = String(cron || "").trim();
    if (!cleanCron) return "Scheduled";
    return SCHEDULE_LABEL_BY_CRON.get(cleanCron) ?? `Schedule (${cleanCron})`;
  }
  if (kind === "event") {
    const joined = Array.isArray(watchGlobs) ? normalizeWatchPresetKey(watchGlobs.join(", ")) : "";
    if (!joined) return "On file change";
    return WATCH_PRESET_MAP.get(joined) ?? `On edit (${(watchGlobs || []).length})`;
  }
  return "Manual";
}

export function formatPlainStage(stage: string | null | undefined, status?: string | null): string {
  const clean = String(stage || "idle").trim().toLowerCase();
  const upStatus = String(status || "").trim().toUpperCase();
  if (clean === "stuck" || upStatus === "STUCK" || upStatus === "ERROR") {
    return "Needs attention";
  }
  switch (clean) {
    case "pulling_inbox":
      return "Reading task";
    case "worktree":
      return "Writing code";
    case "running_tests":
      return "Running checks";
    case "scoring":
      return "Scoring changes";
    case "ready":
      return "Ready for review";
    case "idle":
    default:
      return "Waiting at desk";
  }
}

export function buildTeamTriggerPrompt(
  dept: BotDepartment,
  repoPath: string,
  bots: readonly BotFleetItem[],
): string {
  const teamLabel = DEPARTMENT_LABELS[dept] ?? dept;
  const repoArg = repoPath || ".";
  const teamBots = bots
    .filter((b) => resolveBotDepartment(b) === dept && b.enabled)
    .map((b) => b.name || b.bot_key.split("::").pop() || b.bot_key)
    .filter(Boolean);
  const botClause =
    teamBots.length > 0
      ? `Enabled ${teamLabel} bots: ${teamBots.slice(0, 6).join(", ")}.`
      : `Discover enabled bots in department "${dept}".`;
  const noteText =
    dept === "build"
      ? `Fan out with \`bcb sprint fanout <sprint_id> --repo "${repoArg}" --department build --bot-owns "<bot>=<glob>" --auto-stage\` if running multiple builders.`
      : `Run \`bcb sprint fanout <sprint_id> --repo "${repoArg}" --department ${dept} --auto-stage\` (or \`bcb sprint init\` first if no sprint is active).`;
  return [
    `/bcb trigger the ${dept} team in repo \`${repoArg}\`.`,
    botClause,
    noteText,
  ].join("\n");
}

export function parseSkillsInput(raw: string): string[] {
  return Array.from(
    new Set(
      raw
        .split(/[,\n]+/)
        .map((part) => part.trim())
        .filter(Boolean),
    ),
  );
}

export function serializeBotDraft(
  d: Pick<
    BotFormDraft,
    | "name"
    | "role"
    | "department"
    | "mode"
    | "llm_backend"
    | "llm_endpoint"
    | "model_tier"
    | "model_name"
    | "thinking_effort"
    | "ephemeral"
    | "skills"
    | "goal"
    | "instructions"
    | "trigger_type"
    | "cron"
    | "watch_globs"
    | "cooldown_seconds"
    | "enabled"
  >,
): string {
  return JSON.stringify([
    d.name.trim(),
    d.role.trim(),
    d.department,
    d.mode,
    d.llm_backend,
    d.llm_backend === "ide" ? "" : d.llm_endpoint.trim(),
    d.model_tier.trim(),
    d.model_name.trim(),
    d.thinking_effort.trim(),
    Boolean(d.ephemeral),
    parseSkillsInput(d.skills),
    d.goal.trim(),
    d.instructions.trim(),
    d.trigger_type,
    d.trigger_type === "schedule" ? d.cron.trim() : "",
    d.trigger_type === "event" ? normalizeWatchPresetKey(d.watch_globs) : "",
    d.cooldown_seconds.trim(),
    d.enabled,
  ]);
}

export function isBotDraftDirty(d: BotFormDraft): boolean {
  return Boolean(d.initialSignature) && serializeBotDraft(d) !== d.initialSignature;
}

export function serializeRepoConfigDraft(
  d: Pick<
    RepoConfigDraft,
    | "default_mode"
    | "default_model"
    | "default_thinking_effort"
    | "min_oracle_score"
    | "test_command"
    | "lint_command"
    | "tier_1_local"
    | "tier_2_balanced"
    | "tier_3_deep"
    | "decision_enabled"
    | "visual_qa_enabled"
    | "memory_enabled"
    | "handoff_mode"
    | "max_diff_loc_per_submit"
    | "max_changed_files_per_submit"
  >,
): string {
  return JSON.stringify([
    d.default_mode,
    d.default_model.trim(),
    d.default_thinking_effort.trim(),
    d.min_oracle_score.trim(),
    d.test_command.trim(),
    d.lint_command.trim(),
    d.tier_1_local.trim(),
    d.tier_2_balanced.trim(),
    d.tier_3_deep.trim(),
    Boolean(d.decision_enabled),
    Boolean(d.visual_qa_enabled),
    Boolean(d.memory_enabled),
    d.handoff_mode ?? "full_file",
    (d.max_diff_loc_per_submit ?? "3000").trim(),
    (d.max_changed_files_per_submit ?? "50").trim(),
  ]);
}

export function isRepoConfigDraftDirty(d: RepoConfigDraft): boolean {
  return Boolean(d.initialSignature) && serializeRepoConfigDraft(d) !== d.initialSignature;
}

/**
 * Exact parity with Python `spec.infer_department(name, role)`.
 */
export function inferDepartmentUi(name: string, role?: string): BotDepartment {
  const clean = name.trim().toLowerCase();
  const toks = new Set(clean.split("-"));
  if (clean === "project-manager" || clean === "planner" || toks.has("manager")) return "command";
  if (role === "project_researcher" || toks.has("research") || toks.has("researcher") || toks.has("scout")) {
    return "research";
  }
  if (toks.has("builder") || toks.has("designer") || toks.has("coder") || toks.has("fixer")) {
    return "build";
  }
  if (
    role === "security_hunter" ||
    toks.has("audit") ||
    toks.has("auditor") ||
    toks.has("test") ||
    toks.has("tester") ||
    toks.has("qa") ||
    toks.has("review") ||
    toks.has("reviewer") ||
    toks.has("security")
  ) {
    return "audit";
  }
  return "build";
}

export function resolveBotDepartment(bot: Pick<BotFleetItem, "bot_key" | "name" | "role" | "department">): BotDepartment {
  const raw = typeof bot.department === "string" ? bot.department.trim().toLowerCase() : "";
  if (VALID_DEPT_SET.has(raw)) {
    return raw as BotDepartment;
  }
  const displayName = bot.name || bot.bot_key.split("::").pop() || bot.bot_key;
  return inferDepartmentUi(displayName, bot.role);
}

export function countBotsByDepartment(bots: readonly BotFleetItem[]): Record<"all" | BotDepartment, number> {
  const counts: Record<"all" | BotDepartment, number> = {
    all: bots.length,
    command: 0,
    research: 0,
    build: 0,
    audit: 0,
  };
  for (const bot of bots) {
    const dept = resolveBotDepartment(bot);
    if (Object.hasOwn(counts, dept)) {
      counts[dept] += 1;
    }
  }
  return counts;
}

export function countEnabledBotsByDepartment(bots: readonly BotFleetItem[]): Record<"all" | BotDepartment, number> {
  const counts: Record<"all" | BotDepartment, number> = {
    all: 0,
    command: 0,
    research: 0,
    build: 0,
    audit: 0,
  };
  for (const bot of bots) {
    if (!bot.enabled) continue;
    counts.all += 1;
    const dept = resolveBotDepartment(bot);
    if (Object.hasOwn(counts, dept)) {
      counts[dept] += 1;
    }
  }
  return counts;
}

export function filterFleetBots(bots: readonly BotFleetItem[], filter: "all" | BotDepartment): BotFleetItem[] {
  if (filter === "all") return [...bots];
  return bots.filter((b) => resolveBotDepartment(b) === filter);
}

export function formatSprintSquadLabel(sp: SprintStateSummary, isCompletedWithProposal: boolean): string | null {
  if (isCompletedWithProposal) {
    return sp.current_bot ? `@${sp.current_bot}` : null;
  }
  if (Array.isArray(sp.active_bots)) {
    const valid = sp.active_bots.filter((slot) => slot && typeof slot.bot === "string" && slot.bot.trim().length > 0);
    if (valid.length > 1) {
      return `${valid.length} active: ${valid.map((slot) => `@${slot.bot.trim()}`).join(", ")}`;
    }
    if (valid.length === 1) {
      return `@${valid[0].bot.trim()}`;
    }
    return "0 active (awaiting handoff)";
  }
  return sp.current_bot ? `@${sp.current_bot}` : null;
}
