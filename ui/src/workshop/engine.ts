import type { BotFleetItem } from "../types.ts";
import { stepWorkers, syncWorkersSnapshot } from "./router.ts";
import type {
  FloorFilterMode,
  HitTarget,
  MotionMode,
  ThemeMode,
  WorkshopThemeId,
  WorkshopWorkerState,
} from "./types.ts";

export const IDLE_FPS = 12;
export const WALK_FPS = 60;
const IDLE_FRAME_INTERVAL_MS = 1000 / IDLE_FPS; // ~83.33ms
const WALK_FRAME_INTERVAL_MS = 1000 / WALK_FPS; // ~16.67ms
const IDLE_TICK_STEP_MS = 166; // ~6 Hz micro-animations (CRT, cog, steam, beacon)

export interface EngineHooks {
  requestFrame: (cb: (nowMs: number) => void) => number;
  cancelFrame: (id: number) => void;
  now: () => number;
}

export interface EngineSnapshot {
  workers: readonly WorkshopWorkerState[];
  theme: ThemeMode;
  workshopTheme: WorkshopThemeId;
  idleTick: number;
  stuckCount: number;
  motionMode: MotionMode;
  visible: boolean;
  hidden: boolean;
  rafId: number | null;
  targetFps: 0 | 12 | 60;
  hasActiveWalk: boolean;
  selectedTarget: HitTarget | null;
  hoveredTarget: HitTarget | null;
  spotlightEnabled: boolean;
  floorFilter: FloorFilterMode;
}

function defaultHooks(): EngineHooks {
  return {
    requestFrame: (cb) => window.requestAnimationFrame(cb),
    cancelFrame: (id) => window.cancelAnimationFrame(id),
    now: () => (typeof performance !== "undefined" ? performance.now() : Date.now()),
  };
}

export class WorkshopEngine {
  private readonly hooks: EngineHooks;
  private readonly onRender: (snap: EngineSnapshot) => void;
  private workers: WorkshopWorkerState[] = [];
  private theme: ThemeMode = "dark";
  private workshopTheme: WorkshopThemeId = "studio";
  private motionMode: MotionMode = "auto";
  private visible = false;
  private hidden = false;
  private stuckCount = 0;
  private idleTick = 0;
  private idleAccumMs = 0;
  private rafId: number | null = null;
  private lastTickMs: number | null = null;
  private selectedTarget: HitTarget | null = null;
  private hoveredTarget: HitTarget | null = null;
  private spotlightEnabled = true;
  private floorFilter: FloorFilterMode = "auto";
  private disposed = false;

  constructor(onRender: (snap: EngineSnapshot) => void, hooks?: Partial<EngineHooks>) {
    this.onRender = onRender;
    const base = defaultHooks();
    this.hooks = {
      requestFrame: hooks?.requestFrame ?? base.requestFrame,
      cancelFrame: hooks?.cancelFrame ?? base.cancelFrame,
      now: hooks?.now ?? base.now,
    };
  }

  get hasActiveWalk(): boolean {
    return this.workers.some((w) => w.walkProgress < 1);
  }

  get shouldAnimate(): boolean {
    return !this.disposed && this.visible && !this.hidden && this.motionMode === "auto";
  }

  get targetFps(): 0 | 12 | 60 {
    if (!this.shouldAnimate) return 0;
    return this.hasActiveWalk ? 60 : 12;
  }

  get currentRafId(): number | null {
    return this.rafId;
  }

  getSnapshot(): EngineSnapshot {
    return {
      workers: this.workers,
      theme: this.theme,
      workshopTheme: this.workshopTheme,
      idleTick: this.idleTick,
      stuckCount: this.stuckCount,
      motionMode: this.motionMode,
      visible: this.visible,
      hidden: this.hidden,
      rafId: this.rafId,
      targetFps: this.targetFps,
      hasActiveWalk: this.hasActiveWalk,
      selectedTarget: this.selectedTarget,
      hoveredTarget: this.hoveredTarget,
      spotlightEnabled: this.spotlightEnabled,
      floorFilter: this.floorFilter,
    };
  }

  setVisible(visible: boolean): void {
    if (this.disposed || this.visible === visible) return;
    this.visible = visible;
    this.syncLoop();
    if (this.visible) this.emitRender();
  }

  setHidden(hidden: boolean): void {
    if (this.disposed || this.hidden === hidden) return;
    this.hidden = hidden;
    this.syncLoop();
    if (this.shouldAnimate) this.emitRender();
  }

  setMotionMode(mode: MotionMode): void {
    if (this.disposed || this.motionMode === mode) return;
    this.motionMode = mode;
    if (mode === "static") {
      this.workers = this.workers.map((w) =>
        w.walkProgress < 1 || w.walkFrame !== 0 || w.viaCorridor || w.bubbleText
          ? {
              ...w,
              x: w.targetX,
              y: w.targetY,
              walkProgress: 1,
              walkFrame: 0,
              viaCorridor: false,
              bubbleText: null,
              bubbleRemainingMs: 0,
            }
          : w,
      );
      this.stopLoop();
    } else {
      this.syncLoop();
    }
    if (this.visible) {
      this.emitRender();
    }
  }

  setTheme(theme: ThemeMode): void {
    if (this.disposed || this.theme === theme) return;
    this.theme = theme;
    // Live palette switch preserves active walkProgress & coordinates untouched.
    if (this.visible) {
      this.emitRender();
    }
  }

  setWorkshopTheme(workshopTheme: WorkshopThemeId): void {
    if (this.disposed || this.workshopTheme === workshopTheme) return;
    this.workshopTheme = workshopTheme;
    // Live world theme switch preserves active walkProgress & coordinates untouched.
    if (this.visible) {
      this.emitRender();
    }
  }

  setSpotlightEnabled(enabled: boolean): void {
    if (this.disposed || this.spotlightEnabled === enabled) return;
    this.spotlightEnabled = enabled;
    if (this.visible) {
      this.emitRender();
    }
  }

  setFloorFilter(filter: FloorFilterMode): void {
    if (this.disposed || this.floorFilter === filter) return;
    this.floorFilter = filter;
    if (this.visible) {
      this.emitRender();
    }
  }

  setSelectedTarget(target: HitTarget | null): void {
    this.selectedTarget = target;
    if (this.visible) this.emitRender();
  }

  setHoveredTargetSilent(target: HitTarget | null): boolean {
    const prevKey = this.hoveredTarget
      ? this.hoveredTarget.kind === "worker"
        ? `w:${this.hoveredTarget.workerId}`
        : `s:${this.hoveredTarget.station}`
      : "";
    const nextKey = target
      ? target.kind === "worker"
        ? `w:${target.workerId}`
        : `s:${target.station}`
      : "";
    if (prevKey === nextKey) return false;
    this.hoveredTarget = target;
    return true;
  }

  setHoveredTarget(target: HitTarget | null): void {
    if (!this.setHoveredTargetSilent(target)) return;
    if (this.visible) this.emitRender();
  }

  syncBots(
    bots: readonly BotFleetItem[],
    stuckExceptionsCount = 0,
    visibilityReasons?: ReadonlyMap<string, string>,
  ): void {
    if (this.disposed) return;
    const instant = !this.visible || this.motionMode === "static";
    this.workers = syncWorkersSnapshot(this.workers, bots, { instant, visibilityReasons });
    const stuckWorkers = this.workers.filter(
      (w) => w.stage === "stuck" || w.status.toUpperCase() === "STUCK" || Boolean(w.blockedReason),
    ).length;
    this.stuckCount = Math.max(stuckWorkers, stuckExceptionsCount);

    if (this.selectedTarget?.kind === "worker") {
      const targetId = this.selectedTarget.workerId;
      const stillPresent = this.workers.some((w) => w.id === targetId);
      if (!stillPresent) this.selectedTarget = null;
    }
    if (this.hoveredTarget?.kind === "worker") {
      const targetId = this.hoveredTarget.workerId;
      const stillPresent = this.workers.some((w) => w.id === targetId);
      if (!stillPresent) this.hoveredTarget = null;
    }

    this.syncLoop();
    if (this.visible) {
      this.emitRender();
    }
  }

  /**
   * Deterministic tick entry point (called by rAF or unit tests).
   */
  tick(nowMs: number): void {
    this.rafId = null;
    if (!this.shouldAnimate) {
      this.lastTickMs = null;
      return;
    }

    if (this.lastTickMs === null) {
      this.lastTickMs = nowMs;
      this.emitRender();
      this.scheduleNextFrame();
      return;
    }

    const elapsed = Math.max(0, nowMs - this.lastTickMs);
    const minInterval = this.hasActiveWalk ? WALK_FRAME_INTERVAL_MS - 1.5 : IDLE_FRAME_INTERVAL_MS - 2;

    if (elapsed >= minInterval) {
      const dt = Math.min(100, elapsed);
      this.lastTickMs = nowMs;
      stepWorkers(this.workers, dt);
      this.idleAccumMs += dt;
      while (this.idleAccumMs >= IDLE_TICK_STEP_MS) {
        this.idleAccumMs -= IDLE_TICK_STEP_MS;
        this.idleTick = (this.idleTick + 1) % 1024;
      }
      this.emitRender();
    }

    this.scheduleNextFrame();
  }

  dispose(): void {
    this.disposed = true;
    this.visible = false;
    this.stopLoop();
  }

  private emitRender(): void {
    if (this.disposed) return;
    this.onRender(this.getSnapshot());
  }

  private syncLoop(): void {
    if (!this.shouldAnimate) {
      this.stopLoop();
      return;
    }
    if (this.rafId === null) {
      this.lastTickMs = this.hooks.now();
      this.scheduleNextFrame();
    }
  }

  private scheduleNextFrame(): void {
    if (!this.shouldAnimate || this.rafId !== null) return;
    this.rafId = this.hooks.requestFrame((ts) => this.tick(ts));
  }

  private stopLoop(): void {
    if (this.rafId !== null) {
      this.hooks.cancelFrame(this.rafId);
      this.rafId = null;
    }
    this.lastTickMs = null;
  }
}
