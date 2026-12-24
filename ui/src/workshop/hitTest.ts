import { STATIONS, getPropDrawCoords, gridToScreen } from "./geometry.ts";
import type { HitTarget, StationDef, StationId, WorkshopWorkerState } from "./types.ts";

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

  // 2. Check all clickable stations (including Alert / stuck_alarm) + dynamic visible home desks
  // unified in descending isometric depth order so foreground props win cleanly.
  const clickableStations = stations.filter((st) => st.clickable);
  const waitingDef = clickableStations.find((st) => st.id === "waiting_couch");
  const waitingMat = waitingDef ? gridToScreen(waitingDef.gx, waitingDef.gy) : null;

  type HitCandidate =
    | { kind: "station"; depth: number; st: StationDef }
    | { kind: "desk"; depth: number; gx: number; gy: number };

  const candidates: HitCandidate[] = clickableStations.map((st) => ({
    kind: "station",
    depth: st.gx + st.gy,
    st,
  }));

  if (waitingDef) {
    for (const w of workers) {
      candidates.push({
        kind: "desk",
        depth: w.homeDeskGx + w.homeDeskGy,
        gx: w.homeDeskGx,
        gy: w.homeDeskGy,
      });
    }
  }
  candidates.sort((a, b) => b.depth - a.depth);

  for (const cand of candidates) {
    if (cand.kind === "desk") {
      if (!waitingMat) continue;
      const dp = gridToScreen(cand.gx, cand.gy);
      const drawDp = gridToScreen(cand.gx - 0.14, cand.gy - 0.14);
      const hitsDeskProp =
        sx >= drawDp.sx - 10 &&
        sx <= drawDp.sx + 10 &&
        sy >= drawDp.sy - 13 &&
        sy <= drawDp.sy + 5;
      const hitsDeskPad = Math.hypot((sx - dp.sx) / 8, (sy - dp.sy) / 5.5) <= 1.0;
      if (hitsDeskProp || hitsDeskPad) {
        return {
          kind: "station",
          station: "waiting_couch",
          sx: waitingMat.sx,
          sy: waitingMat.sy,
        };
      }
      continue;
    }

    const st = cand.st;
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
        station: st.id as StationId,
        sx: matPos.sx,
        sy: matPos.sy,
      };
    }
  }

  return null;
}
