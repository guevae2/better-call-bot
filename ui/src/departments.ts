import { formatShortTime } from "./dom.ts";
import type {
  BotDepartment,
  BotFleetItem,
  BotFormDraft,
  RepoConfigDraft,
  SprintStateSummary,
} from "./types.ts";

export const BOT_DEPARTMENTS: readonly BotDepartment[] = ["command", "research", "build", "audit"];
export const DEPARTMENT_LABELS: Record<BotDepartment, string> = {
  command: "Command",
  research: "Research",
  build: "Build",
  audit: "Audit",
};

export const NEON_DEFAULT_BOTS = new Set(["project-manager", "planner", "tester", "game-tester"]);
export const DEFAULT_HYDROGEN_MODEL = "gemini-4-hydrogen-high";
export const DEFAULT_NEON_MODEL = "gemini-4-neon-high";
export const CUSTOM_MODEL_SENTINEL = "__custom__";
export const CUSTOM_PRESET_SENTINEL = "__custom__";

export const GEMINI_MODEL_PRESETS: ReadonlyArray<[string, string]> = [
  ["gemini-4-hydrogen-high", "Gemini 4 Hydrogen High (Default Fast)"],
  ["gemini-4-hydrogen-xhigh", "Gemini 4 Hydrogen XHigh"],
  ["gemini-4-neon-high", "Gemini 4 Neon High (PM / Planner / Tester)"],
  ["gemini-4-carbon-high", "Gemini 4 Carbon High"],
  ["gemini-decision-1", "Gemini Decision 1 (Router / Triage)"],
];

export const THINKING_EFFORT_OPTIONS: ReadonlyArray<[string, string]> = [
  ["tier_1_local", "Low (Fast)"],
  ["tier_2_balanced", "Medium (Balanced)"],
  ["tier_3_deep", "High (Deep)"],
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
    model_name: DEFAULT_HYDROGEN_MODEL,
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
    model_name: DEFAULT_HYDROGEN_MODEL,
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
    model_name: DEFAULT_HYDROGEN_MODEL,
    model_tier: "tier_2_balanced",
    goal: "Explore the codebase and summarize options, risks, and architecture in plain English.",
    instructions:
      "Operate strictly read-only. Produce concise, evidence-backed digests for Morning Review or the sprint planner.",
  },
  {
    id: "bug-fixer",
    label: "Bug Fixer",
    name: "bug-hunter",
    department: "build",
    role: "bug_hunter",
    model_name: DEFAULT_HYDROGEN_MODEL,
    model_tier: "tier_2_balanced",
    goal: "Find root causes of bugs and prepare minimal, tested fixes for Morning Review.",
    instructions:
      "Work inside an isolated BCB worktree, verify every fix against the project oracle, and leave existing tests untouched.",
  },
];

export const FIELD_HELP_TIPS: Record<string, string> = {
  name: "Short lowercase ID used in commands and Workshop badges. Example: ui-designer or security-auditor.",
  department:
    "Which team this bot belongs to: Command plans, Research reads, Build codes, Audit checks. Example: Audit for reviewers and testers.",
  mode: "Review First sends changes to Morning Review so you approve first. Full Auto applies directly when all safety checks pass.",
  model_name:
    "Which AI model runs this bot. Keep the default, pick another Gemini preset, or choose Custom for a local server model.",
  trigger_type:
    "When this bot wakes up: Manual waits for you, On a Schedule runs on a timer, and When Files Change reacts to matching edits.",
  cron: "How often a scheduled bot runs. Pick a plain preset like Every hour, or choose Custom cron for advanced schedules.",
  watch_globs:
    "Which files wake up an event bot when edited. Example: Frontend / UI files.",
  goal: "One short sentence telling the bot what good work looks like. Example: Improve narrow-pane responsiveness without breaking layout.",
  instructions:
    "Extra rules or checklist the bot should follow on every task. Example: Always run tests and explain changes in simple bullet points.",
  model_tier:
    "How deeply the bot thinks when AI Model is set to Default. Example: High (Deep) for tough bugs or audits.",
  llm_backend:
    "Where the bot runs: Antigravity IDE uses your active chat session, Local AI Server runs offline at $0, Cloud API uses BCB_API_KEY.",
  llm_endpoint:
    "Web address of your Local AI Server or Cloud API. Leave blank when using Antigravity IDE.",
  role: "Safety tool template for this bot. Research and Audit templates block direct code edits automatically.",
  cooldown_seconds:
    "Minimum wait time (in seconds, min 60) before a timer or file trigger can wake the same bot again. Example: 300 = 5 minutes.",
  default_mode:
    "Team-wide safety setting unless a bot overrides it. Review First keeps you in control before code merges.",
  min_oracle_score:
    "Minimum quality score from 0.50 to 1.00 required before a change counts as Verified. Example: 0.75.",
  test_command:
    "Command BCB runs to verify every proposed fix passes tests. Example: pytest -q or node --test.",
  lint_command:
    "Optional code style or type check command run during verification. Example: ruff check .",
  decision_enabled:
    "Opt-in Smart Routing (gemini-decision-1) picks the best bot and ranks finished proposals. Leave OFF for $0 offline rules.",
  visual_qa_enabled:
    "Lets Smart Routing inspect screenshots during reviews (only active when Smart Routing and your API key are set).",
  memory_enabled:
    "Opt-in Cross-Project Memory (gemini-embedding-2) saves lessons into a local SQLite index so bots recall past fixes.",
};

export const WORKSHOP_ROOM_GUIDE: ReadonlyArray<{ station: string; plain: string }> = [
  { station: "Couch", plain: "Waiting / Idle" },
  { station: "Inbox", plain: "Reading Task" },
  { station: "Desk", plain: "Writing Code" },
  { station: "Lab", plain: "Running Checks" },
  { station: "Bench", plain: "Scoring Quality" },
  { station: "Counter", plain: "Ready for Review" },
  { station: "Alarm", plain: "Needs Attention" },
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

export function defaultModelForBotName(name: string): string {
  return NEON_DEFAULT_BOTS.has(name.trim().toLowerCase()) ? DEFAULT_NEON_MODEL : DEFAULT_HYDROGEN_MODEL;
}

export function isCustomModelValue(val: string): boolean {
  const trimmed = val.trim();
  return Boolean(trimmed) && !GEMINI_PRESET_IDS.has(trimmed);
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
  switch (String(tier || "").trim()) {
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
      return "Waiting on couch";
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
    d.llm_endpoint.trim(),
    d.model_tier.trim(),
    d.model_name.trim(),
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
    | "min_oracle_score"
    | "test_command"
    | "lint_command"
    | "tier_1_local"
    | "tier_2_balanced"
    | "tier_3_deep"
    | "decision_enabled"
    | "visual_qa_enabled"
    | "memory_enabled"
  >,
): string {
  return JSON.stringify([
    d.default_mode,
    d.min_oracle_score.trim(),
    d.test_command.trim(),
    d.lint_command.trim(),
    d.tier_1_local.trim(),
    d.tier_2_balanced.trim(),
    d.tier_3_deep.trim(),
    Boolean(d.decision_enabled),
    Boolean(d.visual_qa_enabled),
    Boolean(d.memory_enabled),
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
