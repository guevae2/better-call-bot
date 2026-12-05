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
    hitW: 34,
    hitH: 28,
    hitOffsetY: 11,
  },
  {
    id: "waiting_couch",
    label: "Waiting Couch",
    subtitle: "Idle & Standby",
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
    const [ox, oy] = STATION_SLOT_OFFSETS[slot];
    gx = clampFloorCoord(st.gx + ox);
    gy = clampFloorCoord(st.gy + oy);
  } else {
    const baseAngle = Math.atan2(3.35 - st.gy, 3.35 - st.gx);
    const spread = Math.PI * 0.78;
    const angle = baseAngle + (slot / (STATION_SLOT_OFFSETS.length - 1) - 0.5) * spread;
    const radius = 1.68 + (r - 1) * 0.55;
    gx = clampFloorCoord(st.gx + Math.cos(angle) * radius);
    gy = clampFloorCoord(st.gy + Math.sin(angle) * radius);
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
