import type { BotFleetItem, BotStage } from "./types.ts";

export const OPTIMISTIC_BOOT_TTL_MS = 90_000;

export interface OptimisticBootEntry {
  startedAtMs: number;
  prevStageUpdatedAt: string | null;
  prevStage?: BotStage;
}

const VALID_STAGES: ReadonlySet<string> = new Set([
  "idle",
  "pulling_inbox",
  "worktree",
  "running_tests",
  "scoring",
  "ready",
  "stuck",
]);

const ACTIVE_OVERLAY_STAGES: ReadonlySet<BotStage> = new Set([
  "pulling_inbox",
  "worktree",
  "running_tests",
  "scoring",
]);

function resolveBotStage(stage?: string | null, status?: string | null): BotStage {
  const s = (stage || "").trim().toLowerCase();
  if (VALID_STAGES.has(s)) return s as BotStage;
  const st = (status || "").trim().toUpperCase();
  if (st === "STUCK" || st === "ERROR") return "stuck";
  return "idle";
}

export function applyOptimisticSummonOverlay(
  bots: readonly BotFleetItem[],
  optimisticBooting: Readonly<Record<string, OptimisticBootEntry>>,
  nowMs: number = Date.now(),
): { bots: BotFleetItem[]; activeBootKeys: Set<string>; expiredKeys: string[] } {
  const activeBootKeys = new Set<string>();
  const expiredKeys: string[] = [];
  const out = bots.map((b) => {
    const boot = Object.hasOwn(optimisticBooting, b.bot_key) ? optimisticBooting[b.bot_key] : undefined;
    if (!boot) return b;
    const age = nowMs - boot.startedAtMs;
    const serverStage = resolveBotStage(b.stage, b.status);
    const prevStage: BotStage = boot.prevStage ?? "idle";
    const tsAdvanced =
      typeof b.stage_updated_at === "string" &&
      b.stage_updated_at.trim().length > 0 &&
      b.stage_updated_at !== boot.prevStageUpdatedAt;
    const serverAdvanced =
      ACTIVE_OVERLAY_STAGES.has(serverStage) ||
      tsAdvanced ||
      (serverStage !== prevStage && serverStage !== "idle");
    if (serverAdvanced) {
      return b;
    }
    if (age >= OPTIMISTIC_BOOT_TTL_MS) {
      expiredKeys.push(b.bot_key);
      return b;
    }
    activeBootKeys.add(b.bot_key);
    return {
      ...b,
      stage: "pulling_inbox" as BotStage,
      stage_updated_at: new Date(boot.startedAtMs).toISOString(),
      stage_note: "Summoned \u2014 booting background chat...",
    };
  });
  return { bots: out, activeBootKeys, expiredKeys };
}
