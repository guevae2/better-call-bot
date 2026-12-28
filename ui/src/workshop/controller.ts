import { DEPARTMENT_LABELS, formatPlainStage, formatRelativeTime, WORKSHOP_ROOM_GUIDE } from "../departments.ts";
import { el, formatShortTime } from "../dom.ts";
import type { BotFleetItem, ExceptionItem, ProposalItem, SprintStateSummary } from "../types.ts";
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
import {
  computeSimulatedStage,
  filterVisibleWorkshopBots,
  getSimulateIntervalMs,
  getStationWorkerCounts,
  isSprintFocusActive,
} from "./router.ts";
import type {
  FloorFilterMode,
  HitTarget,
  MotionMode,
  StationId,
  ThemeMode,
  WorkshopThemeId,
  WorkshopWorkerState,
} from "./types.ts";

export { filterVisibleWorkshopBots, isSprintFocusActive };

const THEME_OPTIONS: ReadonlyArray<{ id: WorkshopThemeId; label: string; title: string }> = [
  { id: "studio", label: "Studio", title: "Architectural Studio" },
  { id: "skyship", label: "Skyship", title: "Skyship Deck" },
  { id: "island", label: "Island", title: "Painted Island" },
  { id: "cyber", label: "Cyber", title: "Cyber Command" },
];

export const MAX_VISIBLE_CALLOUTS = 6;
const ACTIVE_WORK_STAGES = new Set(["pulling_inbox", "worktree", "running_tests", "scoring"]);

export function formatCompactBotStatus(
  stage: string,
  rawRole: string,
  status: string,
  botName = "",
  isBooting = false,
): string {
  if (isBooting) return "booting";
  const st = (stage || "idle").toLowerCase();
  if (st === "stuck" || (status || "").toUpperCase() === "STUCK") return "stuck";
  const role = (rawRole || "").toLowerCase();
  const name = (botName || "").toLowerCase();
  if (st === "pulling_inbox") {
    if (role === "project_researcher" || name.includes("research")) return "researching";
    if (name.includes("plan")) return "planning";
    if (name.includes("audit") || role === "security_hunter") return "auditing";
    if (name.includes("manager") || name === "pm") return "delegating";
    return "reading";
  }
  if (st === "worktree") return "coding";
  if (st === "running_tests") {
    return name.includes("audit") || role === "security_hunter" ? "auditing" : "testing";
  }
  if (st === "scoring") return "scoring";
  if (st === "ready") return "ready";
  return "idle";
}

function formatStreamTime(iso?: string | null): string {
  if (!iso) return "--:--:--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(11, 19) || "--:--:--";
  return d.toTimeString().slice(0, 8);
}

export interface WorkshopControllerOptions {
  initialTheme?: ThemeMode;
  initialWorkshopTheme?: WorkshopThemeId;
  onWorkshopThemeChange?: (theme: WorkshopThemeId) => void;
  onOpenMorningReview: () => void;
  onOpenFleet: () => void;
  onAddBotInFleet: () => void;
  onRunBot?: (botKey: string) => void;
  onToggleBot?: (botKey: string, nextEnabled: boolean) => void;
  onClearStuck?: (botKey: string) => void;
  onRetryStronger?: (botKey: string) => void;
  onCopyThread?: (convId: string) => void;
}

export interface WorkshopSnapshotInput {
  bots: readonly BotFleetItem[];
  proposals: readonly ProposalItem[];
  exceptions: readonly ExceptionItem[];
  sprintState?: SprintStateSummary | null;
  bootingBotKeys?: ReadonlySet<string>;
  summonedThreads?: Readonly<Record<string, { conversationId: string; startedAtMs: number }>>;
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
  let lastSprintState: SprintStateSummary | null = null;
  let lastBootingKeys: ReadonlySet<string> = new Set();
  let lastSummonedThreads: Readonly<Record<string, { conversationId: string; startedAtMs: number }>> =
    Object.create(null);
  let floorFilter: FloorFilterMode = "auto";
  let spotlightEnabled = true;
  let lastIsSprintFocus = false;
  let lastAutoCount = 0;
  let lastTotalCount = 0;
  let lastPointerClient: { clientX: number; clientY: number } | null = null;
  let lastInspectorKey = "";
  let lastLegendKey = "";
  let lastCalloutsKey = "";
  let lastTooltipKey = "";
  let lastStreamKey = "";
  let lastStreamBotId = "";
  let lastEmptyCtaMode = "";
  let streamOpen = false;
  let streamBotId: string | null = null;
  let roomGuideOpen = false;
  let simulateRunning = false;
  let simulateTick = 0;
  let simulateTimer: number | null = null;
  let simulateIntervalMs = 0;
  let lastInspectorTrigger: HTMLElement | null = null;
  let lastInspectorFocusKey: string | null = null;
  let lastInspectorStationId: string | null = null;
  let inspectorWasOpen = false;
  let currentDpr = 0;

  const canvas = el("canvas", {
    className: "bcb-workshop-canvas",
    ariaLabel: "2.5D Isometric Workshop Floor",
    attrs: { width: HD_W, height: HD_H, tabindex: "0" },
  });

  const calloutsEl = el("div", { className: "bcb-workshop-callouts" });
  const moreBtnEl = el("button", {
    type: "button",
    className: "bcb-workshop-callout-more",
    attrs: { hidden: "hidden", "aria-label": "View additional bots in Live Stream" },
    onClick: () => {
      if (!streamOpen) {
        setStreamPanelOpen(true);
      } else {
        streamPanelEl.focus({ preventScroll: true });
        if (typeof streamPanelEl.scrollIntoView === "function") {
          streamPanelEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      }
    },
  });
  const tooltipEl = el("div", { className: "bcb-workshop-tooltip", attrs: { hidden: "hidden" } });
  const inspectorEl = el("aside", {
    className: "bcb-workshop-inspector bcb-slide-inspector",
    ariaLabel: "Bot inspector",
    attrs: { hidden: "hidden", tabindex: "-1" },
  });
  const stageEl = el("div", { className: "bcb-workshop-stage" }, canvas, calloutsEl, moreBtnEl, tooltipEl, inspectorEl);
  const emptyCtaEl = el("div", {
    className: "bcb-workshop-empty-cta",
    attrs: { hidden: "hidden" },
  });
  const dockEl = el("div", {
    className: "bcb-workshop-dock",
    attrs: { role: "toolbar", "aria-label": "Workshop controls" },
  });
  const canvasFrameEl = el(
    "div",
    { className: "bcb-workshop-canvas-frame" },
    stageEl,
    dockEl,
    emptyCtaEl,
  );

  const statusPillEl = el("span", { className: "bcb-badge bcb-badge-neutral" }, "Paused");
  const streamBtnEl = el(
    "button",
    {
      type: "button",
      className: "bcb-btn bcb-btn-sm",
      dataset: { focusKey: "workshop:stream-toggle" },
      attrs: { "aria-expanded": "false", title: "Toggle collapsible Live Log panel" },
    },
    "Live Log",
  );
  const simulateBtnEl = el(
    "button",
    {
      type: "button",
      className: "bcb-btn bcb-btn-sm",
      dataset: { focusKey: "workshop:simulate-toggle" },
      attrs: { "aria-pressed": "false", title: "Preview staggered bot movement on the floor (5s gap, read-only)" },
    },
    "Simulate",
  );
  const motionBtnEl = el("button", {
    type: "button",
    className: "bcb-btn bcb-btn-sm",
    dataset: { focusKey: "workshop:motion-toggle" },
  });
  const autoFilterBtnEl = el(
    "button",
    {
      type: "button",
      className: "bcb-workshop-theme-btn is-active",
      dataset: { floorFilter: "auto", focusKey: "workshop:filter:auto" },
      attrs: { "aria-pressed": "true", title: "Show active sprint squad (or enabled bots when idle) + STUCK safety override" },
    },
    "Enabled (0)",
  );
  const allFilterBtnEl = el(
    "button",
    {
      type: "button",
      className: "bcb-workshop-theme-btn",
      dataset: { floorFilter: "all", focusKey: "workshop:filter:all" },
      attrs: { "aria-pressed": "false", title: "Show all configured bots on the floor" },
    },
    "All Bots (0)",
  );
  const filterGroupEl = el(
    "div",
    {
      className: "bcb-workshop-filter-group",
      attrs: { role: "group", "aria-label": "Workshop floor visibility filter" },
    },
    autoFilterBtnEl,
    allFilterBtnEl,
  );
  const spotlightBtnEl = el(
    "button",
    {
      type: "button",
      className: "bcb-btn bcb-btn-sm bcb-workshop-spotlight-btn is-active",
      dataset: { focusKey: "workshop:spotlight-toggle" },
      attrs: { "aria-pressed": "true", title: "Dim parked idle bots to keep active and stuck workers prominent" },
    },
    "Spotlight: ON",
  );
  const roomGuideBtnEl = el(
    "button",
    {
      type: "button",
      className: "bcb-btn bcb-btn-sm",
      dataset: { focusKey: "workshop:room-guide" },
      attrs: { "aria-expanded": "false", title: "Show plain-English Workshop room guide" },
    },
    "? Rooms",
  );
  const roomGuideEl = el(
    "div",
    {
      className: "bcb-workshop-room-guide",
      attrs: { hidden: "hidden", role: "region", "aria-label": "Workshop room guide" },
    },
    el("strong", { className: "bcb-fl" }, "Rooms:"),
    ...WORKSHOP_ROOM_GUIDE.map((item) =>
      el("span", { className: "bcb-badge bcb-badge-neutral" }, `${item.station} = ${item.plain}`),
    ),
  );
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
          dataset: { workshopTheme: opt.id, focusKey: `workshop:theme:${opt.id}` },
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
  const streamPanelEl = el("aside", {
    className: "bcb-workshop-stream",
    ariaLabel: "Live worker activity log",
    attrs: { hidden: "hidden", tabindex: "-1" },
  });

  dockEl.replaceChildren(filterGroupEl, spotlightBtnEl, simulateBtnEl, streamBtnEl, themeGroupEl);

  const toolbarEl = el(
    "div",
    { className: "bcb-workshop-toolbar" },
    el(
      "div",
      { className: "bcb-workshop-toolbar-left" },
      el("strong", {}, "Workshop"),
      statusPillEl,
      roomGuideBtnEl,
    ),
    el("div", { className: "bcb-workshop-toolbar-right" }, motionBtnEl),
  );

  const stageWrapEl = el(
    "div",
    { className: "bcb-workshop-stage-wrap" },
    canvasFrameEl,
    streamPanelEl,
  );

  const simHintEl = el("div", {
    className: "bcb-confirm-detail bcb-workshop-sim-hint",
    attrs: { role: "status", hidden: "hidden" },
  });

  const rootEl = el(
    "section",
    { className: "bcb-workshop-shell", ariaLabel: "2.5D Isometric Workshop" },
    toolbarEl,
    roomGuideEl,
    legendBarEl,
    stageWrapEl,
    simHintEl,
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

    const autoLabel = lastIsSprintFocus ? `Squad (${lastAutoCount})` : `Enabled (${lastAutoCount})`;
    const allLabel = `All Bots (${lastTotalCount})`;
    if (autoFilterBtnEl.textContent !== autoLabel) autoFilterBtnEl.textContent = autoLabel;
    if (allFilterBtnEl.textContent !== allLabel) allFilterBtnEl.textContent = allLabel;
    const isAuto = snap.floorFilter === "auto";
    autoFilterBtnEl.classList.toggle("is-active", isAuto);
    autoFilterBtnEl.setAttribute("aria-pressed", isAuto ? "true" : "false");
    allFilterBtnEl.classList.toggle("is-active", !isAuto);
    allFilterBtnEl.setAttribute("aria-pressed", !isAuto ? "true" : "false");

    const spotLabel = snap.spotlightEnabled ? "Spotlight: ON" : "Spotlight: OFF";
    if (spotlightBtnEl.textContent !== spotLabel) spotlightBtnEl.textContent = spotLabel;
    spotlightBtnEl.classList.toggle("is-active", snap.spotlightEnabled);
    spotlightBtnEl.setAttribute("aria-pressed", snap.spotlightEnabled ? "true" : "false");

    const simLabel = simulateRunning ? "Pause Sim" : "Simulate";
    if (simulateBtnEl.textContent !== simLabel) simulateBtnEl.textContent = simLabel;
    simulateBtnEl.classList.toggle("bcb-btn-primary", simulateRunning);
    simulateBtnEl.setAttribute("aria-pressed", simulateRunning ? "true" : "false");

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

    const activeEl = typeof document !== "undefined" ? (document.activeElement as HTMLElement | null) : null;
    const focusedStationId =
      activeEl && legendBarEl.contains(activeEl) ? activeEl.dataset?.stationId ?? null : null;

    const chips: HTMLElement[] = getClickableStations().map((st) => {
      const rawCount = counts[st.id as StationId] ?? 0;
      const count = st.id === "stuck_alarm" ? Math.max(rawCount, snap.stuckCount) : rawCount;
      const isSelected = selStation === st.id;
      const isAlertHot = st.id === "stuck_alarm" && count > 0;
      return el(
        "button",
        {
          type: "button",
          className: `bcb-workshop-legend-chip${isSelected ? " is-active" : ""}${isAlertHot ? " is-alert" : ""}`,
          dataset: { stationId: st.id },
          attrs: { "aria-pressed": isSelected ? "true" : "false" },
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
        el("span", { className: `bcb-badge ${isAlertHot ? "bcb-badge-danger" : "bcb-badge-neutral"}` }, String(count)),
      );
    });
    legendBarEl.replaceChildren(...chips);
    if (focusedStationId) {
      const match = legendBarEl.querySelector(`[data-station-id="${escapeSelectorValue(focusedStationId)}"]`) as HTMLElement | null;
      match?.focus?.();
    }
  }

  function updateEmptyCta(snap: EngineSnapshot): void {
    canvasFrameEl.classList.toggle("is-empty", snap.workers.length === 0);
    if (snap.workers.length > 0) {
      emptyCtaEl.setAttribute("hidden", "hidden");
      if (emptyCtaEl.childElementCount > 0) emptyCtaEl.replaceChildren();
      lastEmptyCtaMode = "";
      return;
    }
    emptyCtaEl.removeAttribute("hidden");
    const nextMode = lastBots.length > 0 && snap.floorFilter === "auto"
      ? `filtered:${lastBots.length}:${lastIsSprintFocus ? 1 : 0}`
      : "none";
    if (nextMode === lastEmptyCtaMode && emptyCtaEl.childElementCount > 0) return;
    lastEmptyCtaMode = nextMode;

    if (lastBots.length > 0 && snap.floorFilter === "auto") {
      emptyCtaEl.replaceChildren(
        el(
          "div",
          { className: "bcb-empty-title" },
          lastIsSprintFocus ? "No sprint squad bots visible yet" : "No enabled bots on the workshop floor",
        ),
        el(
          "div",
          { className: "bcb-confirm-detail" },
          lastIsSprintFocus
            ? `${lastBots.length} configured bot${lastBots.length === 1 ? "" : "s"} hidden outside the active sprint squad.`
            : `${lastBots.length} configured bot${lastBots.length === 1 ? "" : "s"} currently disabled. Switch to All Bots to view them.`,
        ),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-primary bcb-btn-sm",
            dataset: { focusKey: "workshop:show-all-bots" },
            onClick: () => setFloorFilter("all"),
          },
          `Show All Bots (${lastBots.length})`,
        ),
      );
      return;
    }

    emptyCtaEl.replaceChildren(
      el("div", { className: "bcb-empty-title" }, "No bots on the workshop floor"),
      el(
        "div",
        { className: "bcb-confirm-detail" },
        "Create a bot in Bots-Profile to watch bots work across stations.",
      ),
      el(
        "button",
        {
          type: "button",
          className: "bcb-btn bcb-btn-primary bcb-btn-sm",
          dataset: { focusKey: "workshop:create-bot" },
          onClick: () => opts.onAddBotInFleet(),
        },
        "+ Create New Bot",
      ),
    );
  }

  function getBotClearableState(w: WorkshopWorkerState): {
    rawBot: BotFleetItem | undefined;
    rawStatusUpper: string;
    rawStage: string;
    canClearStuck: boolean;
  } {
    const rawBot = lastBots.find((b) => b.bot_key === w.id);
    const rawStatusUpper = (rawBot?.status || w.status || "idle").toUpperCase();
    const rawStage = (
      rawBot
        ? (rawBot.stage ?? "")
        : rawStatusUpper === "ERROR" || rawStatusUpper === "BLOCKED"
          ? ""
          : (w.stage || "")
    ).toLowerCase();
    const canClearStuck = rawStatusUpper === "STUCK" || rawStage === "stuck";
    return { rawBot, rawStatusUpper, rawStage, canClearStuck };
  }

  function renderWorkerCard(w: WorkshopWorkerState): HTMLElement {
    const st = getStationDef(w.station);
    const matchingProposals = lastProposals.filter((p) => p.bot_name === w.name).length;
    const { rawBot, rawStatusUpper, canClearStuck } = getBotClearableState(w);
    const isRunBlocked = canClearStuck || rawStatusUpper === "ERROR" || w.stage === "stuck";
    const isStuck = w.stage === "stuck" || canClearStuck || Boolean(w.blockedReason);
    const lastFailureSig = rawBot?.last_failure_sig ?? w.lastFailureSig ?? null;
    const rescueAttempted = rawBot?.rescue_attempted ?? w.rescueAttempted ?? false;
    const staleSec = rawBot?.stale_stage_seconds ?? w.staleStageSeconds ?? null;
    const showRecoveryRows = isStuck || Boolean(lastFailureSig) || rescueAttempted;
    return el(
      "div",
      { className: "bcb-workshop-inspector-body" },
      el(
        "div",
        { className: "bcb-card-title-row" },
        el("strong", { className: "bcb-bot-name bcb-mono" }, w.name),
        el("span", { className: "bcb-badge bcb-badge-info" }, DEPARTMENT_LABELS[w.department] || w.department),
        !w.enabled ? el("span", { className: "bcb-badge bcb-badge-neutral" }, "Off") : null,
        el(
          "span",
          {
            className: `bcb-badge ${isStuck ? "bcb-badge-danger" : w.enabled ? "bcb-badge-success" : "bcb-badge-neutral"}`,
            title: w.stage,
          },
          formatPlainStage(w.stage, w.status),
        ),
        typeof staleSec === "number" && staleSec > 0
          ? el("span", { className: "bcb-badge bcb-badge-warning" }, `Stale ${Math.max(1, Math.round(staleSec / 60))}m`)
          : null,
      ),
      rawBot?.stage_note
        ? el("div", { className: "bcb-confirm-detail bcb-stage-note", title: rawBot.stage_note }, rawBot.stage_note)
        : null,
      el(
        "div",
        { className: "bcb-workshop-kv" },
        el("span", { className: "bcb-fl" }, "Role"),
        el("span", { className: "bcb-mono" }, w.rawRole),
        el("span", { className: "bcb-fl" }, "Station"),
        el("span", {}, st.label),
        el("span", { className: "bcb-fl" }, "Last Bundle"),
        el("span", {}, w.lastTitle || "No recent activity"),
        el("span", { className: "bcb-fl" }, "Last Updated"),
        el("span", { title: formatShortTime(w.lastUpdated) }, formatRelativeTime(w.lastUpdated)),
        el("span", { className: "bcb-fl" }, "Blocked Reason"),
        el(
          "span",
          {
            className: w.blockedReason
              ? "bcb-badge bcb-badge-danger bcb-workshop-blocked-badge"
              : "bcb-confirm-detail",
          },
          w.blockedReason || "\u2014",
        ),
        ...(showRecoveryRows
          ? [
              el("span", { className: "bcb-fl" }, "Error Fingerprint"),
              el("span", { className: "bcb-mono" }, lastFailureSig || "\u2014"),
              el("span", { className: "bcb-fl" }, "Rescue Attempted"),
              el(
                "span",
                { className: `bcb-badge ${rescueAttempted ? "bcb-badge-warning" : "bcb-badge-neutral"}` },
                rescueAttempted ? "Yes" : "No",
              ),
            ]
          : []),
      ),
      matchingProposals > 0
        ? el(
            "div",
            { className: "bcb-confirm-detail" },
            `${matchingProposals} proposal${matchingProposals === 1 ? "" : "s"} in For Review.`,
          )
        : null,
      el(
        "div",
        { className: "bcb-actions-group" },
        opts.onRunBot
          ? (() => {
              const realStage = (rawBot ? (rawBot.stage ?? "idle") : (simulateRunning ? "idle" : w.stage)).toLowerCase();
              const isWorking = ACTIVE_WORK_STAGES.has(realStage) || lastBootingKeys.has(w.id);
              return el(
                "button",
                {
                  type: "button",
                  className: "bcb-btn bcb-btn-primary bcb-btn-sm",
                  dataset: { focusKey: `workshop:run:${w.id}` },
                  disabled: !w.enabled || isRunBlocked || isWorking,
                  title: isWorking
                    ? "Worker is already running in background"
                    : isRunBlocked
                      ? canClearStuck
                        ? "Clear STUCK before running this worker"
                        : "Resolve worker error before running"
                      : !w.enabled
                        ? "Enable bot before running"
                        : "Run or summon this worker",
                  onClick: () => opts.onRunBot?.(w.id),
                },
                isWorking ? "Working..." : "Run / Summon",
              );
            })()
          : null,
        opts.onToggleBot && rawBot
          ? el(
              "button",
              {
                type: "button",
                className: "bcb-btn bcb-btn-sm",
                dataset: { focusKey: `workshop:toggle:${w.id}` },
                onClick: () => opts.onToggleBot?.(w.id, !rawBot.enabled),
              },
              rawBot.enabled ? "Pause" : "Enable",
            )
          : null,
        canClearStuck && opts.onRetryStronger
          ? el(
              "button",
              {
                type: "button",
                className: "bcb-btn bcb-btn-primary bcb-btn-sm",
                dataset: { focusKey: `workshop:retry-stronger:${w.id}` },
                disabled: !w.enabled,
                title: !w.enabled
                  ? "Enable bot before retrying"
                  : "Clear STUCK and open Run Task pre-filled with escalated tier & failure log",
                onClick: () => {
                  if (!w.enabled) return;
                  opts.onRetryStronger?.(w.id);
                },
              },
              "Retry Stronger",
            )
          : null,
        canClearStuck && opts.onClearStuck
          ? el(
              "button",
              {
                type: "button",
                className: "bcb-btn bcb-btn-danger bcb-btn-sm",
                dataset: { focusKey: `workshop:clear-stuck:${w.id}` },
                onClick: () => opts.onClearStuck?.(w.id),
              },
              "Clear STUCK",
            )
          : null,
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-sm",
            dataset: { focusKey: "workshop:open-review" },
            onClick: () => opts.onOpenMorningReview(),
          },
          "For Review",
        ),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-sm",
            dataset: { focusKey: "workshop:open-fleet" },
            onClick: () => opts.onOpenFleet(),
          },
          "Open in Bots-Profile",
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
      const capacity = stationId === "waiting_couch" ? 12 : 8;
      const overflow = Math.max(0, workersHere.length - capacity);
      const isAlertStation = stationId === "stuck_alarm";
      return el(
        "div",
        { className: "bcb-workshop-inspector-body" },
        el(
          "div",
          { className: "bcb-card-title-row" },
          el("strong", {}, st.label),
          el(
            "span",
            { className: `bcb-badge ${isAlertStation && workersHere.length > 0 ? "bcb-badge-danger" : "bcb-badge-neutral"}` },
            `${workersHere.length} bot${workersHere.length === 1 ? "" : "s"}`,
          ),
          overflow > 0
            ? el("span", { className: "bcb-badge bcb-badge-warning" }, `+${overflow} overflow`)
            : null,
        ),
        el("div", { className: "bcb-confirm-detail" }, st.subtitle),
        workersHere.length === 0
          ? el(
              "div",
              { className: "bcb-confirm-detail" },
              isAlertStation ? "No blocked or STUCK bots right now." : "No workers currently assigned to this station.",
            )
          : isAlertStation
            ? el(
                "div",
                { className: "bcb-workshop-alert-list" },
                ...workersHere.map((w) => {
                  const pos = gridToScreen(w.x, w.y);
                  const { rawBot, rawStatusUpper, canClearStuck } = getBotClearableState(w);
                  const failSig = rawBot?.last_failure_sig ?? w.lastFailureSig ?? null;
                  const rescued = rawBot?.rescue_attempted ?? w.rescueAttempted ?? false;
                  const alertBadge = canClearStuck
                    ? "STUCK"
                    : rawStatusUpper === "ERROR"
                      ? "ERROR"
                      : rawStatusUpper === "BLOCKED" || Boolean(w.blockedReason)
                        ? "BLOCKED"
                        : rawStatusUpper || "ALERT";
                  return el(
                    "div",
                    { className: "bcb-workshop-alert-card" },
                    el(
                      "button",
                      {
                        type: "button",
                        className: "bcb-workshop-worker-row",
                        dataset: { focusKey: `workshop:station-worker:${w.id}` },
                        onClick: () => {
                          engine.setSelectedTarget({
                            kind: "worker",
                            workerId: w.id,
                            station: w.station,
                            sx: pos.sx,
                            sy: pos.sy,
                          });
                        },
                      },
                      el("span", { className: "bcb-mono" }, w.name),
                      el("span", { className: "bcb-badge bcb-badge-danger" }, alertBadge),
                    ),
                    w.blockedReason
                      ? el("div", { className: "bcb-badge bcb-badge-danger bcb-workshop-blocked-badge" }, w.blockedReason)
                      : null,
                    el(
                      "div",
                      { className: "bcb-confirm-detail" },
                      `Sig: ${failSig || "\u2014"} \u00b7 Rescue attempted: ${rescued ? "Yes" : "No"}`,
                    ),
                    canClearStuck && (opts.onRetryStronger || opts.onClearStuck)
                      ? el(
                          "div",
                          { className: "bcb-actions-group" },
                          opts.onRetryStronger
                            ? el(
                                "button",
                                {
                                  type: "button",
                                  className: "bcb-btn bcb-btn-primary bcb-btn-sm",
                                  dataset: { focusKey: `workshop:alert-retry-stronger:${w.id}` },
                                  disabled: !w.enabled,
                                  title: !w.enabled
                                    ? "Enable bot before retrying"
                                    : "Clear STUCK and open Run Task pre-filled with escalated tier & failure log",
                                  onClick: () => {
                                    if (!w.enabled) return;
                                    opts.onRetryStronger?.(w.id);
                                  },
                                },
                                "Retry Stronger",
                              )
                            : null,
                          opts.onClearStuck
                            ? el(
                                "button",
                                {
                                  type: "button",
                                  className: "bcb-btn bcb-btn-danger bcb-btn-sm",
                                  dataset: { focusKey: `workshop:alert-clear-stuck:${w.id}` },
                                  onClick: () => opts.onClearStuck?.(w.id),
                                },
                                "Clear STUCK",
                              )
                            : null,
                        )
                      : el(
                          "div",
                          { className: "bcb-confirm-detail" },
                          rawStatusUpper === "ERROR"
                            ? "Resolve worker error before running."
                            : "Click worker to inspect blocked details.",
                        ),
                  );
                }),
              )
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
                      dataset: { focusKey: `workshop:station-worker:${w.id}` },
                      onClick: () => {
                        engine.setSelectedTarget({
                          kind: "worker",
                          workerId: w.id,
                          station: w.station,
                          sx: pos.sx,
                          sy: pos.sy,
                        });
                        if (streamOpen) {
                          streamBotId = w.id;
                          lastStreamKey = "";
                          updateStreamPanel(engine.getSnapshot());
                        }
                      },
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
              dataset: { focusKey: "workshop:open-review" },
              onClick: () => opts.onOpenMorningReview(),
            },
            "Open in For Review",
          ),
          el(
            "button",
            {
              type: "button",
              className: "bcb-btn bcb-btn-sm",
              dataset: { focusKey: "workshop:open-fleet" },
              onClick: () => opts.onOpenFleet(),
            },
            "Open in Bots-Profile",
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
            className: "bcb-btn bcb-btn-sm",
            dataset: { focusKey: "workshop:open-review" },
            onClick: () => opts.onOpenMorningReview(),
          },
          "For Review",
        ),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-sm",
            dataset: { focusKey: "workshop:open-fleet" },
            onClick: () => opts.onOpenFleet(),
          },
          "Open in Bots-Profile",
        ),
      ),
    );
  }

  function escapeSelectorValue(raw: string): string {
    if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
      return CSS.escape(raw);
    }
    return raw.replace(/["\\]/g, "\\$&");
  }

  function isBlockingOverlayOpen(): boolean {
    if (typeof document === "undefined") return false;
    return Boolean(document.querySelector(".bcb-drawer") || document.querySelector('.bcb-tip-btn[aria-expanded="true"]'));
  }

  function isSimEligible(b: BotFleetItem): boolean {
    return (
      Boolean(b.enabled) &&
      String(b.status || "").toUpperCase() !== "STUCK" &&
      String(b.stage || "").toLowerCase() !== "stuck"
    );
  }

  function closeInspectorAndRestoreFocus(): void {
    const restoreEl = lastInspectorTrigger;
    const restoreFocusKey = lastInspectorFocusKey;
    const restoreStationId = lastInspectorStationId;
    lastInspectorTrigger = null;
    lastInspectorFocusKey = null;
    lastInspectorStationId = null;
    engine.setSelectedTarget(null);
    let target: HTMLElement | null = null;
    if (
      restoreEl &&
      restoreEl.isConnected &&
      typeof restoreEl.focus === "function" &&
      restoreEl !== document.body &&
      !restoreEl.closest("[hidden]")
    ) {
      target = restoreEl;
    }
    if (!target && restoreFocusKey) {
      target = rootEl.querySelector(`[data-focus-key="${escapeSelectorValue(restoreFocusKey)}"]`) as HTMLElement | null;
    }
    if (!target && restoreStationId) {
      target = rootEl.querySelector(`[data-station-id="${escapeSelectorValue(restoreStationId)}"]`) as HTMLElement | null;
    }
    if (!target || target.closest("[hidden]")) target = canvas;
    if (target && typeof target.focus === "function") {
      try {
        target.focus({ preventScroll: true });
      } catch {
        // Ignore detached element focus failures.
      }
    }
  }

  function updateInspector(snap: EngineSnapshot): void {
    const isOpen = snap.selectedTarget !== null;
    const activeEl = typeof document !== "undefined" ? (document.activeElement as HTMLElement | null) : null;
    const savedInspFocusKey =
      activeEl && inspectorEl.contains(activeEl) ? activeEl.dataset?.focusKey ?? null : null;
    if (isOpen && !inspectorWasOpen) {
      if (activeEl && !inspectorEl.contains(activeEl)) {
        lastInspectorTrigger = activeEl;
        lastInspectorFocusKey = activeEl.dataset?.focusKey ?? null;
        lastInspectorStationId = activeEl.dataset?.stationId ?? null;
      }
    } else if (!isOpen) {
      lastInspectorTrigger = null;
      lastInspectorFocusKey = null;
      lastInspectorStationId = null;
    }
    inspectorWasOpen = isOpen;
    if (isOpen) {
      inspectorEl.removeAttribute("hidden");
    } else {
      inspectorEl.setAttribute("hidden", "hidden");
    }

    const selKey = snap.selectedTarget
      ? snap.selectedTarget.kind === "worker"
        ? `w:${snap.selectedTarget.workerId}`
        : `s:${snap.selectedTarget.station}`
      : "none";
    const propCountByBot = new Map<string, number>();
    for (const p of lastProposals) {
      if (p.bot_name) propCountByBot.set(p.bot_name, (propCountByBot.get(p.bot_name) ?? 0) + 1);
    }
    const botNoteByKey = new Map<string, string>();
    for (const b of lastBots) {
      if (b.stage_note) botNoteByKey.set(b.bot_key, b.stage_note);
    }
    const dataSig = snap.workers
      .map((w) => {
        const { rawStage, canClearStuck } = getBotClearableState(w);
        return `${w.id}:${w.department}:${w.enabled ? 1 : 0}:${lastBootingKeys.has(w.id) ? 1 : 0}:${w.rawRole}:${w.station}:${w.stage}:${rawStage}:${canClearStuck ? 1 : 0}:${w.status}:${w.walkProgress < 1 ? 1 : 0}:${propCountByBot.get(w.name) ?? 0}:${w.lastTitle ?? ""}:${w.blockedReason ?? ""}:${w.lastFailureSig ?? ""}:${w.rescueAttempted ? 1 : 0}:${w.staleStageSeconds ?? ""}:${w.lastUpdated ?? ""}:${botNoteByKey.get(w.id) ?? ""}`;
      })
      .join("|");
    const fullKey = `${snap.workshopTheme}::${snap.floorFilter}::${snap.spotlightEnabled ? 1 : 0}::${selKey}::${dataSig}::${lastProposals.length}::${lastExceptions.length}`;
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
            el("span", { className: "bcb-fl" }, "Bot Inspector"),
            el(
              "button",
              {
                type: "button",
                className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
                ariaLabel: "Close inspector",
                dataset: { focusKey: "workshop:clear-sel" },
                onClick: () => closeInspectorAndRestoreFocus(),
              },
              "\u00d7",
            ),
          ),
          renderWorkerCard(w),
        );
        if (savedInspFocusKey) {
          (inspectorEl.querySelector(`[data-focus-key="${escapeSelectorValue(savedInspFocusKey)}"]`) as HTMLElement | null)?.focus?.({ preventScroll: true });
        }
        return;
      }
    }
    const headerBar = isOpen
      ? el(
          "div",
          { className: "bcb-fleet-top" },
          el("span", { className: "bcb-fl" }, "Station Inspector"),
          el(
            "button",
            {
              type: "button",
              className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
              ariaLabel: "Close inspector",
              dataset: { focusKey: "workshop:clear-sel" },
              onClick: () => closeInspectorAndRestoreFocus(),
            },
            "\u00d7",
          ),
        )
      : null;
    inspectorEl.replaceChildren(
      ...(headerBar ? [headerBar] : []),
      renderStationOrOverview(snap),
    );
    if (savedInspFocusKey) {
      (inspectorEl.querySelector(`[data-focus-key="${escapeSelectorValue(savedInspFocusKey)}"]`) as HTMLElement | null)?.focus?.({ preventScroll: true });
    }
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
      spotlightEnabled: snap.spotlightEnabled,
      floorFilter: snap.floorFilter,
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
      const rawNote = lastBots.find((b) => b.bot_key === w.id)?.stage_note;
      title = `${w.name} (${w.role})`;
      detail = w.blockedReason
        ? `Needs attention: ${w.blockedReason}`
        : `${formatPlainStage(w.stage, w.status)} \u00b7 ${rawNote || w.lastTitle || "Idle on standby"} \u00b7 ${formatRelativeTime(w.lastUpdated)}`;
    } else {
      const st = getStationDef(target.station);
      const count = snap.workers.filter((w) => w.station === target.station).length;
      title = `${st.label} (${count})`;
      detail = st.subtitle;
    }

    const frameW = canvas.clientWidth || LOGICAL_W;
    const frameH = canvas.clientHeight || LOGICAL_H;
    const sxRounded = Math.round(target.sx);
    const syRounded = Math.round(target.sy);
    const tipKey = `${title}|${detail}|${sxRounded}|${syRounded}|${Math.round(frameW)}x${Math.round(frameH)}`;
    if (tipKey === lastTooltipKey) return;
    lastTooltipKey = tipKey;

    tooltipEl.replaceChildren(
      el("div", { className: "bcb-workshop-tooltip-title" }, title),
      el("div", { className: "bcb-workshop-tooltip-detail" }, detail),
    );
    tooltipEl.removeAttribute("hidden");

    const pxX = (target.sx / LOGICAL_W) * frameW;
    const pxY = (target.sy / LOGICAL_H) * frameH;
    const tipW = tooltipEl.offsetWidth || 160;
    const tipH = tooltipEl.offsetHeight || 36;
    const clampedX = Math.max(6, Math.min(frameW - tipW - 6, Math.round(pxX - tipW / 2)));
    const clampedY = Math.max(6, Math.min(frameH - tipH - 6, Math.round(pxY - tipH - 22)));
    tooltipEl.style.left = `${clampedX}px`;
    tooltipEl.style.top = `${clampedY}px`;
  }

  function setStreamPanelOpen(nextOpen: boolean, targetBotId?: string | null): void {
    streamOpen = nextOpen;
    if (typeof targetBotId === "string" && targetBotId) {
      streamBotId = targetBotId;
    }
    stageWrapEl.classList.toggle("has-stream", streamOpen);
    streamBtnEl.setAttribute("aria-expanded", streamOpen ? "true" : "false");
    streamBtnEl.classList.toggle("bcb-btn-primary", streamOpen);
    if (streamOpen) {
      streamPanelEl.removeAttribute("hidden");
    } else {
      streamPanelEl.setAttribute("hidden", "hidden");
    }
    lastStreamKey = "";
    lastCalloutsKey = "";
    clearHover();
    const curSnap = engine.getSnapshot();
    updateStreamPanel(curSnap);
    updateCanvasScale();
    updateDomCallouts(curSnap);
  }

  function updateStreamPanel(snap: EngineSnapshot): void {
    const activeCount = snap.workers.filter(
      (w) => ACTIVE_WORK_STAGES.has(w.stage) || lastBootingKeys.has(w.id),
    ).length;
    const btnLabel = activeCount > 0 ? `Live Log (${activeCount})` : "Live Log";
    if (streamBtnEl.textContent !== btnLabel) streamBtnEl.textContent = btnLabel;
    if (!streamOpen) return;

    const priorityOf = (w: WorkshopWorkerState): number => {
      if (lastBootingKeys.has(w.id) || ACTIVE_WORK_STAGES.has(w.stage)) return 0;
      if (w.stage === "stuck" || w.status.toUpperCase() === "STUCK") return 1;
      if (w.stage === "ready") return 2;
      return w.enabled ? 3 : 4;
    };
    const sorted = [...snap.workers].sort((a, b) => {
      const pd = priorityOf(a) - priorityOf(b);
      return pd !== 0 ? pd : a.name.localeCompare(b.name);
    });

    if (sorted.length === 0) {
      if (lastStreamKey === "empty") return;
      lastStreamKey = "empty";
      streamPanelEl.replaceChildren(
        el(
          "div",
          { className: "bcb-stream-head" },
          el("strong", {}, "Live Stream"),
          el(
            "button",
            {
              type: "button",
              className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
              ariaLabel: "Collapse stream panel",
              dataset: { focusKey: "workshop:stream-close" },
              onClick: () => setStreamPanelOpen(false),
            },
            "\u00d7",
          ),
        ),
        el("div", { className: "bcb-confirm-detail" }, "No bots configured yet."),
      );
      return;
    }

    if (!streamBotId || !sorted.some((w) => w.id === streamBotId)) {
      const selT = snap.selectedTarget;
      streamBotId =
        selT && selT.kind === "worker" && sorted.some((w) => w.id === selT.workerId)
          ? selT.workerId
          : sorted[0].id;
    }
    const selWorker = sorted.find((w) => w.id === streamBotId) ?? sorted[0];
    const { rawBot: selBot, rawStatusUpper: rawBotStatus, canClearStuck } = getBotClearableState(selWorker);
    const isBooting = lastBootingKeys.has(selWorker.id);
    const realSelStage = (selBot ? (selBot.stage ?? "idle") : (simulateRunning ? "idle" : selWorker.stage)).toLowerCase();
    const isWorking = isBooting || ACTIVE_WORK_STAGES.has(realSelStage);
    const isRunBlocked = canClearStuck || rawBotStatus === "ERROR" || selWorker.stage === "stuck";
    const threadInfo = Object.hasOwn(lastSummonedThreads, selWorker.id) ? lastSummonedThreads[selWorker.id] : undefined;
    const logs = Array.isArray(selBot?.stage_log) ? selBot.stage_log : [];

    const streamSig = [
      selWorker.id,
      selWorker.stage,
      realSelStage,
      selWorker.status,
      canClearStuck ? "1" : "0",
      selWorker.enabled ? "1" : "0",
      isBooting ? "1" : "0",
      threadInfo?.conversationId ?? "",
      sorted.map((w) => `${w.id}:${w.stage}:${w.status}:${w.enabled ? 1 : 0}:${lastBootingKeys.has(w.id) ? 1 : 0}`).join(","),
      logs.map((l) => `${l.ts}:${l.stage}:${l.note ?? ""}`).join("|"),
      selBot?.stage_note ?? "",
    ].join("::");
    if (streamSig === lastStreamKey) return;
    lastStreamKey = streamSig;
    const activeStreamEl = typeof document !== "undefined" ? (document.activeElement as HTMLElement | null) : null;
    const savedStreamFocusKey =
      activeStreamEl && streamPanelEl.contains(activeStreamEl) ? activeStreamEl.dataset?.focusKey ?? null : null;
    const prevFeedScrollTop =
      selWorker.id === lastStreamBotId
        ? (streamPanelEl.querySelector<HTMLElement>(".bcb-stream-feed")?.scrollTop ?? 0)
        : 0;
    lastStreamBotId = selWorker.id;

    const botChips = sorted.map((w) => {
      const prof = resolveBotAppearance(w);
      const compact = formatCompactBotStatus(w.stage, w.rawRole, w.status, w.name, lastBootingKeys.has(w.id));
      return el(
        "button",
        {
          type: "button",
          className: `bcb-stream-bot-chip${w.id === selWorker.id ? " is-active" : ""}`,
          dataset: { focusKey: `workshop:stream-bot:${w.id}` },
          title: `${w.name} (${compact})`,
          attrs: { "aria-pressed": w.id === selWorker.id ? "true" : "false" },
          onClick: () => {
            streamBotId = w.id;
            const pos = gridToScreen(w.x, w.y);
            engine.setSelectedTarget({ kind: "worker", workerId: w.id, station: w.station, sx: pos.sx, sy: pos.sy });
            lastStreamKey = "";
            updateStreamPanel(engine.getSnapshot());
          },
        },
        el("span", { className: "bcb-workshop-callout-dot", attrs: { style: `background:${prof.accent}` } }),
        `${w.name} \u00b7 ${compact}`,
      );
    });

    const feedRows: HTMLElement[] = [];
    if (isBooting) {
      feedRows.push(
        el(
          "div",
          { className: "bcb-stream-row" },
          el(
            "div",
            { className: "bcb-stream-row-top" },
            el("span", { className: "bcb-badge bcb-badge-info" }, "booting"),
            el("span", { className: "bcb-stream-ts" }, "live"),
          ),
          el("div", { className: "bcb-stream-note" }, "Summoned \u2014 waiting for background IDE chat to report first stage..."),
        ),
      );
    }
    const orderedLogs = [...logs].reverse();
    for (const item of orderedLogs) {
      const itemLabel = formatCompactBotStatus(String(item.stage || "idle"), selWorker.rawRole, "", selWorker.name, false);
      const cls =
        item.stage === "stuck"
          ? "bcb-badge-danger"
          : item.stage === "ready"
            ? "bcb-badge-success"
            : ACTIVE_WORK_STAGES.has(String(item.stage))
              ? "bcb-badge-info"
              : "bcb-badge-neutral";
      feedRows.push(
        el(
          "div",
          { className: "bcb-stream-row" },
          el(
            "div",
            { className: "bcb-stream-row-top" },
            el("span", { className: `bcb-badge ${cls}` }, itemLabel),
            el("span", { className: "bcb-stream-ts" }, formatStreamTime(item.ts)),
          ),
          el("div", { className: "bcb-stream-note" }, item.note || `Stage: ${item.stage}`),
        ),
      );
    }
    if (feedRows.length === 0 && selBot?.stage_note) {
      feedRows.push(
        el(
          "div",
          { className: "bcb-stream-row" },
          el(
            "div",
            { className: "bcb-stream-row-top" },
            el("span", { className: "bcb-badge bcb-badge-info" }, formatCompactBotStatus(selWorker.stage, selWorker.rawRole, selWorker.status, selWorker.name, false)),
            el("span", { className: "bcb-stream-ts" }, formatStreamTime(selBot.stage_updated_at)),
          ),
          el("div", { className: "bcb-stream-note" }, selBot.stage_note),
        ),
      );
    }
    if (feedRows.length === 0) {
      feedRows.push(el("div", { className: "bcb-confirm-detail" }, "No stream activity recorded yet."));
    }

    streamPanelEl.replaceChildren(
      el(
        "div",
        { className: "bcb-stream-head" },
        el("strong", {}, `Stream: ${selWorker.name}`),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
            ariaLabel: "Collapse stream panel",
            dataset: { focusKey: "workshop:stream-close" },
            onClick: () => setStreamPanelOpen(false),
          },
          "\u00d7",
        ),
      ),
      el("div", { className: "bcb-stream-bots" }, ...botChips),
      el("div", { className: "bcb-stream-feed" }, ...feedRows),
      el(
        "div",
        { className: "bcb-actions-group" },
        opts.onRunBot
          ? el(
              "button",
              {
                type: "button",
                className: "bcb-btn bcb-btn-primary bcb-btn-sm",
                dataset: { focusKey: `workshop:stream-summon:${selWorker.id}` },
                disabled: !selWorker.enabled || isRunBlocked || isWorking,
                onClick: () => opts.onRunBot?.(selWorker.id),
              },
              isWorking ? "Working..." : "Summon",
            )
          : null,
        canClearStuck && opts.onClearStuck
          ? el("button", { type: "button", className: "bcb-btn bcb-btn-danger bcb-btn-sm", dataset: { focusKey: `workshop:stream-clear-stuck:${selWorker.id}` }, onClick: () => opts.onClearStuck?.(selWorker.id) }, "Clear STUCK")
          : null,
        threadInfo?.conversationId && opts.onCopyThread
          ? el(
              "button",
              {
                type: "button",
                className: "bcb-btn bcb-btn-sm",
                dataset: { focusKey: `workshop:stream-thread:${selWorker.id}` },
                onClick: () => opts.onCopyThread?.(threadInfo.conversationId),
              },
              `Thread ${threadInfo.conversationId.slice(0, 6)}`,
            )
          : null,
        el("button", { type: "button", className: "bcb-btn bcb-btn-sm", dataset: { focusKey: "workshop:stream-review" }, onClick: () => opts.onOpenMorningReview() }, "For Review"),
      ),
    );
    const nextFeedEl = streamPanelEl.querySelector<HTMLElement>(".bcb-stream-feed");
    if (nextFeedEl && prevFeedScrollTop > 0) {
      nextFeedEl.scrollTop = prevFeedScrollTop;
    }
    if (savedStreamFocusKey) {
      (streamPanelEl.querySelector(`[data-focus-key="${escapeSelectorValue(savedStreamFocusKey)}"]`) as HTMLElement | null)?.focus?.({ preventScroll: true });
    }
  }

  function updateDomCallouts(snap: EngineSnapshot): void {
    interface CalloutCandidate {
      worker: WorkshopWorkerState;
      isStuck: boolean;
      isMuted: boolean;
      isSel: boolean;
      isHovered: boolean;
      isBooting: boolean;
      isActive: boolean;
      priority: number;
      statusWord: string;
    }
    const candidates: CalloutCandidate[] = [];
    for (const w of snap.workers) {
      const isStuck = w.stage === "stuck" || w.status.toUpperCase() === "STUCK" || Boolean(w.blockedReason);
      const isSel = snap.selectedTarget?.kind === "worker" && snap.selectedTarget.workerId === w.id;
      const isHovered = snap.hoveredTarget?.kind === "worker" && snap.hoveredTarget.workerId === w.id;
      const isBooting = lastBootingKeys.has(w.id);
      const isActive = isBooting || ACTIVE_WORK_STAGES.has(w.stage);
      const isReady = w.stage === "ready";
      const isDisabledInAll = snap.floorFilter === "all" && !w.enabled && !isStuck && !isActive;
      if (!isStuck && !isActive && !isReady && !isSel && !isHovered && !isDisabledInAll) {
        continue;
      }
      const statusWord = isDisabledInAll
        ? "Off"
        : formatCompactBotStatus(w.stage, w.rawRole, w.status, w.name, isBooting);
      const priority = isStuck ? 0 : isActive ? 1 : isSel ? 2 : isReady ? 3 : isHovered ? 4 : 5;
      candidates.push({
        worker: w,
        isStuck,
        isMuted: isDisabledInAll,
        isSel,
        isHovered,
        isBooting,
        isActive,
        priority,
        statusWord,
      });
    }
    candidates.sort((a, b) => (a.priority !== b.priority ? a.priority - b.priority : a.worker.name.localeCompare(b.worker.name)));

    const selectedOrPinned = candidates.filter((c) => c.isSel || c.isHovered);
    const others = candidates.filter((c) => !c.isSel && !c.isHovered);
    const visibleOthers = others.slice(0, MAX_VISIBLE_CALLOUTS);
    const overflowCount = Math.max(0, others.length - visibleOthers.length);
    const toPlace = [...selectedOrPinned, ...visibleOthers];

    const cssW = canvas.clientWidth || LOGICAL_W;
    const cssScale = Math.max(0.28, Math.min(1.5, cssW / HD_W));
    const edgeX = Math.min(260, Math.max(84, Math.round(78 / cssScale)));
    const minCy = Math.min(180, Math.max(40, Math.round(24 / cssScale)));
    const maxCy = HD_H - 12;
    const bumpX = Math.min(420, Math.max(152, Math.round(152 / cssScale)));
    const bumpY = Math.min(96, Math.max(28, Math.round(22 / cssScale)));
    const reserveMoreX = overflowCount > 0 ? HD_W - Math.round(92 / cssScale) : HD_W + 1;
    const reserveMoreY = overflowCount > 0 ? Math.round(44 / cssScale) : -1;

    const collidesAny = (x: number, y: number, list: ReadonlyArray<{ cx: number; cy: number }>): boolean => {
      if (overflowCount > 0 && x + edgeX > reserveMoreX && y < reserveMoreY + bumpY) {
        return true;
      }
      return list.some((prev) => Math.abs(x - prev.cx) < bumpX && Math.abs(y - prev.cy) < bumpY);
    };

    const placed: Array<{ cx: number; cy: number; name: string; statusWord: string; isStuck: boolean; isMuted: boolean; accent: string }> = [];
    for (const c of toPlace) {
      const w = c.worker;
      const pos = gridToScreen(w.x, w.y);
      const cx = Math.max(edgeX, Math.min(HD_W - edgeX, Math.round(pos.sx * HD_SCALE)));
      const baseCy = Math.max(minCy, Math.min(maxCy, Math.round(pos.sy * HD_SCALE - 44)));
      let cy = baseCy;
      if (collidesAny(cx, cy, placed)) {
        let resolved = false;
        for (let step = 1; step <= 6; step++) {
          const upCy = baseCy - step * bumpY;
          if (upCy >= minCy && !collidesAny(cx, upCy, placed)) {
            cy = upCy;
            resolved = true;
            break;
          }
          const downCy = baseCy + step * bumpY;
          if (downCy <= maxCy && !collidesAny(cx, downCy, placed)) {
            cy = downCy;
            resolved = true;
            break;
          }
        }
        if (!resolved) {
          cy = Math.max(minCy, Math.min(maxCy, baseCy));
        }
      }
      const prof = resolveBotAppearance(w);
      placed.push({ cx, cy, name: w.name, statusWord: c.statusWord, isStuck: c.isStuck, isMuted: c.isMuted, accent: prof.accent });
    }

    if (overflowCount > 0) {
      const moreText = `+${overflowCount} more`;
      const moreTitle = streamOpen
        ? `${overflowCount} more active/ready bot(s) — shown in Live Stream panel`
        : `${overflowCount} more active/ready bot(s) hidden to keep the floor clear — click to open Live Stream`;
      if (moreBtnEl.textContent !== moreText) moreBtnEl.textContent = moreText;
      if (moreBtnEl.title !== moreTitle) {
        moreBtnEl.title = moreTitle;
        moreBtnEl.setAttribute("aria-label", moreTitle);
      }
      moreBtnEl.removeAttribute("hidden");
    } else {
      moreBtnEl.setAttribute("hidden", "hidden");
    }

    const nextKey = `${Math.round(cssW)}::${overflowCount}::` + placed
      .map((p) => `${p.cx}:${p.cy}:${p.name}:${p.statusWord}:${p.isStuck ? 1 : 0}:${p.isMuted ? 1 : 0}:${p.accent}`)
      .join("|");
    if (nextKey === lastCalloutsKey) return;
    lastCalloutsKey = nextKey;

    const pills: HTMLElement[] = placed.map((p) => {
      const pill = el(
        "div",
        { className: `bcb-workshop-callout${p.isStuck ? " is-alert" : ""}${p.isMuted ? " is-muted" : ""}` },
        el("span", {
          className: "bcb-workshop-callout-dot",
          attrs: { style: `background:${p.isStuck ? "#f43f5e" : p.isMuted ? "#64748b" : p.accent}` },
        }),
        el("span", { className: "bcb-workshop-callout-name" }, p.name),
        el("span", { className: "bcb-workshop-callout-status" }, `\u00b7 ${p.statusWord}`),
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
    updateStreamPanel(latestSnap);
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
    if (target?.kind === "worker") {
      setStreamPanelOpen(true, target.workerId);
    }
  });

  function stopSimulate(): void {
    simulateRunning = false;
    simulateTick = 0;
    simulateIntervalMs = 0;
    if (simulateTimer !== null) {
      window.clearInterval(simulateTimer);
      simulateTimer = null;
    }
  }

  function scheduleSimulateTimer(eligibleCount: number): void {
    const nextIntervalMs = getSimulateIntervalMs(eligibleCount);
    if (simulateTimer !== null && simulateIntervalMs === nextIntervalMs) {
      return;
    }
    if (simulateTimer !== null) {
      window.clearInterval(simulateTimer);
      simulateTimer = null;
    }
    simulateIntervalMs = nextIntervalMs;
    simulateTimer = window.setInterval(() => {
      if (controllerDisposed) {
        stopSimulate();
        return;
      }
      if (!lastBots.some(isSimEligible)) {
        stopSimulate();
        applyFloorFilterAndSync();
        return;
      }
      simulateTick += 1;
      applyFloorFilterAndSync();
    }, nextIntervalMs);
  }

  function setSimHint(msg: string | null): void {
    if (!msg) {
      simHintEl.textContent = "";
      simHintEl.setAttribute("hidden", "hidden");
    } else {
      simHintEl.textContent = msg;
      simHintEl.removeAttribute("hidden");
    }
  }

  function applyFloorFilterAndSync(): void {
    const eligibleCount = lastBots.reduce((acc, b) => acc + (isSimEligible(b) ? 1 : 0), 0);
    if (eligibleCount > 0) {
      setSimHint(null);
    }
    if (simulateRunning) {
      if (eligibleCount === 0) {
        stopSimulate();
      } else {
        scheduleSimulateTimer(eligibleCount);
      }
    }
    let eligibleIdx = 0;
    const sourceBots = simulateRunning
      ? lastBots.map((b) =>
          isSimEligible(b)
            ? { ...b, stage: computeSimulatedStage(eligibleIdx++, eligibleCount, simulateTick) }
            : b,
        )
      : lastBots;
    const res = filterVisibleWorkshopBots({
      bots: sourceBots,
      sprintState: lastSprintState,
      proposals: lastProposals,
      bootingBotKeys: lastBootingKeys,
      floorFilter,
    });
    lastIsSprintFocus = res.isSprintFocus;
    lastAutoCount = res.autoCount;
    lastTotalCount = res.totalCount;
    const stuckExceptions = lastExceptions.filter((e) => e.kind === "STUCK").length;
    engine.setFloorFilter(floorFilter);
    engine.syncBots(res.visibleBots, stuckExceptions, res.reasons);
    const snap = engine.getSnapshot();
    updateStatusAndControls(snap);
    updateEmptyCta(snap);
    updateLegend(snap);
    updateInspector(snap);
    updateStreamPanel(snap);
    updateDomCallouts(snap);
  }

  function setFloorFilter(next: FloorFilterMode): void {
    if (floorFilter === next) return;
    floorFilter = next;
    applyFloorFilterAndSync();
  }

  autoFilterBtnEl.addEventListener("click", () => {
    setFloorFilter("auto");
  });

  allFilterBtnEl.addEventListener("click", () => {
    setFloorFilter("all");
  });

  spotlightBtnEl.addEventListener("click", () => {
    spotlightEnabled = !spotlightEnabled;
    engine.setSpotlightEnabled(spotlightEnabled);
    const snap = engine.getSnapshot();
    updateStatusAndControls(snap);
    updateInspector(snap);
  });

  streamBtnEl.addEventListener("click", () => {
    setStreamPanelOpen(!streamOpen);
  });

  simulateBtnEl.addEventListener("click", () => {
    if (simulateRunning) {
      stopSimulate();
      setSimHint(null);
    } else {
      const eligibleCount = lastBots.reduce((acc, b) => acc + (isSimEligible(b) ? 1 : 0), 0);
      if (eligibleCount === 0) {
        setSimHint("Enable at least 1 bot in Bots-Profile to preview movement.");
        return;
      }
      setSimHint(null);
      simulateRunning = true;
      simulateTick = 0;
      scheduleSimulateTimer(eligibleCount);
    }
    applyFloorFilterAndSync();
  });

  roomGuideBtnEl.addEventListener("click", () => {
    roomGuideOpen = !roomGuideOpen;
    roomGuideBtnEl.setAttribute("aria-expanded", roomGuideOpen ? "true" : "false");
    roomGuideBtnEl.classList.toggle("bcb-btn-primary", roomGuideOpen);
    if (roomGuideOpen) {
      roomGuideEl.removeAttribute("hidden");
    } else {
      roomGuideEl.setAttribute("hidden", "hidden");
    }
  });

  const onDocumentEscape = (ev: KeyboardEvent): void => {
    if (ev.key !== "Escape") return;
    const snap = engine.getSnapshot();
    if (!snap.visible || snap.hidden || snap.selectedTarget === null) return;
    if (isBlockingOverlayOpen()) return;
    closeInspectorAndRestoreFocus();
  };
  if (typeof document !== "undefined") {
    document.addEventListener("keydown", onDocumentEscape);
  }

  rootEl.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && engine.getSnapshot().selectedTarget !== null && !isBlockingOverlayOpen()) {
      ev.stopPropagation();
      closeInspectorAndRestoreFocus();
    }
  });

  canvas.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      if (engine.getSnapshot().selectedTarget !== null && !isBlockingOverlayOpen()) {
        ev.stopPropagation();
        closeInspectorAndRestoreFocus();
      }
    } else if ((ev.key === "t" || ev.key === "T") && !ev.metaKey && !ev.ctrlKey && !ev.altKey) {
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

  const handleLayoutResize = (): void => {
    lastTooltipKey = "";
    lastCalloutsKey = "";
    updateCanvasScale();
    updateDomCallouts(engine.getSnapshot());
  };
  let resizeObserver: ResizeObserver | null = null;
  if (typeof ResizeObserver === "function") {
    resizeObserver = new ResizeObserver(handleLayoutResize);
    resizeObserver.observe(canvasFrameEl);
  }
  const onWindowResize = handleLayoutResize;
  if (typeof window !== "undefined") {
    window.addEventListener("resize", onWindowResize);
  }
  updateCanvasScale();

  let controllerDisposed = false;

  return {
    element: rootEl,
    syncSnapshot(input: WorkshopSnapshotInput): void {
      if (controllerDisposed) return;
      lastBots = input.bots;
      lastProposals = input.proposals;
      lastExceptions = input.exceptions;
      lastSprintState = input.sprintState ?? null;
      lastBootingKeys = input.bootingBotKeys ?? new Set();
      lastSummonedThreads = input.summonedThreads ?? Object.create(null);
      if (simulateRunning && !lastBots.some(isSimEligible)) {
        stopSimulate();
      }
      applyFloorFilterAndSync();
      updateCanvasScale();
    },
    setVisible(visible: boolean): void {
      if (controllerDisposed) return;
      if (!visible) {
        clearHover();
        if (simulateRunning) {
          stopSimulate();
          applyFloorFilterAndSync();
        }
      }
      engine.setVisible(visible);
      if (visible) {
        if (typeof queueMicrotask === "function") {
          queueMicrotask(() => {
            if (!controllerDisposed) updateCanvasScale();
          });
        } else {
          updateCanvasScale();
        }
      }
    },
    setHidden(hidden: boolean): void {
      if (controllerDisposed) return;
      if (hidden) {
        clearHover();
        if (simulateRunning) {
          stopSimulate();
          applyFloorFilterAndSync();
        }
      }
      engine.setHidden(hidden);
    },
    setTheme(theme: ThemeMode): void {
      if (controllerDisposed) return;
      engine.setTheme(theme);
    },
    setWorkshopTheme(theme: WorkshopThemeId): void {
      if (controllerDisposed) return;
      engine.setWorkshopTheme(theme);
    },
    dispose(): void {
      controllerDisposed = true;
      stopSimulate();
      engine.dispose();
      resizeObserver?.disconnect();
      if (motionQuery && typeof motionQuery.removeEventListener === "function") {
        motionQuery.removeEventListener("change", onMotionPrefChange);
      }
      if (typeof window !== "undefined") {
        window.removeEventListener("resize", onWindowResize);
      }
      if (typeof document !== "undefined") {
        document.removeEventListener("keydown", onDocumentEscape);
      }
      lastInspectorTrigger = null;
      lastInspectorFocusKey = null;
      lastInspectorStationId = null;
      lastPointerClient = null;
    },
  };
}
