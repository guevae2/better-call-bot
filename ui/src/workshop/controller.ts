import { el, formatShortTime } from "../dom.ts";
import type { BotFleetItem, ExceptionItem, ProposalItem } from "../types.ts";
import { WorkshopEngine, type EngineSnapshot } from "./engine.ts";
import {
  LOGICAL_H,
  LOGICAL_W,
  STATIONS,
  getClickableStations,
  getStationDef,
  gridToScreen,
} from "./geometry.ts";
import { hitTestWorkshop } from "./hitTest.ts";
import { HD_H, HD_SCALE, HD_W, renderWorkshopFrame, resolveBotAppearance } from "./renderer.ts";
import { getStationWorkerCounts } from "./router.ts";
import type {
  HitTarget,
  MotionMode,
  StationId,
  ThemeMode,
  WorkshopThemeId,
  WorkshopWorkerState,
} from "./types.ts";

const THEME_OPTIONS: ReadonlyArray<{ id: WorkshopThemeId; label: string; title: string }> = [
  { id: "studio", label: "Studio", title: "Architectural Studio" },
  { id: "skyship", label: "Skyship", title: "Skyship Deck" },
  { id: "island", label: "Island", title: "Painted Island" },
  { id: "cyber", label: "Cyber", title: "Cyber Command" },
];

export interface WorkshopControllerOptions {
  initialTheme?: ThemeMode;
  initialWorkshopTheme?: WorkshopThemeId;
  onWorkshopThemeChange?: (theme: WorkshopThemeId) => void;
  onOpenMorningReview: () => void;
  onOpenFleet: () => void;
  onAddBotInFleet: () => void;
}

export interface WorkshopSnapshotInput {
  bots: readonly BotFleetItem[];
  proposals: readonly ProposalItem[];
  exceptions: readonly ExceptionItem[];
}

export interface WorkshopController {
  readonly element: HTMLElement;
  syncSnapshot(input: WorkshopSnapshotInput): void;
  setVisible(visible: boolean): void;
  setHidden(hidden: boolean): void;
  setTheme(theme: ThemeMode): void;
  setWorkshopTheme(theme: WorkshopThemeId): void;
  dispose(): void;
}

function detectInitialMotionMode(): MotionMode {
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    try {
      if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        return "static";
      }
    } catch {
      // Ignore matchMedia errors in restricted environments.
    }
  }
  return "auto";
}

export function createWorkshopController(opts: WorkshopControllerOptions): WorkshopController {
  let lastBots: readonly BotFleetItem[] = [];
  let lastProposals: readonly ProposalItem[] = [];
  let lastExceptions: readonly ExceptionItem[] = [];
  let lastPointerClient: { clientX: number; clientY: number } | null = null;
  let lastInspectorKey = "";
  let lastLegendKey = "";
  let lastCalloutsKey = "";
  let lastTooltipKey = "";
  let currentDpr = 0;

  const canvas = el("canvas", {
    className: "bcb-workshop-canvas",
    ariaLabel: "2.5D Isometric Workshop Floor",
    attrs: { width: HD_W, height: HD_H, tabindex: "0" },
  });

  const calloutsEl = el("div", { className: "bcb-workshop-callouts" });
  const tooltipEl = el("div", { className: "bcb-workshop-tooltip", attrs: { hidden: "hidden" } });
  const stageEl = el("div", { className: "bcb-workshop-stage" }, canvas, calloutsEl, tooltipEl);
  const emptyCtaEl = el("div", {
    className: "bcb-workshop-empty-cta",
    attrs: { hidden: "hidden" },
  });
  const canvasFrameEl = el(
    "div",
    { className: "bcb-workshop-canvas-frame" },
    stageEl,
    emptyCtaEl,
  );

  const statusPillEl = el("span", { className: "bcb-badge bcb-badge-neutral" }, "Paused");
  const motionBtnEl = el("button", {
    type: "button",
    className: "bcb-btn bcb-btn-sm",
  });
  const themeButtons = new Map<WorkshopThemeId, HTMLButtonElement>();
  const themeGroupEl = el(
    "div",
    {
      className: "bcb-workshop-theme-group",
      attrs: { role: "group", "aria-label": "Workshop world theme" },
    },
    ...THEME_OPTIONS.map((opt) => {
      const btn = el(
        "button",
        {
          type: "button",
          className: "bcb-workshop-theme-btn",
          dataset: { workshopTheme: opt.id },
          attrs: { title: opt.title, "aria-pressed": "false" },
          onClick: () => {
            engine.setWorkshopTheme(opt.id);
            opts.onWorkshopThemeChange?.(opt.id);
          },
        },
        opt.label,
      );
      themeButtons.set(opt.id, btn);
      return btn;
    }),
  );
  const legendBarEl = el("div", { className: "bcb-workshop-legend" });
  const inspectorEl = el("aside", {
    className: "bcb-workshop-inspector",
    ariaLabel: "Workshop inspector",
  });

  const toolbarEl = el(
    "div",
    { className: "bcb-workshop-toolbar" },
    el(
      "div",
      { className: "bcb-workshop-toolbar-left" },
      el("strong", {}, "Workshop Floor"),
      statusPillEl,
    ),
    el("div", { className: "bcb-workshop-toolbar-right" }, themeGroupEl, motionBtnEl),
  );

  const stageWrapEl = el(
    "div",
    { className: "bcb-workshop-stage-wrap" },
    canvasFrameEl,
    inspectorEl,
  );

  const rootEl = el(
    "section",
    { className: "bcb-workshop-shell", ariaLabel: "2.5D Isometric Workshop" },
    toolbarEl,
    legendBarEl,
    stageWrapEl,
  );

  function updateCanvasScale(redrawIfResized = true): void {
    const rawDpr = typeof window !== "undefined" ? (window.devicePixelRatio || 1) : 1;
    const dpr = Math.min(2.5, Math.max(1, rawDpr));
    const targetW = Math.round(HD_W * dpr);
    const targetH = Math.round(HD_H * dpr);
    if (dpr !== currentDpr || canvas.width !== targetW || canvas.height !== targetH) {
      currentDpr = dpr;
      canvas.width = targetW;
      canvas.height = targetH;
      if (redrawIfResized && typeof engine !== "undefined" && engine.getSnapshot().visible) {
        drawCanvasBitmap(engine.getSnapshot());
      }
    }
  }

  function updateStatusAndControls(snap: EngineSnapshot): void {
    const modeLabel = snap.motionMode === "static" ? "Motion: Static" : "Motion: Auto";
    if (motionBtnEl.textContent !== modeLabel) {
      motionBtnEl.textContent = modeLabel;
    }
    motionBtnEl.setAttribute("aria-pressed", snap.motionMode === "static" ? "true" : "false");

    for (const [id, btn] of themeButtons.entries()) {
      const act = id === snap.workshopTheme;
      btn.classList.toggle("is-active", act);
      btn.setAttribute("aria-pressed", act ? "true" : "false");
    }

    let pillText: string;
    let pillCls: string;
    if (snap.motionMode === "static") {
      pillText = "Static";
      pillCls = "bcb-badge bcb-badge-neutral";
    } else if (snap.visible && !snap.hidden) {
      pillText = snap.hasActiveWalk ? "Live · 60 fps" : "Live · 12 fps";
      pillCls = "bcb-badge bcb-badge-success";
    } else {
      pillText = "Paused";
      pillCls = "bcb-badge bcb-badge-warning";
    }
    if (statusPillEl.textContent !== pillText) statusPillEl.textContent = pillText;
    if (statusPillEl.className !== pillCls) statusPillEl.className = pillCls;
  }

  function updateLegend(snap: EngineSnapshot): void {
    const counts = getStationWorkerCounts(snap.workers);
    const selStation =
      snap.selectedTarget?.kind === "station"
        ? snap.selectedTarget.station
        : snap.selectedTarget?.kind === "worker"
          ? snap.selectedTarget.station
          : "";
    const key = `${JSON.stringify(counts)}|${snap.stuckCount}|${selStation}`;
    if (key === lastLegendKey) return;
    lastLegendKey = key;

    const chips: HTMLElement[] = getClickableStations().map((st) => {
      const count = counts[st.id as StationId] ?? 0;
      const isSelected = selStation === st.id;
      return el(
        "button",
        {
          type: "button",
          className: `bcb-workshop-legend-chip${isSelected ? " is-active" : ""}`,
          onClick: () => {
            const pos = gridToScreen(st.gx, st.gy);
            engine.setSelectedTarget({
              kind: "station",
              station: st.id as StationId,
              sx: pos.sx,
              sy: pos.sy,
            });
          },
        },
        el("span", {}, st.label),
        el("span", { className: "bcb-badge bcb-badge-neutral" }, String(count)),
      );
    });

    if (snap.stuckCount > 0) {
      chips.push(
        el(
          "span",
          { className: "bcb-badge bcb-badge-danger" },
          `Alarm: ${snap.stuckCount} stuck`,
        ),
      );
    }
    legendBarEl.replaceChildren(...chips);
  }

  function updateEmptyCta(snap: EngineSnapshot): void {
    if (snap.workers.length > 0) {
      emptyCtaEl.setAttribute("hidden", "hidden");
      if (emptyCtaEl.childElementCount > 0) emptyCtaEl.replaceChildren();
      return;
    }
    emptyCtaEl.removeAttribute("hidden");
    if (emptyCtaEl.childElementCount === 0) {
      emptyCtaEl.replaceChildren(
        el("div", { className: "bcb-empty-title" }, "No bots on the workshop floor"),
        el(
          "div",
          { className: "bcb-confirm-detail" },
          "Add a worker spec in Fleet to watch bots route across stations.",
        ),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-primary bcb-btn-sm",
            onClick: () => opts.onAddBotInFleet(),
          },
          "+ Add Bot in Fleet",
        ),
      );
    }
  }

  function renderWorkerCard(w: WorkshopWorkerState): HTMLElement {
    const st = getStationDef(w.station);
    const matchingProposals = lastProposals.filter((p) => p.bot_name === w.name).length;
    const isStuck = w.stage === "stuck" || w.status.toUpperCase() === "STUCK" || Boolean(w.blockedReason);
    return el(
      "div",
      { className: "bcb-workshop-inspector-body" },
      el(
        "div",
        { className: "bcb-card-title-row" },
        el("strong", { className: "bcb-bot-name bcb-mono" }, w.name),
        el("span", { className: "bcb-badge bcb-badge-info" }, w.role),
        el(
          "span",
          { className: `bcb-badge ${isStuck ? "bcb-badge-danger" : w.enabled ? "bcb-badge-success" : "bcb-badge-neutral"}` },
          w.stage,
        ),
      ),
      el(
        "div",
        { className: "bcb-workshop-kv" },
        el("span", { className: "bcb-fl" }, "Raw Role"),
        el("span", { className: "bcb-mono" }, w.rawRole),
        el("span", { className: "bcb-fl" }, "Station"),
        el("span", {}, st.label),
        el("span", { className: "bcb-fl" }, "Last Bundle"),
        el("span", {}, w.lastTitle || "No recent activity"),
        el("span", { className: "bcb-fl" }, "Last Updated"),
        el("span", {}, formatShortTime(w.lastUpdated)),
        el("span", { className: "bcb-fl" }, "Blocked Reason"),
        el(
          "span",
          {
            className: w.blockedReason
              ? "bcb-badge bcb-badge-danger bcb-workshop-blocked-badge"
              : "bcb-confirm-detail",
          },
          w.blockedReason || "—",
        ),
      ),
      matchingProposals > 0
        ? el(
            "div",
            { className: "bcb-confirm-detail" },
            `${matchingProposals} proposal${matchingProposals === 1 ? "" : "s"} in Morning Review.`,
          )
        : null,
      el(
        "div",
        { className: "bcb-actions-group" },
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-primary bcb-btn-sm",
            onClick: () => opts.onOpenMorningReview(),
          },
          "Open in Morning Review",
        ),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-sm",
            onClick: () => opts.onOpenFleet(),
          },
          "Open in Fleet",
        ),
      ),
    );
  }

  function renderStationOrOverview(snap: EngineSnapshot): HTMLElement {
    const stationId: StationId | null =
      snap.selectedTarget?.kind === "station" ? snap.selectedTarget.station : null;
    if (stationId) {
      const st = getStationDef(stationId);
      const workersHere = snap.workers
        .filter((w) => w.station === stationId)
        .sort((a, b) => a.name.localeCompare(b.name));
      const overflow = Math.max(0, workersHere.length - 8);
      return el(
        "div",
        { className: "bcb-workshop-inspector-body" },
        el(
          "div",
          { className: "bcb-card-title-row" },
          el("strong", {}, st.label),
          el("span", { className: "bcb-badge bcb-badge-neutral" }, `${workersHere.length} bot${workersHere.length === 1 ? "" : "s"}`),
          overflow > 0
            ? el("span", { className: "bcb-badge bcb-badge-warning" }, `+${overflow} overflow`)
            : null,
        ),
        el("div", { className: "bcb-confirm-detail" }, st.subtitle),
        workersHere.length === 0
          ? el("div", { className: "bcb-confirm-detail" }, "No workers currently assigned to this station.")
          : el(
              "div",
              { className: "bcb-workshop-worker-list" },
              ...workersHere.map((w) => {
                const pos = gridToScreen(w.x, w.y);
                return el(
                  "button",
                  {
                    type: "button",
                    className: "bcb-workshop-worker-row",
                    onClick: () =>
                      engine.setSelectedTarget({
                        kind: "worker",
                        workerId: w.id,
                        station: w.station,
                        sx: pos.sx,
                        sy: pos.sy,
                      }),
                  },
                  el("span", { className: "bcb-mono" }, w.name),
                  el("span", { className: "bcb-badge bcb-badge-neutral" }, w.stage),
                );
              }),
            ),
        el(
          "div",
          { className: "bcb-actions-group" },
          el(
            "button",
            {
              type: "button",
              className: "bcb-btn bcb-btn-primary bcb-btn-sm",
              onClick: () => opts.onOpenMorningReview(),
            },
            "Open in Morning Review",
          ),
          el(
            "button",
            {
              type: "button",
              className: "bcb-btn bcb-btn-sm",
              onClick: () => opts.onOpenFleet(),
            },
            "Open in Fleet",
          ),
        ),
      );
    }

    const activeWorkers = snap.workers.filter((w) => w.walkProgress < 1 || w.station !== "waiting_couch").length;
    const themeTitle = THEME_OPTIONS.find((t) => t.id === snap.workshopTheme)?.title ?? "Architectural Studio";
    return el(
      "div",
      { className: "bcb-workshop-inspector-body" },
      el("strong", {}, "Inspector"),
      el(
        "div",
        { className: "bcb-confirm-detail" },
        "Click any worker sprite or workshop station to inspect live role, stage, recent bundle, and blocked details.",
      ),
      el(
        "div",
        { className: "bcb-workshop-kv" },
        el("span", { className: "bcb-fl" }, "World"),
        el("span", {}, themeTitle),
        el("span", { className: "bcb-fl" }, "Bots"),
        el("span", {}, `${snap.workers.length} total (${activeWorkers} active)`),
        el("span", { className: "bcb-fl" }, "Proposals"),
        el("span", {}, String(lastProposals.length)),
        el("span", { className: "bcb-fl" }, "Exceptions"),
        el("span", {}, String(lastExceptions.length)),
      ),
      el(
        "div",
        { className: "bcb-actions-group" },
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-primary bcb-btn-sm",
            onClick: () => opts.onOpenMorningReview(),
          },
          "Open in Morning Review",
        ),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-sm",
            onClick: () => opts.onOpenFleet(),
          },
          "Open in Fleet",
        ),
      ),
    );
  }

  function updateInspector(snap: EngineSnapshot): void {
    const selKey = snap.selectedTarget
      ? snap.selectedTarget.kind === "worker"
        ? `w:${snap.selectedTarget.workerId}`
        : `s:${snap.selectedTarget.station}`
      : "none";
    const propCountByBot = new Map<string, number>();
    for (const p of lastProposals) {
      if (p.bot_name) propCountByBot.set(p.bot_name, (propCountByBot.get(p.bot_name) ?? 0) + 1);
    }
    const dataSig = snap.workers
      .map(
        (w) =>
          `${w.id}:${w.enabled ? 1 : 0}:${w.rawRole}:${w.station}:${w.stage}:${w.status}:${propCountByBot.get(w.name) ?? 0}:${w.lastTitle ?? ""}:${w.blockedReason ?? ""}:${w.lastUpdated ?? ""}`,
      )
      .join("|");
    const fullKey = `${snap.workshopTheme}::${selKey}::${dataSig}::${lastProposals.length}::${lastExceptions.length}`;
    if (fullKey === lastInspectorKey) return;
    lastInspectorKey = fullKey;

    if (snap.selectedTarget?.kind === "worker") {
      const targetWorkerId = snap.selectedTarget.workerId;
      const w = snap.workers.find((item) => item.id === targetWorkerId);
      if (w) {
        inspectorEl.replaceChildren(
          el(
            "div",
            { className: "bcb-fleet-top" },
            el("span", { className: "bcb-fl" }, "Worker Inspector"),
            el(
              "button",
              {
                type: "button",
                className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
                onClick: () => engine.setSelectedTarget(null),
              },
              "Clear",
            ),
          ),
          renderWorkerCard(w),
        );
        return;
      }
    }
    inspectorEl.replaceChildren(renderStationOrOverview(snap));
  }

  function clearHover(): void {
    lastPointerClient = null;
    canvas.style.cursor = "default";
    engine.setHoveredTarget(null);
    tooltipEl.setAttribute("hidden", "hidden");
  }

  function drawCanvasBitmap(snap: EngineSnapshot): void {
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const dpr = currentDpr || 1;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    renderWorkshopFrame(ctx, {
      workers: snap.workers,
      theme: snap.theme,
      workshopTheme: snap.workshopTheme,
      idleTick: snap.idleTick,
      stuckCount: snap.stuckCount,
      selectedTarget: snap.selectedTarget,
      hoveredTarget: snap.hoveredTarget,
      omitBubbles: true,
    });
  }

  function updateTooltip(target: HitTarget | null, snap: EngineSnapshot): void {
    if (!target) {
      if (lastTooltipKey !== "") {
        lastTooltipKey = "";
        tooltipEl.setAttribute("hidden", "hidden");
      }
      return;
    }

    let title = "";
    let detail = "";
    if (target.kind === "worker") {
      const w = snap.workers.find((item) => item.id === target.workerId);
      if (!w) {
        if (lastTooltipKey !== "") {
          lastTooltipKey = "";
          tooltipEl.setAttribute("hidden", "hidden");
        }
        return;
      }
      title = `${w.name} (${w.role})`;
      detail = w.blockedReason
        ? `STUCK: ${w.blockedReason}`
        : `${w.stage} · ${w.lastTitle || "No recent activity"} · ${formatShortTime(w.lastUpdated)}`;
    } else {
      const st = getStationDef(target.station);
      const count = snap.workers.filter((w) => w.station === target.station).length;
      title = `${st.label} (${count})`;
      detail = st.subtitle;
    }

    const sxRounded = Math.round(target.sx);
    const syRounded = Math.round(target.sy);
    const tipKey = `${title}|${detail}|${sxRounded}|${syRounded}`;
    if (tipKey === lastTooltipKey) return;
    lastTooltipKey = tipKey;

    tooltipEl.replaceChildren(
      el("div", { className: "bcb-workshop-tooltip-title" }, title),
      el("div", { className: "bcb-workshop-tooltip-detail" }, detail),
    );
    tooltipEl.removeAttribute("hidden");

    const frameW = canvas.clientWidth || LOGICAL_W;
    const frameH = canvas.clientHeight || LOGICAL_H;
    const pxX = (target.sx / LOGICAL_W) * frameW;
    const pxY = (target.sy / LOGICAL_H) * frameH;
    const tipW = tooltipEl.offsetWidth || 160;
    const tipH = tooltipEl.offsetHeight || 36;
    const clampedX = Math.max(6, Math.min(frameW - tipW - 6, Math.round(pxX - tipW / 2)));
    const clampedY = Math.max(6, Math.min(frameH - tipH - 6, Math.round(pxY - tipH - 22)));
    tooltipEl.style.left = `${clampedX}px`;
    tooltipEl.style.top = `${clampedY}px`;
  }

  function updateDomCallouts(snap: EngineSnapshot): void {
    const placed: Array<{ cx: number; cy: number; name: string; msg: string; isStuck: boolean; accent: string }> = [];

    for (const w of snap.workers) {
      const isStuck = w.stage === "stuck" || w.status.toUpperCase() === "STUCK" || Boolean(w.blockedReason);
      const isSel = snap.selectedTarget?.kind === "worker" && snap.selectedTarget.workerId === w.id;
      const msg = w.bubbleText || (isStuck ? "STUCK!" : isSel ? w.stage : null);
      if (!msg) continue;

      const pos = gridToScreen(w.x, w.y);
      const cx = Math.max(110, Math.min(HD_W - 110, Math.round(pos.sx * HD_SCALE)));
      let cy = Math.max(54, Math.min(HD_H - 42, Math.round(pos.sy * HD_SCALE - 46)));
      for (let pass = 0; pass < 3; pass++) {
        let bumped = false;
        for (const prev of placed) {
          if (Math.abs(cx - prev.cx) < 175 && Math.abs(cy - prev.cy) < 34) {
            cy = Math.max(48, prev.cy - 34);
            bumped = true;
          }
        }
        if (!bumped) break;
      }
      const prof = resolveBotAppearance(w);
      placed.push({ cx, cy, name: w.name, msg, isStuck, accent: prof.accent });
    }

    const nextKey = placed
      .map((p) => `${p.cx}:${p.cy}:${p.name}:${p.msg}:${p.isStuck ? 1 : 0}:${p.accent}`)
      .join("|");
    if (nextKey === lastCalloutsKey) return;
    lastCalloutsKey = nextKey;

    const pills = placed.map((p) => {
      const pill = el(
        "div",
        { className: `bcb-workshop-callout${p.isStuck ? " is-alert" : ""}` },
        el("span", {
          className: "bcb-workshop-callout-dot",
          attrs: { style: `background:${p.isStuck ? "#f43f5e" : p.accent}` },
        }),
        el("span", { className: "bcb-workshop-callout-name" }, p.name),
        el("span", {}, p.msg),
      );
      pill.style.left = `${((p.cx / HD_W) * 100).toFixed(2)}%`;
      pill.style.top = `${((p.cy / HD_H) * 100).toFixed(2)}%`;
      return pill;
    });
    calloutsEl.replaceChildren(...pills);
  }

  function handleRender(snap: EngineSnapshot): void {
    if (lastPointerClient && snap.hasActiveWalk) {
      const pt = toLogicalCoords(lastPointerClient);
      if (pt) {
        const refreshed = hitTestWorkshop(pt.sx, pt.sy, snap.workers, STATIONS);
        canvas.style.cursor = refreshed ? "pointer" : "default";
        engine.setHoveredTargetSilent(refreshed);
      }
    }
    updateCanvasScale(false);
    const latestSnap = engine.getSnapshot();
    drawCanvasBitmap(latestSnap);
    updateDomCallouts(latestSnap);
    updateStatusAndControls(latestSnap);
    updateLegend(latestSnap);
    updateEmptyCta(latestSnap);
    updateInspector(latestSnap);
    updateTooltip(latestSnap.hoveredTarget, latestSnap);
  }

  const engine = new WorkshopEngine(handleRender);
  engine.setMotionMode(detectInitialMotionMode());
  if (opts.initialTheme) engine.setTheme(opts.initialTheme);
  if (opts.initialWorkshopTheme) engine.setWorkshopTheme(opts.initialWorkshopTheme);

  function toLogicalCoords(ev: { clientX: number; clientY: number }): { sx: number; sy: number } | null {
    const rect = canvas.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    return {
      sx: ((ev.clientX - rect.left) / rect.width) * LOGICAL_W,
      sy: ((ev.clientY - rect.top) / rect.height) * LOGICAL_H,
    };
  }

  canvas.addEventListener("pointermove", (ev) => {
    lastPointerClient = { clientX: ev.clientX, clientY: ev.clientY };
    const pt = toLogicalCoords(ev);
    if (!pt) return;
    const snap = engine.getSnapshot();
    const target = hitTestWorkshop(pt.sx, pt.sy, snap.workers, STATIONS);
    canvas.style.cursor = target ? "pointer" : "default";
    engine.setHoveredTarget(target);
    updateTooltip(target, snap);
  });

  canvas.addEventListener("pointerleave", () => {
    clearHover();
  });

  canvas.addEventListener("click", (ev) => {
    const pt = toLogicalCoords(ev);
    if (!pt) return;
    const snap = engine.getSnapshot();
    const target = hitTestWorkshop(pt.sx, pt.sy, snap.workers, STATIONS);
    engine.setSelectedTarget(target);
  });

  canvas.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      engine.setSelectedTarget(null);
    } else if (ev.key === "t" || ev.key === "T") {
      const cur = engine.getSnapshot().workshopTheme;
      const idx = THEME_OPTIONS.findIndex((o) => o.id === cur);
      const next = THEME_OPTIONS[(idx + 1) % THEME_OPTIONS.length].id;
      engine.setWorkshopTheme(next);
      opts.onWorkshopThemeChange?.(next);
    }
  });

  motionBtnEl.addEventListener("click", () => {
    const next: MotionMode = engine.getSnapshot().motionMode === "auto" ? "static" : "auto";
    engine.setMotionMode(next);
  });

  let motionQuery: MediaQueryList | null = null;
  const onMotionPrefChange = (ev: MediaQueryListEvent): void => {
    engine.setMotionMode(ev.matches ? "static" : "auto");
  };
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    try {
      motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
      if (typeof motionQuery.addEventListener === "function") {
        motionQuery.addEventListener("change", onMotionPrefChange);
      }
    } catch {
      motionQuery = null;
    }
  }

  let resizeObserver: ResizeObserver | null = null;
  if (typeof ResizeObserver === "function") {
    resizeObserver = new ResizeObserver(() => updateCanvasScale());
    resizeObserver.observe(canvasFrameEl);
  }
  const onWindowResize = () => updateCanvasScale();
  if (typeof window !== "undefined") {
    window.addEventListener("resize", onWindowResize);
  }
  updateCanvasScale();

  return {
    element: rootEl,
    syncSnapshot(input: WorkshopSnapshotInput): void {
      lastBots = input.bots;
      lastProposals = input.proposals;
      lastExceptions = input.exceptions;
      const stuckExceptions = input.exceptions.filter((e) => e.kind === "STUCK").length;
      engine.syncBots(lastBots, stuckExceptions);
      updateCanvasScale();
    },
    setVisible(visible: boolean): void {
      if (!visible) clearHover();
      engine.setVisible(visible);
      if (visible) {
        if (typeof queueMicrotask === "function") {
          queueMicrotask(() => updateCanvasScale());
        } else {
          updateCanvasScale();
        }
      }
    },
    setHidden(hidden: boolean): void {
      if (hidden) clearHover();
      engine.setHidden(hidden);
    },
    setTheme(theme: ThemeMode): void {
      engine.setTheme(theme);
    },
    setWorkshopTheme(theme: WorkshopThemeId): void {
      engine.setWorkshopTheme(theme);
    },
    dispose(): void {
      engine.dispose();
      resizeObserver?.disconnect();
      if (motionQuery && typeof motionQuery.removeEventListener === "function") {
        motionQuery.removeEventListener("change", onMotionPrefChange);
      }
      if (typeof window !== "undefined") {
        window.removeEventListener("resize", onWindowResize);
      }
    },
  };
}
