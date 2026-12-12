import type { PropId, StationDef, StationId } from "./types.ts";

export const LOGICAL_W = 320;
export const LOGICAL_H = 180;
export const GRID_SIZE = 7;
export const TILE_W = 36;
export const TILE_H = 18;
export const ORIGIN_X = 160;
export const ORIGIN_Y = 38;

export const FLOOR_MIN = 0.45;
export const FLOOR_MAX = 6.25;

export const CORRIDOR_WAYPOINT: readonly [number, number] = [3.0, 3.0];

export interface BotHomeDesk {
  slot: number;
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

/**
 * 2x4 Bay of Individual Bot Home Desks inside the Bot Desks office room
 * ([3.85..7.0, 2.35..4.65]), kept strictly within [FLOOR_MIN, FLOOR_MAX]
 * with pairwise isometric screen separation >= 7.8px.
 */
export const BOT_HOME_DESKS: readonly BotHomeDesk[] = [
  { slot: 0, gx: 4.55, gy: 2.65, label: "Desk 1" },
  { slot: 1, gx: 5.85, gy: 2.65, label: "Desk 2" },
  { slot: 2, gx: 4.55, gy: 3.25, label: "Desk 3" },
  { slot: 3, gx: 5.85, gy: 3.25, label: "Desk 4" },
  { slot: 4, gx: 4.55, gy: 3.85, label: "Desk 5" },
  { slot: 5, gx: 5.85, gy: 3.85, label: "Desk 6" },
  { slot: 6, gx: 4.55, gy: 4.45, label: "Desk 7" },
  { slot: 7, gx: 5.85, gy: 4.45, label: "Desk 8" },
];

/**
 * Cutaway interior office partition walls with clear doorway openings leading
 * through the central routing hub at (3.0, 3.0).
 */
export const OFFICE_WALLS: readonly OfficeWallSegment[] = [
  { x1: 2.45, y1: 0, x2: 2.45, y2: 1.85 },
  { x1: 4.85, y1: 0, x2: 4.85, y2: 1.85 },
  { x1: 0, y1: 2.35, x2: 1.35, y2: 2.35 },
  { x1: 2.05, y1: 2.35, x2: 3.15, y2: 2.35 },
  { x1: 3.85, y1: 2.35, x2: 5.15, y2: 2.35 },
  { x1: 5.95, y1: 2.35, x2: 7.0, y2: 2.35 },
  { x1: 2.55, y1: 2.35, x2: 2.55, y2: 3.05 },
  { x1: 2.55, y1: 3.85, x2: 2.55, y2: 4.65 },
  { x1: 3.85, y1: 2.35, x2: 3.85, y2: 3.1 },
  { x1: 3.85, y1: 3.95, x2: 3.85, y2: 4.65 },
  { x1: 0, y1: 4.65, x2: 2.05, y2: 4.65 },
  { x1: 2.85, y1: 4.65, x2: 4.4, y2: 4.65 },
  { x1: 5.2, y1: 4.65, x2: 7.0, y2: 4.65 },
  { x1: 3.6, y1: 5.25, x2: 3.6, y2: 7.0 },
];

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

export const STATIONS: readonly StationDef[] = [
  {
    id: "inbox_bench",
    label: "Inbox Bench",
    subtitle: "Queue & Intake",
    gx: 1.2,
    gy: 1.2,
    clickable: true,
    hitW: 34,
    hitH: 24,
    hitOffsetY: 8,
  },
  {
    id: "work_terminal",
    label: "Work Terminal",
    subtitle: "Active Coding & Fixing",
    gx: 1.2,
    gy: 3.4,
    clickable: true,
    hitW: 34,
    hitH: 26,
    hitOffsetY: 9,
  },
  {
    id: "test_rig",
    label: "Test Rig",
    subtitle: "Oracle & Verification",
    gx: 3.5,
    gy: 1.2,
    clickable: true,
    hitW: 36,
    hitH: 26,
    hitOffsetY: 9,
  },
  {
    id: "judge_desk",
    label: "Judge Desk",
    subtitle: "Scoring & Pending Review",
    gx: 2.2,
    gy: 5.6,
    clickable: true,
    hitW: 34,
    hitH: 26,
    hitOffsetY: 9,
  },
  {
    id: "ready_shelf",
    label: "Ready Shelf",
    subtitle: "Approved & Merge Ready",
    gx: 5.0,
    gy: 5.6,
    clickable: true,
    hitW: 24,
    hitH: 20,
    hitOffsetY: 8,
  },
  {
    id: "waiting_couch",
    label: "Bot Desks",
    subtitle: "Idle & Home Workstations",
    gx: 5.2,
    gy: 3.4,
    clickable: true,
    hitW: 36,
    hitH: 24,
    hitOffsetY: 8,
  },
  {
    id: "stuck_alarm",
    label: "Stuck Alarm",
    subtitle: "Blocked Beacon",
    gx: 5.8,
    gy: 1.2,
    clickable: false,
    hitW: 20,
    hitH: 26,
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
 * of tall furniture while staying inside room walls (>= 0.5).
 */
export function getPropDrawCoords(prop: StationDef): { gx: number; gy: number } {
  if (!prop.clickable) {
    return { gx: prop.gx, gy: prop.gy };
  }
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

const OUTER_CHEVRON_OFFSETS: readonly (readonly [number, number])[] = [
  [1.36, 0.0],
  [1.46, -0.58],
  [1.46, 0.58],
  [1.96, -0.34],
  [1.96, 0.34],
  [2.48, 0.0],
  [2.52, -0.66],
  [2.52, 0.66],
];

const STUCK_ALARM_OUTER_OFFSETS: readonly (readonly [number, number])[] = [
  [-1.25, 0.55],
  [-1.7, 0.15],
  [-1.85, 0.9],
  [-2.25, 1.45],
  [-2.55, 0.95],
  [-2.7, 1.8],
  [-2.15, 2.2],
  [-2.95, 2.3],
];

export function computeSlotPosition(
  stationId: StationId,
  slotIndex: number,
  ring = 0,
): { gx: number; gy: number; slot: number } {
  const st = getStationDef(stationId);
  const slot = ((Math.trunc(slotIndex) % STATION_SLOT_OFFSETS.length) + STATION_SLOT_OFFSETS.length) %
    STATION_SLOT_OFFSETS.length;
  const r = Math.max(0, Math.trunc(ring));
  let gx: number;
  let gy: number;
  if (r === 0) {
    if (stationId === "waiting_couch") {
      const desk = BOT_HOME_DESKS[slot];
      return {
        gx: clampFloorCoord(desk.gx),
        gy: clampFloorCoord(desk.gy),
        slot,
      };
    }
    const [ox, oy] = STATION_SLOT_OFFSETS[slot];
    gx = clampFloorCoord(st.gx + ox);
    gy = clampFloorCoord(st.gy + oy);
  } else if (st.id === "stuck_alarm") {
    const [ox, oy] = STUCK_ALARM_OUTER_OFFSETS[slot];
    const scale = 1 + (r - 1) * 0.18;
    gx = clampFloorCoord(st.gx + ox * scale);
    gy = clampFloorCoord(st.gy + oy * scale);
  } else {
    const dx = 3.15 - st.gx;
    const dy = 3.35 - st.gy;
    const len = Math.hypot(dx, dy) || 1;
    const fx = dx / len;
    const fy = dy / len;
    const lx = -fy;
    const ly = fx;
    const [fwd, lat] = OUTER_CHEVRON_OFFSETS[slot];
    const f = fwd + (r - 1) * 0.45;
    gx = clampFloorCoord(st.gx + fx * f + lx * lat);
    gy = clampFloorCoord(st.gy + fy * f + ly * lat);
    // Repel away from every other station's furniture prop so outer-ring bots never stand on neighbor stations.
    for (let pass = 0; pass < 3; pass++) {
      for (const other of STATIONS) {
        if (other.id === st.id) continue;
        const op = getPropDrawCoords(other);
        const ox = gx - op.gx;
        const oy = gy - op.gy;
        const dist = Math.hypot(ox, oy);
        if (dist < 1.05) {
          const push = (1.08 - dist) / (dist || 1);
          gx = clampFloorCoord(gx + ox * push);
          gy = clampFloorCoord(gy + oy * push);
        }
      }
    }
    if (gx > 5.35 && gy > 5.35) {
      if (gx - 5.35 <= gy - 5.35) gx = 5.35;
      else gy = 5.35;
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
