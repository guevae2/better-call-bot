import {
  GRID_SIZE,
  LOGICAL_H,
  LOGICAL_W,
  STATIONS,
  getPropDrawCoords,
  gridToScreen,
} from "./geometry.ts";
import { getPalette } from "./palettes.ts";
import { getStationWorkerCounts } from "./router.ts";
import { SPRITE_H, SPRITE_W, SpriteCache } from "./sprites.ts";
import type {
  HitTarget,
  PropId,
  StationDef,
  ThemeMode,
  WorkshopPalette,
  WorkshopWorkerState,
} from "./types.ts";

export interface RenderPassItem {
  pass: 1 | 2 | 3;
  depth: number;
  kind: "floor" | "prop" | "worker" | "bubble";
  id: string;
  prop?: StationDef;
  worker?: WorkshopWorkerState;
}

export interface RenderFrameState {
  workers: readonly WorkshopWorkerState[];
  theme: ThemeMode;
  idleTick: number;
  stuckCount: number;
  selectedTarget: HitTarget | null;
  hoveredTarget: HitTarget | null;
}

export function compareRenderItems(a: RenderPassItem, b: RenderPassItem): number {
  if (a.pass !== b.pass) return a.pass - b.pass;
  if (Math.abs(a.depth - b.depth) > 1e-6) return a.depth - b.depth;
  if (a.kind !== b.kind) {
    const rank = (k: RenderPassItem["kind"]) =>
      k === "floor" ? 0 : k === "prop" ? 1 : k === "worker" ? 2 : 3;
    return rank(a.kind) - rank(b.kind);
  }
  return a.id.localeCompare(b.id);
}

export function buildRenderPassItems(
  workers: readonly WorkshopWorkerState[],
  stations: readonly StationDef[] = STATIONS,
): RenderPassItem[] {
  const items: RenderPassItem[] = [
    { pass: 1, depth: 0, kind: "floor", id: "room-floor" },
  ];

  for (const st of stations) {
    const drawPos = getPropDrawCoords(st);
    items.push({
      pass: 2,
      depth: drawPos.gx + drawPos.gy,
      kind: "prop",
      id: st.id,
      prop: st,
    });
  }

  for (const w of workers) {
    items.push({
      pass: 2,
      depth: w.x + w.y,
      kind: "worker",
      id: w.id,
      worker: w,
    });
    if (w.bubbleText) {
      items.push({
        pass: 3,
        depth: w.x + w.y,
        kind: "bubble",
        id: `bubble:${w.id}`,
        worker: w,
      });
    }
  }

  items.sort(compareRenderItems);
  return items;
}

function drawQuad(
  ctx: CanvasRenderingContext2D,
  p1: { sx: number; sy: number },
  p2: { sx: number; sy: number },
  p3: { sx: number; sy: number },
  p4: { sx: number; sy: number },
  fill: string,
  stroke?: string,
): void {
  ctx.beginPath();
  ctx.moveTo(Math.round(p1.sx), Math.round(p1.sy));
  ctx.lineTo(Math.round(p2.sx), Math.round(p2.sy));
  ctx.lineTo(Math.round(p3.sx), Math.round(p3.sy));
  ctx.lineTo(Math.round(p4.sx), Math.round(p4.sy));
  ctx.closePath();
  ctx.fillStyle = fill;
  ctx.fill();
  if (stroke) {
    ctx.strokeStyle = stroke;
    ctx.lineWidth = 1;
    ctx.stroke();
  }
}

function drawDiamond(
  ctx: CanvasRenderingContext2D,
  cx: number,
  cy: number,
  rx: number,
  ry: number,
  stroke: string,
  fill?: string,
): void {
  ctx.beginPath();
  ctx.moveTo(Math.round(cx), Math.round(cy - ry));
  ctx.lineTo(Math.round(cx + rx), Math.round(cy));
  ctx.lineTo(Math.round(cx), Math.round(cy + ry));
  ctx.lineTo(Math.round(cx - rx), Math.round(cy));
  ctx.closePath();
  if (fill) {
    ctx.fillStyle = fill;
    ctx.fill();
  }
  ctx.strokeStyle = stroke;
  ctx.lineWidth = 1;
  ctx.stroke();
}

function renderPass1Room(
  ctx: CanvasRenderingContext2D,
  pal: WorkshopPalette,
  idleTick: number,
): void {
  ctx.fillStyle = pal.bg;
  ctx.fillRect(0, 0, LOGICAL_W, LOGICAL_H);

  const wallH = 28;
  // Left back wall (gx = 0, gy = 0..7)
  drawQuad(
    ctx,
    gridToScreen(0, 0, wallH),
    gridToScreen(0, GRID_SIZE, wallH),
    gridToScreen(0, GRID_SIZE, 0),
    gridToScreen(0, 0, 0),
    pal.wallLeft,
  );
  // Left wall baseboard & top trim
  drawQuad(
    ctx,
    gridToScreen(0, 0, 4),
    gridToScreen(0, GRID_SIZE, 4),
    gridToScreen(0, GRID_SIZE, 0),
    gridToScreen(0, 0, 0),
    pal.wallBaseboard,
  );
  drawQuad(
    ctx,
    gridToScreen(0, 0, wallH),
    gridToScreen(0, GRID_SIZE, wallH),
    gridToScreen(0, GRID_SIZE, wallH - 2),
    gridToScreen(0, 0, wallH - 2),
    pal.wallTrim,
  );

  // Window on left wall (gy = 2.0..4.5, gz = 9..23)
  drawQuad(
    ctx,
    gridToScreen(0, 2.0, 23),
    gridToScreen(0, 4.5, 23),
    gridToScreen(0, 4.5, 9),
    gridToScreen(0, 2.0, 9),
    pal.windowFrame,
  );
  drawQuad(
    ctx,
    gridToScreen(0, 2.2, 21),
    gridToScreen(0, 4.3, 21),
    gridToScreen(0, 4.3, 11),
    gridToScreen(0, 2.2, 11),
    pal.windowGlass,
  );
  // Window mullion & subtle glint
  const wmTop = gridToScreen(0, 3.25, 21);
  const wmBot = gridToScreen(0, 3.25, 11);
  ctx.strokeStyle = pal.windowFrame;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(Math.round(wmTop.sx), Math.round(wmTop.sy));
  ctx.lineTo(Math.round(wmBot.sx), Math.round(wmBot.sy));
  ctx.stroke();
  const glint = gridToScreen(0, 2.6, 18);
  ctx.fillStyle = pal.windowGlow;
  ctx.fillRect(Math.round(glint.sx) - 2, Math.round(glint.sy), 3, 2);

  // Right back wall (gy = 0, gx = 0..7)
  drawQuad(
    ctx,
    gridToScreen(0, 0, wallH),
    gridToScreen(GRID_SIZE, 0, wallH),
    gridToScreen(GRID_SIZE, 0, 0),
    gridToScreen(0, 0, 0),
    pal.wallRight,
  );
  drawQuad(
    ctx,
    gridToScreen(0, 0, 4),
    gridToScreen(GRID_SIZE, 0, 4),
    gridToScreen(GRID_SIZE, 0, 0),
    gridToScreen(0, 0, 0),
    pal.wallBaseboard,
  );
  drawQuad(
    ctx,
    gridToScreen(0, 0, wallH),
    gridToScreen(GRID_SIZE, 0, wallH),
    gridToScreen(GRID_SIZE, 0, wallH - 2),
    gridToScreen(0, 0, wallH - 2),
    pal.wallTrim,
  );

  // Blueprint poster on right wall (gx = 2.0..4.0, gz = 10..22)
  drawQuad(
    ctx,
    gridToScreen(2.0, 0, 22),
    gridToScreen(4.0, 0, 22),
    gridToScreen(4.0, 0, 10),
    gridToScreen(2.0, 0, 10),
    pal.crtDark,
    pal.wallTrim,
  );
  const bp = gridToScreen(3.0, 0, 16);
  ctx.fillStyle = pal.crt;
  ctx.fillRect(Math.round(bp.sx) - 5, Math.round(bp.sy) - 2, 10, 1);
  ctx.fillRect(Math.round(bp.sx) - 3, Math.round(bp.sy) + 1, 7, 1);

  // Corner vertical line
  const cTop = gridToScreen(0, 0, wallH);
  const cBot = gridToScreen(0, 0, 0);
  ctx.strokeStyle = pal.wallTrim;
  ctx.beginPath();
  ctx.moveTo(Math.round(cTop.sx), Math.round(cTop.sy));
  ctx.lineTo(Math.round(cBot.sx), Math.round(cBot.sy));
  ctx.stroke();

  // Floor slab thickness (extruded 6px rim along front edges gx=7 and gy=7)
  drawQuad(
    ctx,
    gridToScreen(0, GRID_SIZE, 0),
    gridToScreen(GRID_SIZE, GRID_SIZE, 0),
    gridToScreen(GRID_SIZE, GRID_SIZE, -6),
    gridToScreen(0, GRID_SIZE, -6),
    pal.floorDepth,
  );
  drawQuad(
    ctx,
    gridToScreen(GRID_SIZE, 0, 0),
    gridToScreen(GRID_SIZE, GRID_SIZE, 0),
    gridToScreen(GRID_SIZE, GRID_SIZE, -6),
    gridToScreen(GRID_SIZE, 0, -6),
    pal.floorEdge,
  );

  // 7x7 checkerboard floor tiles
  for (let gx = 0; gx < GRID_SIZE; gx++) {
    for (let gy = 0; gy < GRID_SIZE; gy++) {
      const color = (gx + gy) % 2 === 0 ? pal.floorA : pal.floorB;
      drawQuad(
        ctx,
        gridToScreen(gx, gy),
        gridToScreen(gx + 1, gy),
        gridToScreen(gx + 1, gy + 1),
        gridToScreen(gx, gy + 1),
        color,
        pal.floorEdge,
      );
    }
  }

  // Central corridor rug around (3.0, 3.0)
  drawQuad(
    ctx,
    gridToScreen(2.15, 2.15),
    gridToScreen(3.85, 2.15),
    gridToScreen(3.85, 3.85),
    gridToScreen(2.15, 3.85),
    pal.rugOuter,
    pal.rugTrim,
  );
  drawQuad(
    ctx,
    gridToScreen(2.35, 2.35),
    gridToScreen(3.65, 2.35),
    gridToScreen(3.65, 3.65),
    gridToScreen(2.35, 3.65),
    pal.rugInner,
  );
  const rugCenter = gridToScreen(3.0, 3.0);
  drawDiamond(ctx, rugCenter.sx, rugCenter.sy, 6, 3, pal.rugTrim);

  // Station floor mats
  for (const st of STATIONS) {
    const pos = gridToScreen(st.gx, st.gy);
    const accent =
      st.id === "stuck_alarm"
        ? pal.alarm
        : st.id === "ready_shelf"
          ? pal.emerald
          : st.id === "judge_desk"
            ? pal.violet
            : st.id === "test_rig"
              ? pal.amber
              : st.id === "work_terminal"
                ? pal.crt
                : pal.matBorder;
    drawDiamond(ctx, pos.sx, pos.sy, 14, 7, accent);
  }
  void idleTick;
}

function drawProp(
  ctx: CanvasRenderingContext2D,
  prop: StationDef,
  pal: WorkshopPalette,
  idleTick: number,
  stuckCount: number,
  isSelected: boolean,
  isHovered: boolean,
): void {
  const drawPos = getPropDrawCoords(prop);
  const { sx, sy } = gridToScreen(drawPos.gx, drawPos.gy);
  const x = Math.round(sx);
  const y = Math.round(sy);

  if (isSelected || isHovered) {
    const ringPos = gridToScreen(prop.gx, prop.gy);
    drawDiamond(
      ctx,
      ringPos.sx,
      ringPos.sy,
      16,
      8,
      isSelected ? pal.selectionRing : pal.hoverRing,
    );
  }

  // Drop shadow beneath furniture
  ctx.fillStyle = pal.shadow;
  ctx.fillRect(x - 11, y - 2, 22, 5);

  const id: PropId = prop.id;
  switch (id) {
    case "inbox_bench": {
      // Wooden sorting bench + stacked inbox trays + paper sheets
      ctx.fillStyle = pal.woodDark;
      ctx.fillRect(x - 12, y - 6, 24, 7);
      ctx.fillStyle = pal.woodMid;
      ctx.fillRect(x - 13, y - 9, 26, 4);
      ctx.fillStyle = pal.woodLight;
      ctx.fillRect(x - 12, y - 9, 24, 1);
      // Tray 1 (left)
      ctx.fillStyle = pal.metalMid;
      ctx.fillRect(x - 10, y - 13, 9, 4);
      ctx.fillStyle = pal.paper;
      ctx.fillRect(x - 9, y - 15, 7, 3);
      ctx.fillStyle = pal.crt;
      ctx.fillRect(x - 8, y - 14, 4, 1);
      // Tray 2 (right)
      ctx.fillStyle = pal.metalMid;
      ctx.fillRect(x + 1, y - 12, 9, 3);
      ctx.fillStyle = pal.paper;
      ctx.fillRect(x + 2, y - 14, 7, 3);
      ctx.fillStyle = pal.amber;
      ctx.fillRect(x + 3, y - 13, 4, 1);
      break;
    }
    case "work_terminal": {
      // Desk + glowing CRT monitor + keyboard + tower LED
      ctx.fillStyle = pal.woodDark;
      ctx.fillRect(x - 12, y - 6, 24, 7);
      ctx.fillStyle = pal.woodMid;
      ctx.fillRect(x - 13, y - 9, 26, 4);
      // Monitor casing
      ctx.fillStyle = pal.metalDark;
      ctx.fillRect(x - 7, y - 19, 14, 10);
      ctx.fillStyle = pal.metalLight;
      ctx.fillRect(x - 7, y - 19, 14, 1);
      // Screen glow with subtle typing line flicker
      ctx.fillStyle = pal.crtDark;
      ctx.fillRect(x - 5, y - 17, 10, 6);
      ctx.fillStyle = pal.crt;
      ctx.fillRect(x - 4, y - 16, 6, 1);
      ctx.fillStyle = idleTick % 2 === 0 ? pal.amber : pal.crt;
      ctx.fillRect(x - 4, y - 14, idleTick % 2 === 0 ? 7 : 4, 1);
      // Keyboard
      ctx.fillStyle = pal.metalLight;
      ctx.fillRect(x - 5, y - 8, 10, 2);
      // Tower
      ctx.fillStyle = pal.metalDark;
      ctx.fillRect(x + 8, y - 15, 4, 7);
      ctx.fillStyle = idleTick % 3 === 0 ? pal.emerald : pal.amber;
      ctx.fillRect(x + 9, y - 13, 2, 1);
      break;
    }
    case "test_rig": {
      // Metal verification rack + oscilloscope + spinning pixel cog + LEDs
      ctx.fillStyle = pal.metalDark;
      ctx.fillRect(x - 13, y - 7, 26, 8);
      ctx.fillStyle = pal.metalMid;
      ctx.fillRect(x - 14, y - 10, 28, 4);
      // Left test console
      ctx.fillStyle = pal.metalDark;
      ctx.fillRect(x - 11, y - 19, 11, 9);
      ctx.fillStyle = pal.crtDark;
      ctx.fillRect(x - 9, y - 17, 7, 5);
      // Animated oscilloscope wave
      ctx.fillStyle = pal.emerald;
      const waveY = idleTick % 2 === 0 ? y - 15 : y - 14;
      ctx.fillRect(x - 8, waveY, 2, 1);
      ctx.fillRect(x - 6, waveY - 1, 2, 1);
      ctx.fillRect(x - 4, waveY, 2, 1);
      // Spinning cog on right
      const cx = x + 6;
      const cy = y - 15;
      ctx.fillStyle = pal.amber;
      ctx.fillRect(cx - 2, cy - 2, 5, 5);
      ctx.fillStyle = pal.metalDark;
      ctx.fillRect(cx, cy, 1, 1);
      ctx.fillStyle = pal.metalLight;
      if (idleTick % 2 === 0) {
        ctx.fillRect(cx, cy - 3, 1, 1);
        ctx.fillRect(cx, cy + 3, 1, 1);
        ctx.fillRect(cx - 3, cy, 1, 1);
        ctx.fillRect(cx + 3, cy, 1, 1);
      } else {
        ctx.fillRect(cx - 2, cy - 3, 1, 1);
        ctx.fillRect(cx + 2, cy - 3, 1, 1);
        ctx.fillRect(cx - 2, cy + 3, 1, 1);
        ctx.fillRect(cx + 2, cy + 3, 1, 1);
      }
      // Status LEDs
      ctx.fillStyle = pal.emerald;
      ctx.fillRect(x - 10, y - 8, 2, 1);
      ctx.fillStyle = idleTick % 2 === 0 ? pal.amber : pal.crt;
      ctx.fillRect(x - 6, y - 8, 2, 1);
      break;
    }
    case "judge_desk": {
      // Oak podium + violet cloth runner + brass scales of justice
      ctx.fillStyle = pal.woodDark;
      ctx.fillRect(x - 11, y - 8, 22, 9);
      ctx.fillStyle = pal.woodMid;
      ctx.fillRect(x - 12, y - 11, 24, 4);
      // Violet runner
      ctx.fillStyle = pal.violet;
      ctx.fillRect(x - 4, y - 11, 8, 10);
      // Brass balance scale
      ctx.fillStyle = pal.amber;
      ctx.fillRect(x - 1, y - 20, 2, 9); // pillar
      ctx.fillRect(x - 6, y - 19, 12, 1); // beam
      ctx.fillRect(x - 7, y - 18, 1, 3);
      ctx.fillRect(x + 6, y - 18, 1, 3);
      ctx.fillRect(x - 8, y - 15, 3, 1); // left pan
      ctx.fillRect(x + 5, y - 15, 3, 1); // right pan
      // Gavel block
      ctx.fillStyle = pal.woodLight;
      ctx.fillRect(x + 6, y - 12, 4, 2);
      break;
    }
    case "ready_shelf": {
      // Tiered shelving unit + crates + emerald checkmark sign
      ctx.fillStyle = pal.woodDark;
      ctx.fillRect(x - 12, y - 22, 2, 23);
      ctx.fillRect(x + 10, y - 22, 2, 23);
      // Shelves
      ctx.fillStyle = pal.woodMid;
      ctx.fillRect(x - 12, y - 6, 24, 2);
      ctx.fillRect(x - 12, y - 14, 24, 2);
      ctx.fillRect(x - 12, y - 22, 24, 2);
      // Crates on shelves
      ctx.fillStyle = pal.woodLight;
      ctx.fillRect(x - 9, y - 12, 7, 6);
      ctx.fillRect(x + 2, y - 11, 7, 5);
      ctx.fillRect(x - 8, y - 20, 6, 6);
      // Emerald checkmark badge crate on top
      ctx.fillStyle = pal.emerald;
      ctx.fillRect(x + 1, y - 20, 8, 6);
      ctx.fillStyle = pal.paper;
      ctx.fillRect(x + 3, y - 17, 1, 1);
      ctx.fillRect(x + 4, y - 16, 1, 1);
      ctx.fillRect(x + 5, y - 17, 1, 1);
      ctx.fillRect(x + 6, y - 18, 1, 1);
      break;
    }
    case "waiting_couch": {
      // Cozy plush 2-seat sofa + side coffee table + mug + rising steam
      ctx.fillStyle = pal.couch;
      ctx.fillRect(x - 14, y - 12, 20, 7); // backrest
      ctx.fillRect(x - 15, y - 7, 22, 6); // base/arms
      ctx.fillStyle = pal.couchLight;
      ctx.fillRect(x - 13, y - 11, 18, 2); // back highlight
      ctx.fillRect(x - 12, y - 7, 7, 3); // cushion 1
      ctx.fillRect(x - 4, y - 7, 7, 3); // cushion 2
      // Throw pillow
      ctx.fillStyle = pal.amber;
      ctx.fillRect(x - 12, y - 10, 3, 3);
      // Side coffee table
      ctx.fillStyle = pal.woodDark;
      ctx.fillRect(x + 8, y - 5, 7, 5);
      ctx.fillStyle = pal.woodLight;
      ctx.fillRect(x + 7, y - 6, 9, 2);
      // Mug
      ctx.fillStyle = pal.paper;
      ctx.fillRect(x + 10, y - 9, 3, 3);
      // Rising steam pixel
      ctx.fillStyle = pal.metalLight;
      const steamOffset = idleTick % 3;
      ctx.fillRect(x + 11, y - 11 - steamOffset, 1, 2);
      break;
    }
    case "stuck_alarm": {
      // Non-clickable hazard pedestal + pulsing crimson beacon
      ctx.fillStyle = pal.metalDark;
      ctx.fillRect(x - 5, y - 5, 10, 6);
      ctx.fillStyle = pal.amber;
      ctx.fillRect(x - 4, y - 4, 2, 1);
      ctx.fillRect(x, y - 4, 2, 1);
      // Post
      ctx.fillStyle = pal.metalMid;
      ctx.fillRect(x - 1, y - 17, 3, 12);
      // Beacon dome
      const active = stuckCount > 0;
      const pulse = active && idleTick % 2 === 0;
      ctx.fillStyle = active ? pal.alarm : pal.metalLight;
      ctx.fillRect(x - 3, y - 21, 7, 4);
      if (pulse) {
        ctx.fillStyle = pal.paper;
        ctx.fillRect(x - 1, y - 20, 3, 2);
        // Subtle glow rays
        ctx.fillStyle = pal.alarm;
        ctx.fillRect(x - 6, y - 20, 2, 1);
        ctx.fillRect(x + 5, y - 20, 2, 1);
        ctx.fillRect(x, y - 24, 1, 2);
      }
      break;
    }
  }
}

function drawWorker(
  ctx: CanvasRenderingContext2D,
  w: WorkshopWorkerState,
  pal: WorkshopPalette,
  spriteCache: SpriteCache,
  idleTick: number,
  isSelected: boolean,
  isHovered: boolean,
): void {
  const pos = gridToScreen(w.x, w.y);
  const sx = Math.round(pos.sx);
  const sy = Math.round(pos.sy);

  // Selection or hover ring
  if (isSelected || isHovered) {
    drawDiamond(
      ctx,
      sx,
      sy,
      8,
      4,
      isSelected ? pal.selectionRing : pal.hoverRing,
    );
  }

  // Pixel drop shadow
  ctx.fillStyle = pal.shadow;
  ctx.fillRect(sx - 5, sy - 1, 10, 3);

  const isWalking = w.walkProgress < 1;
  const frame = isWalking ? w.walkFrame : w.enabled && w.station !== "waiting_couch" ? idleTick % 2 : 0;
  const bob = isWalking && w.walkFrame === 1 ? -1 : 0;

  const spriteCanvas = spriteCache.getSpriteCanvas(w.role, frame, w.facingLeft, pal);
  if (spriteCanvas) {
    ctx.drawImage(spriteCanvas, sx - Math.floor(SPRITE_W / 2), sy - SPRITE_H + 2 + bob);
  } else {
    ctx.fillStyle = pal.crt;
    ctx.fillRect(sx - 5, sy - 16 + bob, 10, 16);
  }
}

function drawStuckBadge(
  ctx: CanvasRenderingContext2D,
  w: WorkshopWorkerState,
  pal: WorkshopPalette,
): void {
  if (w.stage !== "stuck" && w.status.toUpperCase() !== "STUCK" && !w.blockedReason) {
    return;
  }
  const pos = gridToScreen(w.x, w.y);
  const sx = Math.round(pos.sx);
  const sy = Math.round(pos.sy);
  const bx = Math.max(2, Math.min(LOGICAL_W - 9, sx - 3));
  const by = Math.max(2, Math.min(LOGICAL_H - 9, sy - SPRITE_H - 5));
  ctx.fillStyle = pal.alarm;
  ctx.fillRect(bx, by, 7, 7);
  ctx.fillStyle = pal.paper;
  ctx.fillRect(bx + 3, by + 1, 1, 3);
  ctx.fillRect(bx + 3, by + 5, 1, 1);
}

function drawClampedBubble(
  ctx: CanvasRenderingContext2D,
  anchorX: number,
  anchorY: number,
  text: string,
  pal: WorkshopPalette,
): void {
  ctx.font = "bold 7px monospace";
  ctx.textBaseline = "top";
  const measured = Math.ceil(ctx.measureText(text).width);
  const boxW = Math.min(LOGICAL_W - 8, measured + 6);
  const boxH = 11;
  const bx = Math.max(2, Math.min(LOGICAL_W - boxW - 2, Math.round(anchorX - boxW / 2)));
  const by = Math.max(2, Math.min(LOGICAL_H - boxH - 4, Math.round(anchorY - boxH - 2)));

  ctx.fillStyle = pal.bubbleBorder;
  ctx.fillRect(bx - 1, by - 1, boxW + 2, boxH + 2);
  ctx.fillStyle = pal.bubbleBg;
  ctx.fillRect(bx, by, boxW, boxH);

  // Small tail clamped under bubble
  const tx = Math.max(bx + 2, Math.min(bx + boxW - 4, Math.round(anchorX - 1)));
  ctx.fillStyle = pal.bubbleBorder;
  ctx.fillRect(tx, by + boxH + 1, 2, 2);

  ctx.fillStyle = pal.bubbleText;
  ctx.fillText(text, bx + 3, by + 2, boxW - 4);
}

export function renderWorkshopFrame(
  ctx: CanvasRenderingContext2D,
  state: RenderFrameState,
  spriteCache: SpriteCache,
): void {
  ctx.imageSmoothingEnabled = false;
  const pal = getPalette(state.theme);
  const items = buildRenderPassItems(state.workers);

  // Pass 1: Room shell, floor & rugs
  renderPass1Room(ctx, pal, state.idleTick);

  // Pass 2: Y-sorted furniture + sprites
  for (const item of items) {
    if (item.pass !== 2) continue;
    if (item.kind === "prop" && item.prop) {
      const isSelected =
        state.selectedTarget?.kind === "station" && state.selectedTarget.station === item.prop.id;
      const isHovered =
        state.hoveredTarget?.kind === "station" && state.hoveredTarget.station === item.prop.id;
      drawProp(ctx, item.prop, pal, state.idleTick, state.stuckCount, isSelected, isHovered);
    } else if (item.kind === "worker" && item.worker) {
      const isSelected =
        state.selectedTarget?.kind === "worker" && state.selectedTarget.workerId === item.worker.id;
      const isHovered =
        state.hoveredTarget?.kind === "worker" && state.hoveredTarget.workerId === item.worker.id;
      drawWorker(ctx, item.worker, pal, spriteCache, state.idleTick, isSelected, isHovered);
    }
  }

  // Pass 3: Stuck '!' alert badges, +N overflow badges, arrival bubbles, and hover/selection tags
  for (const w of state.workers) {
    drawStuckBadge(ctx, w, pal);
  }

  const counts = getStationWorkerCounts(state.workers);
  for (const st of STATIONS) {
    if (!st.clickable || st.id === "stuck_alarm") continue;
    const count = counts[st.id] ?? 0;
    if (count > 8) {
      const pos = gridToScreen(st.gx, st.gy);
      const label = `+${count - 8}`;
      ctx.font = "bold 7px monospace";
      ctx.textBaseline = "top";
      const w = Math.ceil(ctx.measureText(label).width) + 4;
      const bx = Math.max(2, Math.min(LOGICAL_W - w - 2, Math.round(pos.sx + 9)));
      const by = Math.max(2, Math.min(LOGICAL_H - 12, Math.round(pos.sy - 24)));
      ctx.fillStyle = pal.amber;
      ctx.fillRect(bx, by, w, 9);
      ctx.fillStyle = pal.badgeBg;
      ctx.fillText(label, bx + 2, by + 1);
    }
  }

  for (const item of items) {
    if (item.pass !== 3 || !item.worker || !item.worker.bubbleText) continue;
    const pos = gridToScreen(item.worker.x, item.worker.y);
    drawClampedBubble(ctx, pos.sx, pos.sy - SPRITE_H - 2, item.worker.bubbleText, pal);
  }

  // Hover or selected name tag
  const activeWorkerId =
    state.hoveredTarget?.kind === "worker"
      ? state.hoveredTarget.workerId
      : state.selectedTarget?.kind === "worker"
        ? state.selectedTarget.workerId
        : null;
  if (activeWorkerId) {
    const w = state.workers.find((item) => item.id === activeWorkerId);
    if (w) {
      const pos = gridToScreen(w.x, w.y);
      const tag = w.name.length > 18 ? `${w.name.slice(0, 17)}…` : w.name;
      drawClampedBubble(ctx, pos.sx, pos.sy - SPRITE_H - (w.bubbleText ? 14 : 2), tag, pal);
    }
  } else if (state.hoveredTarget?.kind === "station") {
    const st = STATIONS.find((s) => s.id === state.hoveredTarget?.station);
    if (st) {
      const pos = gridToScreen(st.gx, st.gy);
      drawClampedBubble(ctx, pos.sx, pos.sy - 20, st.label, pal);
    }
  }
}
