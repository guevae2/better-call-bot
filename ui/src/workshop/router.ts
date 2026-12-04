import type { BotFleetItem, BotStage } from "../types.ts";
import { CORRIDOR_WAYPOINT, computeSlotPosition, getStationDef } from "./geometry.ts";
import type { RoleId, StationId, WorkshopWorkerState } from "./types.ts";

export const WALK_DURATION_MS = 2400;
export const BUBBLE_DURATION_MS = 3000;

export function smoothstep(t: number): number {
  const x = Math.max(0, Math.min(1, t));
  return x * x * (3 - 2 * x);
}

export function mapRole(rawRole?: string | null, botName?: string | null): RoleId {
  const r = (rawRole ?? "").trim().toLowerCase();
  if (r === "security_hunter") return "scanner";
  if (r === "bug_hunter") return "fixer";
  if (r === "recursive_improver") return "tester";
  if (r === "project_researcher") return "reviewer";

  const combined = `${r} ${(botName ?? "").trim().toLowerCase()}`;
  if (/(scan|audit|sec)/.test(combined)) return "scanner";
  if (/(fix|bug|patch|lint)/.test(combined)) return "fixer";
  if (/(test|verif|improv|qa|bench)/.test(combined)) return "tester";
  if (/(review|judge|research|doc)/.test(combined)) return "reviewer";
  return "worker";
}

const STAGE_STATION_ALIASES: Record<string, { stage: BotStage; station: StationId }> = {
  pulling_inbox: { stage: "pulling_inbox", station: "inbox_bench" },
  queued: { stage: "pulling_inbox", station: "inbox_bench" },
  inbox: { stage: "pulling_inbox", station: "inbox_bench" },
  queue: { stage: "pulling_inbox", station: "inbox_bench" },
  worktree: { stage: "worktree", station: "work_terminal" },
  working: { stage: "worktree", station: "work_terminal" },
  coding: { stage: "worktree", station: "work_terminal" },
  fixing: { stage: "worktree", station: "work_terminal" },
  running: { stage: "worktree", station: "work_terminal" },
  active: { stage: "worktree", station: "work_terminal" },
  running_tests: { stage: "running_tests", station: "test_rig" },
  testing: { stage: "running_tests", station: "test_rig" },
  verifying: { stage: "running_tests", station: "test_rig" },
  test: { stage: "running_tests", station: "test_rig" },
  scoring: { stage: "scoring", station: "judge_desk" },
  pending_review: { stage: "scoring", station: "judge_desk" },
  reviewing: { stage: "scoring", station: "judge_desk" },
  review: { stage: "scoring", station: "judge_desk" },
  judging: { stage: "scoring", station: "judge_desk" },
  ready: { stage: "ready", station: "ready_shelf" },
  approved: { stage: "ready", station: "ready_shelf" },
  merge_ready: { stage: "ready", station: "ready_shelf" },
  done: { stage: "ready", station: "ready_shelf" },
  idle: { stage: "idle", station: "waiting_couch" },
  standby: { stage: "idle", station: "waiting_couch" },
  paused: { stage: "idle", station: "waiting_couch" },
  disabled: { stage: "idle", station: "waiting_couch" },
  stuck: { stage: "stuck", station: "waiting_couch" },
  blocked: { stage: "stuck", station: "waiting_couch" },
  error: { stage: "stuck", station: "waiting_couch" },
  failed: { stage: "stuck", station: "waiting_couch" },
};

export function mapBotToStation(bot: {
  stage?: string | null;
  status?: string | null;
  enabled?: boolean;
  blocked_reason?: string | null;
}): { stage: BotStage; station: StationId; isStuck: boolean } {
  const stageKey = (bot.stage ?? "").trim().toLowerCase();
  const statusKey = (bot.status ?? "").trim().toLowerCase();

  if (stageKey === "stuck" || statusKey === "stuck" || statusKey === "blocked" || statusKey === "error") {
    return { stage: "stuck", station: "waiting_couch", isStuck: true };
  }
  if (stageKey && stageKey in STAGE_STATION_ALIASES) {
    const mapped = STAGE_STATION_ALIASES[stageKey];
    return { stage: mapped.stage, station: mapped.station, isStuck: mapped.stage === "stuck" };
  }
  if (statusKey && statusKey in STAGE_STATION_ALIASES) {
    const mapped = STAGE_STATION_ALIASES[statusKey];
    return { stage: mapped.stage, station: mapped.station, isStuck: mapped.stage === "stuck" };
  }
  if (bot.blocked_reason) {
    return { stage: "stuck", station: "waiting_couch", isStuck: true };
  }
  return { stage: "idle", station: "waiting_couch", isStuck: false };
}

export function formatArrivalBubble(stage: string, station: StationId): string {
  switch (station) {
    case "inbox_bench":
      return "Inbox";
    case "work_terminal":
      return "Coding";
    case "test_rig":
      return "Testing";
    case "judge_desk":
      return "Review";
    case "ready_shelf":
      return "Ready!";
    case "waiting_couch":
      return stage === "stuck" ? "Stuck!" : "Idle";
  }
}

export function syncWorkersSnapshot(
  prevWorkers: readonly WorkshopWorkerState[],
  bots: readonly BotFleetItem[],
  opts?: { instant?: boolean },
): WorkshopWorkerState[] {
  const instant = Boolean(opts?.instant);
  const prevById = new Map<string, WorkshopWorkerState>(prevWorkers.map((w) => [w.id, w]));

  interface ResolvedBot {
    id: string;
    name: string;
    bot: BotFleetItem;
    role: RoleId;
    stage: BotStage;
    station: StationId;
  }

  const resolved: ResolvedBot[] = bots.map((bot) => {
    const id = bot.bot_key || bot.name || "bot";
    const name = bot.name || (bot.bot_key || "").split("::").pop() || id;
    const role = mapRole(bot.role, name);
    const { stage, station } = mapBotToStation(bot);
    return { id, name, bot, role, stage, station };
  });

  // Group by station and sort deterministically by id so slots 0..7 are stable.
  const byStation = new Map<StationId, ResolvedBot[]>();
  for (const item of resolved) {
    let arr = byStation.get(item.station);
    if (!arr) {
      arr = [];
      byStation.set(item.station, arr);
    }
    arr.push(item);
  }
  for (const arr of byStation.values()) {
    arr.sort((a, b) => a.id.localeCompare(b.id));
  }

  const nextWorkers: WorkshopWorkerState[] = [];
  for (const [station, group] of byStation.entries()) {
    const stationDef = getStationDef(station);
    group.forEach((item, idx) => {
      const slot = idx % 8;
      const pos = computeSlotPosition(station, slot);
      const prev = prevById.get(item.id);
      const lastTitle = item.bot.last_title ?? null;
      const blockedReason = item.bot.blocked_reason ?? null;
      const lastUpdated = item.bot.last_updated ?? item.bot.last_run_at ?? null;
      const status = item.bot.status || item.stage;

      if (!prev) {
        const defaultFacingLeft = pos.gx - stationDef.gx < 0;
        nextWorkers.push({
          id: item.id,
          name: item.name,
          role: item.role,
          rawRole: item.bot.role || "custom",
          stage: item.stage,
          status,
          enabled: item.bot.enabled,
          station,
          slotIndex: slot,
          fromX: pos.gx,
          fromY: pos.gy,
          x: pos.gx,
          y: pos.gy,
          targetX: pos.gx,
          targetY: pos.gy,
          walkProgress: 1,
          walkElapsedMs: WALK_DURATION_MS,
          walkFrame: 0,
          viaCorridor: false,
          facingLeft: defaultFacingLeft,
          bubbleText: null,
          bubbleRemainingMs: 0,
          lastTitle,
          blockedReason,
          lastUpdated,
        });
        return;
      }

      const stationChanged = prev.station !== station;
      const targetChanged =
        Math.abs(prev.targetX - pos.gx) > 1e-4 || Math.abs(prev.targetY - pos.gy) > 1e-4;

      if (instant) {
        nextWorkers.push({
          ...prev,
          name: item.name,
          role: item.role,
          rawRole: item.bot.role || prev.rawRole,
          stage: item.stage,
          status,
          enabled: item.bot.enabled,
          station,
          slotIndex: slot,
          fromX: pos.gx,
          fromY: pos.gy,
          x: pos.gx,
          y: pos.gy,
          targetX: pos.gx,
          targetY: pos.gy,
          walkProgress: 1,
          walkElapsedMs: WALK_DURATION_MS,
          walkFrame: 0,
          viaCorridor: false,
          bubbleText: stationChanged ? formatArrivalBubble(item.stage, station) : prev.bubbleText,
          bubbleRemainingMs: stationChanged ? BUBBLE_DURATION_MS : prev.bubbleRemainingMs,
          lastTitle,
          blockedReason,
          lastUpdated,
        });
        return;
      }

      if (stationChanged) {
        nextWorkers.push({
          ...prev,
          name: item.name,
          role: item.role,
          rawRole: item.bot.role || prev.rawRole,
          stage: item.stage,
          status,
          enabled: item.bot.enabled,
          station,
          slotIndex: slot,
          fromX: prev.x,
          fromY: prev.y,
          targetX: pos.gx,
          targetY: pos.gy,
          walkProgress: 0,
          walkElapsedMs: 0,
          walkFrame: 0,
          viaCorridor: true,
          bubbleText: null,
          bubbleRemainingMs: 0,
          lastTitle,
          blockedReason,
          lastUpdated,
        });
        return;
      }

      if (targetChanged && prev.walkProgress >= 1) {
        nextWorkers.push({
          ...prev,
          name: item.name,
          role: item.role,
          rawRole: item.bot.role || prev.rawRole,
          stage: item.stage,
          status,
          enabled: item.bot.enabled,
          station,
          slotIndex: slot,
          fromX: prev.x,
          fromY: prev.y,
          targetX: pos.gx,
          targetY: pos.gy,
          walkProgress: 0,
          walkElapsedMs: 0,
          walkFrame: 0,
          viaCorridor: false,
          lastTitle,
          blockedReason,
          lastUpdated,
        });
        return;
      }

      nextWorkers.push({
        ...prev,
        name: item.name,
        role: item.role,
        rawRole: item.bot.role || prev.rawRole,
        stage: item.stage,
        status,
        enabled: item.bot.enabled,
        station,
        slotIndex: slot,
        targetX: pos.gx,
        targetY: pos.gy,
        lastTitle,
        blockedReason,
        lastUpdated,
      });
    });
  }

  nextWorkers.sort((a, b) => a.id.localeCompare(b.id));
  return nextWorkers;
}

function interpolateCorridorPath(
  w: WorkshopWorkerState,
  eased: number,
): { x: number; y: number; dx: number; dy: number } {
  if (!w.viaCorridor) {
    const dx = w.targetX - w.fromX;
    const dy = w.targetY - w.fromY;
    return {
      x: w.fromX + dx * eased,
      y: w.fromY + dy * eased,
      dx,
      dy,
    };
  }
  const [wx, wy] = CORRIDOR_WAYPOINT;
  const dx1 = wx - w.fromX;
  const dy1 = wy - w.fromY;
  const dx2 = w.targetX - wx;
  const dy2 = w.targetY - wy;
  const len1 = Math.hypot(dx1, dy1);
  const len2 = Math.hypot(dx2, dy2);
  const total = len1 + len2;
  const split = total > 1e-6 ? len1 / total : 0.5;

  if (eased <= split) {
    const u = split > 1e-6 ? eased / split : 1;
    return { x: w.fromX + dx1 * u, y: w.fromY + dy1 * u, dx: dx1, dy: dy1 };
  }
  const rem = 1 - split;
  const u = rem > 1e-6 ? (eased - split) / rem : 1;
  return { x: wx + dx2 * u, y: wy + dy2 * u, dx: dx2, dy: dy2 };
}

export function stepWorkers(
  workers: WorkshopWorkerState[],
  dtMs: number,
): { hasActiveWalk: boolean; hasActiveBubble: boolean } {
  const dt = Math.max(0, dtMs);
  let hasActiveWalk = false;
  let hasActiveBubble = false;

  for (const w of workers) {
    let justArrived = false;
    if (w.walkProgress < 1) {
      w.walkElapsedMs = Math.min(WALK_DURATION_MS, w.walkElapsedMs + dt);
      const rawPhase = Math.min(1, w.walkElapsedMs / WALK_DURATION_MS);
      const eased = smoothstep(rawPhase);
      w.walkProgress = rawPhase;

      if (rawPhase >= 1) {
        w.x = w.targetX;
        w.y = w.targetY;
        w.walkFrame = 0;
        w.viaCorridor = false;
        w.bubbleText = formatArrivalBubble(w.stage, w.station);
        w.bubbleRemainingMs = BUBBLE_DURATION_MS;
        justArrived = true;
        hasActiveBubble = true;
      } else {
        const pt = interpolateCorridorPath(w, eased);
        w.x = pt.x;
        w.y = pt.y;
        w.walkFrame = Math.floor(rawPhase * 4) % 2;
        const screenDx = pt.dx - pt.dy;
        if (Math.abs(screenDx) > 0.005) {
          w.facingLeft = screenDx < 0;
        }
        hasActiveWalk = true;
      }
    }

    if (!justArrived && w.bubbleRemainingMs > 0) {
      w.bubbleRemainingMs = Math.max(0, w.bubbleRemainingMs - dt);
      if (w.bubbleRemainingMs === 0) {
        w.bubbleText = null;
      } else {
        hasActiveBubble = true;
      }
    }
  }

  return { hasActiveWalk, hasActiveBubble };
}

export function getStationWorkerCounts(workers: readonly WorkshopWorkerState[]): Record<StationId, number> {
  const counts: Record<StationId, number> = {
    inbox_bench: 0,
    work_terminal: 0,
    test_rig: 0,
    judge_desk: 0,
    ready_shelf: 0,
    waiting_couch: 0,
  };
  for (const w of workers) {
    counts[w.station] = (counts[w.station] ?? 0) + 1;
  }
  return counts;
}
