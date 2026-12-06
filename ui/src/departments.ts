import type { BotDepartment, BotFleetItem, SprintStateSummary } from "./types";

export const BOT_DEPARTMENTS: readonly BotDepartment[] = ["command", "research", "build", "audit"];
export const NEON_DEFAULT_BOTS = new Set(["project-manager", "planner", "tester", "game-tester"]);
export const DEFAULT_HYDROGEN_MODEL = "gemini-4-hydrogen-high";
export const DEFAULT_NEON_MODEL = "gemini-4-neon-high";
export const CUSTOM_MODEL_SENTINEL = "__custom__";

export const GEMINI_MODEL_PRESETS: ReadonlyArray<[string, string]> = [
  ["gemini-4-hydrogen-high", "Gemini 4 Hydrogen High (Default)"],
  ["gemini-4-hydrogen-xhigh", "Gemini 4 Hydrogen XHigh"],
  ["gemini-4-neon-high", "Gemini 4 Neon High (PM / Planner / Tester)"],
  ["gemini-4-carbon-high", "Gemini 4 Carbon High"],
  ["gemini-decision-1", "Gemini Decision 1 (Router / Triage)"],
];

export const GEMINI_PRESET_IDS = new Set(GEMINI_MODEL_PRESETS.map(([id]) => id));
const VALID_DEPT_SET = new Set<string>(BOT_DEPARTMENTS);

export function defaultModelForBotName(name: string): string {
  return NEON_DEFAULT_BOTS.has(name.trim().toLowerCase()) ? DEFAULT_NEON_MODEL : DEFAULT_HYDROGEN_MODEL;
}

export function isCustomModelValue(val: string): boolean {
  const trimmed = val.trim();
  return Boolean(trimmed) && !GEMINI_PRESET_IDS.has(trimmed);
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
