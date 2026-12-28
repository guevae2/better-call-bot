import { resolveBotDepartment } from "../departments.ts";
import type { BotDepartment, BotFleetItem, BotStage, ProposalItem, SprintStateSummary } from "../types.ts";
import {
  BOT_HOME_DESKS,
  CORRIDOR_WAYPOINT,
  POD_NEIGHBOR_ORDER,
  clampFloorCoord,
  computeOverflowDeskPosition,
  computeSlotPosition,
  getStationDef,
  podForDepartment,
  type TeamPodId,
} from "./geometry.ts";
import type { FloorFilterMode, RoleId, StationId, WorkshopWorkerState } from "./types.ts";

export const WALK_DURATION_MS = 2400;
export const BUBBLE_DURATION_MS = 3000;
export const SIM_STAGES: readonly BotStage[] = [
  "pulling_inbox",
  "worktree",
  "running_tests",
  "scoring",
  "ready",
  "idle",
];
export const SIM_MOVE_GAP_MS = 5000;
export const SIM_SINGLE_BOT_STEP_MS = WALK_DURATION_MS + SIM_MOVE_GAP_MS; // 7400ms (2.4s walk + 5.0s work dwell)
export const SIM_MAX_STAGGER_GROUPS = 3;

export function getSimulateIntervalMs(eligibleCount: number): number {
  return eligibleCount <= 1 ? SIM_SINGLE_BOT_STEP_MS : SIM_MOVE_GAP_MS;
}

export function computeSimulatedStage(
  eligibleIndex: number,
  eligibleCount: number,
  tick: number,
): BotStage {
  if (eligibleCount <= 0 || eligibleIndex < 0 || tick < 0) return "idle";
  const groups = Math.max(1, Math.min(eligibleCount, SIM_MAX_STAGGER_GROUPS));
  const group = eligibleIndex % groups;
  if (tick < group) return "idle";
  const advances = Math.floor((tick - group) / groups);
  const startOffset = Math.floor(eligibleIndex / groups) % 4;
  return SIM_STAGES[(startOffset + advances) % SIM_STAGES.length];
}

const ACTIVE_NON_IDLE_STAGES = new Set<BotStage>([
  "pulling_inbox",
  "worktree",
  "running_tests",
  "scoring",
  "ready",
]);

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
  stuck: { stage: "stuck", station: "stuck_alarm" },
  blocked: { stage: "stuck", station: "stuck_alarm" },
  error: { stage: "stuck", station: "stuck_alarm" },
  failed: { stage: "stuck", station: "stuck_alarm" },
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
    return { stage: "stuck", station: "stuck_alarm", isStuck: true };
  }
  if (stageKey && Object.hasOwn(STAGE_STATION_ALIASES, stageKey)) {
    const mapped = STAGE_STATION_ALIASES[stageKey];
    return { stage: mapped.stage, station: mapped.station, isStuck: mapped.stage === "stuck" };
  }
  if (statusKey && Object.hasOwn(STAGE_STATION_ALIASES, statusKey)) {
    const mapped = STAGE_STATION_ALIASES[statusKey];
    return { stage: mapped.stage, station: mapped.station, isStuck: mapped.stage === "stuck" };
  }
  if (bot.blocked_reason) {
    return { stage: "stuck", station: "stuck_alarm", isStuck: true };
  }
  return { stage: "idle", station: "waiting_couch", isStuck: false };
}

export function isSprintFocusActive(
  sprintState: SprintStateSummary | null | undefined,
  proposals: readonly Pick<ProposalItem, "proposal_id">[] = [],
): boolean {
  if (!sprintState) return false;
  const st = String(sprintState.status || "").trim().toLowerCase();
  if (st === "active") return true;
  if (st === "completed" && sprintState.proposal_id) {
    return proposals.some((p) => p.proposal_id === sprintState.proposal_id);
  }
  return false;
}

function botLeafName(bot: Pick<BotFleetItem, "bot_key" | "name">): string {
  return (bot.name || (bot.bot_key || "").split("::").pop() || bot.bot_key || "").trim().toLowerCase();
}

export function getBotSafetyOverrideReason(
  bot: BotFleetItem,
  bootingBotKeys?: ReadonlySet<string>,
): string | null {
  const { stage, isStuck } = mapBotToStation(bot);
  const statusUpper = String(bot.status || "").trim().toUpperCase();
  if (isStuck || stage === "stuck" || statusUpper === "STUCK" || statusUpper === "ERROR" || Boolean(bot.blocked_reason)) {
    return "safety_override:stuck";
  }
  if (bootingBotKeys && bootingBotKeys.has(bot.bot_key)) {
    return "safety_override:booting";
  }
  if (ACTIVE_NON_IDLE_STAGES.has(stage)) {
    return "safety_override:active";
  }
  return null;
}

export interface FilterWorkshopBotsInput {
  bots: readonly BotFleetItem[];
  sprintState?: SprintStateSummary | null;
  proposals?: readonly Pick<ProposalItem, "proposal_id">[];
  bootingBotKeys?: ReadonlySet<string>;
  floorFilter?: FloorFilterMode;
}

export interface FilterWorkshopBotsResult {
  visibleBots: BotFleetItem[];
  reasons: Map<string, string>;
  isSprintFocus: boolean;
  autoCount: number;
  totalCount: number;
}

export function filterVisibleWorkshopBots(input: FilterWorkshopBotsInput): FilterWorkshopBotsResult {
  const floorFilter: FloorFilterMode = input.floorFilter ?? "auto";
  const proposals = input.proposals ?? [];
  const sprintFocus = isSprintFocusActive(input.sprintState, proposals);

  const squadNames = new Set<string>();
  if (sprintFocus && input.sprintState) {
    if (Array.isArray(input.sprintState.participants)) {
      for (const p of input.sprintState.participants) {
        if (typeof p === "string" && p.trim()) squadNames.add(p.trim().toLowerCase());
      }
    }
    if (Array.isArray(input.sprintState.active_bots)) {
      for (const slot of input.sprintState.active_bots) {
        if (slot && typeof slot.bot === "string" && slot.bot.trim()) {
          squadNames.add(slot.bot.trim().toLowerCase());
        }
      }
    }
  }

  const visibleBots: BotFleetItem[] = [];
  const reasons = new Map<string, string>();
  let autoCount = 0;

  for (const bot of input.bots) {
    const id = bot.bot_key || bot.name || "bot";
    const safety = getBotSafetyOverrideReason(bot, input.bootingBotKeys);
    const leaf = botLeafName(bot);
    const keyLower = (bot.bot_key || "").trim().toLowerCase();

    let autoReason: string | null = safety;
    if (!autoReason) {
      if (sprintFocus) {
        if (squadNames.has(leaf) || (keyLower && squadNames.has(keyLower))) {
          autoReason = "sprint_squad";
        }
      } else if (bot.enabled === true) {
        autoReason = "idle_enabled";
      }
    }

    if (autoReason) {
      autoCount += 1;
    }

    if (floorFilter === "all") {
      visibleBots.push(bot);
      reasons.set(id, autoReason ?? (bot.enabled ? "all:enabled" : "all:disabled"));
    } else if (autoReason) {
      visibleBots.push(bot);
      reasons.set(id, autoReason);
    }
  }

  return {
    visibleBots,
    reasons,
    isSprintFocus: sprintFocus,
    autoCount,
    totalCount: input.bots.length,
  };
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
    case "stuck_alarm":
      return "Alert!";
    case "waiting_couch":
      return stage === "stuck" ? "Alert!" : "Idle";
  }
}

interface ResolvedBot {
  id: string;
  name: string;
  bot: BotFleetItem;
  department: BotDepartment;
  pod: TeamPodId;
  role: RoleId;
  stage: BotStage;
  station: StationId;
  visibilityReason: string;
}

function assignHomeDesks(
  resolved: readonly ResolvedBot[],
): Map<string, { gx: number; gy: number; slot: number }> {
  const out = new Map<string, { gx: number; gy: number; slot: number }>();
  const usedSlots = new Set<number>();
  const desksByPod: Record<TeamPodId, typeof BOT_HOME_DESKS[number][]> = {
    command_research: [],
    build: [],
    audit: [],
  };
  for (const d of BOT_HOME_DESKS) {
    desksByPod[d.pod].push(d);
  }

  const byPod: Record<TeamPodId, ResolvedBot[]> = {
    command_research: [],
    build: [],
    audit: [],
  };
  for (const item of resolved) {
    byPod[item.pod].push(item);
  }
  for (const pod of Object.keys(byPod) as TeamPodId[]) {
    byPod[pod].sort((a, b) => a.id.localeCompare(b.id));
  }

  const overflow: ResolvedBot[] = [];

  // Pass 1: assign each bot to a primary slot inside its own department's Team Pod (up to 4 per pod).
  for (const pod of ["command_research", "build", "audit"] as const) {
    const podDesks = desksByPod[pod];
    const members = byPod[pod];
    for (let i = 0; i < members.length; i++) {
      const m = members[i];
      if (i < podDesks.length) {
        const desk = podDesks[i];
        usedSlots.add(desk.slot);
        out.set(m.id, { gx: clampFloorCoord(desk.gx), gy: clampFloorCoord(desk.gy), slot: desk.slot });
      } else {
        overflow.push(m);
      }
    }
  }

  // Pass 2: deterministically overflow bots 5+ into unused slots in neighboring pods, then OUTER_CHEVRON_OFFSETS.
  overflow.sort((a, b) => a.id.localeCompare(b.id));
  let outerIdx = 0;
  for (const m of overflow) {
    let assigned = false;
    for (const neighborPod of POD_NEIGHBOR_ORDER[m.pod]) {
      for (const desk of desksByPod[neighborPod]) {
        if (!usedSlots.has(desk.slot)) {
          usedSlots.add(desk.slot);
          out.set(m.id, { gx: clampFloorCoord(desk.gx), gy: clampFloorCoord(desk.gy), slot: desk.slot });
          assigned = true;
          break;
        }
      }
      if (assigned) break;
    }
    if (!assigned) {
      const pos = computeOverflowDeskPosition(outerIdx);
      out.set(m.id, { gx: pos.gx, gy: pos.gy, slot: BOT_HOME_DESKS.length + outerIdx });
      outerIdx += 1;
    }
  }

  return out;
}

export function syncWorkersSnapshot(
  prevWorkers: readonly WorkshopWorkerState[],
  bots: readonly BotFleetItem[],
  opts?: { instant?: boolean; visibilityReasons?: ReadonlyMap<string, string> },
): WorkshopWorkerState[] {
  const instant = Boolean(opts?.instant);
  const visibilityReasons = opts?.visibilityReasons;
  const prevById = new Map<string, WorkshopWorkerState>(prevWorkers.map((w) => [w.id, w]));

  const resolved: ResolvedBot[] = bots.map((bot) => {
    const id = bot.bot_key || bot.name || "bot";
    const name = bot.name || (bot.bot_key || "").split("::").pop() || id;
    const department = resolveBotDepartment(bot);
    const pod = podForDepartment(department);
    const role = mapRole(bot.role, name);
    const { stage, station } = mapBotToStation(bot);
    const visibilityReason = visibilityReasons?.get(id) ?? "visible";
    return { id, name, bot, department, pod, role, stage, station, visibilityReason };
  });

  const homeDesks = assignHomeDesks(resolved);

  // Group by station and sort deterministically by id so collision slots are stable.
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
      const assignedDesk = homeDesks.get(item.id) ?? {
        gx: clampFloorCoord(BOT_HOME_DESKS[0].gx),
        gy: clampFloorCoord(BOT_HOME_DESKS[0].gy),
        slot: 0,
      };
      const slot = station === "waiting_couch" ? assignedDesk.slot : idx % 8;
      const ring = Math.floor(idx / 8);
      const pos =
        station === "waiting_couch"
          ? { gx: assignedDesk.gx, gy: assignedDesk.gy, slot: assignedDesk.slot }
          : computeSlotPosition(station, slot, ring);

      const prev = prevById.get(item.id);
      const lastTitle = item.bot.last_title ?? null;
      const blockedReason = item.bot.blocked_reason ?? null;
      const lastFailureSig = item.bot.last_failure_sig ?? null;
      const rescueAttempted = Boolean(item.bot.rescue_attempted);
      const staleStageSeconds = item.bot.stale_stage_seconds ?? null;
      const lastUpdated = item.bot.last_updated ?? item.bot.last_run_at ?? null;
      const status = item.bot.status || item.stage;

      if (!prev) {
        const defaultFacingLeft = pos.gx - stationDef.gx < 0;
        nextWorkers.push({
          id: item.id,
          name: item.name,
          role: item.role,
          rawRole: item.bot.role || "custom",
          department: item.department,
          stage: item.stage,
          status,
          enabled: item.bot.enabled,
          station,
          slotIndex: slot,
          homeDeskGx: assignedDesk.gx,
          homeDeskGy: assignedDesk.gy,
          visibilityReason: item.visibilityReason,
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
          lastFailureSig,
          rescueAttempted,
          staleStageSeconds,
          lastUpdated,
        });
        return;
      }

      const stationChanged = prev.station !== station;
      const targetChanged =
        Math.abs(prev.targetX - pos.gx) > 1e-4 || Math.abs(prev.targetY - pos.gy) > 1e-4;

      const commonMeta = {
        name: item.name,
        role: item.role,
        rawRole: item.bot.role || prev.rawRole,
        department: item.department,
        stage: item.stage,
        status,
        enabled: item.bot.enabled,
        station,
        slotIndex: slot,
        homeDeskGx: assignedDesk.gx,
        homeDeskGy: assignedDesk.gy,
        visibilityReason: item.visibilityReason,
        lastTitle,
        blockedReason,
        lastFailureSig,
        rescueAttempted,
        staleStageSeconds,
        lastUpdated,
      };

      if (instant) {
        nextWorkers.push({
          ...prev,
          ...commonMeta,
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
          bubbleText: null,
          bubbleRemainingMs: 0,
        });
        return;
      }

      if (stationChanged) {
        nextWorkers.push({
          ...prev,
          ...commonMeta,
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
        });
        return;
      }

      if (targetChanged && prev.walkProgress >= 1) {
        nextWorkers.push({
          ...prev,
          ...commonMeta,
          fromX: prev.x,
          fromY: prev.y,
          targetX: pos.gx,
          targetY: pos.gy,
          walkProgress: 0,
          walkElapsedMs: 0,
          walkFrame: 0,
          viaCorridor: false,
        });
        return;
      }

      nextWorkers.push({
        ...prev,
        ...commonMeta,
        targetX: pos.gx,
        targetY: pos.gy,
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
    stuck_alarm: 0,
  };
  for (const w of workers) {
    counts[w.station] = (counts[w.station] ?? 0) + 1;
  }
  return counts;
}
