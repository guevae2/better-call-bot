import type { BotDepartment } from "../types.ts";
import type { PropId, StationDef, StationId } from "./types.ts";

export const LOGICAL_W = 320;
export const LOGICAL_H = 180;
export const GRID_SIZE = 8;
export const TILE_W = 32;
export const TILE_H = 16;
export const ORIGIN_X = 160;
export const ORIGIN_Y = 32;

export const FLOOR_MIN = 0.45;
export const FLOOR_MAX = 7.45;

export const CORRIDOR_WAYPOINT: readonly [number, number] = [3.8, 3.8];

export type TeamPodId = "command_research" | "build" | "audit";

export interface BotHomeDesk {
  slot: number;
  pod: TeamPodId;
  gx: number;
  gy: number;
  label: string;
}

export interface OfficeWallSegment {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

export interface FloorZoneRug {
  id: "pipeline" | "command_research" | "build" | "audit";
  label: string;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  tint: "cyan" | "violet" | "amber" | "emerald";
}

export const FLOOR_ZONE_RUGS: readonly FloorZoneRug[] = [
  { id: "pipeline", label: "Pipeline", x1: 0.35, y1: 0.35, x2: 3.85, y2: 3.85, tint: "cyan" },
  { id: "command_research", label: "Command & Research", x1: 4.10, y1: 0.35, x2: 6.60, y2: 2.75, tint: "violet" },
  { id: "build", label: "Build Pod", x1: 4.10, y1: 3.15, x2: 6.60, y2: 5.55, tint: "amber" },
  { id: "audit", label: "Audit Pod", x1: 0.35, y1: 4.25, x2: 2.90, y2: 6.75, tint: "emerald" },
];

export function podForDepartment(dept: BotDepartment): TeamPodId {
  if (dept === "command" || dept === "research") return "command_research";
  if (dept === "audit") return "audit";
  return "build";
}

export const POD_NEIGHBOR_ORDER: Record<TeamPodId, readonly TeamPodId[]> = {
  command_research: ["command_research", "build", "audit"],
  build: ["build", "command_research", "audit"],
  audit: ["audit", "build", "command_research"],
};

/**
 * 3 Department Team Desk Pods (12 primary home desks: 4 Command/Research,
 * 4 Build, 4 Audit) inside the 8x8 Option A Open-Plan Studio.
 * Pairwise desk separation >= 1.25 tiles (>= 1.15 required);
 * desk-to-station clearance >= 1.33 tiles (>= 1.10 required).
 */
export const BOT_HOME_DESKS: readonly BotHomeDesk[] = [
  // Command & Research Pod (slots 0..3)
  { slot: 0, pod: "command_research", gx: 4.65, gy: 0.90, label: "Cmd/Res 1" },
  { slot: 1, pod: "command_research", gx: 5.95, gy: 0.90, label: "Cmd/Res 2" },
  { slot: 2, pod: "command_research", gx: 4.65, gy: 2.15, label: "Cmd/Res 3" },
  { slot: 3, pod: "command_research", gx: 5.95, gy: 2.15, label: "Cmd/Res 4" },
  // Build Pod (slots 4..7)
  { slot: 4, pod: "build", gx: 4.65, gy: 3.70, label: "Build 1" },
  { slot: 5, pod: "build", gx: 5.95, gy: 3.70, label: "Build 2" },
  { slot: 6, pod: "build", gx: 4.65, gy: 4.95, label: "Build 3" },
  { slot: 7, pod: "build", gx: 5.95, gy: 4.95, label: "Build 4" },
  // Audit Pod (slots 8..11)
  { slot: 8, pod: "audit", gx: 0.95, gy: 4.85, label: "Audit 1" },
  { slot: 9, pod: "audit", gx: 2.25, gy: 4.85, label: "Audit 2" },
  { slot: 10, pod: "audit", gx: 0.95, gy: 6.10, label: "Audit 3" },
  { slot: 11, pod: "audit", gx: 2.25, gy: 6.10, label: "Audit 4" },
];

/**
 * Option A Open-Plan Studio: 0 interior partition walls.
 * Only outer cutaway back walls on x=0 and y=0 are rendered.
 */
export const OFFICE_WALLS: readonly OfficeWallSegment[] = [];

export const STATION_SLOT_OFFSETS: readonly (readonly [number, number])[] = [
  [0.0, 0.0],
  [0.33, -0.33],
  [0.64, 0.24],
  [0.48, 0.62],
  [-0.05, 0.54],
  [-0.54, 0.05],
  [-0.62, -0.48],
  [-0.24, -0.64],
];

const STUCK_ALARM_SLOT_OFFSETS: readonly (readonly [number, number])[] = [
  [0.0, 0.0],
  [-0.36, 0.36],
  [-0.70, -0.26],
  [-0.52, -0.68],
  [0.06, -0.60],
  [0.26, 0.70],
  [-0.10, 1.05],
  [-0.62, 0.88],
];

export const STATIONS: readonly StationDef[] = [
  {
    id: "inbox_bench",
    label: "Inbox Bench",
    subtitle: "Queue & Intake",
    gx: 1.10,
    gy: 1.10,
    clickable: true,
    hitW: 34,
    hitH: 24,
    hitOffsetY: 8,
  },
  {
    id: "work_terminal",
    label: "Work Terminal",
    subtitle: "Active Coding & Fixing",
    gx: 1.10,
    gy: 3.10,
    clickable: true,
    hitW: 34,
    hitH: 26,
    hitOffsetY: 9,
  },
  {
    id: "test_rig",
    label: "Test Rig",
    subtitle: "Oracle & Verification",
    gx: 3.10,
    gy: 1.10,
    clickable: true,
    hitW: 36,
    hitH: 26,
    hitOffsetY: 9,
  },
  {
    id: "judge_desk",
    label: "Judge Desk",
    subtitle: "Scoring & Pending Review",
    gx: 3.80,
    gy: 6.60,
    clickable: true,
    hitW: 34,
    hitH: 26,
    hitOffsetY: 9,
  },
  {
    id: "ready_shelf",
    label: "Ready Shelf",
    subtitle: "Approved & Merge Ready",
    gx: 5.75,
    gy: 6.60,
    clickable: true,
    hitW: 26,
    hitH: 22,
    hitOffsetY: 8,
  },
  {
    id: "waiting_couch",
    label: "Bot Desks",
    subtitle: "Team Pods & Home Workstations",
    gx: 3.30,
    gy: 3.30,
    clickable: true,
    hitW: 34,
    hitH: 24,
    hitOffsetY: 8,
  },
  {
    id: "stuck_alarm",
    label: "Alert",
    subtitle: "Blocked Beacon & Auto-Rescue",
    gx: 7.05,
    gy: 2.95,
    clickable: true,
    hitW: 26,
    hitH: 28,
    hitOffsetY: 10,
  },
];

const STATION_MAP = new Map<PropId, StationDef>(STATIONS.map((s) => [s.id, s]));

export function getStationDef(id: PropId): StationDef {
  const found = STATION_MAP.get(id);
  if (found) return found;
  return STATIONS[5];
}

export function getClickableStations(): StationDef[] {
  return STATIONS.filter((s) => s.clickable);
}

/**
 * Returns the visual draw coordinates for a station prop, shifted slightly
 * back-left so workers standing at slot 0..7 remain cleanly visible in front
 * of tall furniture while staying inside floor bounds (>= 0.5).
 */
export function getPropDrawCoords(prop: StationDef): { gx: number; gy: number } {
  return {
    gx: Math.max(0.5, prop.gx - 0.35),
    gy: Math.max(0.5, prop.gy - 0.35),
  };
}

export function gridToScreen(gx: number, gy: number, gz = 0): { sx: number; sy: number } {
  return {
    sx: ORIGIN_X + (gx - gy) * (TILE_W / 2),
    sy: ORIGIN_Y + (gx + gy) * (TILE_H / 2) - gz,
  };
}

export function screenToGrid(sx: number, sy: number): { gx: number; gy: number } {
  const dx = (sx - ORIGIN_X) / (TILE_W / 2);
  const dy = (sy - ORIGIN_Y) / (TILE_H / 2);
  return { gx: (dx + dy) / 2, gy: (dy - dx) / 2 };
}

export function clampFloorCoord(v: number): number {
  return Math.max(FLOOR_MIN, Math.min(FLOOR_MAX, v));
}

export const OUTER_CHEVRON_OFFSETS: readonly (readonly [number, number])[] = [
  [1.36, 0.0],
  [1.46, -0.58],
  [1.46, 0.58],
  [1.96, -0.34],
  [1.96, 0.34],
  [2.48, 0.0],
  [2.52, -0.66],
  [2.52, 0.66],
];

const STATION_OUTER_RING_SLOTS: Record<StationId, readonly (readonly [number, number])[]> = {
  inbox_bench: [
    [2.15, 2.05],
    [1.95, 3.85],
    [3.85, 1.95],
    [2.45, 4.35],
    [4.35, 2.45],
    [1.65, 4.45],
    [4.45, 1.65],
    [3.45, 4.35],
  ],
  work_terminal: [
    [0.85, 4.35],
    [1.65, 4.35],
    [2.45, 4.35],
    [0.85, 5.15],
    [1.65, 5.15],
    [2.45, 5.15],
    [1.25, 5.95],
    [2.05, 5.95],
  ],
  test_rig: [
    [4.35, 0.85],
    [4.35, 1.65],
    [4.35, 2.45],
    [5.15, 0.85],
    [5.15, 1.65],
    [5.15, 2.45],
    [5.95, 0.95],
    [5.75, 1.75],
  ],
  waiting_couch: [
    [3.50, 2.05],
    [3.50, 4.25],
    [3.50, 4.95],
    [2.15, 4.15],
    [2.05, 2.05],
    [4.15, 2.95],
    [4.15, 4.45],
    [2.85, 4.95],
  ],
  judge_desk: [
    [3.65, 5.15],
    [4.25, 5.35],
    [2.95, 5.15],
    [3.65, 4.45],
    [4.45, 4.55],
    [2.75, 4.45],
    [4.65, 3.85],
    [2.15, 5.35],
  ],
  ready_shelf: [
    [5.55, 5.15],
    [6.25, 5.25],
    [4.85, 5.15],
    [5.55, 4.45],
    [6.35, 4.55],
    [4.75, 4.45],
    [5.55, 3.75],
    [6.45, 3.85],
  ],
  stuck_alarm: [
    [5.80, 3.50],
    [5.35, 3.10],
    [5.20, 3.85],
    [4.80, 4.40],
    [4.50, 3.90],
    [4.35, 4.75],
    [4.90, 5.15],
    [4.10, 5.25],
  ],
};

/**
 * Clear perimeter & open-bay overflow desk slots for fleets exceeding the 12
 * primary Team Pod desks (bots 13..22). Every slot maintains >= 1.20 tiles
 * clearance from all 12 BOT_HOME_DESKS, >= 1.10 tiles from all 7 STATIONS,
 * >= 1.20 tiles pairwise separation inside [FLOOR_MIN, FLOOR_MAX], and stays
 * clear of the Painted Island water cove ([6.65..8, 6.65..8]).
 */
export const OVERFLOW_DESK_BANDS: readonly (readonly [number, number])[] = [
  // East perimeter band (clear of Cmd/Res Pod, Build Pod, and Alert at 7.05, 2.95)
  [7.25, 1.45],
  [7.25, 4.45],
  [7.25, 5.85],
  // Open studio central bay (replaces old [7.25, 7.25] island water cove slot)
  [3.45, 2.20],
  // South perimeter band (clear of Audit Pod, Judge Desk, and Ready Shelf)
  [1.45, 7.35],
  [2.65, 7.35],
  [4.75, 7.35],
  // Open studio central bays (clear of Pipeline, Audit Pod, and Build Pod)
  [3.45, 5.05],
  [2.15, 2.15],
  [2.15, 3.65],
];

function clampOutOfIslandCove(gx: number, gy: number): { gx: number; gy: number } {
  let x = clampFloorCoord(gx);
  let y = clampFloorCoord(gy);
  if (x > 6.65 && y > 6.65) {
    if (x - 6.65 <= y - 6.65) x = 6.65;
    else y = 6.65;
  }
  return { gx: x, gy: y };
}

export function computeOverflowDeskPosition(overflowIndex: number): { gx: number; gy: number } {
  const idx = Math.max(0, Math.trunc(overflowIndex));
  const ring = Math.floor(idx / OVERFLOW_DESK_BANDS.length);
  const slot = idx % OVERFLOW_DESK_BANDS.length;
  const [bx, by] = OVERFLOW_DESK_BANDS[slot];
  if (ring === 0) {
    return clampOutOfIslandCove(bx, by);
  }

  // Ring 1+ (23+ bots): offset deterministically and repel away from all 12
  // primary desks and all 7 stations while staying inside [FLOOR_MIN, FLOOR_MAX]
  // and clear of the Painted Island water cove ([6.65..8, 6.65..8]).
  const angle = slot * 2.399963229728653 + ring * 0.85;
  const radius = 0.45 * ring;
  let { gx, gy } = clampOutOfIslandCove(bx + Math.cos(angle) * radius, by + Math.sin(angle) * radius);
  const minClearance = 0.95;
  for (let iter = 0; iter < 12; iter++) {
    let moved = false;
    for (const d of BOT_HOME_DESKS) {
      const dx = gx - d.gx;
      const dy = gy - d.gy;
      const dist = Math.hypot(dx, dy);
      if (dist < minClearance) {
        const push = minClearance - dist + 0.05;
        const nx = dist > 1e-4 ? dx / dist : Math.cos(angle + iter);
        const ny = dist > 1e-4 ? dy / dist : Math.sin(angle + iter);
        ({ gx, gy } = clampOutOfIslandCove(gx + nx * push, gy + ny * push));
        moved = true;
      }
    }
    for (const st of STATIONS) {
      const dx = gx - st.gx;
      const dy = gy - st.gy;
      const dist = Math.hypot(dx, dy);
      if (dist < minClearance) {
        const push = minClearance - dist + 0.05;
        const nx = dist > 1e-4 ? dx / dist : Math.cos(angle + iter);
        const ny = dist > 1e-4 ? dy / dist : Math.sin(angle + iter);
        ({ gx, gy } = clampOutOfIslandCove(gx + nx * push, gy + ny * push));
        moved = true;
      }
    }
    if (!moved) break;
  }
  return clampOutOfIslandCove(gx, gy);
}

export function computeSlotPosition(
  stationId: StationId,
  slotIndex: number,
  ring = 0,
): { gx: number; gy: number; slot: number } {
  const st = getStationDef(stationId);
  const r = Math.max(0, Math.trunc(ring));
  if (r === 0 && stationId === "waiting_couch") {
    const deskCount = BOT_HOME_DESKS.length;
    const deskSlot = ((Math.trunc(slotIndex) % deskCount) + deskCount) % deskCount;
    const desk = BOT_HOME_DESKS[deskSlot];
    return {
      gx: clampFloorCoord(desk.gx),
      gy: clampFloorCoord(desk.gy),
      slot: deskSlot,
    };
  }

  const slot = ((Math.trunc(slotIndex) % STATION_SLOT_OFFSETS.length) + STATION_SLOT_OFFSETS.length) %
    STATION_SLOT_OFFSETS.length;
  let gx: number;
  let gy: number;
  if (r === 0) {
    const offsets = st.id === "stuck_alarm" ? STUCK_ALARM_SLOT_OFFSETS : STATION_SLOT_OFFSETS;
    const [ox, oy] = offsets[slot];
    gx = clampFloorCoord(st.gx + ox);
    gy = clampFloorCoord(st.gy + oy);
  } else {
    const [bx, by] = STATION_OUTER_RING_SLOTS[st.id][slot];
    const step = (r - 1) * 0.35;
    gx = clampFloorCoord(bx + step);
    gy = clampFloorCoord(by + step);
    if (gx > 6.35 && gy > 6.35) {
      if (gx - 6.35 <= gy - 6.35) gx = 6.35;
      else gy = 6.35;
    }
  }
  return {
    gx,
    gy,
    slot,
  };
}

export function computeIntegerScale(containerWidth: number): 1 | 2 | 3 {
  if (!Number.isFinite(containerWidth) || containerWidth <= 0) return 1;
  const raw = Math.floor(containerWidth / LOGICAL_W);
  if (raw >= 3) return 3;
  if (raw >= 2) return 2;
  return 1;
}
