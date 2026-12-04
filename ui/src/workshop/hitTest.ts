import { STATIONS, getPropDrawCoords, gridToScreen } from "./geometry.ts";
import type { HitTarget, StationDef, WorkshopWorkerState } from "./types.ts";

export function hitTestWorkshop(
  sx: number,
  sy: number,
  workers: readonly WorkshopWorkerState[],
  stations: readonly StationDef[] = STATIONS,
): HitTarget | null {
  if (!Number.isFinite(sx) || !Number.isFinite(sy)) return null;

  // 1. Check frontmost workers first (descending gx + gy matches reverse draw order).
  const sortedWorkers = [...workers].sort((a, b) => {
    const depthDiff = b.x + b.y - (a.x + a.y);
    if (Math.abs(depthDiff) > 1e-6) return depthDiff;
    return b.id.localeCompare(a.id);
  });

  for (const w of sortedWorkers) {
    const pos = gridToScreen(w.x, w.y);
    const minX = pos.sx - 9;
    const maxX = pos.sx + 9;
    const minY = pos.sy - 20;
    const maxY = pos.sy + 3;
    if (sx >= minX && sx <= maxX && sy >= minY && sy <= maxY) {
      return {
        kind: "worker",
        workerId: w.id,
        station: w.station,
        sx: pos.sx,
        sy: pos.sy,
      };
    }
  }

  // 2. Check clickable stations (explicitly excluding stuck_alarm where clickable === false).
  const clickableStations = stations
    .filter((st) => st.clickable && st.id !== "stuck_alarm")
    .sort((a, b) => b.gx + b.gy - (a.gx + a.gy));

  for (const st of clickableStations) {
    const matPos = gridToScreen(st.gx, st.gy);
    const drawCoords = getPropDrawCoords(st);
    const propPos = gridToScreen(drawCoords.gx, drawCoords.gy);
    const halfW = st.hitW / 2;
    const halfH = st.hitH / 2;
    const propCy = propPos.sy - st.hitOffsetY;
    const hitsProp =
      sx >= propPos.sx - halfW &&
      sx <= propPos.sx + halfW &&
      sy >= propCy - halfH &&
      sy <= propCy + halfH;
    const hitsMat =
      Math.abs(sx - matPos.sx) / 16 + Math.abs(sy - matPos.sy) / 8 <= 1.05;
    if (hitsProp || hitsMat) {
      return {
        kind: "station",
        station: st.id as Exclude<StationDef["id"], "stuck_alarm">,
        sx: matPos.sx,
        sy: matPos.sy,
      };
    }
  }

  return null;
}
