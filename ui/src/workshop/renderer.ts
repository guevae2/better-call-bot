import {
  CORRIDOR_WAYPOINT,
  FLOOR_MAX,
  FLOOR_ZONE_RUGS,
  GRID_SIZE,
  LOGICAL_H,
  LOGICAL_W,
  OFFICE_WALLS,
  STATIONS,
  TILE_H,
  TILE_W,
  getPropDrawCoords,
  getStationDef,
  gridToScreen,
  podForDepartment,
} from "./geometry.ts";
import type { BotHomeDesk, FloorZoneRug, OfficeWallSegment } from "./geometry.ts";
import type { SpriteCache } from "./sprites.ts";
import type {
  BotVisualProfile,
  FloorFilterMode,
  HitTarget,
  StationDef,
  ThemeMode,
  WorkshopThemeId,
  WorkshopWorkerState,
} from "./types.ts";

export interface RenderPassItem {
  pass: 1 | 2 | 3;
  depth: number;
  kind: "floor" | "prop" | "worker" | "bubble" | "wall" | "home_desk";
  id: string;
  prop?: StationDef;
  worker?: WorkshopWorkerState;
}

export interface RenderFrameState {
  workers: readonly WorkshopWorkerState[];
  theme: ThemeMode;
  workshopTheme?: WorkshopThemeId;
  idleTick: number;
  stuckCount: number;
  selectedTarget: HitTarget | null;
  hoveredTarget: HitTarget | null;
  omitBubbles?: boolean;
  spotlightEnabled?: boolean;
  floorFilter?: FloorFilterMode;
}

export const SPOTLIGHT_IDLE_ALPHA = 0.58;
export const BACK_WALL_HEIGHT_HD = 52;

export const HD_SCALE = 3;
export const HD_W = LOGICAL_W * HD_SCALE; // 960
export const HD_H = LOGICAL_H * HD_SCALE; // 540

const CUSTOM_BOT_PALETTES: ReadonlyArray<{ accent: string; accentDark: string; eyeCol: string }> = [
  { accent: "#2dd4bf", accentDark: "#0f766e", eyeCol: "#5eead4" },
  { accent: "#f472b6", accentDark: "#be185d", eyeCol: "#f9a8d4" },
  { accent: "#818cf8", accentDark: "#4338ca", eyeCol: "#a5b4fc" },
  { accent: "#a3e635", accentDark: "#4d7c0f", eyeCol: "#bef264" },
  { accent: "#fb923c", accentDark: "#c2410c", eyeCol: "#fdba74" },
  { accent: "#e879f9", accentDark: "#a21caf", eyeCol: "#f0abfc" },
  { accent: "#22d3ee", accentDark: "#0e7490", eyeCol: "#67e8f9" },
  { accent: "#facc15", accentDark: "#a16207", eyeCol: "#fef08a" },
];

const ROLE_GEAR: Record<WorkshopWorkerState["role"], BotVisualProfile["gear"]> = {
  scanner: "dish",
  fixer: "lamp",
  tester: "coils",
  reviewer: "halo",
  worker: "fin",
};

const CANONICAL_ACCENTS: Record<string, { accent: string; accentDark: string; eyeCol: string }> = {
  security_hunter: { accent: "#38bdf8", accentDark: "#0284c7", eyeCol: "#7dd3fc" },
  bug_hunter: { accent: "#f59e0b", accentDark: "#b45309", eyeCol: "#fde68a" },
  recursive_improver: { accent: "#34d399", accentDark: "#059669", eyeCol: "#a7f3d0" },
  project_researcher: { accent: "#a78bfa", accentDark: "#6d28d9", eyeCol: "#c4b5fd" },
};

function hashBotId(id: string): number {
  let h = 2166136261;
  for (let i = 0; i < id.length; i++) {
    h ^= id.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

export function resolveBotAppearance(
  worker: Pick<WorkshopWorkerState, "id" | "role" | "rawRole">,
): BotVisualProfile {
  const gear = ROLE_GEAR[worker.role] ?? "fin";
  const rawKey = (worker.rawRole || "").trim().toLowerCase();
  const canonical = Object.hasOwn(CANONICAL_ACCENTS, rawKey) ? CANONICAL_ACCENTS[rawKey] : undefined;
  if (canonical && worker.role !== "worker") {
    return { ...canonical, gear, isCustomAccent: false };
  }
  const custom = CUSTOM_BOT_PALETTES[hashBotId(worker.id || worker.rawRole || "bot") % CUSTOM_BOT_PALETTES.length];
  return { ...custom, gear, isCustomAccent: true };
}

export function compareRenderItems(a: RenderPassItem, b: RenderPassItem): number {
  if (a.pass !== b.pass) return a.pass - b.pass;
  if (Math.abs(a.depth - b.depth) > 1e-6) return a.depth - b.depth;
  if (a.kind !== b.kind) {
    const rank = (k: RenderPassItem["kind"]) =>
      k === "floor" ? 0 : k === "home_desk" || k === "prop" || k === "wall" ? 1 : k === "worker" ? 2 : 3;
    return rank(a.kind) - rank(b.kind);
  }
  return a.id.localeCompare(b.id);
}

export interface OfficeWallSlice extends OfficeWallSegment {
  capStart?: boolean;
  capEnd?: boolean;
}

export function subdivideOfficeWall(seg: OfficeWallSegment, maxLen = 0.20): OfficeWallSlice[] {
  const dx = seg.x2 - seg.x1;
  const dy = seg.y2 - seg.y1;
  const len = Math.hypot(dx, dy);
  const count = Math.max(1, Math.ceil(len / maxLen));
  const out: OfficeWallSlice[] = [];
  for (let i = 0; i < count; i += 1) {
    const t0 = i / count;
    const t1 = (i + 1) / count;
    out.push({
      x1: seg.x1 + dx * t0,
      y1: seg.y1 + dy * t0,
      x2: seg.x1 + dx * t1,
      y2: seg.y1 + dy * t1,
      capStart: i === 0,
      capEnd: i === count - 1,
    });
  }
  return out;
}

export function computeOfficeWallDepth(wallSeg: OfficeWallSegment): number {
  const mx = (wallSeg.x1 + wallSeg.x2) * 0.5;
  const my = (wallSeg.y1 + wallSeg.y2) * 0.5;
  return mx + my;
}

export function computeHomeDeskDepth(desk: BotHomeDesk): number {
  return desk.gx + desk.gy - 0.06;
}

export function buildRenderPassItems(
  workers: readonly WorkshopWorkerState[],
  stations: readonly StationDef[] = STATIONS,
): RenderPassItem[] {
  const items: RenderPassItem[] = [{ pass: 1, depth: 0, kind: "floor", id: "room-floor" }];
  for (const st of stations) {
    const dc = getPropDrawCoords(st);
    items.push({ pass: 2, depth: dc.gx + dc.gy, kind: "prop", id: st.id, prop: st });
  }
  for (const w of workers) {
    items.push({
      pass: 2,
      depth: w.homeDeskGx + w.homeDeskGy - 0.06,
      kind: "home_desk",
      id: `home_desk:${w.id}`,
      worker: w,
    });
    items.push({ pass: 2, depth: w.x + w.y, kind: "worker", id: w.id, worker: w });
    if (w.bubbleText) {
      items.push({ pass: 3, depth: w.x + w.y, kind: "bubble", id: `bubble:${w.id}`, worker: w });
    }
  }
  items.sort(compareRenderItems);
  return items;
}

function hdPt(gx: number, gy: number, gz = 0): { sx: number; sy: number } {
  const p = gridToScreen(gx, gy, 0);
  return { sx: p.sx * HD_SCALE, sy: p.sy * HD_SCALE - gz };
}

function rrect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number): void {
  const rr = Math.min(r, w * 0.5, h * 0.5);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

function quad(
  ctx: CanvasRenderingContext2D,
  p0: { sx: number; sy: number },
  p1: { sx: number; sy: number },
  p2: { sx: number; sy: number },
  p3: { sx: number; sy: number },
  fill: string | null,
  stroke?: string | null,
  lw = 1,
): void {
  ctx.beginPath();
  ctx.moveTo(p0.sx, p0.sy);
  ctx.lineTo(p1.sx, p1.sy);
  ctx.lineTo(p2.sx, p2.sy);
  ctx.lineTo(p3.sx, p3.sy);
  ctx.closePath();
  if (fill) { ctx.fillStyle = fill; ctx.fill(); }
  if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw; ctx.stroke(); }
}

function diamond(
  ctx: CanvasRenderingContext2D,
  cx: number,
  cy: number,
  hw: number,
  hh: number,
  fill: string | null,
  stroke?: string | null,
  lw = 1,
): void {
  ctx.beginPath();
  ctx.moveTo(cx, cy - hh);
  ctx.lineTo(cx + hw, cy);
  ctx.lineTo(cx, cy + hh);
  ctx.lineTo(cx - hw, cy);
  ctx.closePath();
  if (fill) { ctx.fillStyle = fill; ctx.fill(); }
  if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw; ctx.stroke(); }
}

function prism(
  ctx: CanvasRenderingContext2D,
  gx: number,
  gy: number,
  wx: number,
  wy: number,
  h: number,
  topCol: string,
  leftCol: string,
  rightCol: string,
  strokeCol: string | null = null,
  z0 = 0,
): void {
  const p00 = hdPt(gx - wx * 0.5, gy - wy * 0.5, z0);
  const p10 = hdPt(gx + wx * 0.5, gy - wy * 0.5, z0);
  const p11 = hdPt(gx + wx * 0.5, gy + wy * 0.5, z0);
  const p01 = hdPt(gx - wx * 0.5, gy + wy * 0.5, z0);
  const t00 = { sx: p00.sx, sy: p00.sy - h };
  const t10 = { sx: p10.sx, sy: p10.sy - h };
  const t11 = { sx: p11.sx, sy: p11.sy - h };
  const t01 = { sx: p01.sx, sy: p01.sy - h };
  quad(ctx, t01, t11, p11, p01, leftCol, strokeCol, 0.75);
  quad(ctx, t11, t10, p10, p11, rightCol, strokeCol, 0.75);
  quad(ctx, t00, t10, t11, t01, topCol, strokeCol, 0.85);
}

function drawVines(ctx: CanvasRenderingContext2D, x: number, y: number, segs: number, phase: number, day: boolean, flowers = false): void {
  ctx.strokeStyle = day ? "#15803d" : "#16a34a";
  ctx.lineWidth = 1.4;
  ctx.beginPath();
  ctx.moveTo(x, y);
  for (let i = 1; i <= segs; i++) ctx.lineTo(x + Math.sin(i * 0.7 + phase) * 3, y + i * 5.6);
  ctx.stroke();
  for (let i = 1; i <= segs; i++) {
    const lx = x + Math.sin(i * 0.7 + phase) * 3, ly = y + i * 5.4, dir = i % 2 === 0 ? 1 : -1;
    ctx.fillStyle = i % 2 === 0 ? (day ? "#22c55e" : "#34d399") : "#166534";
    ctx.beginPath();
    ctx.ellipse(lx + dir * 3, ly, 3.4, 1.9, dir * 0.45, 0, Math.PI * 2);
    ctx.fill();
    if (flowers && i % 2 === 1) {
      ctx.fillStyle = "#f472b6";
      ctx.beginPath();
      ctx.arc(lx - dir * 2, ly - 1, 1.8, 0, Math.PI * 2);
      ctx.fill();
    }
  }
}

function drawScales(ctx: CanvasRenderingContext2D, x: number, y: number, tilt: number, chainCol: string, panCol: string): void {
  ctx.strokeStyle = "#fbbf24";
  ctx.lineWidth = 2.2;
  ctx.beginPath();
  ctx.moveTo(x, y);
  ctx.lineTo(x, y - 26);
  ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(x - 15, y - 23 - tilt * 0.5);
  ctx.lineTo(x + 15, y - 23 + tilt * 0.5);
  ctx.stroke();
  for (const [side, dy] of [[-15, -tilt * 0.5], [15, tilt * 0.5]] as const) {
    const px = x + side, py = y - 13 + dy;
    ctx.strokeStyle = chainCol;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(px, y - 23 + dy);
    ctx.lineTo(px - 4.5, py);
    ctx.moveTo(px, y - 23 + dy);
    ctx.lineTo(px + 4.5, py);
    ctx.stroke();
    ctx.fillStyle = panCol;
    ctx.beginPath();
    ctx.ellipse(px, py, 5.8, 2.3, 0, 0, Math.PI * 2);
    ctx.fill();
  }
}

function drawThemeEnvironment(
  ctx: CanvasRenderingContext2D,
  wTheme: WorkshopThemeId,
  day: boolean,
  tick: number,
  stuckActive: boolean,
): void {
  const phase = tick * 0.18;
  const backC = hdPt(0, 0);
  const rightC = hdPt(GRID_SIZE, 0);
  const leftC = hdPt(0, GRID_SIZE);
  const frontC = hdPt(GRID_SIZE, GRID_SIZE);
  const hubPt = hdPt(CORRIDOR_WAYPOINT[0], CORRIDOR_WAYPOINT[1], 0.5);
  const tileHw = (TILE_W / 2) * HD_SCALE;
  const tileHh = (TILE_H / 2) * HD_SCALE;
  const wallH = BACK_WALL_HEIGHT_HD;

  // 1. Theme Backdrop
  const bg = ctx.createLinearGradient(0, 0, 0, HD_H);
  if (wTheme === "skyship") {
    if (day) {
      bg.addColorStop(0, "#1d2b53");
      bg.addColorStop(0.5, "#634c78");
      bg.addColorStop(0.84, "#d97757");
      bg.addColorStop(1, "#f6b26b");
    } else {
      bg.addColorStop(0, "#090e20");
      bg.addColorStop(0.55, "#1b2447");
      bg.addColorStop(1, "#33264d");
    }
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, HD_W, HD_H);
    if (day) {
      const sg = ctx.createRadialGradient(820, 120, 10, 820, 120, 180);
      sg.addColorStop(0, "rgba(254, 243, 199, 0.8)");
      sg.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = sg;
      ctx.fillRect(620, 0, 340, 300);
    } else {
      ctx.fillStyle = "#fde68a";
      for (let s = 0; s < 16; s++) {
        ctx.globalAlpha = 0.35 + 0.5 * Math.abs(Math.sin(phase * 0.4 + s));
        ctx.fillRect((s * 97 + 35) % HD_W, (s * 43 + 18) % 230, 2, 2);
      }
      ctx.globalAlpha = 1;
    }
    for (let c = 0; c < 5; c++) {
      const cx = (((c * 230 - phase * 4.5) % (HD_W + 220)) + (HD_W + 220)) % (HD_W + 220) - 110;
      const cy = 70 + (c % 3) * 155;
      ctx.fillStyle = day ? "rgba(255, 241, 224, 0.22)" : "rgba(148, 163, 184, 0.10)";
      ctx.beginPath();
      ctx.arc(cx, cy, 24, 0, Math.PI * 2);
      ctx.arc(cx + 24, cy - 8, 30, 0, Math.PI * 2);
      ctx.arc(cx + 50, cy, 20, 0, Math.PI * 2);
      ctx.fill();
    }
  } else if (wTheme === "island") {
    if (day) {
      bg.addColorStop(0, "#0b6fa4");
      bg.addColorStop(0.55, "#1496bb");
      bg.addColorStop(1, "#0d7fa8");
    } else {
      bg.addColorStop(0, "#051428");
      bg.addColorStop(0.55, "#092544");
      bg.addColorStop(1, "#0a3357");
    }
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, HD_W, HD_H);
    ctx.strokeStyle = day ? "rgba(224, 242, 254, 0.35)" : "rgba(125, 211, 252, 0.18)";
    ctx.lineWidth = 1.6;
    for (let w = 0; w < 14; w++) {
      const wx = ((w * 94 + phase * 3.8) % (HD_W + 50)) - 25;
      const wy = 38 + ((w * 73) % (HD_H - 76));
      ctx.beginPath();
      ctx.moveTo(wx, wy);
      ctx.quadraticCurveTo(wx + 12, wy - 3, wx + 24, wy);
      ctx.stroke();
    }
    const waveEx = 12 + Math.sin(phase * 0.65) * 3.5;
    quad(
      ctx,
      { sx: backC.sx, sy: backC.sy - waveEx * 0.5 },
      { sx: rightC.sx + waveEx, sy: rightC.sy + 12 },
      { sx: frontC.sx, sy: frontC.sy + 26 + waveEx * 0.5 },
      { sx: leftC.sx - waveEx, sy: leftC.sy + 12 },
      day ? "rgba(255,255,255,0.22)" : "rgba(186,230,253,0.12)",
      day ? "rgba(255,255,255,0.52)" : "rgba(186,230,253,0.26)",
      1.8,
    );
  } else if (wTheme === "cyber") {
    if (day) {
      bg.addColorStop(0, "#e2e8f0");
      bg.addColorStop(1, "#cbd5e1");
    } else {
      bg.addColorStop(0, "#050811");
      bg.addColorStop(0.55, "#090f1d");
      bg.addColorStop(1, "#04060c");
    }
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, HD_W, HD_H);
    ctx.strokeStyle = day ? "rgba(15, 23, 42, 0.045)" : "rgba(56, 189, 248, 0.055)";
    ctx.lineWidth = 1;
    for (let gx = 32; gx < HD_W; gx += 32) {
      ctx.beginPath(); ctx.moveTo(gx, 0); ctx.lineTo(gx, HD_H); ctx.stroke();
    }
    for (let gy = 32; gy < HD_H; gy += 32) {
      ctx.beginPath(); ctx.moveTo(0, gy); ctx.lineTo(HD_W, gy); ctx.stroke();
    }
  } else {
    if (day) {
      bg.addColorStop(0, "#eef3f9");
      bg.addColorStop(1, "#d5dfec");
    } else {
      bg.addColorStop(0, "#070a12");
      bg.addColorStop(1, "#06080f");
    }
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, HD_W, HD_H);
    ctx.strokeStyle = day ? "rgba(15, 23, 42, 0.035)" : "rgba(148, 163, 184, 0.035)";
    ctx.lineWidth = 1;
    for (let gx = 40; gx < HD_W; gx += 40) {
      ctx.beginPath(); ctx.moveTo(gx, 0); ctx.lineTo(gx, HD_H); ctx.stroke();
    }
    for (let gy = 40; gy < HD_H; gy += 40) {
      ctx.beginPath(); ctx.moveTo(0, gy); ctx.lineTo(HD_W, gy); ctx.stroke();
    }
  }

  // 2. Grounded Shadow under Floating Island (non-ocean themes)
  if (wTheme !== "island") {
    ctx.save();
    ctx.translate(frontC.sx, frontC.sy + 24);
    ctx.scale(1, 0.42);
    const sh = ctx.createRadialGradient(0, 0, 40, 0, 0, 410);
    sh.addColorStop(0, day ? "rgba(15, 23, 42, 0.24)" : "rgba(0, 0, 0, 0.72)");
    sh.addColorStop(1, "rgba(0, 0, 0, 0)");
    ctx.fillStyle = sh;
    ctx.beginPath();
    ctx.arc(0, 0, 410, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  // 3. Cutaway Slab Skirt
  const alarmBlink = stuckActive && tick % 4 < 2;
  if (wTheme === "skyship") {
    ctx.strokeStyle = day ? "rgba(253, 224, 175, 0.52)" : "rgba(234, 179, 8, 0.44)";
    ctx.lineWidth = 1.5;
    for (const [rx, ry, dx] of [[leftC.sx, leftC.sy - wallH, 26], [backC.sx, backC.sy - wallH, 0], [rightC.sx, rightC.sy - wallH, -26]] as const) {
      ctx.beginPath(); ctx.moveTo(rx, ry); ctx.lineTo(rx + dx, 0); ctx.stroke();
    }
    quad(ctx, leftC, frontC, { sx: frontC.sx, sy: frontC.sy + 26 }, { sx: leftC.sx, sy: leftC.sy + 26 }, "#6e3f25", "#29140a", 1.2);
    quad(ctx, frontC, rightC, { sx: rightC.sx, sy: rightC.sy + 26 }, { sx: frontC.sx, sy: frontC.sy + 26 }, "#4d2a1b", "#29140a", 1.2);
    ctx.strokeStyle = alarmBlink ? "#f43f5e" : "#eab308";
    ctx.lineWidth = 2.8;
    ctx.beginPath();
    ctx.moveTo(leftC.sx, leftC.sy + 12);
    ctx.lineTo(frontC.sx, frontC.sy + 12);
    ctx.lineTo(rightC.sx, rightC.sy + 12);
    ctx.stroke();

    // Carved Bowsprit + Glowing Lantern at Front Prow (8,8)
    const bowTip = { sx: frontC.sx - 26, sy: frontC.sy + 20 };
    ctx.fillStyle = "#6e3f25";
    ctx.strokeStyle = "#1c120d";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(frontC.sx - 3, frontC.sy + 8);
    ctx.lineTo(bowTip.sx, bowTip.sy);
    ctx.lineTo(bowTip.sx + 4, bowTip.sy + 5);
    ctx.lineTo(frontC.sx + 2, frontC.sy + 16);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = "#fef08a";
    ctx.beginPath();
    ctx.arc(bowTip.sx + 2, bowTip.sy + 2.5, 3.2, 0, Math.PI * 2);
    ctx.fill();

    // Cantilevered Side Brass Rotor Nacelles w/ Spinning Propellers
    const halfGrid = GRID_SIZE * 0.5;
    const lRoot = hdPt(halfGrid, GRID_SIZE, -13), lOut = hdPt(halfGrid, GRID_SIZE + 0.45, -13);
    const rRoot = hdPt(GRID_SIZE, halfGrid, -13), rOut = hdPt(GRID_SIZE + 0.45, halfGrid, -13);
    const spin = Math.max(4, Math.abs(Math.sin(phase * 3.8)) * 20);
    ctx.strokeStyle = "#b45309";
    ctx.lineWidth = 3.5;
    ctx.beginPath(); ctx.moveTo(lRoot.sx, lRoot.sy); ctx.lineTo(lOut.sx, lOut.sy); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(rRoot.sx, rRoot.sy); ctx.lineTo(rOut.sx, rOut.sy); ctx.stroke();
    for (const [pt, ang, col] of [[lOut, -0.35, "#78350f"], [rOut, 0.35, "#573420"]] as const) {
      rrect(ctx, pt.sx - 11, pt.sy - 6, 22, 12, 4);
      ctx.fillStyle = col; ctx.fill();
      ctx.strokeStyle = "#eab308"; ctx.lineWidth = 1.4; ctx.stroke();
      ctx.fillStyle = "rgba(226, 232, 240, 0.25)";
      ctx.beginPath(); ctx.ellipse(pt.sx, pt.sy - 7, 21, 6, ang, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = "#f1f5f9";
      ctx.beginPath(); ctx.ellipse(pt.sx, pt.sy - 7, spin, 3.6, ang, 0, Math.PI * 2); ctx.fill();
    }
  } else if (wTheme === "island") {
    // Carved Cove inside tile (7,7): dry land stops at (7,8) -> (7,7) -> (8,7)
    const cMax = GRID_SIZE - 1;
    const pC7 = hdPt(cMax, GRID_SIZE), pCC = hdPt(cMax, cMax), p7C = hdPt(GRID_SIZE, cMax);
    const ch = 22;
    quad(ctx, leftC, pC7, { sx: pC7.sx, sy: pC7.sy + ch }, { sx: leftC.sx, sy: leftC.sy + ch }, "#b87a4b", "#5c3419", 1);
    quad(ctx, pC7, pCC, { sx: pCC.sx, sy: pCC.sy + ch }, { sx: pC7.sx, sy: pC7.sy + ch }, "#8d5833", "#5c3419", 1);
    quad(ctx, pCC, p7C, { sx: p7C.sx, sy: p7C.sy + ch }, { sx: pCC.sx, sy: pCC.sy + ch }, "#a66d42", "#5c3419", 1);
    quad(ctx, p7C, rightC, { sx: rightC.sx, sy: rightC.sy + ch }, { sx: p7C.sx, sy: p7C.sy + ch }, "#8d5833", "#5c3419", 1);
    const w00 = hdPt(cMax, cMax, -10), w10 = hdPt(GRID_SIZE, cMax, -10), w11 = hdPt(GRID_SIZE, GRID_SIZE, -10), w01 = hdPt(cMax, GRID_SIZE, -10);
    quad(ctx, w00, w10, w11, w01, day ? "rgba(56,189,248,0.72)" : "rgba(14,116,144,0.78)", "rgba(186,230,253,0.65)", 1.4);
  } else if (wTheme === "cyber") {
    for (const cp of [leftC, frontC, rightC]) {
      const tg = ctx.createRadialGradient(cp.sx, cp.sy + 28, 2, cp.sx, cp.sy + 36, 22);
      tg.addColorStop(0, "rgba(56,189,248,0.52)");
      tg.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = tg;
      ctx.beginPath(); ctx.arc(cp.sx, cp.sy + 32, 22, 0, Math.PI * 2); ctx.fill();
    }
    quad(ctx, leftC, frontC, { sx: frontC.sx, sy: frontC.sy + 25 }, { sx: leftC.sx, sy: leftC.sy + 25 }, day ? "#64748b" : "#1b2436", "#0f172a", 1);
    quad(ctx, frontC, rightC, { sx: rightC.sx, sy: rightC.sy + 25 }, { sx: frontC.sx, sy: frontC.sy + 25 }, day ? "#475569" : "#111827", "#0f172a", 1);
    ctx.strokeStyle = alarmBlink ? "#f43f5e" : "#38bdf8";
    ctx.lineWidth = 2.2;
    ctx.beginPath(); ctx.moveTo(leftC.sx, leftC.sy + 10); ctx.lineTo(frontC.sx, frontC.sy + 10); ctx.lineTo(rightC.sx, rightC.sy + 10); ctx.stroke();
  } else {
    quad(ctx, leftC, frontC, { sx: frontC.sx, sy: frontC.sy + 10 }, { sx: leftC.sx, sy: leftC.sy + 10 }, day ? "#8b5a3c" : "#4b2e1e");
    quad(ctx, { sx: leftC.sx, sy: leftC.sy + 10 }, { sx: frontC.sx, sy: frontC.sy + 10 }, { sx: frontC.sx, sy: frontC.sy + 26 }, { sx: leftC.sx, sy: leftC.sy + 26 }, day ? "#cbd5e1" : "#1e2638");
    quad(ctx, frontC, rightC, { sx: rightC.sx, sy: rightC.sy + 10 }, { sx: frontC.sx, sy: frontC.sy + 10 }, day ? "#6f452c" : "#382115");
    quad(ctx, { sx: frontC.sx, sy: frontC.sy + 10 }, { sx: rightC.sx, sy: rightC.sy + 10 }, { sx: rightC.sx, sy: rightC.sy + 26 }, { sx: frontC.sx, sy: frontC.sy + 26 }, day ? "#94a3b8" : "#131926");
    ctx.strokeStyle = alarmBlink ? "rgba(244,63,94,0.85)" : (day ? "rgba(2,132,199,0.55)" : "rgba(56,189,248,0.65)");
    ctx.lineWidth = 2;
    ctx.beginPath(); ctx.moveTo(leftC.sx, leftC.sy + 10); ctx.lineTo(frontC.sx, frontC.sy + 10); ctx.lineTo(rightC.sx, rightC.sy + 10); ctx.stroke();
  }

  // 4. Outer Cutaway Back Walls (52px HD, x=0 & y=0 only — 0 interior walls)
  if (wTheme === "island") {
    quad(ctx, { sx: backC.sx, sy: backC.sy - wallH }, { sx: leftC.sx, sy: leftC.sy - wallH }, leftC, backC, day ? "#faf3e0" : "#222b3d", "#8d5833", 1.2);
    quad(ctx, { sx: backC.sx, sy: backC.sy - wallH }, { sx: rightC.sx, sy: rightC.sy - wallH }, rightC, backC, day ? "#efe4c8" : "#1b2333", "#8d5833", 1.2);
    ctx.strokeStyle = "#d95d39"; ctx.lineWidth = 4; ctx.lineCap = "round";
    ctx.beginPath(); ctx.moveTo(leftC.sx, leftC.sy - wallH); ctx.lineTo(backC.sx, backC.sy - wallH); ctx.lineTo(rightC.sx, rightC.sy - wallH); ctx.stroke();
    for (const gyW of [1.4, 3.6, 5.8]) {
      quad(ctx, hdPt(0, gyW, 38), hdPt(0, gyW + 0.95, 38), hdPt(0, gyW + 0.95, 12), hdPt(0, gyW, 12), day ? "#38bdf8" : "#0b2747", "#8d5833", 1.4);
    }
    for (const [vx, vy, fl] of [[0.1, 1.2, true], [0.1, 5.2, true], [1.6, 0.1, false], [5.4, 0.1, true]] as const) {
      const vp = hdPt(vx, vy, 48);
      drawVines(ctx, vp.sx, vp.sy, 3, phase * 0.25 + vx + vy, day, fl);
    }
  } else {
    const lwCol = wTheme === "skyship" ? (day ? "#4d2a1b" : "#2a1914") : (wTheme === "cyber" ? (day ? "#dbe4ef" : "#0f172a") : (day ? "#f1f5f9" : "#131a29"));
    const rwCol = wTheme === "skyship" ? (day ? "#3d2115" : "#22130f") : (wTheme === "cyber" ? (day ? "#cbd5e1" : "#131c31") : (day ? "#e2e8f0" : "#182032"));
    const wStroke = wTheme === "skyship" ? "#78350f" : (wTheme === "cyber" ? "#334155" : (day ? "#cbd5e1" : "#263248"));
    quad(ctx, { sx: backC.sx, sy: backC.sy - wallH }, { sx: leftC.sx, sy: leftC.sy - wallH }, leftC, backC, lwCol, wStroke, 1);
    quad(ctx, { sx: backC.sx, sy: backC.sy - wallH }, { sx: rightC.sx, sy: rightC.sy - wallH }, rightC, backC, rwCol, wStroke, 1);
    ctx.strokeStyle = wTheme === "skyship" ? "#eab308" : (wTheme === "cyber" ? "#38bdf8" : (day ? "#64748b" : "#475569"));
    ctx.lineWidth = 3.2; ctx.lineCap = "round";
    ctx.beginPath(); ctx.moveTo(leftC.sx, leftC.sy - wallH); ctx.lineTo(backC.sx, backC.sy - wallH); ctx.lineTo(rightC.sx, rightC.sy - wallH); ctx.stroke();

    if (wTheme === "skyship") {
      for (const wPos of [1.2, 4.4]) {
        quad(ctx, hdPt(0, wPos, 43), hdPt(0, wPos + 1.8, 43), hdPt(0, wPos + 1.8, 14), hdPt(0, wPos, 14), day ? "#f6b26b" : "#1b2447", "#eab308", 1.8);
        quad(ctx, hdPt(wPos, 0, 43), hdPt(wPos + 1.8, 0, 43), hdPt(wPos + 1.8, 0, 14), hdPt(wPos, 0, 14), day ? "#f6b26b" : "#1b2447", "#eab308", 1.8);
      }
      for (const [lx, ly] of [[2.2, 0.45], [5.4, 0.45], [0.45, 3.8]] as const) {
        const cPt = hdPt(lx, ly, 48), lPt = hdPt(lx, ly, 35);
        ctx.strokeStyle = "#b45309"; ctx.lineWidth = 1.2;
        ctx.beginPath(); ctx.moveTo(cPt.sx, cPt.sy); ctx.lineTo(lPt.sx, lPt.sy); ctx.stroke();
        ctx.fillStyle = "#fef08a"; ctx.beginPath(); ctx.arc(lPt.sx, lPt.sy + 3, 3.5, 0, Math.PI * 2); ctx.fill();
      }
      drawVines(ctx, hdPt(0.1, 1.0, 46).sx, hdPt(0.1, 1.0, 46).sy, 3, phase * 0.25, day);
    } else if (wTheme === "cyber") {
      const lwA0 = hdPt(0, 1.2, 12), lwA1 = hdPt(0, 6.4, 12), lwB1 = hdPt(0, 6.4, 44), lwB0 = hdPt(0, 1.2, 44);
      quad(ctx, lwB0, lwB1, lwA1, lwA0, "#050b16", "#38bdf8", 1.5);
      ctx.strokeStyle = "#38bdf8"; ctx.lineWidth = 1.4; ctx.beginPath();
      for (let i = 0; i <= 18; i++) {
        const t = i / 18, px = lwA0.sx + (lwA1.sx - lwA0.sx) * t, py = lwA0.sy + (lwA1.sy - lwA0.sy) * t - 16 + Math.sin(t * 9 + phase * 1.1) * 6;
        if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      }
      ctx.stroke();

      const rwA0 = hdPt(1.2, 0, 12), rwA1 = hdPt(6.4, 0, 12), rwB1 = hdPt(6.4, 0, 44), rwB0 = hdPt(1.2, 0, 44);
      quad(ctx, rwB0, rwB1, rwA1, rwA0, "#050b16", "#34d399", 1.5);
      for (let b = 0; b < 6; b++) {
        const u = 0.14 + b * 0.14;
        const bx = rwA0.sx + (rwA1.sx - rwA0.sx) * u, by = rwA0.sy + (rwA1.sy - rwA0.sy) * u - 5;
        ctx.strokeStyle = b % 2 === 0 ? "#34d399" : "#38bdf8"; ctx.lineWidth = 3.4;
        ctx.beginPath(); ctx.moveTo(bx, by); ctx.lineTo(bx, by - (8 + Math.abs(Math.sin(phase * 0.7 + b)) * 13)); ctx.stroke();
      }
      const gL = hdPt(1.0, 0.3, 47), gR = hdPt(7.0, 0.3, 47);
      ctx.strokeStyle = "#38bdf8"; ctx.lineWidth = 3;
      ctx.beginPath(); ctx.moveTo(gL.sx, gL.sy); ctx.lineTo(gR.sx, gR.sy); ctx.stroke();
      const trU = Math.sin(phase * 0.18) * 0.5 + 0.5;
      const trPt = hdPt(1.4 + trU * 5.2, 0.3, 45);
      rrect(ctx, trPt.sx - 8, trPt.sy - 4.5, 16, 9, 2.5);
      ctx.fillStyle = "#1e293b"; ctx.fill(); ctx.strokeStyle = "#38bdf8"; ctx.lineWidth = 1.2; ctx.stroke();
    } else {
      quad(ctx, hdPt(0, 1.0, 45), hdPt(0, 6.6, 45), hdPt(0, 6.6, 12), hdPt(0, 1.0, 12), day ? "#bae6fd" : "#101935", day ? "#334155" : "#090d16", 2);
      for (const m of [2.4, 3.8, 5.2]) {
        const mt = hdPt(0, m, 45), mb = hdPt(0, m, 12);
        ctx.beginPath(); ctx.moveTo(mt.sx, mt.sy); ctx.lineTo(mb.sx, mb.sy); ctx.stroke();
      }
      quad(ctx, hdPt(1.1, 0, 45), hdPt(6.7, 0, 45), hdPt(6.7, 0, 26), hdPt(1.1, 0, 26), day ? "#bae6fd" : "#101935", day ? "#334155" : "#090d16", 2);
      for (let s = 1.2; s <= 6.4; s += 0.32) {
        const sb = hdPt(s, 0, 6), stp = hdPt(s, 0, 22);
        ctx.strokeStyle = day ? "rgba(139,90,60,0.52)" : "rgba(180,118,78,0.30)"; ctx.lineWidth = 1.6;
        ctx.beginPath(); ctx.moveTo(sb.sx, sb.sy); ctx.lineTo(stp.sx, stp.sy); ctx.stroke();
      }
      for (const [lgx, lgy] of [[2.2, 0.45], [5.4, 0.45], [0.45, 3.8]] as const) {
        const cp = hdPt(lgx, lgy, 48), lp = hdPt(lgx, lgy, 36);
        ctx.strokeStyle = "#64748b"; ctx.lineWidth = 1.1;
        ctx.beginPath(); ctx.moveTo(cp.sx, cp.sy); ctx.lineTo(lp.sx, lp.sy); ctx.stroke();
        rrect(ctx, lp.sx - 5, lp.sy - 2.5, 10, 4.5, 2); ctx.fillStyle = "#1e293b"; ctx.fill();
        ctx.fillStyle = day ? "#fef08a" : "#fbbf24"; ctx.fillRect(lp.sx - 3.5, lp.sy + 2, 7, 1.8);
      }
      drawVines(ctx, hdPt(0.1, 1.4, 46).sx, hdPt(0.1, 1.4, 46).sy, 3, phase * 0.25, day);
      drawVines(ctx, hdPt(0.1, 5.1, 46).sx, hdPt(0.1, 5.1, 46).sy, 3, phase * 0.25 + 1.2, day);
    }
  }

  // 5. 8x8 Floor Grid Tiles & 4 Recessed Floor Zone Rugs
  const coveTile = GRID_SIZE - 1;
  for (let gx = 0; gx < GRID_SIZE; gx++) {
    for (let gy = 0; gy < GRID_SIZE; gy++) {
      if (wTheme === "island" && gx === coveTile && gy === coveTile) continue;
      const p = hdPt(gx + 0.5, gy + 0.5, 0);
      const isRim = gx === 0 || gy === 0 || gx === GRID_SIZE - 1 || gy === GRID_SIZE - 1;
      const alt = (gx + gy) % 2 === 0;
      let fill: string, stroke: string;

      if (wTheme === "skyship") {
        fill = alt ? "#9c623d" : "#875332";
        stroke = "#683c24";
      } else if (wTheme === "island") {
        const coveRim = (gx === coveTile - 1 && gy === coveTile) || (gx === coveTile && gy === coveTile - 1);
        if (isRim || coveRim) {
          fill = day ? (alt ? "#f2dfb3" : "#e8d29e") : (alt ? "#6e5d43" : "#5e4f38");
          stroke = day ? "#d4bc84" : "#4a3d2b";
        } else {
          fill = day ? (alt ? "#66c970" : "#56bd63") : (alt ? "#1e4b36" : "#183e2c");
          stroke = day ? "#46a654" : "#143525";
        }
      } else if (wTheme === "cyber") {
        fill = day ? (alt ? "#dbe3ee" : "#d0dae8") : (alt ? "#111a2c" : "#0e1626");
        stroke = day ? "#94a3b8" : "#1e2e4a";
      } else {
        fill = isRim
          ? (day ? (alt ? "#e4e8ee" : "#dce2ea") : (alt ? "#171f2e" : "#141b28"))
          : (day ? (alt ? "#efe6d8" : "#e7dccb") : (alt ? "#1d2434" : "#19202e"));
        stroke = day ? "#cbd5e1" : "#222c40";
      }
      diamond(ctx, p.sx, p.sy, tileHw, tileHh, fill, stroke, 0.85);
    }
  }

  // 4 Colored Recessed Floor Zone Rugs (Pipeline, Command & Research, Build Pod, Audit Pod)
  const rugPalette = (rug: FloorZoneRug): { fill: string; inner: string; stroke: string } => {
    const tints: Record<FloorZoneRug["tint"], { dark: [string, string, string]; light: [string, string, string] }> = {
      cyan: {
        dark: ["rgba(14, 165, 233, 0.12)", "rgba(56, 189, 248, 0.08)", "rgba(56, 189, 248, 0.36)"],
        light: ["rgba(2, 132, 199, 0.10)", "rgba(14, 165, 233, 0.06)", "rgba(2, 132, 199, 0.34)"],
      },
      violet: {
        dark: ["rgba(139, 92, 246, 0.13)", "rgba(167, 139, 250, 0.08)", "rgba(167, 139, 250, 0.38)"],
        light: ["rgba(124, 58, 237, 0.10)", "rgba(139, 92, 246, 0.06)", "rgba(124, 58, 237, 0.34)"],
      },
      amber: {
        dark: ["rgba(245, 158, 11, 0.13)", "rgba(251, 191, 36, 0.08)", "rgba(251, 191, 36, 0.38)"],
        light: ["rgba(217, 119, 6, 0.11)", "rgba(245, 158, 11, 0.06)", "rgba(217, 119, 6, 0.36)"],
      },
      emerald: {
        dark: ["rgba(16, 185, 129, 0.13)", "rgba(52, 211, 153, 0.08)", "rgba(52, 211, 153, 0.38)"],
        light: ["rgba(5, 150, 105, 0.10)", "rgba(16, 185, 129, 0.06)", "rgba(5, 150, 105, 0.34)"],
      },
    };
    const [fill, inner, stroke] = day ? tints[rug.tint].light : tints[rug.tint].dark;
    return { fill, inner, stroke };
  };
  for (const rug of FLOOR_ZONE_RUGS) {
    const pal = rugPalette(rug);
    quad(
      ctx,
      hdPt(rug.x1, rug.y1, 0.4),
      hdPt(rug.x2, rug.y1, 0.4),
      hdPt(rug.x2, rug.y2, 0.4),
      hdPt(rug.x1, rug.y2, 0.4),
      pal.fill,
      pal.stroke,
      1.3,
    );
    const pad = 0.14;
    quad(
      ctx,
      hdPt(rug.x1 + pad, rug.y1 + pad, 0.4),
      hdPt(rug.x2 - pad, rug.y1 + pad, 0.4),
      hdPt(rug.x2 - pad, rug.y2 - pad, 0.4),
      hdPt(rug.x1 + pad, rug.y2 - pad, 0.4),
      pal.inner,
      null,
    );
  }

  // Routing Paths / Inlays / Cove Pier + Boat
  if (wTheme === "skyship") {
    diamond(ctx, hubPt.sx, hubPt.sy, 44, 22, "rgba(234,179,8,0.14)", "#eab308", 1.5);
    diamond(ctx, hubPt.sx, hubPt.sy, 20, 10, "rgba(234,179,8,0.22)", "#fef08a", 1.2);
    ctx.strokeStyle = "rgba(234,179,8,0.34)"; ctx.lineWidth = 1.4;
    for (const st of STATIONS) {
      const sp = hdPt(st.gx, st.gy, 0.5);
      ctx.beginPath(); ctx.moveTo(hubPt.sx, hubPt.sy); ctx.lineTo(sp.sx, sp.sy); ctx.stroke();
    }
  } else if (wTheme === "island") {
    ctx.strokeStyle = day ? "#ebdcb9" : "#78664b"; ctx.lineWidth = 13; ctx.lineCap = "round";
    for (const st of STATIONS) {
      const sp = hdPt(st.gx, st.gy, 0.5);
      ctx.beginPath(); ctx.moveTo(hubPt.sx, hubPt.sy); ctx.lineTo(sp.sx, sp.sy); ctx.stroke();
    }
    diamond(ctx, hubPt.sx, hubPt.sy, 38, 19, day ? "#ebdcb9" : "#78664b", "#c4a873", 1.4);

    // Wooden Cove Mini-Pier on Submerged Pilings + Bobbing Emerald Sailboat in (7,7) Cove
    const pA = hdPt(6.82, 7.28, 0), pB = hdPt(7.58, 7.28, 0);
    for (const gp of [7.12, 7.5]) {
      const pt = hdPt(gp, 7.28, 0), pb = hdPt(gp, 7.28, -10);
      ctx.strokeStyle = "#451a03"; ctx.lineWidth = 3;
      ctx.beginPath(); ctx.moveTo(pt.sx, pt.sy); ctx.lineTo(pb.sx, pb.sy); ctx.stroke();
    }
    ctx.strokeStyle = "#5c3419"; ctx.lineWidth = 11; ctx.lineCap = "butt";
    ctx.beginPath(); ctx.moveTo(pA.sx, pA.sy); ctx.lineTo(pB.sx, pB.sy); ctx.stroke();
    ctx.strokeStyle = "#a16207"; ctx.lineWidth = 8;
    ctx.beginPath(); ctx.moveTo(pA.sx, pA.sy); ctx.lineTo(pB.sx, pB.sy); ctx.stroke();

    const boat = hdPt(7.5, 7.68, -8 + Math.sin(phase * 0.7) * 2.2);
    ctx.fillStyle = "rgba(255,255,255,0.45)";
    ctx.beginPath(); ctx.ellipse(boat.sx, boat.sy + 5, 15, 4.5, 0, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = "#faf3e0"; ctx.strokeStyle = "#3d281c"; ctx.lineWidth = 1.2;
    ctx.beginPath(); ctx.moveTo(boat.sx - 13, boat.sy); ctx.lineTo(boat.sx + 13, boat.sy); ctx.lineTo(boat.sx + 7.5, boat.sy + 6); ctx.lineTo(boat.sx - 7.5, boat.sy + 6); ctx.closePath(); ctx.fill(); ctx.stroke();
    ctx.fillStyle = "#10b981";
    ctx.beginPath(); ctx.moveTo(boat.sx - 1, boat.sy - 2); ctx.lineTo(boat.sx - 1, boat.sy - 21); ctx.lineTo(boat.sx + 11, boat.sy - 5); ctx.closePath(); ctx.fill(); ctx.stroke();
  } else if (wTheme === "cyber") {
    ctx.strokeStyle = "rgba(34,211,238,0.34)"; ctx.lineWidth = 2.6; ctx.lineCap = "round";
    for (const st of STATIONS) {
      const mid = hdPt(st.gx, CORRIDOR_WAYPOINT[1], 0.5), end = hdPt(st.gx, st.gy, 0.5);
      ctx.beginPath(); ctx.moveTo(hubPt.sx, hubPt.sy); ctx.lineTo(mid.sx, mid.sy); ctx.lineTo(end.sx, end.sy); ctx.stroke();
      const pkU = (phase * 0.22 + st.gx * 0.19) % 1;
      const pk = pkU < 0.5
        ? { sx: hubPt.sx + (mid.sx - hubPt.sx) * pkU * 2, sy: hubPt.sy + (mid.sy - hubPt.sy) * pkU * 2 }
        : { sx: mid.sx + (end.sx - mid.sx) * (pkU - 0.5) * 2, sy: mid.sy + (end.sy - mid.sy) * (pkU - 0.5) * 2 };
      ctx.fillStyle = "#38bdf8"; ctx.beginPath(); ctx.arc(pk.sx, pk.sy, 2.2, 0, Math.PI * 2); ctx.fill();
    }
    diamond(ctx, hubPt.sx, hubPt.sy, 44, 22, "rgba(14,165,233,0.14)", "#38bdf8", 1.4);
    diamond(ctx, hubPt.sx, hubPt.sy, 22, 11, "rgba(52,211,153,0.16)", "#34d399", 1.2);
  } else {
    ctx.save(); ctx.setLineDash([4, 5]);
    ctx.strokeStyle = day ? "rgba(2,132,199,0.22)" : "rgba(56,189,248,0.18)"; ctx.lineWidth = 1.3;
    for (const st of STATIONS) {
      const sp = hdPt(st.gx, st.gy, 0.5);
      ctx.beginPath(); ctx.moveTo(hubPt.sx, hubPt.sy); ctx.lineTo(sp.sx, sp.sy); ctx.stroke();
    }
    ctx.restore();
    diamond(ctx, hubPt.sx, hubPt.sy, 44, 22, day ? "rgba(203,213,225,0.52)" : "rgba(30,41,59,0.72)", day ? "#94a3b8" : "#334155", 1.2);
    diamond(ctx, hubPt.sx, hubPt.sy, 24, 12, day ? "rgba(2,132,199,0.10)" : "rgba(56,189,248,0.14)", day ? "#0284c7" : "#38bdf8", 1);
  }

  // Wall AO Crease & Stuck Quarantine Glow
  ctx.strokeStyle = day ? "rgba(15,23,42,0.13)" : "rgba(0,0,0,0.50)"; ctx.lineWidth = 4;
  ctx.beginPath(); ctx.moveTo(leftC.sx, leftC.sy); ctx.lineTo(backC.sx, backC.sy); ctx.lineTo(rightC.sx, rightC.sy); ctx.stroke();
  if (alarmBlink) {
    const alarmSt = getStationDef("stuck_alarm");
    const ap = hdPt(alarmSt.gx, alarmSt.gy);
    const rad = ctx.createRadialGradient(ap.sx, ap.sy, 4, ap.sx, ap.sy, 108);
    rad.addColorStop(0, "rgba(244, 63, 94, 0.44)"); rad.addColorStop(1, "rgba(244, 63, 94, 0)");
    ctx.fillStyle = rad; ctx.fillRect(ap.sx - 110, ap.sy - 64, 220, 128);
  }
}

function drawCornerDecor(ctx: CanvasRenderingContext2D, wTheme: WorkshopThemeId, gx: number, gy: number, day: boolean, tick: number): void {
  if (wTheme === "cyber") {
    prism(ctx, gx, gy, 0.42, 0.42, 34, "#1e293b", "#0f172a", "#070b14", "#38bdf8");
    const t = hdPt(gx, gy, 34);
    ctx.fillStyle = tick % 4 < 2 ? "#38bdf8" : "#34d399";
    ctx.beginPath(); ctx.arc(t.sx, t.sy - 5, 3.2, 0, Math.PI * 2); ctx.fill();
  } else if (wTheme === "island") {
    const p = hdPt(gx, gy, 0);
    prism(ctx, gx, gy, 0.22, 0.22, 13, "#78350f", "#5c3419", "#3d281c");
    for (const [dx, dy, r, c] of [[-9, -22, 12, "#15803d"], [9, -21, 11, "#15803d"], [0, -30, 15, "#22c55e"], [-3, -34, 8, "#4ade80"]] as const) {
      ctx.fillStyle = c; ctx.beginPath(); ctx.arc(p.sx + dx, p.sy + dy, r, 0, Math.PI * 2); ctx.fill();
    }
  } else {
    prism(
      ctx, gx, gy, 0.42, 0.42, 13,
      wTheme === "skyship" ? "#eab308" : (day ? "#f8fafc" : "#334155"),
      wTheme === "skyship" ? "#b45309" : (day ? "#cbd5e1" : "#1e293b"),
      wTheme === "skyship" ? "#78350f" : (day ? "#94a3b8" : "#0f172a"),
    );
    const t = hdPt(gx, gy, 13), sw = Math.sin(tick * 0.25 + gx) * 1.4;
    for (const [dx, dy, rot, col] of [[-9, -9, -0.5, "#15803d"], [9, -8, 0.5, "#16a34a"], [-3, -16, -0.2, "#22c55e"], [4, -15, 0.25, "#34d399"]] as const) {
      ctx.fillStyle = col; ctx.beginPath(); ctx.ellipse(t.sx + dx + sw, t.sy + dy, 6, 3.5, rot, 0, Math.PI * 2); ctx.fill();
    }
  }
}

function drawStation(
  ctx: CanvasRenderingContext2D,
  wTheme: WorkshopThemeId,
  st: StationDef,
  tick: number,
  day: boolean,
  stuckActive: boolean,
  isSelected: boolean,
  isHovered: boolean,
  hasTesting: boolean,
  hasReady: boolean,
): void {
  const mat = hdPt(st.gx, st.gy, 0);
  if (st.clickable) {
    const isAlarm = st.id === "stuck_alarm";
    const strokeCol = isSelected
      ? "#38bdf8"
      : isHovered
        ? "#f59e0b"
        : isAlarm && stuckActive
          ? "rgba(244,63,94,0.68)"
          : wTheme === "island"
            ? "rgba(180,148,95,0.45)"
            : "rgba(148,163,184,0.22)";
    const fillCol = isSelected
      ? "rgba(56,189,248,0.14)"
      : isAlarm && stuckActive
        ? "rgba(244,63,94,0.12)"
        : null;
    diamond(ctx, mat.sx, mat.sy, isAlarm ? 36 : 42, isAlarm ? 18 : 21, fillCol, strokeCol, isSelected || isHovered || (isAlarm && stuckActive) ? 2 : 1);
  }

  const drawCoords = getPropDrawCoords(st);
  const px = drawCoords.gx;
  const py = drawCoords.gy;
  const { sx: x, sy: y } = hdPt(px, py, 0);
  const phase = tick * 0.22;

  if (wTheme === "island") {
    switch (st.id) {
      case "inbox_bench":
        prism(ctx, px, py, 0.82, 0.64, 20, "#faf3e0", "#e6d8be", "#c9b898", "#5c3419");
        prism(ctx, px, py, 0.90, 0.72, 9, "#d95d39", "#b91c1c", "#7f1d1d", "#3d281c", 20);
        rrect(ctx, x + 20, y - 13, 9, 9, 2.5); ctx.fillStyle = "#ef4444"; ctx.fill();
        return;
      case "work_terminal":
        prism(ctx, px, py, 0.92, 0.66, 19, "#faf3e0", "#d4b483", "#a67c52", "#5c3419");
        prism(ctx, px, py, 0.98, 0.72, 8, "#d97706", "#b45309", "#78350f", "#3d281c", 19);
        rrect(ctx, x + 11, y - 40, 7, 15, 1.5); ctx.fillStyle = "#b91c1c"; ctx.fill();
        ctx.fillStyle = "rgba(255,255,255,0.55)"; ctx.beginPath(); ctx.arc(x + 14.5, y - 45 - (tick % 8) * 1.4, 3.6, 0, Math.PI * 2); ctx.fill();
        rrect(ctx, x - 17, y - 21, 22, 11, 2); ctx.fillStyle = "#083344"; ctx.fill();
        ctx.fillStyle = "#34d399"; ctx.fillRect(x - 13, y - 17, 11, 2);
        return;
      case "test_rig": {
        prism(ctx, px, py, 0.90, 0.90, 9, "#cbd5e1", "#94a3b8", "#64748b", "#475569");
        ctx.fillStyle = "#38bdf8"; ctx.beginPath(); ctx.ellipse(x, y - 11, 21, 9.5, 0, 0, Math.PI * 2); ctx.fill();
        const bob = Math.sin(phase) * 2.4;
        ctx.fillStyle = hasTesting ? "#34d399" : "#a7f3d0"; ctx.strokeStyle = "#047857"; ctx.lineWidth = 1.4;
        ctx.beginPath(); ctx.moveTo(x, y - 46 + bob); ctx.lineTo(x + 8.5, y - 27 + bob); ctx.lineTo(x, y - 15 + bob); ctx.lineTo(x - 8.5, y - 27 + bob); ctx.closePath(); ctx.fill(); ctx.stroke();
        return;
      }
      case "judge_desk":
        prism(ctx, px, py, 0.84, 0.64, 11, "#f1f5f9", "#cbd5e1", "#94a3b8", "#475569");
        for (const cxOff of [-14, -5, 5, 14]) { ctx.fillStyle = "#f8fafc"; ctx.fillRect(x + cxOff - 1.8, y - 34, 3.6, 23); }
        ctx.fillStyle = "#6d28d9"; ctx.strokeStyle = "#2e1065"; ctx.lineWidth = 1.2;
        ctx.beginPath(); ctx.moveTo(x - 20, y - 34); ctx.lineTo(x, y - 45); ctx.lineTo(x + 20, y - 34); ctx.closePath(); ctx.fill(); ctx.stroke();
        drawScales(ctx, x, y - 13, Math.sin(phase * 0.8) * 2.5, "rgba(251,191,36,0.75)", "#fde047");
        return;
      case "ready_shelf":
        prism(ctx, px, py, 0.84, 0.58, 9, "#a16207", "#78350f", "#5c3419", "#3d281c");
        for (const [ox, oy] of [[-12, -21], [2, -21], [-4, -31]] as const) {
          rrect(ctx, x + ox, y + oy, 12, 10, 2); ctx.fillStyle = hasReady ? "#34d399" : "#10b981"; ctx.fill();
        }
        return;
      case "waiting_couch":
        prism(ctx, px, py, 0.88, 0.72, 2, day ? "#e7dccb" : "#1c273b", day ? "#cbb99e" : "#141d2e", day ? "#b8a386" : "#0e1524", day ? "#94a3b8" : "#2dd4bf");
        return;
      case "stuck_alarm": {
        prism(ctx, px, py, 0.58, 0.58, 8, "#cbd5e1", "#94a3b8", "#64748b", "#475569");
        ctx.save();
        ctx.beginPath(); ctx.moveTo(x - 10, y - 8); ctx.lineTo(x - 6.5, y - 46); ctx.lineTo(x + 6.5, y - 46); ctx.lineTo(x + 10, y - 8); ctx.closePath();
        ctx.clip();
        ctx.fillStyle = "#fafaf9"; ctx.fillRect(x - 12, y - 48, 24, 42);
        ctx.fillStyle = "#ef4444"; ctx.fillRect(x - 12, y - 36, 24, 9); ctx.fillRect(x - 12, y - 17, 24, 8);
        ctx.restore();
        const lit = stuckActive && tick % 4 < 2;
        rrect(ctx, x - 6.5, y - 53, 13, 7.5, 3); ctx.fillStyle = lit ? "#f43f5e" : "#fde047"; ctx.fill();
        if (lit) {
          const halo = ctx.createRadialGradient(x, y - 49, 2, x, y - 49, 26);
          halo.addColorStop(0, "rgba(255,255,255,0.9)"); halo.addColorStop(0.4, "rgba(244,63,94,0.6)"); halo.addColorStop(1, "rgba(0,0,0,0)");
          ctx.fillStyle = halo; ctx.beginPath(); ctx.arc(x, y - 49, 26, 0, Math.PI * 2); ctx.fill();
        }
        return;
      }
    }
  }

  const isSky = wTheme === "skyship", isCyb = wTheme === "cyber";
  switch (st.id) {
    case "inbox_bench": {
      const c = isSky ? ["#8c5838", "#6e3f25", "#4d2a1b"] : isCyb ? ["#1e293b", "#0f172a", "#070b14"] : [day ? "#e2e8f0" : "#334155", day ? "#94a3b8" : "#1e293b", day ? "#64748b" : "#0f172a"];
      prism(ctx, px, py, 0.76, 0.60, 15, c[0], c[1], c[2], isCyb ? "#38bdf8" : null);
      rrect(ctx, x - 8.5, y - 45, 17, 30, 5.5); ctx.fillStyle = "rgba(56,189,248,0.24)"; ctx.fill();
      ctx.strokeStyle = isSky ? "#eab308" : "#38bdf8"; ctx.lineWidth = 1.4; ctx.stroke();
      rrect(ctx, x - 4.5, y - 34 + Math.sin(phase) * 2.5, 9, 6.5, 2); ctx.fillStyle = "#fef3c7"; ctx.fill();
      return;
    }
    case "work_terminal": {
      const c = isSky ? ["#9c623d", "#6e3f25", "#3d2115"] : isCyb ? ["#1e293b", "#0f172a", "#070b14"] : [day ? "#dfc3a4" : "#9c6b49", day ? "#b59272" : "#6e472f", day ? "#334155" : "#161e2e"];
      prism(ctx, px, py, 0.92, 0.64, 16, c[0], c[1], c[2], isCyb ? "#f59e0b" : null);
      ctx.fillStyle = "#0f172a"; ctx.fillRect(x - 3, y - 24, 6, 8);
      rrect(ctx, x - 24, y - 42, 30, 19, 3); ctx.fillStyle = "#071321"; ctx.fill(); ctx.strokeStyle = isSky ? "#eab308" : "#38bdf8"; ctx.lineWidth = 1.2; ctx.stroke();
      rrect(ctx, x + 8, y - 44, 14, 21, 2.5); ctx.fillStyle = "#081c24"; ctx.fill(); ctx.stroke();
      const sc = tick % 5;
      for (let r = 0; r < 4; r++) {
        ctx.fillStyle = ["#38bdf8", "#34d399", "#fbbf24", "#c4b5fd"][(r + sc) % 4];
        ctx.fillRect(x - 20, y - 37 + r * 3.3, 10 + ((r * 5 + sc * 3) % 12), 1.7);
      }
      return;
    }
    case "test_rig": {
      const c = isSky ? ["#78350f", "#573420", "#3d2115"] : isCyb ? ["#1e293b", "#0f172a", "#070b14"] : [day ? "#64748b" : "#334155", day ? "#475569" : "#1e293b", day ? "#334155" : "#0f172a"];
      prism(ctx, px, py, 0.86, 0.86, 13, c[0], c[1], c[2], isCyb ? "#34d399" : null);
      const grad = ctx.createLinearGradient(x - 19, y - 51, x + 19, y - 13);
      grad.addColorStop(0, "rgba(56,189,248,0.28)"); grad.addColorStop(0.5, "rgba(52,211,153,0.16)"); grad.addColorStop(1, "rgba(56,189,248,0.28)");
      rrect(ctx, x - 19, y - 50, 38, 37, 11); ctx.fillStyle = grad; ctx.fill();
      ctx.strokeStyle = "rgba(125,211,252,0.75)"; ctx.lineWidth = 1.3; ctx.stroke();
      ctx.save(); ctx.translate(x, y - 31);
      ctx.strokeStyle = "#fbbf24"; ctx.lineWidth = 1.7;
      ctx.beginPath(); ctx.ellipse(0, 0, 13, 5, Math.sin(phase * 0.9) * 0.45, 0, Math.PI * 2); ctx.stroke();
      ctx.strokeStyle = isSky ? "#34d399" : "#38bdf8"; ctx.lineWidth = 1.4;
      ctx.beginPath(); ctx.ellipse(0, 0, 9.5, 4, Math.cos(-phase * 1.1) * 0.55, 0, Math.PI * 2); ctx.stroke();
      ctx.fillStyle = hasTesting ? "#34d399" : "#38bdf8"; ctx.beginPath(); ctx.arc(0, 0, 3.8, 0, Math.PI * 2); ctx.fill();
      ctx.restore();
      return;
    }
    case "judge_desk": {
      const c = isSky ? ["#581c87", "#4c2870", "#2e1065"] : isCyb ? ["#312e81", "#1e1b4b", "#0f172a"] : [day ? "#8b5cf6" : "#6d28d9", day ? "#7c3aed" : "#4c1d95", day ? "#5b21b6" : "#2e1065"];
      prism(ctx, px, py, 0.80, 0.62, 16, c[0], c[1], c[2], isCyb ? "#a78bfa" : "#eab308");
      drawScales(ctx, x, y - 16, Math.sin(phase * 0.7) * 2.5, "rgba(251,191,36,0.72)", "#fbbf24");
      return;
    }
    case "ready_shelf": {
      const c = isCyb ? ["#065f46", "#064e3b", "#022c22"] : ["#10b981", "#059669", "#047857"];
      prism(ctx, px, py, 0.86, 0.58, 9, c[0], c[1], c[2], isCyb ? "#2dd4bf" : null);
      ctx.fillStyle = isSky ? "#78350f" : "#0f172a";
      ctx.fillRect(x - 22, y - 47, 3.2, 39); ctx.fillRect(x + 18.8, y - 47, 3.2, 39);
      ctx.fillRect(x - 22, y - 28, 44, 2.8); ctx.fillRect(x - 22, y - 45, 44, 2.8);
      for (const [ox, oy, col] of [[-16, -24, "#f59e0b"], [2, -24, "#10b981"], [-13, -41, hasReady ? "#34d399" : "#10b981"]] as const) {
        rrect(ctx, x + ox, y + oy, 13, 10, 2); ctx.fillStyle = col; ctx.fill();
        ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 1.3;
        ctx.beginPath(); ctx.moveTo(x + ox + 3.5, y + oy + 5); ctx.lineTo(x + ox + 6, y + oy + 7.5); ctx.lineTo(x + ox + 9.5, y + oy + 3); ctx.stroke();
      }
      return;
    }
    case "waiting_couch": {
      const topC = isSky ? "#7c4c30" : isCyb ? "#132036" : (day ? "#dfd4c3" : "#1a2234");
      const sideL = isSky ? "#5c3419" : isCyb ? "#0c1628" : (day ? "#c4b6a2" : "#121827");
      const sideR = isSky ? "#422411" : isCyb ? "#080f1d" : (day ? "#ab9b85" : "#0c111d");
      prism(ctx, px, py, 0.90, 0.74, 2, topC, sideL, sideR, isCyb ? "rgba(56,189,248,0.35)" : null);
      return;
    }
    case "stuck_alarm": {
      prism(ctx, px, py, 0.58, 0.58, 8, stuckActive ? "#fbbf24" : "#475569", "#334155", "#1e293b", isCyb ? "#f43f5e" : null);
      ctx.fillStyle = "#64748b"; ctx.fillRect(x - 2.2, y - 38, 4.4, 30);
      const lit = stuckActive && tick % 4 < 2;
      rrect(ctx, x - 7.5, y - 47, 15, 10, 4.5); ctx.fillStyle = stuckActive ? "#f43f5e" : "#475569"; ctx.fill();
      if (lit) {
        const halo = ctx.createRadialGradient(x, y - 42, 2, x, y - 42, 28);
        halo.addColorStop(0, "rgba(255,255,255,0.92)"); halo.addColorStop(0.35, "rgba(244,63,94,0.65)"); halo.addColorStop(1, "rgba(0,0,0,0)");
        ctx.fillStyle = halo; ctx.beginPath(); ctx.arc(x, y - 42, 28, 0, Math.PI * 2); ctx.fill();
      }
    }
  }
}

function drawOledEyes(
  ctx: CanvasRenderingContext2D,
  vx: number,
  vy: number,
  mood: "normal" | "code" | "stuck" | "happy",
  blink: boolean,
  eyeCol: string,
  tick: number,
  cx: number,
  ySweat: number,
): void {
  if (mood === "stuck") {
    ctx.strokeStyle = "#fb7185"; ctx.lineWidth = 2; ctx.lineCap = "round";
    for (const ex of [cx - 4.4, cx + 4.4]) {
      ctx.beginPath(); ctx.moveTo(ex - 2.1, vy - 2.1); ctx.lineTo(ex + 2.1, vy + 2.1); ctx.moveTo(ex + 2.1, vy - 2.1); ctx.lineTo(ex - 2.1, vy + 2.1); ctx.stroke();
    }
    ctx.fillStyle = "#38bdf8"; ctx.beginPath(); ctx.arc(cx + 11.8, ySweat + ((tick * 1.4) % 7), 2.1, 0, Math.PI * 2); ctx.fill();
  } else if (mood === "happy") {
    ctx.strokeStyle = "#34d399"; ctx.lineWidth = 2; ctx.lineCap = "round";
    for (const ex of [vx - 4.3, vx + 4.3]) { ctx.beginPath(); ctx.arc(ex, vy + 1.3, 2.6, Math.PI * 1.12, Math.PI * 1.88); ctx.stroke(); }
  } else if (mood === "code") {
    ctx.strokeStyle = "#fde047"; ctx.lineWidth = 1.9; ctx.lineCap = "round"; ctx.lineJoin = "round";
    ctx.beginPath(); ctx.moveTo(vx - 6.2, vy - 2); ctx.lineTo(vx - 2.9, vy); ctx.lineTo(vx - 6.2, vy + 2);
    ctx.moveTo(vx + 6.2, vy - 2); ctx.lineTo(vx + 2.9, vy); ctx.lineTo(vx + 6.2, vy + 2); ctx.stroke();
  } else if (blink) {
    ctx.fillStyle = eyeCol;
    rrect(ctx, vx - 6.4, vy - 0.6, 4.2, 1.4, 0.7); ctx.fill();
    rrect(ctx, vx + 2.2, vy - 0.6, 4.2, 1.4, 0.7); ctx.fill();
  } else {
    ctx.fillStyle = eyeCol;
    rrect(ctx, vx - 6.3, vy - 2.6, 4.1, 5, 1.8); ctx.fill();
    rrect(ctx, vx + 2.2, vy - 2.6, 4.1, 5, 1.8); ctx.fill();
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(vx - 5.3, vy - 1.7, 1.3, 1.3); ctx.fillRect(vx + 3.1, vy - 1.7, 1.3, 1.3);
  }
}

function drawWorkerProp(ctx: CanvasRenderingContext2D, station: WorkshopWorkerState["station"], isStuck: boolean, cx: number, py: number, flip: boolean): void {
  if (isStuck) return;
  const px = cx + (flip ? -14 : 14);
  if (station === "inbox_bench") {
    rrect(ctx, px - 5.5, py - 4, 11, 8, 2); ctx.fillStyle = "#fef3c7"; ctx.fill();
    ctx.fillStyle = "#ef4444"; ctx.beginPath(); ctx.arc(px, py + 0.5, 1.8, 0, Math.PI * 2); ctx.fill();
  } else if (station === "test_rig") {
    rrect(ctx, px - 4, py - 4, 8, 8, 2.8); ctx.fillStyle = "#22d3ee"; ctx.fill();
  } else if (station === "judge_desk") {
    rrect(ctx, px - 5, py - 3.5, 10, 7.5, 2.2); ctx.fillStyle = "#fbbf24"; ctx.fill();
  } else if (station === "ready_shelf") {
    rrect(ctx, px - 6, py - 5.5, 12, 10, 2.2); ctx.fillStyle = "#10b981"; ctx.fill();
    ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 1.4;
    ctx.beginPath(); ctx.moveTo(px - 2.2, py - 0.4); ctx.lineTo(px - 0.3, py + 1.6); ctx.lineTo(px + 2.8, py - 2); ctx.stroke();
  } else if (station === "waiting_couch") {
    rrect(ctx, px - 3.2, py - 2.8, 6.4, 6, 1.6); ctx.fillStyle = "#ffffff"; ctx.fill();
  }
}

function drawWorkerUnit(
  ctx: CanvasRenderingContext2D,
  wTheme: WorkshopThemeId,
  w: WorkshopWorkerState,
  tick: number,
  isSelected: boolean,
  isHovered: boolean,
): void {
  const { sx: cx, sy: footY } = hdPt(Math.min(FLOOR_MAX, w.x), Math.min(FLOOR_MAX, w.y), 0);
  const prof = resolveBotAppearance(w);
  const walking = w.walkProgress < 1;
  const isStuck = w.stage === "stuck" || w.status.toUpperCase() === "STUCK" || Boolean(w.blockedReason);
  const mood: "normal" | "code" | "stuck" | "happy" = isStuck
    ? "stuck"
    : w.station === "work_terminal" || w.station === "test_rig"
      ? "code"
      : w.station === "ready_shelf"
        ? "happy"
        : "normal";
  const gaze = w.facingLeft ? -1 : 1;
  const bob = walking ? Math.abs(Math.sin(w.walkProgress * Math.PI * 6)) * 4.5 : (w.walkFrame ? 1.4 : 0);
  const blink = (tick + w.id.length * 7) % 38 === 37;

  // Pulsing red halo for STUCK bots stationed at Alert
  if (isStuck) {
    const pulse = 0.55 + 0.35 * Math.sin(tick * 0.55);
    const halo = ctx.createRadialGradient(cx, footY - 12, 3, cx, footY - 12, 26);
    halo.addColorStop(0, `rgba(244, 63, 94, ${(0.42 * pulse).toFixed(2)})`);
    halo.addColorStop(1, "rgba(244, 63, 94, 0)");
    ctx.fillStyle = halo;
    ctx.beginPath();
    ctx.arc(cx, footY - 12, 26, 0, Math.PI * 2);
    ctx.fill();
    diamond(ctx, cx, footY, 21, 10, "rgba(244, 63, 94, 0.16)", "#f43f5e", 1.8);
  }

  if (wTheme === "cyber") {
    const hover = Math.sin(tick * 0.45 + w.id.length) * 2.2 + bob * 0.5;
    const y = footY - 8 - hover;
    diamond(ctx, cx, footY, isSelected ? 22 : 17, isSelected ? 10 : 7.5, isSelected ? "rgba(56,189,248,0.22)" : "rgba(0,0,0,0.34)", isSelected || isHovered ? prof.accent : prof.accentDark, isSelected ? 2 : 1.1);
    for (const tx of [-4.5, 4.5]) {
      ctx.fillStyle = prof.accent;
      ctx.beginPath(); ctx.moveTo(cx + tx - 2.4, y - 1); ctx.lineTo(cx + tx + 2.4, y - 1); ctx.lineTo(cx + tx, y + 6 + (walking ? 2.5 : 0)); ctx.closePath(); ctx.fill();
    }
    rrect(ctx, cx - 14.5, y - 22, 3.8, 11, 1.8); ctx.fillStyle = prof.accentDark; ctx.fill();
    rrect(ctx, cx + 10.7, y - 22, 3.8, 11, 1.8); ctx.fill();
    const cg = ctx.createLinearGradient(cx - 11, y - 34, cx + 11, y - 2);
    cg.addColorStop(0, "#334155"); cg.addColorStop(1, "#0f172a");
    ctx.fillStyle = cg; ctx.strokeStyle = prof.accent; ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(cx - 8.5, y - 33); ctx.lineTo(cx + 8.5, y - 33); ctx.lineTo(cx + 12, y - 24);
    ctx.lineTo(cx + 10, y - 6); ctx.lineTo(cx + 5, y); ctx.lineTo(cx - 5, y);
    ctx.lineTo(cx - 10, y - 6); ctx.lineTo(cx - 12, y - 24); ctx.closePath(); ctx.fill(); ctx.stroke();

    rrect(ctx, cx - 4.5, y - 36, 9, 3.2, 1.4); ctx.fillStyle = prof.accent; ctx.fill();
    if (prof.gear === "dish") {
      ctx.strokeStyle = prof.accent; ctx.lineWidth = 1.3; ctx.beginPath(); ctx.moveTo(cx + 4, y - 36); ctx.lineTo(cx + 7.5, y - 42); ctx.stroke();
      ctx.beginPath(); ctx.arc(cx + 7.5, y - 43, 2.3, 0, Math.PI * 2); ctx.fill();
    } else if (prof.gear === "lamp") {
      rrect(ctx, cx - 6, y - 39.2, 12, 3.6, 1.8); ctx.fillStyle = prof.accent; ctx.fill();
      ctx.fillStyle = "#fef9c3"; ctx.beginPath(); ctx.arc(cx, y - 37.4, 1.9, 0, Math.PI * 2); ctx.fill();
    } else if (prof.gear === "halo") {
      ctx.strokeStyle = "#fbbf24"; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.ellipse(cx, y - 41, 8, 2.2, 0, 0, Math.PI * 2); ctx.stroke();
    } else if (prof.gear === "coils") {
      for (const dx of [-4.5, 4.5]) { ctx.fillStyle = prof.accent; ctx.beginPath(); ctx.arc(cx + dx, y - 39, 1.9, 0, Math.PI * 2); ctx.fill(); }
    } else {
      ctx.fillStyle = prof.accent;
      ctx.beginPath(); ctx.moveTo(cx - 2.6, y - 36); ctx.lineTo(cx + (w.facingLeft ? 4.5 : -4.5), y - 42.5); ctx.lineTo(cx + 3, y - 36); ctx.closePath(); ctx.fill();
    }
    rrect(ctx, cx - 9.2, y - 28.5, 18.4, 10.5, 4.2); ctx.fillStyle = "#030712"; ctx.fill();
    drawOledEyes(ctx, cx + gaze * 1.3, y - 23.2, mood, blink, prof.eyeCol, tick, cx, y - 29);
    drawWorkerProp(ctx, w.station, isStuck, cx, y - 12, w.facingLeft);
    return;
  }

  // Pearl-Ceramic & Anodized Mini-Automaton (Studio, Skyship, Island)
  const y = footY - bob;
  if (isSelected || isHovered) diamond(ctx, cx, footY, 22, 11, isSelected ? "rgba(56,189,248,0.22)" : "rgba(255,255,255,0.12)", isHovered ? "#f59e0b" : prof.accent, isSelected ? 2 : 1.3);
  ctx.fillStyle = "rgba(0,0,0,0.34)"; ctx.beginPath(); ctx.ellipse(cx, footY, 11.5, 5, 0, 0, Math.PI * 2); ctx.fill();

  const stride = walking ? Math.sin(w.walkProgress * Math.PI * 12) * 3.2 : 0;
  ctx.fillStyle = "#1e293b";
  rrect(ctx, cx - 7.5, y - 5.5 + stride * 0.5, 5.5, 5.5, 2.2); ctx.fill();
  rrect(ctx, cx + 2, y - 5.5 - stride * 0.5, 5.5, 5.5, 2.2); ctx.fill();

  const tg = ctx.createLinearGradient(cx - 11, y - 20, cx + 11, y - 5);
  tg.addColorStop(0, "#ffffff"); tg.addColorStop(0.65, "#e2e8f0"); tg.addColorStop(1, "#94a3b8");
  rrect(ctx, cx - 10.8, y - 19.5, 21.6, 14.5, 6.5); ctx.fillStyle = tg; ctx.fill();
  ctx.strokeStyle = wTheme === "skyship" ? "#451a03" : "#1e293b"; ctx.lineWidth = 1.2; ctx.stroke();
  rrect(ctx, cx - 11.5, y - 19.5, 23, 4.8, 2.4); ctx.fillStyle = prof.accent; ctx.fill();

  const hg = ctx.createLinearGradient(cx - 13, y - 39, cx + 13, y - 19);
  hg.addColorStop(0, "#ffffff"); hg.addColorStop(0.7, "#f1f5f9"); hg.addColorStop(1, "#cbd5e1");
  rrect(ctx, cx - 13, y - 38, 26, 19.5, 9); ctx.fillStyle = hg; ctx.fill(); ctx.stroke();

  if (prof.gear === "dish") {
    ctx.strokeStyle = "#475569"; ctx.lineWidth = 1.4; ctx.beginPath(); ctx.moveTo(cx + 4.5, y - 38); ctx.lineTo(cx + 7.5, y - 44); ctx.stroke();
    ctx.fillStyle = prof.accent; ctx.beginPath(); ctx.ellipse(cx + 8.5, y - 45, 5, 2.6, -0.45, 0, Math.PI * 2); ctx.fill();
  } else if (prof.gear === "lamp") {
    rrect(ctx, cx - 7.5, y - 41.5, 15, 4.4, 2.2); ctx.fillStyle = prof.accent; ctx.fill();
    ctx.fillStyle = "#fef9c3"; ctx.beginPath(); ctx.arc(cx, y - 39.3, 2.2, 0, Math.PI * 2); ctx.fill();
  } else if (prof.gear === "coils") {
    for (const dx of [-5.5, 5.5]) {
      ctx.strokeStyle = "#475569"; ctx.lineWidth = 1.3; ctx.beginPath(); ctx.moveTo(cx + dx, y - 38); ctx.lineTo(cx + dx, y - 43.5); ctx.stroke();
      ctx.fillStyle = prof.accent; ctx.beginPath(); ctx.arc(cx + dx, y - 44, 2.3, 0, Math.PI * 2); ctx.fill();
    }
  } else if (prof.gear === "halo") {
    ctx.strokeStyle = "#fbbf24"; ctx.lineWidth = 1.9; ctx.beginPath(); ctx.ellipse(cx, y - 43.5, 9, 2.6, 0, 0, Math.PI * 2); ctx.stroke();
  } else {
    ctx.fillStyle = prof.accent;
    ctx.beginPath(); ctx.moveTo(cx - 3, y - 38); ctx.lineTo(cx + (w.facingLeft ? 5 : -5), y - 45); ctx.lineTo(cx + 3.5, y - 38); ctx.closePath(); ctx.fill();
  }

  rrect(ctx, cx - 9.8, y - 33.8, 19.6, 11.4, 5.2); ctx.fillStyle = "#080c16"; ctx.fill();
  rrect(ctx, cx - 8, y - 32.8, 16, 2.5, 1.2); ctx.fillStyle = "rgba(255,255,255,0.10)"; ctx.fill();
  drawOledEyes(ctx, cx + gaze * 1.3, y - 28.2, mood, blink, prof.eyeCol, tick, cx, y - 33);
  drawWorkerProp(ctx, w.station, isStuck, cx, y - 14, w.facingLeft);
}

function strokeEdge(
  ctx: CanvasRenderingContext2D,
  a: { sx: number; sy: number },
  b: { sx: number; sy: number },
  col: string,
  lw = 0.85,
): void {
  ctx.beginPath();
  ctx.moveTo(a.sx, a.sy);
  ctx.lineTo(b.sx, b.sy);
  ctx.strokeStyle = col;
  ctx.lineWidth = lw;
  ctx.stroke();
}

function drawWallSliceBox(
  ctx: CanvasRenderingContext2D,
  cx: number,
  cy: number,
  wx: number,
  wy: number,
  z0: number,
  h: number,
  isX: boolean,
  showStart: boolean,
  showEnd: boolean,
  topCol: string,
  leftCol: string,
  rightCol: string,
  edgeStroke: string | null,
): void {
  const p00 = hdPt(cx - wx * 0.5, gyMin(cy, wy), z0);
  const p10 = hdPt(cx + wx * 0.5, gyMin(cy, wy), z0);
  const p11 = hdPt(cx + wx * 0.5, cy + wy * 0.5, z0);
  const p01 = hdPt(cx - wx * 0.5, cy + wy * 0.5, z0);
  const t00 = { sx: p00.sx, sy: p00.sy - h };
  const t10 = { sx: p10.sx, sy: p10.sy - h };
  const t11 = { sx: p11.sx, sy: p11.sy - h };
  const t01 = { sx: p01.sx, sy: p01.sy - h };

  if (isX) {
    if (showEnd) quad(ctx, t01, t11, p11, p01, leftCol, null);
    quad(ctx, t11, t10, p10, p11, rightCol, null);
  } else {
    quad(ctx, t01, t11, p11, p01, leftCol, null);
    if (showEnd) quad(ctx, t11, t10, p10, p11, rightCol, null);
  }
  quad(ctx, t00, t10, t11, t01, topCol, null);

  if (edgeStroke) {
    if (isX) {
      strokeEdge(ctx, t00, t01, edgeStroke);
      strokeEdge(ctx, t10, t11, edgeStroke);
      if (showStart) strokeEdge(ctx, t00, t10, edgeStroke);
      if (showEnd) strokeEdge(ctx, t01, t11, edgeStroke);
    } else {
      strokeEdge(ctx, t00, t10, edgeStroke);
      strokeEdge(ctx, t01, t11, edgeStroke);
      if (showStart) strokeEdge(ctx, t00, t01, edgeStroke);
      if (showEnd) strokeEdge(ctx, t10, t11, edgeStroke);
    }
  }
}

function gyMin(cy: number, wy: number): number {
  return cy - wy * 0.5;
}

function drawOfficeWallSegment(
  ctx: CanvasRenderingContext2D,
  wTheme: WorkshopThemeId,
  day: boolean,
  seg: OfficeWallSlice,
): void {
  const cx = (seg.x1 + seg.x2) * 0.5;
  const cy = (seg.y1 + seg.y2) * 0.5;
  const isX = Math.abs(seg.x2 - seg.x1) < 0.01;
  const segLen = Math.max(0.08, isX ? Math.abs(seg.y2 - seg.y1) : Math.abs(seg.x2 - seg.x1));
  const showStart = seg.capStart ?? true;
  const showEnd = seg.capEnd ?? true;
  const solidPad = showEnd ? 0 : 0.008;
  const padCx = isX ? cx : cx + solidPad * 0.5;
  const padCy = isX ? cy + solidPad * 0.5 : cy;
  const wx = isX ? 0.07 : segLen + solidPad;
  const wy = isX ? segLen + solidPad : 0.07;
  const gwx = isX ? 0.07 * 0.72 : segLen;
  const gwy = isX ? segLen : 0.07 * 0.72;

  const isSky = wTheme === "skyship";
  const isIsl = wTheme === "island";
  const isCyb = wTheme === "cyber";
  const curbTop = isSky ? "#a16207" : isIsl ? (day ? "#d6b88d" : "#6e553b") : isCyb ? "#1e293b" : (day ? "#cbd5e1" : "#334155");
  const curbL = isSky ? "#78350f" : isIsl ? (day ? "#b59164" : "#523d28") : isCyb ? "#0f172a" : (day ? "#94a3b8" : "#1e293b");
  const curbR = isSky ? "#5c270a" : isIsl ? (day ? "#9c794e" : "#3f2e1d") : isCyb ? "#070b14" : (day ? "#64748b" : "#0f172a");
  const glassTop = isSky ? "rgba(254,240,138,0.24)" : isIsl ? "rgba(186,230,253,0.24)" : isCyb ? "rgba(56,189,248,0.24)" : (day ? "rgba(148,163,184,0.28)" : "rgba(125,211,252,0.20)");
  const glassSide = isSky ? "rgba(234,179,8,0.18)" : isIsl ? "rgba(125,211,252,0.18)" : isCyb ? "rgba(14,165,233,0.18)" : (day ? "rgba(100,116,139,0.20)" : "rgba(56,189,248,0.14)");
  const glassStroke = isSky ? "rgba(234,179,8,0.55)" : isIsl ? "rgba(125,211,252,0.45)" : isCyb ? "rgba(34,211,238,0.55)" : (day ? "rgba(100,116,139,0.45)" : "rgba(148,163,184,0.42)");

  // Low sill + flush frosted cutaway glass (no internal septa/seams) + longitudinal top rail
  drawWallSliceBox(ctx, padCx, padCy, wx, wy, 0, 9, isX, showStart, showEnd, curbTop, curbL, curbR, isCyb ? "#38bdf8" : null);
  drawWallSliceBox(ctx, cx, cy, gwx, gwy, 9, 15, isX, showStart, showEnd, glassTop, glassSide, glassSide, null);
  drawWallSliceBox(ctx, padCx, padCy, wx, wy, 24, 3, isX, showStart, showEnd, curbTop, curbL, curbR, glassStroke);
}

function drawBotHomeDesk(
  ctx: CanvasRenderingContext2D,
  wTheme: WorkshopThemeId,
  day: boolean,
  desk: BotHomeDesk,
  occupied: boolean,
  tick: number,
): void {
  const dx = desk.gx - 0.14;
  const dy = desk.gy - 0.14;
  const isSky = wTheme === "skyship";
  const isIsl = wTheme === "island";
  const isCyb = wTheme === "cyber";
  const dTop = isSky ? "#b46d3d" : isIsl ? (day ? "#e0c29a" : "#7c5838") : isCyb ? "#1e293b" : (day ? "#e2e8f0" : "#475569");
  const dL = isSky ? "#7c4222" : isIsl ? (day ? "#bd9b6c" : "#5c3f26") : isCyb ? "#0f172a" : (day ? "#cbd5e1" : "#334155");
  const dR = isSky ? "#592c14" : isIsl ? (day ? "#9c7a4e" : "#452e1b") : isCyb ? "#090f1c" : (day ? "#94a3b8" : "#1e293b");
  const stroke = isCyb ? "rgba(56,189,248,0.5)" : isSky ? "#eab308" : null;

  prism(ctx, dx, dy, 0.44, 0.30, 10, dTop, dL, dR, stroke, 0);
  const topPt = hdPt(dx - 0.04, dy - 0.05, 10);
  ctx.fillStyle = "#1e293b";
  ctx.fillRect(topPt.sx - 1.5, topPt.sy - 3, 3, 3);
  rrect(ctx, topPt.sx - 8, topPt.sy - 12, 16, 9.5, 2);
  ctx.fillStyle = "#080c16";
  ctx.fill();
  ctx.strokeStyle = occupied ? "#34d399" : (isCyb ? "#38bdf8" : "#475569");
  ctx.lineWidth = 1;
  ctx.stroke();

  if (occupied) {
    const glow = (tick + desk.slot) % 6 < 3 ? "#34d399" : "#10b981";
    ctx.fillStyle = glow;
    ctx.fillRect(topPt.sx - 5.5, topPt.sy - 9.5, 11, 4.5);
  } else {
    ctx.fillStyle = "rgba(148, 163, 184, 0.25)";
    ctx.fillRect(topPt.sx - 5.5, topPt.sy - 9.5, 11, 4.5);
    ctx.fillStyle = "#f59e0b";
    ctx.fillRect(topPt.sx + 3.5, topPt.sy - 6, 2, 1.5);
  }
}

export function isWorkerDimmedBySpotlight(
  w: WorkshopWorkerState,
  state: Pick<RenderFrameState, "spotlightEnabled" | "selectedTarget" | "hoveredTarget">,
): boolean {
  if (!(state.spotlightEnabled ?? true)) return false;
  const statusUpper = (w.status || "").toUpperCase();
  const isStuck =
    w.stage === "stuck" ||
    statusUpper === "STUCK" ||
    statusUpper === "ERROR" ||
    Boolean(w.blockedReason);
  if (isStuck) return false;
  if (w.station !== "waiting_couch" || w.walkProgress < 1) return false;
  if (state.selectedTarget?.kind === "worker" && state.selectedTarget.workerId === w.id) return false;
  if (state.hoveredTarget?.kind === "worker" && state.hoveredTarget.workerId === w.id) return false;
  return true;
}

export function renderWorkshopFrame(
  ctx: CanvasRenderingContext2D,
  state: RenderFrameState,
  _spriteCache?: SpriteCache,
): void {
  const wTheme: WorkshopThemeId = state.workshopTheme ?? "studio";
  const day = state.theme === "light";
  const stuckActive =
    state.stuckCount > 0 ||
    state.workers.some(
      (w) =>
        w.stage === "stuck" ||
        w.status.toUpperCase() === "STUCK" ||
        w.status.toUpperCase() === "ERROR" ||
        Boolean(w.blockedReason),
    );

  const testingNow = state.workers.some((w) => w.station === "test_rig");
  const readyNow = state.workers.some((w) => w.station === "ready_shelf");

  drawThemeEnvironment(ctx, wTheme, day, state.idleTick, stuckActive);

  // Corner decor slots keep clear of workers, pods, and island cove ([7..8, 7..8])
  const queue: Array<{
    kind: "decor" | "prop" | "worker" | "wall" | "home_desk";
    depth: number;
    gx?: number;
    gy?: number;
    st?: StationDef;
    w?: WorkshopWorkerState;
    wallSeg?: OfficeWallSlice;
    desk?: BotHomeDesk;
    occupied?: boolean;
    dimmed?: boolean;
  }> = [
    { kind: "decor", depth: 0.55 + 7.40, gx: 0.55, gy: 7.40 },
    { kind: "decor", depth: 7.40 + 0.55, gx: 7.40, gy: 0.55 },
  ];

  for (const wallSeg of OFFICE_WALLS) {
    for (const slice of subdivideOfficeWall(wallSeg)) {
      queue.push({ kind: "wall", depth: computeOfficeWallDepth(slice), wallSeg: slice });
    }
  }

  // Dynamic home desks: enqueue ONLY desks belonging to currently visible workers (0 orphan desks).
  for (const w of state.workers) {
    const desk: BotHomeDesk = {
      slot: w.slotIndex,
      pod: podForDepartment(w.department),
      gx: w.homeDeskGx,
      gy: w.homeDeskGy,
      label: w.name,
    };
    const occupied =
      w.station === "waiting_couch" &&
      w.walkProgress >= 1 &&
      Math.hypot(w.x - w.homeDeskGx, w.y - w.homeDeskGy) < 0.25;
    const dimmed = isWorkerDimmedBySpotlight(w, state);
    queue.push({ kind: "home_desk", depth: computeHomeDeskDepth(desk), desk, occupied, dimmed });
  }

  for (const st of STATIONS) {
    const dc = getPropDrawCoords(st);
    queue.push({ kind: "prop", depth: dc.gx + dc.gy, st });
  }
  for (const w of state.workers) {
    const dimmed = isWorkerDimmedBySpotlight(w, state);
    queue.push({ kind: "worker", depth: w.x + w.y, w, dimmed });
  }
  queue.sort((a, b) => a.depth - b.depth);

  for (const item of queue) {
    if (item.kind === "decor" && item.gx !== undefined && item.gy !== undefined) {
      drawCornerDecor(ctx, wTheme, item.gx, item.gy, day, state.idleTick);
    } else if (item.kind === "wall" && item.wallSeg) {
      drawOfficeWallSegment(ctx, wTheme, day, item.wallSeg);
    } else if (item.kind === "home_desk" && item.desk) {
      if (item.dimmed) {
        ctx.save();
        ctx.globalAlpha = SPOTLIGHT_IDLE_ALPHA;
        drawBotHomeDesk(ctx, wTheme, day, item.desk, Boolean(item.occupied), state.idleTick);
        ctx.restore();
      } else {
        drawBotHomeDesk(ctx, wTheme, day, item.desk, Boolean(item.occupied), state.idleTick);
      }
    } else if (item.kind === "prop" && item.st) {
      const sel = state.selectedTarget?.kind === "station" && state.selectedTarget.station === item.st.id;
      const hov = state.hoveredTarget?.kind === "station" && state.hoveredTarget.station === item.st.id;
      drawStation(ctx, wTheme, item.st, state.idleTick, day, stuckActive, sel, hov, testingNow, readyNow);
    } else if (item.kind === "worker" && item.w) {
      const sel = state.selectedTarget?.kind === "worker" && state.selectedTarget.workerId === item.w.id;
      const hov = state.hoveredTarget?.kind === "worker" && state.hoveredTarget.workerId === item.w.id;
      if (item.dimmed) {
        ctx.save();
        ctx.globalAlpha = SPOTLIGHT_IDLE_ALPHA;
        drawWorkerUnit(ctx, wTheme, item.w, state.idleTick, sel, hov);
        ctx.restore();
      } else {
        drawWorkerUnit(ctx, wTheme, item.w, state.idleTick, sel, hov);
      }
    }
  }

  // Fallback canvas speech bubbles when caller renders without DOM overlay
  if (!state.omitBubbles) {
    ctx.font = "600 11px ui-monospace, SFMono-Regular, monospace";
    for (const w of state.workers) {
      if (!w.bubbleText) continue;
      const p = hdPt(w.x, w.y, 0);
      const tw = Math.ceil(ctx.measureText(w.bubbleText).width) + 16;
      const bx = Math.max(8, Math.min(HD_W - tw - 8, Math.round(p.sx - tw / 2)));
      const by = Math.max(8, Math.min(HD_H - 30, Math.round(p.sy - 68)));
      rrect(ctx, bx, by, tw, 22, 11);
      ctx.fillStyle = day ? "rgba(255,255,255,0.92)" : "rgba(11,16,28,0.88)";
      ctx.fill();
      ctx.strokeStyle = day ? "#cbd5e1" : "rgba(255,255,255,0.16)";
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.fillStyle = day ? "#0f172a" : "#f8fafc";
      ctx.textBaseline = "middle";
      ctx.fillText(w.bubbleText, bx + 8, by + 11.5);
    }
  }
}
