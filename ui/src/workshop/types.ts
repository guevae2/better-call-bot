import type { BotDepartment } from "../types.ts";

export type StationId =
  | "inbox_bench"
  | "work_terminal"
  | "test_rig"
  | "judge_desk"
  | "ready_shelf"
  | "waiting_couch"
  | "stuck_alarm";

export type PropId = StationId;

export type FloorFilterMode = "auto" | "all";

export type RoleId = "scanner" | "fixer" | "tester" | "reviewer" | "worker";

export type MotionMode = "auto" | "static";

export type ThemeMode = "dark" | "light";

export type WorkshopThemeId = "studio" | "skyship" | "island" | "cyber";

export const VALID_WORKSHOP_THEMES: readonly WorkshopThemeId[] = [
  "studio",
  "skyship",
  "island",
  "cyber",
];

export interface BotVisualProfile {
  accent: string;
  accentDark: string;
  eyeCol: string;
  gear: "dish" | "lamp" | "coils" | "halo" | "fin";
  isCustomAccent: boolean;
}

export interface WorkshopWorkerState {
  id: string;
  name: string;
  role: RoleId;
  rawRole: string;
  department: BotDepartment;
  stage: string;
  status: string;
  enabled: boolean;
  station: StationId;
  slotIndex: number; // 0..11 deterministic pod desk / collision ring slot
  homeDeskGx: number;
  homeDeskGy: number;
  visibilityReason: string;
  fromX: number;
  fromY: number;
  x: number;
  y: number;
  targetX: number;
  targetY: number;
  walkProgress: number; // 0..1; 1 = arrived
  walkElapsedMs: number;
  walkFrame: number; // 0 | 1
  viaCorridor: boolean;
  facingLeft: boolean;
  bubbleText: string | null;
  bubbleRemainingMs: number;
  lastTitle: string | null;
  blockedReason: string | null;
  lastFailureSig?: string | null;
  rescueAttempted?: boolean;
  staleStageSeconds?: number | null;
  lastUpdated: string | null;
}

export interface StationDef {
  id: PropId;
  label: string;
  subtitle: string;
  gx: number;
  gy: number;
  clickable: boolean;
  hitW: number;
  hitH: number;
  hitOffsetY: number;
}

export type HitTarget =
  | { kind: "worker"; workerId: string; station: StationId; sx: number; sy: number }
  | { kind: "station"; station: StationId; sx: number; sy: number };

export interface WorkshopPalette {
  mode: ThemeMode;
  spritePalette: readonly string[]; // 16 indexed colors; index 0 is transparent ("")
  bg: string;
  wallLeft: string;
  wallRight: string;
  wallTrim: string;
  wallBaseboard: string;
  windowFrame: string;
  windowGlass: string;
  windowGlow: string;
  floorA: string;
  floorB: string;
  floorEdge: string;
  floorDepth: string;
  rugOuter: string;
  rugInner: string;
  rugTrim: string;
  matBorder: string;
  woodDark: string;
  woodMid: string;
  woodLight: string;
  metalDark: string;
  metalMid: string;
  metalLight: string;
  amber: string;
  crt: string;
  crtDark: string;
  emerald: string;
  alarm: string;
  violet: string;
  couch: string;
  couchLight: string;
  paper: string;
  shadow: string;
  selectionRing: string;
  hoverRing: string;
  bubbleBg: string;
  bubbleBorder: string;
  bubbleText: string;
  badgeBg: string;
  badgeText: string;
}
