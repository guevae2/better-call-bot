# Phase 7 Specification — Better Call Bot `v1.3.0` (`2D Dimetric Pixel-Art Workshop`)

**Status:** Approved Spec (compiled from `BCB plan - bcb-v1-3-pixel-workshop-20261204-2335.md`)
**Target Release:** `v1.3.0`
**Verified Baseline:** `main` @ `ce94a36` (`291/291` `pytest` passing, `dashboard.html` at `245,646 B` / `239.89 KiB`, `7` MCP tools, `3` dashboard tabs: `Morning Review`, `Fleet`, `History`)
**Release Gate:** `>= 307/307` cumulative `pytest`, `node ui/test.mjs`, `npm --prefix ui run typecheck`, `node ui/build.mjs --check` (`<= 327,680 B`), and `uv run --python 3.12 bcb doctor --repo .`

---

## 1. Assumptions

1. **In-Place Dashboard Evolution:** `v1.3.0` extends the existing `ui/` TypeScript + Vite single-file MCP App bundle (`dashboard.html`) rather than adding a separate desktop window, Electron shell, or HTTP asset server.
2. **Offline-First Zero-Asset Bundling:** All pixel sprites, tilemaps, fonts/labels, and animations MUST be procedurally rendered onto an HTML5 `<canvas>` from compact TypeScript arrays inside `ui/src/workshop/`. Zero PNGs, SVG sprite sheets, WebFonts, or external CDNs are permitted.
3. **Read-Only Telemetry Mirror:** The Pixel Workshop is strictly a visual lens over existing `.bots/*.md` roster metadata and `.bot-proposals/*.json` bundle state plus live `poll` payloads. It NEVER mutates `.bots/*.md`, approval queues, git state, or background watchers directly (except triggering existing read/poll or tab-navigation actions on click).
4. **No Resident Watcher Coupling:** Workshop animations and worker-to-station routing MUST operate smoothly from MCP `poll` snapshots (`1` to `N` workers) even when no background watcher daemon is running (`0` resident daemon assumption preserved).
5. **Single Host Theme Contract:** `ui/src/app.ts` receives host light/dark mode updates via `onhostcontextchanged` (`document.documentElement.dataset.theme`), and the Workshop canvas reads theme state symmetrically with zero extra MCP roundtrips.
6. **Hard Bundle Ceiling:** Inline single-file MCP App constraints allow raising `MAX_BYTES` in `ui/build.mjs` and Python size guards from `250 KiB` (`256,000 B`) to `320 KiB` (`327,680 B`), with a soft warning ceiling at `305 KiB` (`312,320 B`) to reserve margin for future patch releases.

---

## 2. Context & Scope

### In Scope (`v1.3.0`)
- **4th Dashboard Tab (`Workshop`)**: Live `320×180` logical pixel-art dimetric (`2:1`) `<canvas>` inside a new `Workshop` tab (`[data-tab="workshop"]`), preserving existing `Morning Review` (default), `Fleet`, and `History` tabs unchanged.
- **Dimetric Floor & 6 Stations + Visual Prop (`7×7` Grid)**: Procedural `7×7` tile room housing `6` logical stations (`inbox_bench`, `work_terminal`, `test_rig`, `judge_desk`, `ready_shelf`, `waiting_couch`) plus the non-clickable `stuck_alarm` visual beacon (`2-frame` pulsing beacon when `blocked > 0`).
- **3-Pass Z-Sort & Animated Sprites (`5` Worker Roles)**:
  - Floor tiles/corridor rugs -> Y-sorted sprites/furniture (including procedural monitor glow, spinning cog/gear, steam/coffee mug) -> floating speech/thought bubbles & pixel badges.
  - `5` compact `16×20` role sprites (`scanner`, `fixer`, `tester`, `reviewer`, `worker`) encoded using 1-byte packed RLE (`<= 4,096 B` total compressed palette + pixel byte arrays) rendered via offscreen sprite caches (`< 100 KB` heap).
- **8-Slot Crowd Dispersion & Corridor Smoothstep Routing**: Deterministic `8-slot` offset ring + floor clamping on shared stations; smooth `2,400 ms` corridor-waypoint walks between old and new stations on status transitions.
- **Adaptive `rAF` Gating & Host Theme Switch**: `60 fps` during active walks, `12 fps` during idle station micro-animations, `0%` CPU (`rAF` paused) when tab is hidden (`document.hidden`), Workshop tab is inactive, or `Motion: Static` is toggled; dual `DARK_PALETTE` and `LIGHT_PALETTE` palettes.
- **Minimal Read-Only Telemetry Additives**: Add `last_updated`, `last_title`, and `blocked_reason` read-only fields to `actions.py:_scan_bots_and_exceptions()` and typed `BotFleetItem` without adding any new MCP tools (`7` tools total).
- **Interactive Inspection & Cross-Navigation**: Hover tooltips and click selection over stations or sprites displaying live worker/proposal inspector drawer + deep links (`Open in Morning Review` / `Open in Fleet`) + `Motion: Auto | Static` toggle.
- **Build & Test Hardening**: Recursive `ui/src/**` source scan in `ui/build.mjs`, `ui/test.mjs` pure-logic unit runner (Node `--experimental-strip-types`), and `>= 16` new `pytest` assertions in `tests/test_workshop_ui.py` + updated byte-cap tests.

### Out of Scope (`v1.3.0`)
- User-customizable furniture placement, drag-and-drop room editor, or custom PNG sprite uploads.
- Sound effects, WebAudio synthesis, WebGL shaders, or third-party game engine dependencies (e.g., PixiJS, Phaser).
- Direct shell command execution, proposal approval, or bot editing from inside the Workshop canvas without navigating to `Morning Review` or `Fleet`.
- Multi-repo simultaneous room switching inside one canvas (the Workshop reflects the active MCP session repo).

---

## 3. Flows

### Flow 1 — Initial Render & Live Status Mapping (`Snapshot -> Station Assignment`)
1. User opens the BCB dashboard (defaults to `Morning Review` tab; `Workshop` tab rAF loop stays dormant at `0%` CPU).
2. User clicks the `Workshop` tab (`[data-tab="workshop"]`) or presses keyboard shortcut.
3. Workshop engine reads the latest polled `BotFleetItem[]`, `ProposalItem[]`, and `ExceptionItem[]` lists:
   - Maps each discovered `.bots/*.md` worker to a canonical `StationId` (`working`, `pending_review`, `blocked`, `ready`, `idle`, `queued`).
   - Maps role keywords (`scan`/`audit`, `fix`/`patch`, `test`/`verify`, `review`/`judge`, fallback `worker`) to one of the `5` `16×20` sprites.
   - Assigns deterministic station slot offsets (`0..7`) using `bot.name` sort order + soft floor clamping, resolving collisions cleanly up to `8` workers per station.
4. Canvas sizes cleanly to integer DPR multiple `S ∈ {1, 2, 3}` (`image-rendering: pixelated`) and starts the `12 fps` idle `rAF` loop.

### Flow 2 — Status Transition & `2,400 ms` Corridor Walk
1. Background poll delivers updated telemetry (e.g., worker `lint-fixer` moves from `waiting_couch` -> `work_terminal` or `test_rig` -> `ready_shelf`).
2. `router.ts` detects `prevStation !== nextStation` and computes a 2-leg corridor waypoint path through central corridor tile `(3.0, 3.0)`.
3. Engine switches `rAF` target frame pacing to `60 fps` for `2,400 ms`, interpolating position via smoothstep easing (`t * t * (3 - 2 * t)`), toggling `2-frame` walk leg swap (`Math.floor(walkPhase * 4) % 2`), and facing sprite flip (`dx < 0`).
4. On arrival at target station + slot offset, sprite snaps cleanly to station pose, displays status bubble for `3,000 ms`, and engine drops back to `12 fps` (when other animations exist) or pauses if `Motion: Static`.

### Flow 3 — Interactive Hover, Click Inspector & Cross-Tab Jump
1. User moves pointer over the `<canvas>`; screen coordinates map cleanly to logical `320×180` space and `hitTestWorkshop()` checks floating sprites (top Z first), then station footprints.
2. Cursor shows `pointer` over interactive sprites/stations (`stuck_alarm` is non-clickable) and renders a DOM pixel tooltip (`bot.name`, status, `last_title` or `blocked_reason`, and age via `last_updated`).
3. Clicking a worker or station opens/updates the Inspector card (`Role`, `Station`, `Last Bundle`, `Blocked Reason`, and buttons `[Open in Morning Review]` / `[Open in Fleet]`).
4. Clicking `[Open in Morning Review]` activates the `Morning Review` tab (`setVisible(false)` pauses Workshop `rAF` immediately) and shows pending proposals.

---

## 4. Functional Requirements

| ID | Priority | Requirement Statement |
| :--- | :--- | :--- |
| **FR-P7-01** | **P0** | The UI **MUST** add a 4th navigation tab `Workshop` (`[data-tab="workshop"]`) inside `ui/src/` while keeping `Morning Review` (`morning_review`) as the default active tab on initial open, and **MUST** render a crisp `320×180` logical pixel HTML5 `<canvas>` scaled by integer factor `S ∈ {1, 2, 3}` (`image-rendering: pixelated`, CSS `imageRendering = "pixelated"`). |
| **FR-P7-02** | **P0** | The dimetric engine (`ui/src/workshop/geometry.ts` & `renderer.ts`) **MUST** project a `7×7` `2:1` dimetric grid onto `320×180` (`TILE_W = 36`, `TILE_H = 18`, `ORIGIN_X = 160`, `ORIGIN_Y = 38`), render `6` clickable functional stations (`inbox_bench`, `work_terminal`, `test_rig`, `judge_desk`, `ready_shelf`, `waiting_couch`) plus a non-clickable `stuck_alarm` beacon, and draw in strict 3-pass Z-order (`Pass 1`: floor + rugs; `Pass 2`: Y-sorted props + characters (`gx + gy`); `Pass 3`: bubbles + overlays). |
| **FR-P7-03** | **P0** | Sprite packing (`ui/src/workshop/sprites.ts`) **MUST** decode `5` distinct `16×20` role sprites (`scanner`, `fixer`, `tester`, `reviewer`, `worker`) from 1-byte RLE rows (`byte = ((runLen - 1) << 4) \| paletteIdx`, `runLen ∈ [1, 16]`), keep compressed sprite source payload `<= 4,096 B`, cache rendered offscreen canvases cleanly without per-frame allocations, and support horizontal facing flips. |
| **FR-P7-04** | **P0** | State-to-station routing (`ui/src/workshop/router.ts`) **MUST** deterministically map worker telemetry (`working`, `pending_review`, `blocked`, `ready`, `idle`, fallback) to the `6` stations, apply collision-free `8-slot` offset ring placement (`min pairwise separation >= 7.8 px`) clamped within floor bounds `gx, gy ∈ [0.45, 6.25]`, and animate transitions via a `2,400 ms` corridor smoothstep path. |
| **FR-P7-05** | **P0** | Animation lifecycle (`ui/src/workshop/engine.ts`) **MUST** gate `requestAnimationFrame` work strictly by state: `0%` CPU (`rAF` stopped/cancelled) when `document.hidden === true`, when the active tab is not `workshop`, or when `Motion: Static` is active; `12 fps` during stationary station idle; and `60 fps` only while at least one character is actively walking between stations. |
| **FR-P7-06** | **P0** | `src/better_call_bot/actions.py:_scan_bots_and_exceptions()` **MUST** attach read-only additive metadata per discovered bot (`last_updated: str \| None`, `last_title: str \| None`, `blocked_reason: str \| None`) derived strictly from local `.bots/*.md` and `.bot-proposals/*.json` files without changing existing `BotFleetItem` behavior or adding new MCP tools (`7` tools total). |
| **FR-P7-07** | **P1** | The Workshop **MUST** respond live to host dark/light theme changes (`document.documentElement.dataset.theme`), switching immediately between `DARK_PALETTE` and `LIGHT_PALETTE` on initial mount and every `onhostcontextchanged` callback without resetting walk progress. |
| **FR-P7-08** | **P1** | Pointer hit-testing (`ui/src/workshop/hitTest.ts`) **MUST** support hover tooltips and click selection for all `6` functional stations and all visible worker sprites (ignoring clicks on non-interactive `stuck_alarm`), opening a compact inspector panel with one-click deep links to `Morning Review` (`morning_review`) or `Fleet` (`fleet`) tabs and a `Motion: Auto \| Static` toggle. |
| **FR-P7-09** | **P1** | Build and verification tooling **MUST** update `ui/build.mjs` to recursively scan `ui/src/` (including `ui/src/workshop/`) for banned patterns (`<= 320 KiB` / `327,680 B` hard ceiling, `305 KiB` / `312,320 B` warning threshold) and synchronize size assertions across `tests/test_fleet_ui_and_settings.py` and `tests/test_mcp_app_and_plugin.py`. |

---

## 5. Technical Contracts

### 5.1 Python Backend Telemetry Contract (`src/better_call_bot/actions.py`)
Additive read-only fields appended to each bot dict emitted by `_scan_bots_and_exceptions()` (gracefully `None` when absent):

```python
# Additive keys on each bot record in FleetSnapshot:
{
    "name": str,
    "mode": str,
    "status": str,             # existing status string
    "last_updated": str | None,   # ISO-8601 UTC mtime or proposal created_at (newest activity)
    "last_title": str | None,     # Title of most recent proposal bundle for this bot (<= 80 chars)
    "blocked_reason": str | None, # Exception/failure summary if latest state/proposal is blocked (<= 140 chars)
}
```
- **Contract invariant:** Existing callers ignoring these keys work identically; zero schema breaking changes; MCP tool count remains `7`.

### 5.2 TypeScript Data Contracts (`ui/src/workshop/types.ts`)

```typescript
export type StationId =
  | "inbox_bench"
  | "work_terminal"
  | "test_rig"
  | "judge_desk"
  | "ready_shelf"
  | "waiting_couch";

export type PropId = StationId | "stuck_alarm";
export type RoleId = "scanner" | "fixer" | "tester" | "reviewer" | "worker";
export type MotionMode = "auto" | "static";
export type ThemeMode = "dark" | "light";

export interface WorkshopWorkerState {
  id: string;
  role: RoleId;
  station: StationId;
  slotIndex: number;        // 0..7 deterministic collision ring slot
  fromX: number;
  fromY: number;
  x: number;
  y: number;
  targetX: number;
  targetY: number;
  walkProgress: number;     // 0..1; 1 = arrived
  facingLeft: boolean;
  bubbleText: string | null;
  blockedReason: string | null;
  lastUpdated: string | null;
}
```

### 5.3 Dimetric Projection & Station Coordinates (`ui/src/workshop/geometry.ts`)
- **Canvas Logical Dimensions:** `LOGICAL_W = 320`, `LOGICAL_H = 180`.
- **Grid Constants:** `GRID_SIZE = 7` (`0..6` tile indices), `TILE_W = 36`, `TILE_H = 18`, `ORIGIN_X = 160`, `ORIGIN_Y = 38`.
- **Forward Dimetric Projection:**
  ```typescript
  export function gridToScreen(gx: number, gy: number, gz = 0): { sx: number; sy: number } {
    return {
      sx: ORIGIN_X + (gx - gy) * (TILE_W / 2),
      sy: ORIGIN_Y + (gx + gy) * (TILE_H / 2) - gz,
    };
  }
  ```
- **Inverse Screen-to-Grid Projection:**
  ```typescript
  export function screenToGrid(sx: number, sy: number): { gx: number; gy: number } {
    const dx = (sx - ORIGIN_X) / (TILE_W / 2);
    const dy = (sy - ORIGIN_Y) / (TILE_H / 2);
    return { gx: (dx + dy) / 2, gy: (dy - dx) / 2 };
  }
  ```
- **Station & Prop Coordinates (Clamped Floor-Safe Positions):**
  - `inbox_bench`: `(1.2, 1.2)` — Queue / Intake (`clickable: true`)
  - `work_terminal`: `(1.2, 3.4)` — Active Coding / Fixing (`clickable: true`)
  - `test_rig`: `(3.5, 1.2)` — Verification / Runner (`clickable: true`)
  - `judge_desk`: `(2.2, 5.6)` — Pending Review (`clickable: true`)
  - `ready_shelf`: `(5.0, 5.6)` — Ready / Approved (`clickable: true`)
  - `waiting_couch`: `(5.2, 3.4)` — Idle / Standby (`clickable: true`)
  - `stuck_alarm`: `(5.8, 1.2)` — Exception / Blocked visual beacon (`clickable: false`)
  - **Corridor Waypoint:** `(3.0, 3.0)` for multi-tile station hops.

### 5.4 Verified `8-Slot` Collision Dispersion & Soft Floor Clamping
To prevent sprite stacking (`<= 8` sprites sharing any single station) while guaranteeing edge stations (`stuck_alarm`, `judge_desk`, `ready_shelf`) stay inside the room floor:
- **Verified Minimum-Separation `8-Slot` Offset Table (`MIN_DIST_PX = 7.84 px` at `TILE_W=36, TILE_H=18`):**
  ```typescript
  export const STATION_SLOT_OFFSETS: readonly [number, number][] = [
    [0.00,  0.00],
    [0.33, -0.33],
    [0.64,  0.24],
    [0.48,  0.62],
    [-0.05, 0.54],
    [-0.54, 0.05],
    [-0.62, -0.48],
    [-0.24, -0.64],
  ];
  export const FLOOR_MIN = 0.45;
  export const FLOOR_MAX = 6.25;
  ```
- **Overflow Beyond 8:** Slots wrap `(idx % 8)` cleanly without crashing or leaving `FLOOR_MIN..FLOOR_MAX`.

### 5.5 1-Byte RLE Sprite Encoding & Palette Contract (`ui/src/workshop/sprites.ts`, `palettes.ts`)
- **Byte Packing Contract (Zero-Length Guard):**
  Each run byte encodes a palette index (`0..15`, where `0` = transparent) in the low nibble and `runLen - 1` (`0..15` representing `1..16` pixels) in the high nibble:
  ```typescript
  // Encode: const byte = ((runLen - 1) << 4) | (paletteIdx & 0x0f);
  // Decode:
  const runLen = ((byte >> 4) & 0x0f) + 1; // guaranteed 1..16; fits an entire 16-px row in 1 byte
  const paletteIdx = byte & 0x0f;
  ```
- **Integer Canvas Scale Contract:**
  ```typescript
  // Responsive integer scale S in {1, 2, 3} from container width:
  const scale = Math.max(1, Math.min(3, Math.floor(containerWidth / 320)));
  ```
- **Dual Theme Palettes (`palettes.ts`):**
  - `DARK_PALETTE`: Deep slate workshop floor (`#161b26` / `#1c2333`), warm amber desk glow (`#f5a623`), cyan CRT monitors (`#38bdf8`), emerald ready accents (`#34d399`), crimson alarm pulse (`#f87171`).
  - `LIGHT_PALETTE`: Warm blueprint studio floor (`#e8eef7` / `#dbe4f0`), burnt amber (`#d97706`), deep cobalt CRT (`#0284c7`), forest emerald (`#059669`), red alarm (`#dc2626`).

### 5.6 Build Script Contract (`ui/build.mjs`)
- Update `MAX_BYTES` from `250 * 1024` (`256,000 B`) to `320 * 1024` (`327,680 B`).
- Emit a non-fatal warning when built `dashboard.html` exceeds `305 * 1024` (`312,320 B`).
- Update `scanSources()` to walk `ui/src/**` recursively (`*.ts`, `*.tsx`, `*.css`, `*.html`) so files inside `ui/src/workshop/` are checked against `BANNED_SOURCE_PATTERNS` (`fetch(`, `XMLHttpRequest`, `WebSocket`, `http://`, `https://`, etc.).

---

## 6. Non-Functional Requirements

| Metric | Requirement |
| :--- | :--- |
| **Bundle Ceiling** | `dashboard.html` **MUST** remain `<= 327,680 B` (`320 KiB`) hard fail and **SHOULD** remain `<= 312,320 B` (`305 KiB`) soft target. |
| **Compressed Sprite Budget** | Combined RLE sprite byte arrays across all `5` roles (`16×20`) **MUST** occupy `<= 4,096 B` raw source bytes and `< 100 KB` decoded offscreen canvas memory. |
| **Idle & Hidden CPU** | When `document.hidden === true`, active tab is `Morning Review`/`Fleet`/`History`, or `Motion: Static` is enabled, `requestAnimationFrame` ticks **MUST** drop to `0 Hz` (`0` pending `rAF` IDs). |
| **Active Frame Budgets** | Stationary workshop micro-animations **MUST** run at `<= 12 fps`; transition corridor walks (`2,400 ms`) **MUST** run up to `60 fps` and auto-throttle back to `12 fps` within `50 ms` of walk completion. |
| **Network & Auth Footprint** | **0** external network fetches, **0** runtime CDN requests, **0** new MCP tools (`7` tools total), **$0.00/mo** runtime cost. |
| **Determinism & Purity** | All geometry, RLE decode, slot placement, and routing helpers **MUST** be DOM-free pure TypeScript functions testable under Node `ui/test.mjs` with zero browser binary dependency. |
| **Backward Compatibility** | Existing `291` Python tests **MUST** continue passing untouched except updated bundle-size ceiling assertions matching `320 KiB`. |

---

## 7. Failure Modes & Rollback

| Failure Mode | Impact | Mitigation / Guard | Rollback Path |
| :--- | :--- | :--- | :--- |
| **`dashboard.html` exceeds `320 KiB`** | `ui/build.mjs` / Python asset gate fails build. | `ui/build.mjs` enforces `<= 327,680 B` and prints per-section byte report (`305 KiB` warn). | Trim verbose furniture flavor text/RLE frames or revert `ui/src/workshop/`. |
| **RLE `runLen === 0` infinite loop or clipped sprite row** | Blank sprite or frozen render thread. | `(runLen - 1) << 4` encoding makes `0`-length runs unrepresentable; `ui/test.mjs` decodes every role sprite and asserts exact `320` pixels (`16×20`) per role. | Fallback to solid tinted `16×20` bounding silhouette if decoded length mismatches. |
| **High bot count (`> 8` at one station)** | Visual overlap on one station tile. | `8-slot` ring (`7.84 px` min pairwise separation) + `[0.45, 6.25]` floor clamp keeps up to `8` sprites legible; `9+` wraps safely + badge count shows `+N` in station inspector. | Inspector panel always shows full sorted worker list for clicked station regardless of overlap. |
| **Missing / stale `last_updated`, `last_title`, or `blocked_reason`** | Blank inspector metadata or JS exception. | Python returns `None` cleanly; TypeScript normalizes `string \| null` with `"No recent activity"` / `"—"` defaults. | Gracefully omits optional fields without breaking Workshop render loop. |
| **Hidden tab / background leak** | Battery / CPU drain while user reads `Morning Review` or switches desktop tabs. | Explicit `visibilitychange` + tab-switch `setVisible(false)`/`setHidden(true)` cancels pending `rAF` handle and sets `rafId = null`. | `Motion: Static` toggle also immediately freezes all animation frames and yields `0` `rAF` callbacks. |

---

## 8. Verification Plan (100% P0/P1 Coverage)

| Req ID | Priority | Verification Method | Concrete Proof Artifact / Assertion |
| :--- | :--- | :--- | :--- |
| **FR-P7-01** | **P0** | Python + Node test | `tests/test_workshop_ui.py` verifies `[data-tab="workshop"]` markup, `<canvas>`, default `Morning Review` (`morning_review`) active tab, and `ui/test.mjs` verifies `scale ∈ {1, 2, 3}` over `320×180` logical size. |
| **FR-P7-02** | **P0** | Node pure-logic test (`ui/test.mjs`) | Asserts `gridToScreen`/`screenToGrid` roundtrip accuracy (`< 1e-6`), all `7` prop coordinates + `stuck_alarm` `clickable === false`, and strict 3-pass Z-order comparator (`floor < prop/char (gx+gy) < bubble`). |
| **FR-P7-03** | **P0** | Node pure-logic test (`ui/test.mjs`) | Decodes all `5` role sprites (`scanner`, `fixer`, `tester`, `reviewer`, `worker`), asserts zero `0`-length runs, exact `16×20 = 320` pixels each, and compressed source payload `<= 4,096 B`. |
| **FR-P7-04** | **P0** | Node pure-logic test (`ui/test.mjs`) | Tests station mapping across all worker statuses, verifies all `28` pairs in `STATION_SLOT_OFFSETS` across all 6 stations have clamped screen separation `>= 7.8 px` inside `[0.45, 6.25]`, and asserts `2,400 ms` corridor smoothstep progression. |
| **FR-P7-05** | **P0** | Node pure-logic test (`ui/test.mjs`) | Exercises `WorkshopEngine` state machine (`hidden`, inactive tab, `static`, idle `12 fps`, transit `60 fps`), proving `rafId === null` when paused/hidden and auto-throttle on arrival. |
| **FR-P7-06** | **P0** | Python `pytest` (`tests/test_workshop_ui.py`) | Tests `_scan_bots_and_exceptions()` with synthetic `.bots/*.md` + `.bot-proposals/*.json` fixtures for `last_updated`, `last_title`, `blocked_reason` populated & `None` cases, plus `7` MCP tools invariant. |
| **FR-P7-07** | **P1** | Node + Python test | `ui/test.mjs` verifies distinct `DARK_PALETTE` and `LIGHT_PALETTE` color tables & live switch method without resetting `walkProgress`. |
| **FR-P7-08** | **P1** | Node pure-logic test (`ui/test.mjs`) + Python DOM check | `ui/test.mjs` verifies `hitTest()` picks frontmost sprite before station, ignores `stuck_alarm`, and triggers cross-tab navigation + `Motion` toggle hooks in `ui/src/`. |
| **FR-P7-09** | **P1** | Build CLI + `pytest` | `node ui/build.mjs --check` enforces `<= 327,680 B` and scans nested `ui/src/workshop/` files; `test_fleet_ui_and_settings.py` and `test_mcp_app_and_plugin.py` pass with synchronized `320 KiB` cap. |

### Release Verification Command Gate
```bash
node ui/test.mjs && npm --prefix ui run typecheck && node ui/build.mjs --check && uv run --python 3.12 pytest -v && uv run --python 3.12 bcb doctor --repo .
```

---

## 9. Bottlenecks & Trade-offs

1. **Inline Canvas Pixel Art vs. Pre-baked PNG Data URIs:** Procedural `16×20` 1-byte RLE sprites add `< 4 KiB` of source code (`~22–40 KiB` total compiled Workshop TS including geometry, furniture, lighting, and UI inspector) vs. `80+ KiB` for base64 PNG sheets, cleanly staying inside the `320 KiB` single-file HTML MCP App envelope with `~30+ KiB` headroom.
2. **Smoothstep Corridor Waypoint vs. Full A\* Grid Pathfinding:** A `7×7` room needs only a central `(3.0, 3.0)` hub waypoint to avoid walking straight through opposite wall benches. Omitting an A\* heap allocator keeps bundle size small, routing deterministic, and transition latency `< 0.05 ms` per poll tick.
3. **Read-Only Telemetry Additives vs. New MCP Tool:** Adding `3` optional fields (`last_updated`, `last_title`, `blocked_reason`) to existing `_scan_bots_and_exceptions()` avoids registering an `8th` MCP tool (preserving clean LLM/client tool-surface simplicity and `0` extra poll RTTs).

---

## Output Metrics
- **Requirements:** `9` total (`6` P0, `3` P1, `0` P2)
- **P0/P1 Proof Coverage:** `9 / 9` (`100%`)
- **Cumulative Test Target:** `>= 307 / 307` (`291` baseline + `>= 16` new tests in `tests/test_workshop_ui.py` + `ui/test.mjs`)
