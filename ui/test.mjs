import assert from "node:assert/strict";
import fs from "node:fs";
import { registerHooks } from "node:module";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { WorkshopEngine } from "./src/workshop/engine.ts";
import {
  BOT_HOME_DESKS,
  CORRIDOR_WAYPOINT,
  FLOOR_MAX,
  FLOOR_MIN,
  FLOOR_ZONE_RUGS,
  GRID_SIZE,
  LOGICAL_H,
  LOGICAL_W,
  OFFICE_WALLS,
  OVERFLOW_DESK_BANDS,
  STATION_SLOT_OFFSETS,
  STATIONS,
  computeIntegerScale,
  computeOverflowDeskPosition,
  computeSlotPosition,
  getPropDrawCoords,
  getStationDef,
  gridToScreen,
  screenToGrid,
} from "./src/workshop/geometry.ts";
import { hitTestWorkshop } from "./src/workshop/hitTest.ts";
import { DARK_PALETTE, LIGHT_PALETTE } from "./src/workshop/palettes.ts";
import {
  BACK_WALL_HEIGHT_HD,
  HD_H,
  HD_SCALE,
  HD_W,
  SPOTLIGHT_IDLE_ALPHA,
  buildRenderPassItems,
  computeHomeDeskDepth,
  computeOfficeWallDepth,
  isWorkerDimmedBySpotlight,
  resolveBotAppearance,
  subdivideOfficeWall,
} from "./src/workshop/renderer.ts";
import {
  BUBBLE_DURATION_MS,
  SIM_MAX_STAGGER_GROUPS,
  SIM_MOVE_GAP_MS,
  SIM_SINGLE_BOT_STEP_MS,
  SIM_STAGES,
  WALK_DURATION_MS,
  computeSimulatedStage,
  filterVisibleWorkshopBots,
  getSimulateIntervalMs,
  isSprintFocusActive,
  mapBotToStation,
  mapRole,
  smoothstep,
  stepWorkers,
  syncWorkersSnapshot,
} from "./src/workshop/router.ts";
import {
  MAX_SPRITE_PAYLOAD_BYTES,
  ROLE_SPRITES,
  SPRITE_PIXEL_COUNT,
  TOTAL_SPRITE_PAYLOAD_BYTES,
  decodeRleSprite,
  encodeRleSprite,
} from "./src/workshop/sprites.ts";
import { VALID_WORKSHOP_THEMES } from "./src/workshop/types.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

test("FR-P7-01: logical dimensions and integer scale clamping 1..3", () => {
  assert.equal(LOGICAL_W, 320);
  assert.equal(LOGICAL_H, 180);
  assert.equal(computeIntegerScale(0), 1);
  assert.equal(computeIntegerScale(319), 1);
  assert.equal(computeIntegerScale(320), 1);
  assert.equal(computeIntegerScale(639), 1);
  assert.equal(computeIntegerScale(640), 2);
  assert.equal(computeIntegerScale(959), 2);
  assert.equal(computeIntegerScale(960), 3);
  assert.equal(computeIntegerScale(1600), 3);
});

test("FR-P7-02: dimetric gridToScreen/screenToGrid roundtrip, stations, and 3-pass Z-sort", () => {
  const sampleCoords = [
    [0, 0],
    [3.0, 3.0],
    [1.2, 3.4],
    [5.8, 1.2],
    [5.0, 5.6],
    [6.5, 2.25],
  ];
  for (const [gx, gy] of sampleCoords) {
    const { sx, sy } = gridToScreen(gx, gy);
    const rt = screenToGrid(sx, sy);
    assert.ok(Math.abs(rt.gx - gx) < 1e-6, `gx roundtrip failed for ${gx}`);
    assert.ok(Math.abs(rt.gy - gy) < 1e-6, `gy roundtrip failed for ${gy}`);
  }

  assert.equal(STATIONS.length, 7);
  const stuckAlarm = getStationDef("stuck_alarm");
  assert.equal(stuckAlarm.clickable, true);
  assert.equal(stuckAlarm.label, "Alert");
  assert.equal(stuckAlarm.gx, 7.05);
  assert.equal(stuckAlarm.gy, 2.95);

  for (const id of [
    "inbox_bench",
    "work_terminal",
    "test_rig",
    "judge_desk",
    "ready_shelf",
    "waiting_couch",
    "stuck_alarm",
  ]) {
    assert.equal(getStationDef(id).clickable, true);
  }

  const workers = syncWorkersSnapshot([], [
    { bot_key: "a", name: "a", role: "bug_hunter", enabled: true, status: "active", stage: "worktree", runs_today: 1, last_run_at: null },
    { bot_key: "b", name: "b", role: "project_researcher", enabled: true, status: "active", stage: "scoring", runs_today: 1, last_run_at: null },
  ]);
  workers[0].bubbleText = "Coding";
  const items = buildRenderPassItems(workers);

  let prevPass = 0;
  let prevPass2Depth = -Infinity;
  for (const item of items) {
    assert.ok(item.pass >= prevPass, "Passes must be non-decreasing");
    if (item.pass !== prevPass) {
      prevPass = item.pass;
      if (item.pass === 2) prevPass2Depth = -Infinity;
    }
    if (item.pass === 2) {
      assert.ok(item.depth >= prevPass2Depth - 1e-6, "Pass 2 items must be Y-sorted by gx+gy");
      prevPass2Depth = item.depth;
    }
  }
  assert.equal(items[0].pass, 1);
  assert.equal(items[items.length - 1].pass, 3);
});

test("FR-P7-03: 5x2 RLE sprites decode cleanly to 320 pixels within 4096 B budget", () => {
  assert.ok(TOTAL_SPRITE_PAYLOAD_BYTES <= MAX_SPRITE_PAYLOAD_BYTES, `Payload ${TOTAL_SPRITE_PAYLOAD_BYTES} > 4096`);
  const roles = ["scanner", "fixer", "tester", "reviewer", "worker"];
  const frame0Sigs = new Set();

  for (const role of roles) {
    const pair = ROLE_SPRITES[role];
    assert.equal(pair.length, 2);
    for (let f = 0; f < 2; f++) {
      const encoded = pair[f];
      let sumRuns = 0;
      for (const byte of encoded) {
        const runLen = ((byte >> 4) & 0x0f) + 1;
        assert.ok(runLen >= 1 && runLen <= 16);
        sumRuns += runLen;
      }
      assert.equal(sumRuns, SPRITE_PIXEL_COUNT);
      const decoded = decodeRleSprite(encoded);
      assert.equal(decoded.length, SPRITE_PIXEL_COUNT);
      assert.ok(decoded.some((px) => px !== 0));
    }
    const px0 = decodeRleSprite(pair[0]);
    const px1 = decodeRleSprite(pair[1]);
    const sig0 = Array.from(px0).join(",");
    const sig1 = Array.from(px1).join(",");
    assert.notEqual(sig0, sig1, `${role} frame 0 and 1 should animate`);
    frame0Sigs.add(sig0);
  }
  assert.equal(frame0Sigs.size, 5, "All 5 roles must be visually distinct");

  // Malformed payload falls back to valid 320-px silhouette
  const fallbackEmpty = decodeRleSprite(new Uint8Array(0));
  assert.equal(fallbackEmpty.length, SPRITE_PIXEL_COUNT);
  assert.ok(fallbackEmpty.some((px) => px !== 0));

  const fallbackShort = decodeRleSprite(Uint8Array.from([0x11]));
  assert.equal(fallbackShort.length, SPRITE_PIXEL_COUNT);

  // Encode/decode roundtrip
  const roundtrip = decodeRleSprite(encodeRleSprite(decodeRleSprite(ROLE_SPRITES.fixer[0])));
  assert.deepEqual(roundtrip, decodeRleSprite(ROLE_SPRITES.fixer[0]));
});

test("FR-P7-04: role/stage mapping, 8-slot separation >= 7.8px, floor clamp, and 2400ms corridor walk", () => {
  assert.equal(mapRole("security_hunter", "bot"), "scanner");
  assert.equal(mapRole("bug_hunter", "bot"), "fixer");
  assert.equal(mapRole("recursive_improver", "bot"), "tester");
  assert.equal(mapRole("project_researcher", "bot"), "reviewer");
  assert.equal(mapRole("custom", "generic-helper"), "worker");
  assert.equal(mapRole("custom", "vuln-scanner"), "scanner");

  const stageCases = [
    ["pulling_inbox", "inbox_bench"],
    ["worktree", "work_terminal"],
    ["running_tests", "test_rig"],
    ["scoring", "judge_desk"],
    ["ready", "ready_shelf"],
    ["idle", "waiting_couch"],
    ["stuck", "stuck_alarm"],
  ];
  for (const [stage, expectedStation] of stageCases) {
    assert.equal(mapBotToStation({ stage, status: "active" }).station, expectedStation);
  }
  assert.equal(mapBotToStation({ stage: "idle", status: "STUCK" }).isStuck, true);
  assert.equal(mapBotToStation({ status: "working" }).station, "work_terminal");
  assert.equal(mapBotToStation({ status: "pending_review" }).station, "judge_desk");

  // Verify all 28 pairwise distances in STATION_SLOT_OFFSETS >= 7.8 px
  assert.equal(STATION_SLOT_OFFSETS.length, 8);
  let pairsChecked = 0;
  for (let i = 0; i < STATION_SLOT_OFFSETS.length; i++) {
    for (let j = i + 1; j < STATION_SLOT_OFFSETS.length; j++) {
      const [ox1, oy1] = STATION_SLOT_OFFSETS[i];
      const [ox2, oy2] = STATION_SLOT_OFFSETS[j];
      const p1 = gridToScreen(ox1, oy1);
      const p2 = gridToScreen(ox2, oy2);
      const dist = Math.hypot(p2.sx - p1.sx, p2.sy - p1.sy);
      assert.ok(dist >= 7.8, `Pair (${i},${j}) separation ${dist.toFixed(2)} < 7.8px`);
      pairsChecked++;
    }
  }
  assert.equal(pairsChecked, 28);

  // Verify floor clamping AND >= 7.8px separation across ALL clickable stations (clamped positions)
  assert.equal(FLOOR_MIN, 0.45);
  assert.equal(FLOOR_MAX, 7.45);
  for (const st of STATIONS) {
    if (!st.clickable) continue;
    const positions = [];
    for (let slot = 0; slot < 8; slot++) {
      const pos = computeSlotPosition(st.id, slot);
      assert.ok(pos.gx >= FLOOR_MIN && pos.gx <= FLOOR_MAX);
      assert.ok(pos.gy >= FLOOR_MIN && pos.gy <= FLOOR_MAX);
      positions.push(gridToScreen(pos.gx, pos.gy));
    }
    for (let i = 0; i < positions.length; i++) {
      for (let j = i + 1; j < positions.length; j++) {
        const dist = Math.hypot(positions[j].sx - positions[i].sx, positions[j].sy - positions[i].sy);
        assert.ok(dist >= 7.8, `Station ${st.id} clamped slots (${i},${j}) separation ${dist.toFixed(2)} < 7.8px`);
      }
    }
    for (let slot = 8; slot < 12; slot++) {
      const pos = computeSlotPosition(st.id, slot);
      assert.ok(pos.gx >= FLOOR_MIN && pos.gx <= FLOOR_MAX);
      assert.ok(pos.gy >= FLOOR_MIN && pos.gy <= FLOOR_MAX);
    }
  }

  // Verify 2,400ms smoothstep corridor walk
  assert.equal(smoothstep(0), 0);
  assert.equal(smoothstep(0.5), 0.5);
  assert.equal(smoothstep(1), 1);

  const bot = {
    bot_key: "fixer-1",
    name: "fixer-1",
    role: "bug_hunter",
    enabled: true,
    status: "idle",
    stage: "idle",
    runs_today: 0,
    last_run_at: null,
  };
  let workers = syncWorkersSnapshot([], [bot]);
  assert.equal(workers[0].station, "waiting_couch");
  assert.equal(workers[0].walkProgress, 1);

  // Transition to work_terminal -> triggers 2,400ms corridor walk via (3.0, 3.0)
  workers = syncWorkersSnapshot(workers, [{ ...bot, stage: "worktree", status: "active" }]);
  assert.equal(workers[0].station, "work_terminal");
  assert.equal(workers[0].walkProgress, 0);
  assert.equal(workers[0].viaCorridor, true);

  // Step halfway (1200ms) -> passes near corridor waypoint (3.0, 3.0)
  const mid = stepWorkers(workers, WALK_DURATION_MS / 2);
  assert.equal(mid.hasActiveWalk, true);
  assert.ok(Math.abs(workers[0].walkProgress - 0.5) < 1e-6);
  const distToHub = Math.hypot(workers[0].x - CORRIDOR_WAYPOINT[0], workers[0].y - CORRIDOR_WAYPOINT[1]);
  assert.ok(distToHub < 1.5, `Expected worker near corridor waypoint, dist=${distToHub}`);

  // Step remaining 1200ms -> arrives and shows speech bubble
  const end = stepWorkers(workers, WALK_DURATION_MS / 2);
  assert.equal(end.hasActiveWalk, false);
  assert.equal(workers[0].walkProgress, 1);
  assert.equal(workers[0].x, workers[0].targetX);
  assert.equal(workers[0].y, workers[0].targetY);
  assert.equal(workers[0].bubbleText, "Coding");
  assert.equal(workers[0].bubbleRemainingMs, BUBBLE_DURATION_MS);

  // Bubble expires after 3000ms
  stepWorkers(workers, BUBBLE_DURATION_MS);
  assert.equal(workers[0].bubbleText, null);
});

test("FR-P7-05 & FR-P7-07: WorkshopEngine rAF gating (0/12/60 fps) and theme preservation", () => {
  let nextId = 1;
  let nowMs = 1000;
  const scheduled = new Map();
  let renderCount = 0;

  const engine = new WorkshopEngine(
    () => {
      renderCount++;
    },
    {
      requestFrame: (cb) => {
        const id = nextId++;
        scheduled.set(id, cb);
        return id;
      },
      cancelFrame: (id) => {
        scheduled.delete(id);
      },
      now: () => nowMs,
    },
  );

  const bot = {
    bot_key: "tester-1",
    name: "tester-1",
    role: "recursive_improver",
    enabled: true,
    status: "idle",
    stage: "idle",
    runs_today: 0,
    last_run_at: null,
  };

  const runNextFrame = () => {
    const id = engine.currentRafId;
    assert.notEqual(id, null);
    const cb = scheduled.get(id);
    scheduled.delete(id);
    cb(nowMs);
  };

  // Hidden / inactive tab -> 0% CPU (rafId === null)
  engine.syncBots([bot]);
  assert.equal(engine.currentRafId, null);
  assert.equal(engine.targetFps, 0);
  assert.equal(scheduled.size, 0);

  // Become visible -> 12 fps idle loop
  engine.setVisible(true);
  assert.notEqual(engine.currentRafId, null);
  assert.equal(engine.targetFps, 12);

  // 16ms tick during 12fps idle should NOT trigger an animation render step
  const beforeIdleRenders = renderCount;
  nowMs += 16;
  runNextFrame();
  assert.equal(renderCount, beforeIdleRenders);

  // +85ms tick -> triggers 12fps idle render
  nowMs += 85;
  runNextFrame();
  assert.equal(renderCount, beforeIdleRenders + 1);

  // Trigger transition walk -> jumps to 60 fps
  engine.syncBots([{ ...bot, stage: "running_tests", status: "active" }]);
  assert.equal(engine.hasActiveWalk, true);
  assert.equal(engine.targetFps, 60);

  // Step 16ms -> 60fps accepts 16ms ticks!
  const beforeWalkRenders = renderCount;
  nowMs += 16;
  runNextFrame();
  assert.equal(renderCount, beforeWalkRenders + 1);
  const midProgress = engine.getSnapshot().workers[0].walkProgress;
  assert.ok(midProgress > 0 && midProgress < 1);

  // Live theme switch preserves walkProgress!
  assert.notDeepEqual(DARK_PALETTE.floorA, LIGHT_PALETTE.floorA);
  assert.equal(DARK_PALETTE.spritePalette.length, 16);
  assert.equal(LIGHT_PALETTE.spritePalette.length, 16);
  engine.setTheme("light");
  assert.equal(engine.getSnapshot().theme, "light");
  assert.equal(engine.getSnapshot().workers[0].walkProgress, midProgress);

  // Finish walk in 100ms increments -> auto-throttles back to 12 fps
  for (let i = 0; i < 30 && engine.hasActiveWalk; i++) {
    nowMs += 100;
    runNextFrame();
  }
  assert.equal(engine.hasActiveWalk, false);
  assert.equal(engine.targetFps, 12);

  // Hide document -> rafId immediately becomes null
  engine.setHidden(true);
  assert.equal(engine.currentRafId, null);
  assert.equal(engine.targetFps, 0);
  assert.equal(scheduled.size, 0);

  // Unhide then switch to Motion: Static -> rafId immediately becomes null
  engine.setHidden(false);
  assert.notEqual(engine.currentRafId, null);
  engine.setMotionMode("static");
  assert.equal(engine.currentRafId, null);
  assert.equal(engine.targetFps, 0);
  assert.equal(scheduled.size, 0);
});

test("FR-P7-08: hitTestWorkshop prioritizes frontmost worker and resolves clickable Alert (stuck_alarm)", () => {
  const workers = syncWorkersSnapshot([], [
    { bot_key: "back-bot", name: "back-bot", role: "bug_hunter", enabled: true, status: "active", stage: "worktree", runs_today: 0, last_run_at: null },
    { bot_key: "front-bot", name: "front-bot", role: "project_researcher", enabled: true, status: "active", stage: "scoring", runs_today: 0, last_run_at: null },
  ]);
  // Force overlapping positions with front-bot slightly in front (higher gx+gy)
  workers[0].x = 2.0;
  workers[0].y = 2.0;
  workers[1].x = 2.05;
  workers[1].y = 2.05;

  const frontScreen = gridToScreen(workers[1].x, workers[1].y);
  const hitWorker = hitTestWorkshop(frontScreen.sx, frontScreen.sy - 8, workers);
  assert.ok(hitWorker);
  assert.equal(hitWorker.kind, "worker");
  if (hitWorker.kind === "worker") {
    assert.equal(hitWorker.workerId, "front-bot");
  }

  // Station hitbox hits both offset drawn prop and station floor mat
  const wt = getStationDef("work_terminal");
  const wtMatPos = gridToScreen(wt.gx, wt.gy);
  const wtPropCoords = getPropDrawCoords(wt);
  const wtPropPos = gridToScreen(wtPropCoords.gx, wtPropCoords.gy);
  for (const pt of [
    { sx: wtMatPos.sx, sy: wtMatPos.sy },
    { sx: wtPropPos.sx, sy: wtPropPos.sy - 8 },
  ]) {
    const hitStation = hitTestWorkshop(pt.sx, pt.sy, []);
    assert.ok(hitStation);
    assert.equal(hitStation.kind, "station");
    if (hitStation.kind === "station") {
      assert.equal(hitStation.station, "work_terminal");
    }
  }

  // Phase 16 FR-05: stuck_alarm ("Alert") MUST be clickable
  const alarm = getStationDef("stuck_alarm");
  const alarmPos = gridToScreen(alarm.gx, alarm.gy);
  const hitAlarm = hitTestWorkshop(alarmPos.sx, alarmPos.sy - 6, []);
  assert.ok(hitAlarm);
  assert.equal(hitAlarm.kind, "station");
  if (hitAlarm.kind === "station") {
    assert.equal(hitAlarm.station, "stuck_alarm");
  }
});

test("FR-P7-01 & FR-P7-09: UI integration markers and security scan compliance", () => {
  const appTs = fs.readFileSync(path.join(__dirname, "src", "app.ts"), "utf8");
  assert.ok(appTs.includes('"workshop"'));
  assert.match(appTs, /dataset:\s*\{\s*tab:\s*t\.id\b/);
  assert.ok(appTs.includes('normalizeTab(s.uiState.active_tab)') && appTs.includes(': "morning_review"'));
  assert.ok(appTs.includes('activeTab === "fleet" || activeTab === "workshop"'));
});

test("4-theme switcher preserves active walkProgress and newly added custom bots get deterministic procedural rigs", () => {
  assert.deepEqual(VALID_WORKSHOP_THEMES, ["studio", "skyship", "island", "cyber"]);

  const engine = new WorkshopEngine(() => {}, {
    requestFrame: () => 1,
    cancelFrame: () => {},
    now: () => 1000,
  });
  const customBots = [
    { bot_key: "sec-1", name: "sec-1", role: "security_hunter", enabled: true, status: "active", stage: "pulling_inbox", runs_today: 1, last_run_at: null },
    { bot_key: "fix-1", name: "fix-1", role: "bug_hunter", enabled: true, status: "active", stage: "worktree", runs_today: 1, last_run_at: null },
    { bot_key: "test-1", name: "test-1", role: "recursive_improver", enabled: true, status: "active", stage: "running_tests", runs_today: 1, last_run_at: null },
    { bot_key: "rev-1", name: "rev-1", role: "project_researcher", enabled: true, status: "active", stage: "scoring", runs_today: 1, last_run_at: null },
    { bot_key: "custom-docs-bot", name: "custom-docs-bot", role: "custom", enabled: true, status: "active", stage: "worktree", runs_today: 0, last_run_at: null },
    { bot_key: "perf-profiler", name: "perf-profiler", role: "custom_profiler", enabled: true, status: "active", stage: "ready", runs_today: 2, last_run_at: null },
  ];

  // Start mid-walk in visible mode and switch across all 4 themes
  engine.setVisible(true);
  engine.syncBots([customBots[1]]);
  engine.syncBots([{ ...customBots[1], stage: "scoring", status: "active" }]);
  stepWorkers(engine.getSnapshot().workers, WALK_DURATION_MS / 2);
  const midWalk = engine.getSnapshot().workers[0].walkProgress;
  assert.ok(midWalk > 0 && midWalk < 1);

  for (const themeId of VALID_WORKSHOP_THEMES) {
    engine.setWorkshopTheme(themeId);
    assert.equal(engine.getSnapshot().workshopTheme, themeId);
    assert.equal(engine.getSnapshot().workers[0].walkProgress, midWalk);
  }

  // Newly added 5th & 6th bots spawn cleanly with deterministic unique accents and non-overlapping slots
  const workers = syncWorkersSnapshot([], customBots);
  assert.equal(workers.length, 6);
  const wDoc = workers.find((w) => w.id === "custom-docs-bot");
  const wPerf = workers.find((w) => w.id === "perf-profiler");
  assert.ok(wDoc && wPerf);
  assert.equal(wDoc.station, "work_terminal");
  assert.equal(wPerf.station, "ready_shelf");

  const docAppearanceA = resolveBotAppearance(wDoc);
  const docAppearanceB = resolveBotAppearance(wDoc);
  const perfAppearance = resolveBotAppearance(wPerf);
  assert.deepEqual(docAppearanceA, docAppearanceB);
  assert.equal(docAppearanceA.isCustomAccent, true);
  assert.equal(docAppearanceA.gear, "halo");
  assert.equal(perfAppearance.isCustomAccent, true);
  assert.equal(perfAppearance.gear, "fin");

  // Built-in canonical roles keep canonical non-custom accents
  const fixWorker = workers.find((w) => w.id === "fix-1");
  assert.ok(fixWorker);
  assert.equal(resolveBotAppearance(fixWorker).isCustomAccent, false);
  assert.equal(resolveBotAppearance(fixWorker).gear, "lamp");

  // Pairwise slot separation at work_terminal (fix-1 + custom-docs-bot) >= 7.8px logical
  const workWorkers = workers.filter((w) => w.station === "work_terminal");
  assert.equal(workWorkers.length, 2);
  const pA = gridToScreen(workWorkers[0].x, workWorkers[0].y);
  const pB = gridToScreen(workWorkers[1].x, workWorkers[1].y);
  assert.ok(Math.hypot(pA.sx - pB.sx, pA.sy - pB.sy) >= 7.8);
});

test("cycle1 ui guards: extractToolPayload isError, parseCmd, prototype keys, and 10-bot outer ring", async () => {
  const { extractToolPayload } = await import("./src/rpc.ts");
  const { parseCmd } = await import("./src/dom.ts");

  // 1. extractToolPayload normalizes JSON {message} and plain-text errors into .error when isError=true
  const errPayload = extractToolPayload({
    isError: true,
    content: [{ type: "text", text: '{"message":"boom"}' }],
  });
  assert.equal(errPayload.error, "boom");
  const plainErrPayload = extractToolPayload({
    isError: true,
    content: [{ type: "text", text: "plain err" }],
  });
  assert.equal(plainErrPayload.error, "plain err");

  // 2. parseCmd preserves commas inside flags, handles quoted args, and parses JSON arrays
  assert.deepEqual(parseCmd('ruff check --select=E,F -k "test_a or test_b"'), [
    "ruff",
    "check",
    "--select=E,F",
    "-k",
    "test_a or test_b",
  ]);
  assert.deepEqual(parseCmd('["uv", "run", "pytest", "-q"]'), ["uv", "run", "pytest", "-q"]);

  // 3. Prototype property keys ("constructor", "__proto__") do not crash or resolve to Object.prototype functions
  const protoRoleBot = {
    bot_key: "r::constructor",
    name: "constructor",
    role: "constructor",
    mode: "semi",
    enabled: true,
    active_task_id: null,
  };
  assert.equal(mapBotToStation(protoRoleBot).station, "waiting_couch");
  const protoWorker = syncWorkersSnapshot([], [protoRoleBot])[0];
  const protoApp = resolveBotAppearance(protoWorker);
  assert.equal(typeof protoApp.accent, "string");

  const protoIdBot = {
    bot_key: "r::p2",
    name: "__proto__",
    role: "__proto__",
    mode: "semi",
    enabled: false,
    active_task_id: null,
  };
  assert.equal(mapBotToStation(protoIdBot).station, "waiting_couch");
  const protoW2 = syncWorkersSnapshot([], [protoIdBot])[0];
  assert.equal(typeof resolveBotAppearance(protoW2).accent, "string");

  // 4. 10 bots at one station occupy distinct outer ring positions without colliding with inner ring
  const tenBots = Array.from({ length: 10 }, (_, idx) => ({
    bot_key: `r::b${idx}`,
    name: `b-${idx}`,
    role: "bug_hunter",
    mode: "semi",
    enabled: false,
    active_task_id: null,
  }));
  const tenWorkers = syncWorkersSnapshot([], tenBots);
  assert.equal(tenWorkers.length, 10);
  const w8 = gridToScreen(tenWorkers[8].x, tenWorkers[8].y);
  const w9 = gridToScreen(tenWorkers[9].x, tenWorkers[9].y);
  assert.ok(Math.hypot(w8.sx - w9.sx, w8.sy - w9.sy) >= 6.0);
  for (let i = 0; i < 8; i++) {
    const wi = gridToScreen(tenWorkers[i].x, tenWorkers[i].y);
    assert.ok(Math.hypot(w8.sx - wi.sx, w8.sy - wi.sy) >= 5.0);
  }
});

test("cycle2 ui guards: 16-slot geometry across all stations, workshop_theme isError fallback, and jitless order", async () => {
  // 1. All 7 stations keep >= 6.5px screen separation for idx=0..15, avoid island cove, and keep >= 1.05 tile clearance from every other station prop
  for (const st of STATIONS) {
    const pts = Array.from({ length: 16 }, (_, idx) => computeSlotPosition(st.id, idx, Math.floor(idx / 8)));
    let minDist = Infinity;
    for (let i = 0; i < 16; i++) {
      if (i >= 8) {
        assert.ok(!(pts[i].gx > 5.35 && pts[i].gy > 5.35), `${st.id} slot ${i} entered island water cove`);
        for (const other of STATIONS) {
          if (other.id === st.id) continue;
          const op = getPropDrawCoords(other);
          const distOther = Math.hypot(pts[i].gx - op.gx, pts[i].gy - op.gy);
          assert.ok(
            distOther >= 1.05,
            `${st.id} slot ${i} drifted onto ${other.id} prop (dist=${distOther.toFixed(2)})`,
          );
        }
      }
      const a = gridToScreen(pts[i].gx, pts[i].gy);
      for (let j = i + 1; j < 16; j++) {
        const b = gridToScreen(pts[j].gx, pts[j].gy);
        minDist = Math.min(minDist, Math.hypot(a.sx - b.sx, a.sy - b.sy));
      }
    }
    assert.ok(minDist >= 6.5, `${st.id} minDist ${minDist.toFixed(2)} < 6.5`);
  }

  // 2. BoundedToolClient downgrades workshop_theme on MCP isError response (not on generic errors) & serializes saves
  const { BoundedToolClient } = await import("./src/rpc.ts");
  const prevWin = globalThis.window;
  globalThis.window = {
    setTimeout: (fn, ms) => setTimeout(fn, ms),
    clearTimeout: (id) => clearTimeout(id),
  };
  try {
    const sent = [];
    const mockApp = {
      async callServerTool({ name, arguments: args }) {
        sent.push({ name, args });
        if (name === "app_save_ui_state" && "workshop_theme" in args && sent.length === 1) {
          return {
            isError: true,
            content: [{ type: "text", text: "unexpected keyword argument 'workshop_theme'" }],
          };
        }
        return { isError: false, structuredContent: { saved: true }, content: [] };
      },
    };
    const rpc = new BoundedToolClient(mockApp);
    rpc.scheduleSaveUiState(
      { active_tab: "workshop", selected_repo: null, expanded_id: null, filter_role: "all", workshop_theme: "skyship" },
      true,
    );
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(sent.length, 2);
    assert.equal("workshop_theme" in sent[0].args, true);
    assert.equal("workshop_theme" in sent[1].args, false);
  } finally {
    if (prevWin === undefined) delete globalThis.window;
    else globalThis.window = prevWin;
  }

  // 3. Compiled dashboard.html sets zod jitless before MCP schema evaluation
  const htmlPath = path.resolve(__dirname, "../src/better_call_bot/static/dashboard.html");
  const html = fs.readFileSync(htmlPath, "utf-8");
  const jitIdx = html.indexOf("jitless:!0");
  const protoIdx = html.indexOf("protocolVersion");
  assert.ok(jitIdx !== -1 && protoIdx !== -1 && jitIdx < protoIdx, "jitless must evaluate before protocol schemas");

  // 4. WorkshopEngine.dispose() permanently stops future rAF scheduling
  let scheduledAfterDispose = 0;
  const eng = new WorkshopEngine(() => {}, {
    requestFrame: () => ++scheduledAfterDispose,
    cancelFrame: () => {},
    now: () => 0,
  });
  eng.setVisible(true);
  assert.equal(scheduledAfterDispose, 1);
  eng.dispose();
  eng.setVisible(false);
  eng.setVisible(true);
  eng.syncBots([
    {
      bot_key: "r::b1",
      name: "b1",
      role: "bug_hunter",
      mode: "semi",
      enabled: true,
      stage: "worktree",
      active_task_id: "t1",
    },
  ]);
  assert.equal(eng.currentRafId, null);
  assert.equal(scheduledAfterDispose, 1);
});

test("FR-P9-06..11: IDE swarm polling, header focus guard, workspace switcher, init_repo, and toggle redirect", () => {
  const appSrc = fs.readFileSync(path.resolve(__dirname, "./src/app.ts"), "utf-8");
  const ctrlSrc = fs.readFileSync(path.resolve(__dirname, "./src/workshop/controller.ts"), "utf-8");

  assert.match(appSrc, /const POLL_ACTIVE_MS = 2500;/);
  assert.match(appSrc, /const POLL_IDLE_MS = 6000;/);
  assert.match(appSrc, /bootFollowedSavedRepo/);
  assert.match(appSrc, /header:repo-switcher/);
  assert.match(appSrc, /__open_path__/);
  assert.match(appSrc, /headerBar\.contains\(document\.activeElement\)/);
  assert.match(appSrc, /bot\.manifest_enabled === false/);
  assert.match(appSrc, /handlePreviewInitRepo/);
  assert.match(appSrc, /bcb stage/);
  assert.match(appSrc, /bcb worktree/);
  assert.match(appSrc, /bcb submit/);
  assert.match(appSrc, /summonedThreads/);
  assert.match(ctrlSrc, /stage_note/);

  const workshopDir = path.resolve(__dirname, "./src/workshop");
  for (const name of fs.readdirSync(workshopDir)) {
    const content = fs.readFileSync(path.join(workshopDir, name), "utf-8");
    assert.ok(!/https?:\/\//i.test(content), `Forbidden URL in workshop/${name}`);
  }
});

test("FR-P11-01..09: compact 1-word status, optimistic booting overlay, stream panel, inline Workshop Summon, and sprint strip", async () => {
  const { formatCompactBotStatus, MAX_VISIBLE_CALLOUTS } = await import("./src/workshop/controller.ts");
  assert.equal(MAX_VISIBLE_CALLOUTS, 6);
  assert.equal(formatCompactBotStatus("worktree", "custom", "idle", "builder", false), "coding");
  assert.equal(formatCompactBotStatus("pulling_inbox", "project_researcher", "idle", "researcher", false), "researching");
  assert.equal(formatCompactBotStatus("pulling_inbox", "custom", "idle", "planner", false), "planning");
  assert.equal(formatCompactBotStatus("running_tests", "custom", "idle", "auditor", false), "auditing");
  assert.equal(formatCompactBotStatus("running_tests", "custom", "idle", "tester", false), "testing");
  assert.equal(formatCompactBotStatus("pulling_inbox", "custom", "idle", "project-manager", false), "delegating");
  assert.equal(formatCompactBotStatus("idle", "bug_hunter", "idle", "bug-hunter", true), "booting");
  assert.equal(formatCompactBotStatus("idle", "bug_hunter", "STUCK", "bug-hunter", false), "stuck");
  assert.equal(formatCompactBotStatus("idle", "bug_hunter", "idle", "bug-hunter", false), "idle");

  // Verify Phase 11 markers & security compliance in app.ts + controller.ts + styles.css
  const appSrc = fs.readFileSync(path.resolve(__dirname, "./src/app.ts"), "utf-8");
  const ctrlSrc = fs.readFileSync(path.resolve(__dirname, "./src/workshop/controller.ts"), "utf-8");
  const cssSrc = fs.readFileSync(path.resolve(__dirname, "./src/styles.css"), "utf-8");

  assert.match(appSrc, /OPTIMISTIC_BOOT_TTL_MS/);
  assert.match(appSrc, /applyOptimisticSummonOverlay/);
  assert.match(appSrc, /Copy Summon Prompt/);
  assert.match(appSrc, /renderSprintStrip/);
  assert.match(appSrc, /bcb-sprint-slot/);
  assert.match(appSrc, /version: "1\.12\.1"/);
  // Workshop onRunBot must NOT kick user to Bots-Profile tab
  const onRunBlock = appSrc.slice(appSrc.indexOf("onRunBot:"), appSrc.indexOf("onClearStuck:"));
  assert.equal(/switchTab\("fleet"\)/.test(onRunBlock), false, "Workshop onRunBot must stay inside Workshop");

  assert.match(ctrlSrc, /bcb-workshop-stream/);
  assert.match(ctrlSrc, /bcb-workshop-callout-more/);
  assert.match(ctrlSrc, /setStreamPanelOpen/);
  assert.match(appSrc, /bcb-notice-slot/);
  assert.match(cssSrc, /max-width:\s*148px/);
  assert.match(cssSrc, /@media\(max-width:639px\)/);
  assert.ok(
    cssSrc.indexOf("@media(max-width:639px)") > cssSrc.indexOf(".bcb-workshop-stream {"),
    "@media(max-width:639px) must come AFTER .bcb-workshop-stream base rule",
  );

  // Direct runtime test of applyOptimisticSummonOverlay (ready retention, stage_updated_at advance, 90s expiry)
  const { applyOptimisticSummonOverlay, OPTIMISTIC_BOOT_TTL_MS } = await import("./src/optimistic.ts");
  assert.equal(OPTIMISTIC_BOOT_TTL_MS, 90_000);
  const t0 = 1_700_000_000_000;
  const readyBot = {
    bot_key: "demo::builder",
    name: "builder",
    role: "custom",
    mode: "semi",
    enabled: true,
    status: "ok",
    stage: "ready",
    stage_updated_at: "2026-12-06T07:00:00Z",
    runs_today: 1,
    proposals_today: 1,
    last_run_at: "2026-12-06T07:00:00Z",
    last_proposal_id: "p1",
    consecutive_failures: 0,
  };
  const bootMap = {
    "demo::builder": { startedAtMs: t0, prevStageUpdatedAt: "2026-12-06T07:00:00Z", prevStage: "ready" },
  };
  // Summoning a ready bot holds booting overlay until backend updates stage_updated_at or enters active stage
  const r1 = applyOptimisticSummonOverlay([readyBot], bootMap, t0 + 5_000);
  assert.equal(r1.activeBootKeys.has("demo::builder"), true);
  assert.equal(r1.bots[0].stage, "pulling_inbox");
  assert.equal(r1.expiredKeys.length, 0);
  // Once stage_updated_at advances, overlay clears
  const r2 = applyOptimisticSummonOverlay(
    [{ ...readyBot, stage: "worktree", stage_updated_at: "2026-12-06T07:00:10Z" }],
    bootMap,
    t0 + 10_000,
  );
  assert.equal(r2.activeBootKeys.has("demo::builder"), false);
  assert.equal(r2.bots[0].stage, "worktree");
  // After 90s with no backend advance, expiredKeys fires
  const r3 = applyOptimisticSummonOverlay([readyBot], bootMap, t0 + OPTIMISTIC_BOOT_TTL_MS + 1);
  assert.equal(r3.activeBootKeys.has("demo::builder"), false);
  assert.deepEqual(r3.expiredKeys, ["demo::builder"]);

  // Zero forbidden DOM APIs
  for (const rel of ["./src/app.ts", "./src/optimistic.ts", "./src/workshop/controller.ts", "./src/types.ts"]) {
    const src = fs.readFileSync(path.resolve(__dirname, rel), "utf-8");
    assert.equal(/\binnerHTML\b|\bouterHTML\b|\beval\s*\(|\blocalStorage\b/.test(src), false, `Forbidden API in ${rel}`);
  }
});

test("FR-P12-03: Sprint Strip renders completed sprint proposal_id badge with narrow-pane wrap", () => {
  const appSrc = fs.readFileSync(path.resolve(__dirname, "./src/app.ts"), "utf-8");
  const cssSrc = fs.readFileSync(path.resolve(__dirname, "./src/styles.css"), "utf-8");
  assert.match(appSrc, /isCompletedWithProposal\s*=\s*sp\.status\s*===\s*"completed"\s*&&\s*Boolean\(sp\.proposal_id\)/);
  assert.match(appSrc, /bcb-sprint-goal/);
  assert.match(cssSrc, /\.bcb-sprint-goal\s*\{[^}]*overflow-wrap:\s*anywhere/);
});

test("FR-P13: departments, model preset dropdown, multi-bot sprint strip, and bundled History badge", async () => {
  const {
    BOT_DEPARTMENTS,
    countBotsByDepartment,
    defaultModelForBotName,
    filterFleetBots,
    formatSprintSquadLabel,
    inferDepartmentUi,
    isCustomModelValue,
    resolveBotDepartment,
  } = await import("./src/departments.ts");

  assert.deepEqual([...BOT_DEPARTMENTS], ["command", "research", "build", "audit"]);
  assert.equal(defaultModelForBotName("project-manager"), "gemini-4-neon");
  assert.equal(defaultModelForBotName("planner"), "gemini-4-neon");
  assert.equal(defaultModelForBotName("tester"), "gemini-4-neon");
  assert.equal(defaultModelForBotName("game-tester"), "gemini-4-neon");
  assert.equal(defaultModelForBotName("ui-designer"), "gemini-4-hydrogen");
  assert.equal(defaultModelForBotName("builder"), "gemini-4-hydrogen");

  // Exact parity with spec.infer_department including reviewer and test-builder
  assert.equal(inferDepartmentUi("code-reviewer", "custom"), "audit");
  assert.equal(inferDepartmentUi("test-builder", "custom"), "build");
  assert.equal(inferDepartmentUi("memory-scout", "custom"), "research");
  assert.equal(inferDepartmentUi("planner", "custom"), "command");

  // Prototype-key & casing safety in resolveBotDepartment / countBotsByDepartment
  const sampleBots = [
    { bot_key: "r::pm", name: "project-manager", role: "custom", department: "COMMAND", enabled: true, status: "idle", runs_today: 0, last_run_at: null },
    { bot_key: "r::b1", name: "ui-designer", role: "custom", department: "constructor", enabled: true, status: "idle", runs_today: 0, last_run_at: null },
    { bot_key: "r::a1", name: "logic-auditor", role: "custom", department: "audit", enabled: true, status: "idle", runs_today: 0, last_run_at: null },
  ];
  assert.equal(resolveBotDepartment(sampleBots[0]), "command");
  assert.equal(resolveBotDepartment(sampleBots[1]), "build");
  const counts = countBotsByDepartment(sampleBots);
  assert.deepEqual(counts, { all: 3, command: 1, research: 0, build: 1, audit: 1 });
  assert.equal(filterFleetBots(sampleBots, "audit").length, 1);
  assert.equal(filterFleetBots(sampleBots, "research").length, 0);

  // Custom model mode helper (recognizes base IDs and legacy suffixed IDs losslessly)
  assert.equal(isCustomModelValue(""), false);
  assert.equal(isCustomModelValue("gemini-4-hydrogen"), false);
  assert.equal(isCustomModelValue("gemini-4-hydrogen-high"), false);
  assert.equal(isCustomModelValue("local-coder:32b"), true);

  // Sprint squad label handles >1, 1, and 0 checked-in active_bots
  const baseSp = {
    version: 2, sprint_id: "sp1", status: "active", goal: "g", phase: "AUDIT",
    current_bot: "logic-auditor", shared_worktree: null, shared_branch: null,
    audit_loop: 0, max_audit_loops: 3, started_at: "", updated_at: "",
  };
  assert.equal(
    formatSprintSquadLabel({ ...baseSp, active_bots: [{ bot: "a", department: "audit", phase: "AUDIT", stage: "scoring", owns: [], started_at: "" }, { bot: "b", department: "audit", phase: "AUDIT", stage: "scoring", owns: [], started_at: "" }] }, false),
    "2 active: @a, @b",
  );
  assert.equal(
    formatSprintSquadLabel({ ...baseSp, active_bots: [{ bot: "a", department: "audit", phase: "AUDIT", stage: "scoring", owns: [], started_at: "" }] }, false),
    "@a",
  );
  assert.equal(formatSprintSquadLabel({ ...baseSp, active_bots: [] }, false), "0 active (awaiting handoff)");

  const appSrc = fs.readFileSync(path.resolve(__dirname, "./src/app.ts"), "utf-8");
  const deptSrc = fs.readFileSync(path.resolve(__dirname, "./src/departments.ts"), "utf-8");
  assert.match(appSrc, /bcb-fleet-dept-bar/);
  assert.match(appSrc, /renderFleetDeptBar\(\)/);
  assert.match(appSrc, /renderCurrentFleetGrid\(\)/);
  assert.match(appSrc, /Custom \/ Local model\.\.\./);
  assert.match(appSrc, /\["ok", "success", "bundled"\]\.includes/);
  assert.match(appSrc, /No bots in the \$\{activeDeptFilter\} team/);
  assert.equal(/\binnerHTML\b|\bouterHTML\b|\beval\s*\(|\blocalStorage\b/.test(appSrc), false);
  assert.equal(/\binnerHTML\b|\bouterHTML\b|\beval\s*\(|\blocalStorage\b/.test(deptSrc), false);
});

test("FR-P14: v1.9.0 plain UX helpers, 6-level effort clamping, 3-tier defaults, Office geometry, and static security", async () => {
  const {
    BCB_USER_GUIDE_SECTIONS,
    BOT_QUICK_TEMPLATES,
    DEPARTMENT_LABELS,
    FIELD_HELP_TIPS,
    GEMINI_MODEL_PRESETS,
    SCHEDULE_PRESETS,
    THINKING_EFFORT_OPTIONS,
    WATCH_FILE_PRESETS,
    WORKSHOP_ROOM_GUIDE,
    buildTeamTriggerPrompt,
    canonicalWatchPresetValue,
    countEnabledBotsByDepartment,
    formatPlainMode,
    formatPlainStage,
    formatPlainTrigger,
    formatRelativeTime,
    formatThinkingEffort,
    isBotDraftDirty,
    isCustomScheduleValue,
    isCustomWatchValue,
    isRepoConfigDraftDirty,
    normalizeWatchPresetKey,
    resolveEffectiveBotConfigUi,
    resolveModelAndEffortUi,
    serializeBotDraft,
    serializeRepoConfigDraft,
    splitLegacyModelEffort,
  } = await import("./src/departments.ts");

  assert.equal(DEPARTMENT_LABELS.command, "Command");
  assert.equal(DEPARTMENT_LABELS.audit, "Audit");
  assert.deepEqual(THINKING_EFFORT_OPTIONS.map(([k]) => k), ["off", "low", "mid", "high", "xhigh", "max"]);
  assert.equal(GEMINI_MODEL_PRESETS.length, 4);
  assert.equal(formatThinkingEffort("off"), "Off (0)");
  assert.equal(formatThinkingEffort("low"), "Low (2k)");
  assert.equal(formatThinkingEffort("mid"), "Mid (8k)");
  assert.equal(formatThinkingEffort("high"), "High (16k)");
  assert.equal(formatThinkingEffort("xhigh"), "XHigh (32k)");
  assert.equal(formatThinkingEffort("max"), "Max (64k)");
  assert.equal(formatThinkingEffort("tier_1_local"), "Low (Fast)");
  assert.equal(formatThinkingEffort("tier_2_balanced"), "Medium (Balanced)");
  assert.equal(formatThinkingEffort("tier_3_deep"), "High (Deep)");
  assert.equal(formatPlainMode("semi"), "Review First");
  assert.equal(formatPlainMode("auto"), "Full Auto");

  // Clamping & 3-tier precedence
  assert.deepEqual(splitLegacyModelEffort("gemini-4-hydrogen-xhigh"), { baseModel: "gemini-4-hydrogen", legacyEffort: "xhigh" });
  const clampedHyd = resolveModelAndEffortUi("gemini-4-hydrogen", "max");
  assert.equal(clampedHyd.effectiveEffort, "xhigh");
  assert.equal(clampedHyd.budgetTokens, 32768);
  assert.equal(clampedHyd.clamped, true);
  const clampedArgon = resolveModelAndEffortUi("gemini-4-argon", "xhigh");
  assert.equal(clampedArgon.effectiveEffort, "high");
  assert.equal(clampedArgon.clamped, true);

  const wsCfg = { default_mode: "semi", default_model: "gemini-4-carbon", default_thinking_effort: "max", min_oracle_score: 0.75, test_command: ["pytest"], lint_command: [] };
  const inherited = resolveEffectiveBotConfigUi({ bot_key: "r::b", name: "builder", model_name: null, thinking_effort: null }, wsCfg);
  assert.equal(inherited.baseModel, "gemini-4-carbon");
  assert.equal(inherited.effectiveEffort, "max");
  assert.equal(inherited.modelSource, "workspace_default");
  const explicitBot = resolveEffectiveBotConfigUi({ bot_key: "r::p", name: "planner", model_name: "gemini-4-argon", thinking_effort: "mid" }, wsCfg);
  assert.equal(explicitBot.baseModel, "gemini-4-argon");
  assert.equal(explicitBot.effectiveEffort, "mid");
  assert.equal(explicitBot.modelSource, "bot_profile");

  // model_tier_map parity with spec.resolve_effective_bot_config
  const tierMapOnlyCfg = {
    default_mode: "semi",
    default_model: null,
    default_thinking_effort: null,
    min_oracle_score: 0.75,
    test_command: ["pytest"],
    lint_command: [],
    model_tier_map: {
      tier_1_local: "gemini-4-argon",
      tier_3_deep: "gemini-4-carbon-xhigh",
    },
  };
  const fromTierSuffixed = resolveEffectiveBotConfigUi(
    { bot_key: "r::a", name: "custom-auditor", model_name: null, thinking_effort: null, model_tier: "tier_3_deep" },
    tierMapOnlyCfg,
  );
  assert.equal(fromTierSuffixed.baseModel, "gemini-4-carbon");
  assert.equal(fromTierSuffixed.modelSource, "model_tier_map");
  assert.equal(fromTierSuffixed.effectiveEffort, "xhigh");
  assert.equal(fromTierSuffixed.effortSource, "model_tier_map");

  const fromTierPlain = resolveEffectiveBotConfigUi(
    { bot_key: "r::b", name: "custom-helper", model_name: null, thinking_effort: null, model_tier: "tier_1_local" },
    tierMapOnlyCfg,
  );
  assert.equal(fromTierPlain.baseModel, "gemini-4-argon");
  assert.equal(fromTierPlain.modelSource, "model_tier_map");
  assert.equal(fromTierPlain.effectiveEffort, "low");
  assert.equal(fromTierPlain.effortSource, "model_tier_map");

  const wsOverridesTierMap = resolveEffectiveBotConfigUi(
    { bot_key: "r::c", name: "custom-helper", model_name: null, thinking_effort: null, model_tier: "tier_3_deep" },
    { ...tierMapOnlyCfg, default_model: "gemini-4-neon" },
  );
  assert.equal(wsOverridesTierMap.baseModel, "gemini-4-neon");
  assert.equal(wsOverridesTierMap.modelSource, "workspace_default");

  assert.ok(BOT_QUICK_TEMPLATES.length >= 4);
  assert.equal(BOT_QUICK_TEMPLATES.every((t) => t.model_name === "" && t.thinking_effort === ""), true);
  assert.ok(BCB_USER_GUIDE_SECTIONS.length === 4);
  assert.ok(WORKSHOP_ROOM_GUIDE.length >= 7);
  assert.equal(WORKSHOP_ROOM_GUIDE[0].station, "Team Pods");
  assert.ok(WORKSHOP_ROOM_GUIDE.some((r) => r.station === "Alert"));
  assert.ok(Object.keys(FIELD_HELP_TIPS).length >= 21);

  // Phase 16 Option A Open-Plan Studio geometry invariants (0 interior walls + 12 Team Pod desks)
  assert.equal(GRID_SIZE, 8);
  assert.equal(OFFICE_WALLS.length, 0);
  assert.equal(FLOOR_ZONE_RUGS.length, 4);
  assert.equal(BOT_HOME_DESKS.length, 12);
  assert.equal(getStationDef("waiting_couch").label, "Bot Desks");
  for (let i = 0; i < BOT_HOME_DESKS.length; i++) {
    const pos = computeSlotPosition("waiting_couch", i, 0);
    assert.equal(pos.gx, BOT_HOME_DESKS[i].gx);
    assert.equal(pos.gy, BOT_HOME_DESKS[i].gy);
    assert.ok(pos.gx >= FLOOR_MIN && pos.gx <= FLOOR_MAX);
    assert.ok(pos.gy >= FLOOR_MIN && pos.gy <= FLOOR_MAX);
  }
  const rsDef = getStationDef("ready_shelf");
  const rsScreen = gridToScreen(rsDef.gx, rsDef.gy);
  assert.equal(hitTestWorkshop(rsScreen.sx, rsScreen.sy, [])?.station, "ready_shelf");
  // Dynamic desk hit-testing: ONLY visible workers' home desks are hit-tested (zero empty clutter desks)
  const soloWorker = syncWorkersSnapshot([], [
    { bot_key: "r::builder", name: "builder", department: "build", role: "custom", enabled: true, status: "active", stage: "worktree", runs_today: 1, last_run_at: null },
  ], { instant: true });
  assert.equal(soloWorker.length, 1);
  const soloDeskPos = gridToScreen(soloWorker[0].homeDeskGx, soloWorker[0].homeDeskGy);
  assert.equal(hitTestWorkshop(soloDeskPos.sx, soloDeskPos.sy, soloWorker)?.station, "waiting_couch");
  // An unoccupied desk NOT belonging to any visible worker must not hijack clicks when workers list is empty
  const unusedDeskPos = gridToScreen(BOT_HOME_DESKS[1].gx, BOT_HOME_DESKS[1].gy);
  assert.equal(hitTestWorkshop(unusedDeskPos.sx, unusedDeskPos.sy, []), null);
  // Prototype-safe tier fallback
  assert.equal(resolveModelAndEffortUi("gemini-4-hydrogen", "", "toString").effectiveEffort, "mid");

  // Schedule & Watch Files preset detection
  assert.equal(isCustomScheduleValue(""), false);
  assert.equal(isCustomScheduleValue(SCHEDULE_PRESETS[0][0]), false);
  assert.equal(isCustomScheduleValue("7 3 * * *"), true);
  assert.equal(normalizeWatchPresetKey(" ui/** ,  src/**/*.ts "), "ui/**, src/**/*.ts");
  assert.equal(isCustomWatchValue(WATCH_FILE_PRESETS[1][0]), false);
  assert.equal(isCustomWatchValue("custom/**/*.rs"), true);
  assert.equal(canonicalWatchPresetValue("ui/**,src/**/*.ts,src/**/*.tsx,src/**/*.css"), WATCH_FILE_PRESETS[1][0]);

  assert.equal(formatPlainTrigger("manual", null, []), "Manual");
  assert.equal(formatPlainTrigger("schedule", "0 * * * *", []), "Every hour");
  assert.equal(formatPlainTrigger("schedule", "5 4 * * *", []), "Schedule (5 4 * * *)");
  assert.equal(formatPlainTrigger("event", null, ["tests/**", "**/*.test.*"]), "Tests only");
  assert.equal(formatPlainTrigger("event", null, ["a.py", "b.py"]), "On edit (2)");

  // Plain Workshop stages & relative time
  assert.equal(formatPlainStage("idle", "idle"), "Waiting at desk");
  assert.equal(formatPlainStage("pulling_inbox", "ok"), "Reading task");
  assert.equal(formatPlainStage("worktree", "ok"), "Writing code");
  assert.equal(formatPlainStage("running_tests", "ok"), "Running checks");
  assert.equal(formatPlainStage("scoring", "ok"), "Scoring changes");
  assert.equal(formatPlainStage("ready", "ok"), "Ready for review");
  assert.equal(formatPlainStage("idle", "STUCK"), "Needs attention");

  const now = Date.UTC(2026, 11, 6, 12, 0, 0);
  assert.equal(formatRelativeTime(null, now), "Never");
  assert.equal(formatRelativeTime("2026-12-06T11:59:45Z", now), "Just now");
  assert.equal(formatRelativeTime("2026-12-06T11:55:00Z", now), "5m ago");
  assert.equal(formatRelativeTime("2026-12-06T09:00:00Z", now), "3h ago");
  assert.equal(formatRelativeTime("2026-12-05T12:00:00Z", now), "Yesterday");
  assert.equal(formatRelativeTime("2026-12-02T12:00:00Z", now), "4d ago");

  // Team trigger prompt helper
  const prompt = buildTeamTriggerPrompt("audit", "/tmp/demo", [
    { bot_key: "demo::auditor", name: "auditor", department: "audit", role: "security_hunter", enabled: true, status: "idle", runs_today: 0, last_run_at: null },
    { bot_key: "demo::paused", name: "paused-audit", department: "audit", role: "custom", enabled: false, status: "idle", runs_today: 0, last_run_at: null },
  ]);
  assert.match(prompt, /\/bcb trigger the audit team/);
  assert.match(prompt, /Enabled Audit bots: auditor\./);
  assert.match(prompt, /--department audit --auto-stage/);

  // Enabled-only department counts for Trigger <Team> Team
  const enabledCounts = countEnabledBotsByDepartment([
    { bot_key: "demo::a1", name: "a1", department: "audit", role: "custom", enabled: false, status: "idle", runs_today: 0, last_run_at: null },
    { bot_key: "demo::b1", name: "b1", department: "build", role: "custom", enabled: true, status: "idle", runs_today: 0, last_run_at: null },
  ]);
  assert.deepEqual(enabledCounts, { all: 1, command: 0, research: 0, build: 1, audit: 0 });

  // Dirty draft guards (bot & repo_config, including manual/ide round-trip cleanliness)
  const baseBotDraft = {
    createOnly: true,
    name: "ui-designer",
    role: "custom",
    department: "build",
    mode: "semi",
    llm_backend: "ide",
    llm_endpoint: "",
    model_tier: "tier_2_balanced",
    model_name: "",
    thinking_effort: "",
    ephemeral: false,
    skills: "",
    goal: "Improve UI",
    instructions: "",
    trigger_type: "manual",
    cron: "",
    watch_globs: "",
    cooldown_seconds: "300",
    enabled: true,
    autoSwitchHint: false,
    customModelMode: false,
    customCronMode: false,
    customWatchMode: false,
    showTriggerOptions: false,
    showAdvanced: false,
    departmentTouched: false,
    modelTouched: false,
    initialSignature: "",
    confirmDiscardClose: false,
  };
  baseBotDraft.initialSignature = serializeBotDraft(baseBotDraft);
  assert.equal(isBotDraftDirty(baseBotDraft), false);
  assert.equal(isBotDraftDirty({ ...baseBotDraft, goal: "Changed goal" }), true);
  assert.equal(isBotDraftDirty({ ...baseBotDraft, thinking_effort: "xhigh" }), true);
  assert.equal(isBotDraftDirty({ ...baseBotDraft, trigger_type: "manual", cron: "0 * * * *", watch_globs: "src/**" }), false);

  const baseRepoDraft = {
    default_mode: "",
    default_model: "",
    customDefaultModelMode: false,
    default_thinking_effort: "",
    min_oracle_score: "0.75",
    test_command: "pytest -q",
    lint_command: "",
    tier_1_local: "",
    tier_2_balanced: "",
    tier_3_deep: "",
    customTierModes: { tier_1_local: false, tier_2_balanced: false, tier_3_deep: false },
    decision_enabled: false,
    visual_qa_enabled: false,
    memory_enabled: false,
    openSections: { defaults: true, checks: false, smart: false },
    showAdvanced: false,
    initialSignature: "",
    confirmDiscardClose: false,
  };
  baseRepoDraft.initialSignature = serializeRepoConfigDraft(baseRepoDraft);
  assert.equal(isRepoConfigDraftDirty(baseRepoDraft), false);
  assert.equal(isRepoConfigDraftDirty({ ...baseRepoDraft, default_model: "gemini-4-neon" }), true);

  // Verify v1.9.0 Sample A markers, zero visible legacy labels, & zero forbidden APIs
  const appSrc = fs.readFileSync(path.resolve(__dirname, "./src/app.ts"), "utf-8");
  const ctrlSrc = fs.readFileSync(path.resolve(__dirname, "./src/workshop/controller.ts"), "utf-8");
  const cssSrc = fs.readFileSync(path.resolve(__dirname, "./src/styles.css"), "utf-8");
  const deptSrc = fs.readFileSync(path.resolve(__dirname, "./src/departments.ts"), "utf-8");
  const geomSrc = fs.readFileSync(path.resolve(__dirname, "./src/workshop/geometry.ts"), "utf-8");
  assert.match(appSrc, /bcb-metrics-card/);
  assert.match(appSrc, /bcb-accordion/);
  assert.match(appSrc, /bcb-effort-bar/);
  assert.match(appSrc, /bcb-hierarchy-note/);
  assert.match(appSrc, /test_intelligence/);
  assert.match(appSrc, /index_memory/);
  assert.match(cssSrc, /min-width:\s*24px;\s*width:\s*24px;\s*height:\s*24px/);
  for (const [fName, content] of [["app.ts", appSrc], ["departments.ts", deptSrc], ["controller.ts", ctrlSrc], ["geometry.ts", geomSrc]]) {
    assert.equal(/"[^"]*(Morning Review|Waiting Couch|Workspace Settings|Open in Fleet|Open Fleet|Bot Fleet|Fleet Exceptions)[^"]*"/.test(content), false, `Legacy visible label left in ${fName}`);
  }
  for (const rel of ["./src/app.ts", "./src/departments.ts", "./src/workshop/controller.ts", "./src/types.ts"]) {
    const src = fs.readFileSync(path.resolve(__dirname, rel), "utf-8");
    assert.equal(/\binnerHTML\b|\bouterHTML\b|\beval\s*\(|\blocalStorage\b/.test(src), false, `Forbidden API in ${rel}`);
  }
});

// Zero-dep Node DOM runtime tests exercising real createWorkshopController + startDashboard
function installNodeDomShim() {
  const prevGlobals = {
    window: globalThis.window,
    document: globalThis.document,
    Node: globalThis.Node,
    Element: globalThis.Element,
    HTMLElement: globalThis.HTMLElement,
    HTMLButtonElement: globalThis.HTMLButtonElement,
    HTMLInputElement: globalThis.HTMLInputElement,
    HTMLSelectElement: globalThis.HTMLSelectElement,
    HTMLOptionElement: globalThis.HTMLOptionElement,
    HTMLTextAreaElement: globalThis.HTMLTextAreaElement,
    HTMLCanvasElement: globalThis.HTMLCanvasElement,
    SVGElement: globalThis.SVGElement,
    Text: globalThis.Text,
    MutationObserver: globalThis.MutationObserver,
    CSS: globalThis.CSS,
    requestAnimationFrame: globalThis.requestAnimationFrame,
    cancelAnimationFrame: globalThis.cancelAnimationFrame,
    addEventListener: globalThis.addEventListener,
    removeEventListener: globalThis.removeEventListener,
    dispatchEvent: globalThis.dispatchEvent,
    devicePixelRatio: globalThis.devicePixelRatio,
  };

  class FakeEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.key = init.key || "";
      this.bubbles = init.bubbles ?? true;
      this.defaultPrevented = false;
      this.propagationStopped = false;
      this.target = null;
      this.currentTarget = null;
    }
    preventDefault() { this.defaultPrevented = true; }
    stopPropagation() { this.propagationStopped = true; }
  }

  class FakeNode {
    constructor(nodeType, nodeName) {
      this.nodeType = nodeType;
      this.nodeName = nodeName;
      this.parentNode = null;
      this.childNodes = [];
    }
    get firstChild() { return this.childNodes[0] ?? null; }
    appendChild(child) {
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      this.childNodes.push(child);
      return child;
    }
    insertBefore(newNode, refNode) {
      if (!refNode) return this.appendChild(newNode);
      if (newNode.parentNode) newNode.parentNode.removeChild(newNode);
      newNode.parentNode = this;
      const idx = this.childNodes.indexOf(refNode);
      if (idx === -1) this.childNodes.push(newNode);
      else this.childNodes.splice(idx, 0, newNode);
      return newNode;
    }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx >= 0) {
        this.childNodes.splice(idx, 1);
        child.parentNode = null;
      }
      return child;
    }
    remove() {
      if (this.parentNode) this.parentNode.removeChild(this);
    }
    replaceChildren(...nodes) {
      for (const c of [...this.childNodes]) this.removeChild(c);
      for (const n of nodes) this.appendChild(typeof n === "string" ? doc.createTextNode(n) : n);
    }
    replaceWith(...nodes) {
      const p = this.parentNode;
      if (!p) return;
      const idx = p.childNodes.indexOf(this);
      p.childNodes.splice(idx, 1);
      this.parentNode = null;
      let cursor = idx;
      for (const n of nodes) {
        const node = typeof n === "string" ? doc.createTextNode(n) : n;
        if (node.parentNode) node.parentNode.removeChild(node);
        node.parentNode = p;
        p.childNodes.splice(cursor++, 0, node);
      }
    }
    contains(other) {
      let cur = other;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentNode;
      }
      return false;
    }
    get textContent() {
      if (this.nodeType === 3) return this.data;
      return this.childNodes.map((c) => c.textContent).join("");
    }
    set textContent(v) {
      for (const c of [...this.childNodes]) this.removeChild(c);
      if (v !== null && v !== undefined && String(v) !== "") {
        this.appendChild(doc.createTextNode(String(v)));
      }
    }
  }

  class FakeText extends FakeNode {
    constructor(data) {
      super(3, "#text");
      this.data = String(data);
    }
  }

  class FakeElement extends FakeNode {
    constructor(tagName) {
      super(1, String(tagName).toUpperCase());
      this.tagName = String(tagName).toUpperCase();
      this._attrs = new Map();
      this._listeners = new Map();
      this.style = {
        setProperty: (k, v) => { this.style[k] = v; },
        getPropertyValue: (k) => this.style[k] || "",
      };
      const clsSet = new Set();
      this.classList = {
        add: (...names) => { for (const n of names) if (n) clsSet.add(n); },
        remove: (...names) => { for (const n of names) clsSet.delete(n); },
        contains: (n) => clsSet.has(n),
        toggle: (n, force) => {
          const on = force === undefined ? !clsSet.has(n) : Boolean(force);
          if (on) clsSet.add(n); else clsSet.delete(n);
          return on;
        },
        _set: clsSet,
      };
      this.dataset = new Proxy({}, {
        set: (t, prop, val) => {
          const kebab = "data-" + String(prop).replace(/[A-Z]/g, (m) => "-" + m.toLowerCase());
          this._attrs.set(kebab, String(val));
          t[prop] = String(val);
          return true;
        },
        get: (t, prop) => t[prop],
        deleteProperty: (t, prop) => {
          const kebab = "data-" + String(prop).replace(/[A-Z]/g, (m) => "-" + m.toLowerCase());
          this._attrs.delete(kebab);
          delete t[prop];
          return true;
        },
      });
    }
    get id() { return this._attrs.get("id") || ""; }
    set id(v) { this._attrs.set("id", String(v)); }
    get className() { return Array.from(this.classList._set).join(" "); }
    set className(v) {
      this.classList._set.clear();
      for (const tok of String(v || "").split(/\s+/)) if (tok) this.classList._set.add(tok);
    }
    get title() { return this._attrs.get("title") || ""; }
    set title(v) { this._attrs.set("title", String(v)); }
    get children() { return this.childNodes.filter((n) => n instanceof FakeElement); }
    get childElementCount() { return this.children.length; }
    setAttribute(k, v) {
      const key = String(k).toLowerCase();
      this._attrs.set(key, String(v));
      if (key.startsWith("data-")) {
        const camel = key.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[camel] = String(v);
      }
    }
    getAttribute(k) {
      const key = String(k).toLowerCase();
      return this._attrs.has(key) ? this._attrs.get(key) : null;
    }
    hasAttribute(k) { return this._attrs.has(String(k).toLowerCase()); }
    removeAttribute(k) { this._attrs.delete(String(k).toLowerCase()); }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
    }
    removeEventListener(type, fn) {
      const arr = this._listeners.get(type);
      if (arr) this._listeners.set(type, arr.filter((f) => f !== fn));
    }
    dispatchEvent(ev) {
      if (!ev.target) ev.target = this;
      let cur = this;
      while (cur) {
        ev.currentTarget = cur;
        const arr = cur._listeners?.get(ev.type) || [];
        for (const fn of [...arr]) fn.call(cur, ev);
        if (ev.propagationStopped || !ev.bubbles) break;
        cur = cur.parentNode;
      }
      return !ev.defaultPrevented;
    }
    _matchesPart(sel) {
      const s = sel.trim();
      if (!s) return false;
      const parts = s.match(/(?:^[a-zA-Z0-9_-]+)|(?:\.[a-zA-Z0-9_-]+)|(?:#[a-zA-Z0-9_-]+)|(?:\[[^\]]+\])/g);
      if (!parts || parts.join("") !== s) return false;
      for (const tok of parts) {
        if (tok.startsWith(".")) {
          if (!this.classList.contains(tok.slice(1))) return false;
        } else if (tok.startsWith("#")) {
          if (this.id !== tok.slice(1)) return false;
        } else if (tok.startsWith("[")) {
          const eqIdx = tok.indexOf("=");
          if (eqIdx === -1) {
            if (!this.hasAttribute(tok.slice(1, -1))) return false;
          } else {
            const attr = tok.slice(1, eqIdx).trim();
            const val = tok.slice(eqIdx + 1, -1).trim().replace(/^["']|["']$/g, "");
            if (this.getAttribute(attr) !== val) return false;
          }
        } else if (this.tagName !== tok.toUpperCase()) {
          return false;
        }
      }
      return true;
    }
    closest(selector) {
      const choices = selector.split(",");
      let cur = this;
      while (cur) {
        if (cur instanceof FakeElement && choices.some((c) => cur._matchesPart(c))) return cur;
        cur = cur.parentNode;
      }
      return null;
    }
    querySelectorAll(selector) {
      const choices = selector.split(",");
      const out = [];
      const matchesChain = (node, parts) => {
        if (!node._matchesPart(parts[parts.length - 1])) return false;
        let cur = node.parentNode;
        for (let idx = parts.length - 2; idx >= 0; idx--) {
          while (cur && (!(cur instanceof FakeElement) || !cur._matchesPart(parts[idx]))) {
            cur = cur.parentNode;
          }
          if (!cur) return false;
          cur = cur.parentNode;
        }
        return true;
      };
      const walk = (node) => {
        for (const c of node.childNodes) {
          if (c instanceof FakeElement) {
            for (const ch of choices) {
              const trimmed = ch.trim();
              if (!trimmed) continue;
              const chain = [];
              let curTok = "";
              let inBracket = false;
              for (const char of trimmed) {
                if (char === "[") inBracket = true;
                else if (char === "]") inBracket = false;
                if (!inBracket && /\s/.test(char)) {
                  if (curTok) { chain.push(curTok); curTok = ""; }
                } else {
                  curTok += char;
                }
              }
              if (curTok) chain.push(curTok);
              if (chain.length > 0 && matchesChain(c, chain)) {
                out.push(c);
                break;
              }
            }
            walk(c);
          }
        }
      };
      walk(this);
      return out;
    }
    querySelector(selector) {
      return this.querySelectorAll(selector)[0] ?? null;
    }
    focus() { doc.activeElement = this; }
    blur() { if (doc.activeElement === this) doc.activeElement = null; }
    scrollIntoView() {}
    click() {
      if (this.disabled) return;
      this.dispatchEvent(new FakeEvent("click"));
    }
    getBoundingClientRect() { return { left: 0, top: 0, width: 960, height: 540, right: 960, bottom: 540 }; }
  }

  class FakeHTMLElement extends FakeElement {}
  class FakeSVGElement extends FakeElement {}
  class FakeButtonElement extends FakeHTMLElement {
    constructor() { super("button"); this.type = "button"; this.disabled = false; }
  }
  class FakeInputElement extends FakeHTMLElement {
    constructor() { super("input"); this.type = "text"; this.value = ""; this.checked = false; this.disabled = false; this.placeholder = ""; this.selectionStart = 0; this.selectionEnd = 0; }
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }
    click() {
      if (this.disabled) return;
      if (this.type === "checkbox") {
        this.checked = !this.checked;
        this.dispatchEvent(new FakeEvent("change"));
      }
      super.click();
    }
  }
  class FakeSelectElement extends FakeHTMLElement {
    constructor() { super("select"); this._value = ""; this.disabled = false; }
    get value() {
      if (this._value) return this._value;
      const firstOpt = this.children.find((c) => c instanceof FakeOptionElement);
      return firstOpt ? firstOpt.value : "";
    }
    set value(v) { this._value = String(v); }
  }
  class FakeOptionElement extends FakeHTMLElement {
    constructor() { super("option"); this._val = undefined; }
    get value() { return this._val !== undefined ? this._val : this.textContent; }
    set value(v) { this._val = String(v); }
  }
  class FakeTextAreaElement extends FakeHTMLElement {
    constructor() { super("textarea"); this.value = ""; this.disabled = false; this.placeholder = ""; this.selectionStart = 0; this.selectionEnd = 0; }
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }
  }
  class FakeCanvasElement extends FakeHTMLElement {
    constructor() { super("canvas"); this.width = 960; this.height = 540; }
    getContext() {
      const grad = { addColorStop() {} };
      return new Proxy({}, {
        get: (_t, p) => {
          if (p === "measureText") return (txt) => ({ width: String(txt || "").length * 7 });
          if (p === "createLinearGradient" || p === "createRadialGradient") return () => grad;
          return () => {};
        },
        set: () => true,
      });
    }
  }

  const docListeners = new Map();
  const docEl = new FakeHTMLElement("html");
  const headEl = new FakeHTMLElement("head");
  const bodyEl = new FakeHTMLElement("body");
  docEl.appendChild(headEl);
  docEl.appendChild(bodyEl);
  const doc = {
    documentElement: docEl,
    head: headEl,
    body: bodyEl,
    hidden: false,
    activeElement: null,
    createTextNode: (t) => new FakeText(t),
    createElement: (tag) => {
      const low = String(tag).toLowerCase();
      if (low === "button") return new FakeButtonElement();
      if (low === "input") return new FakeInputElement();
      if (low === "select") return new FakeSelectElement();
      if (low === "option") return new FakeOptionElement();
      if (low === "textarea") return new FakeTextAreaElement();
      if (low === "canvas") return new FakeCanvasElement();
      return new FakeHTMLElement(low);
    },
    createElementNS: (_ns, tag) => new FakeSVGElement(tag),
    createDocumentFragment: () => new FakeElement("#document-fragment"),
    getElementById: (id) => docEl.querySelector(`#${id}`),
    querySelector: (sel) => docEl.querySelector(sel),
    querySelectorAll: (sel) => docEl.querySelectorAll(sel),
    addEventListener: (type, fn) => {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    removeEventListener: (type, fn) => {
      const arr = docListeners.get(type);
      if (arr) docListeners.set(type, arr.filter((f) => f !== fn));
    },
    dispatchEvent: (ev) => {
      if (!ev.target) ev.target = docEl;
      for (const fn of [...(docListeners.get(ev.type) || [])]) fn(ev);
    },
  };

  globalThis.Node = FakeNode;
  globalThis.Element = FakeElement;
  globalThis.HTMLElement = FakeHTMLElement;
  globalThis.HTMLButtonElement = FakeButtonElement;
  globalThis.HTMLInputElement = FakeInputElement;
  globalThis.HTMLSelectElement = FakeSelectElement;
  globalThis.HTMLOptionElement = FakeOptionElement;
  globalThis.HTMLTextAreaElement = FakeTextAreaElement;
  globalThis.HTMLCanvasElement = FakeCanvasElement;
  globalThis.SVGElement = FakeSVGElement;
  globalThis.Text = FakeText;
  globalThis.document = doc;
  globalThis.MutationObserver = class { observe() {} disconnect() {} };
  globalThis.CSS = { escape: (s) => String(s).replace(/[^a-zA-Z0-9_-]/g, "\\$&") };
  globalThis.requestAnimationFrame = () => 0;
  globalThis.cancelAnimationFrame = () => {};
  const winListeners = new Map();
  globalThis.addEventListener = (type, fn) => {
    if (!winListeners.has(type)) winListeners.set(type, []);
    winListeners.get(type).push(fn);
  };
  globalThis.removeEventListener = (type, fn) => {
    const arr = winListeners.get(type);
    if (arr) winListeners.set(type, arr.filter((f) => f !== fn));
  };
  globalThis.dispatchEvent = (ev) => {
    for (const fn of [...(winListeners.get(ev.type) || [])]) fn(ev);
    return true;
  };
  globalThis.devicePixelRatio = 1;
  Object.defineProperty(globalThis, "window", { value: globalThis, configurable: true, writable: true });

  return {
    doc,
    FakeEvent,
    restore() {
      for (const [k, v] of Object.entries(prevGlobals)) {
        if (v === undefined) delete globalThis[k];
        else globalThis[k] = v;
      }
    },
  };
}

let tsHookRegistered = false;
function ensureTsLoaderHooks() {
  if (tsHookRegistered) return;
  tsHookRegistered = true;
  const uiSrcRoot = fileURLToPath(new URL("./src/", import.meta.url));
  registerHooks({
    resolve(specifier, context, nextResolve) {
      if (specifier.endsWith(".css")) {
        return { shortCircuit: true, url: "bcb-css://empty" };
      }
      if (
        context.parentURL?.startsWith("file://" + uiSrcRoot) &&
        specifier.startsWith(".") &&
        !/\.(ts|js|mjs|css)$/.test(specifier)
      ) {
        const candUrl = new URL(specifier + ".ts", context.parentURL);
        if (fs.existsSync(candUrl)) {
          return { shortCircuit: true, url: candUrl.href };
        }
      }
      return nextResolve(specifier, context);
    },
    load(url, context, nextLoad) {
      if (url.startsWith("bcb-css://")) {
        return { shortCircuit: true, format: "module", source: "export default {};" };
      }
      return nextLoad(url, context);
    },
  });
}

test("FR-P14 runtime DOM: createWorkshopController + startDashboard Sample A interactions", async () => {
  ensureTsLoaderHooks();
  const shim = installNodeDomShim();
  const { createWorkshopController } = await import("./src/workshop/controller.ts");
  const { startDashboard } = await import("./src/app.ts");
  try {
    const root = shim.doc.createElement("div");
    root.id = "bcb-test-dashboard";
    shim.doc.body.appendChild(root);

    let reviewClicks = 0;
    let fleetClicks = 0;
    const ctrl = createWorkshopController({
      initialTheme: "dark",
      initialWorkshopTheme: "studio",
      onOpenMorningReview: () => { reviewClicks += 1; },
      onOpenFleet: () => { fleetClicks += 1; },
      onAddBotInFleet: () => {},
    });
    ctrl.syncSnapshot({
      bots: [
        { bot_key: "r::auditor", name: "logic-auditor", role: "security_hunter", enabled: true, status: "ok", stage: "idle", runs_today: 1, last_run_at: null },
      ],
      proposals: [],
      exceptions: [],
    });
    ctrl.setVisible(true);
    const openReviewBtn = ctrl.element.querySelector('[data-focus-key="workshop:open-review"]');
    const openFleetBtn = ctrl.element.querySelector('[data-focus-key="workshop:open-fleet"]');
    assert.ok(openReviewBtn && openFleetBtn);
    assert.equal(openReviewBtn.textContent, "For Review");
    assert.equal(openFleetBtn.textContent, "Open in Bots-Profile");
    openReviewBtn.click();
    openFleetBtn.click();
    assert.equal(reviewClicks, 1);
    assert.equal(fleetClicks, 1);
    assert.equal(/\b(Morning Review|Waiting Couch|Open in Fleet)\b/.test(ctrl.element.textContent), false);
    assert.ok(true);

    const toolCalls = [];
    const baseState = {
      repo_path: "/tmp/repo-main",
      proposals: [
        {
          proposal_id: "prop-1",
          bot_name: "builder",
          role: "bug_hunter",
          q_score: 0.91,
          s_test: 1,
          rebase_status: "CLEAN",
          merge_ready: true,
          integrity_error: null,
          files_touched: ["src/app.py"],
          blast_radius_loc: 8,
          summary: "Fix edge case",
          patch_diff: "+ok",
          branch_name: "bcb/prop-1",
          created_at: "2026-12-12T10:00:00Z",
        },
      ],
      exceptions: [],
      bots: [
        {
          bot_key: "/tmp/repo-main::builder",
          name: "builder",
          role: "custom",
          department: "build",
          mode: "semi",
          llm_backend: "ide",
          model_name: "gemini-4-hydrogen",
          thinking_effort: "max",
          enabled: true,
          status: "idle",
          stage: "idle",
          runs_today: 2,
          last_run_at: null,
        },
      ],
      repo_config: {
        default_mode: "semi",
        default_model: null,
        default_thinking_effort: null,
        min_oracle_score: 0.75,
        test_command: ["pytest", "-q"],
        lint_command: [],
        model_tier_map: {},
      },
      intelligence_config: {
        decision_enabled: false,
        decision_model: "gemini-decision-1",
        decision_api_key_detected: true,
        visual_qa_enabled: false,
        memory_enabled: true,
        memory_model: "gemini-embedding-2",
        memory_dimensions: 768,
        memory_api_key_detected: true,
        api_key_detected: true,
        detected_env_var: "GEMINI_API_KEY",
      },
      workspaces: [
        { repo_path: "/tmp/repo-main", name: "repo-main", source: "active", has_bots: true },
        { repo_path: "/tmp/missing-repo", name: "missing-repo", source: "recent", has_bots: false },
      ],
      ui_state: { selected_repo: "/tmp/repo-main", active_tab: "workshop", expanded_id: null, filter_role: "all", workshop_theme: "studio" },
    };

    const fakeApp = {
      async connect() {},
      getHostContext() { return { theme: "dark" }; },
      getHostCapabilities() { return { message: { text: {} }, updateModelContext: { text: {} } }; },
      async callServerTool({ name, arguments: args }) {
        toolCalls.push({ name, args });
        if (name === "app_get_dashboard_state") {
          if (args.repo_path === "/tmp/missing-repo") {
            return {
              isError: false,
              structuredContent: {
                ...baseState,
                repo_path: "/tmp/missing-repo",
                bots: [],
                proposals: [],
                exceptions: [{ kind: "source_unavailable", source: "/tmp/missing-repo", detail: "Path does not exist." }],
              },
            };
          }
          return { isError: false, structuredContent: baseState };
        }
        if (name === "app_preview_action") {
          if (args.action === "test_intelligence") {
            return {
              isError: false,
              structuredContent: {
                approval_id: "appr-test",
                action: "test_intelligence",
                probe: { ok: true, detail: "Decisions: connected (HTTP 200) · Embeddings: connected (768d OK)" },
                preview: { merge_ready: true, rebase_status: "CLEAN", dry_run_ok: true, detail: "Decisions: connected (HTTP 200)" },
              },
            };
          }
          return {
            isError: false,
            structuredContent: {
              approval_id: "appr-1",
              expires_at: new Date(Date.now() + 300_000).toISOString(),
              action: args.action,
              proposal_id: "",
              preview: { merge_ready: true, rebase_status: "CLEAN", dry_run_ok: true, detail: "Preview ready" },
            },
          };
        }
        if (name === "app_confirm_action") {
          return { isError: false, structuredContent: { outcome: "ok", action: "index_memory", detail: "Indexed 12 chunks" } };
        }
        if (name === "app_save_ui_state") {
          return { isError: false, structuredContent: { saved: true } };
        }
        return { isError: false, structuredContent: {} };
      },
      async sendMessage() { return { isError: false }; },
      async updateModelContext() {},
    };

    await startDashboard(root, { app: fakeApp });

    // 1. Workshop is default active tab + Sample A order
    const tabButtons = root.querySelectorAll('[role="tab"]');
    assert.deepEqual(tabButtons.map((b) => b.dataset.tab), ["workshop", "morning_review", "fleet", "history"]);
    assert.equal(root.querySelector('[data-tab="workshop"]')?.getAttribute("aria-selected"), "true");
    assert.equal(/\b(Morning Review|Waiting Couch|Workspace Settings|Open Fleet|Bot Fleet|Fleet Exceptions)\b/.test(root.textContent), false);
    ctrl.dispose();

    // 2. Collapsible Executive Metrics
    const kpiToggle = root.querySelector('[data-focus-key="kpi:toggle"]');
    assert.ok(kpiToggle);
    kpiToggle.click();
    assert.ok(root.querySelector(".bcb-metrics-bar")?.textContent.includes("For Review: 1"));
    root.querySelector('[data-focus-key="kpi:toggle"]')?.click();
    assert.ok(root.querySelector(".bcb-kpi-grid"));

    // 3. Roving ArrowRight moves from Workshop -> For Review (housing All roles filter)
    const tablist = root.querySelector('[role="tablist"]');
    assert.ok(tablist);
    tablist.dispatchEvent(new shim.FakeEvent("keydown", { key: "ArrowRight" }));
    assert.equal(root.querySelector('[data-tab="morning_review"]')?.getAttribute("aria-selected"), "true");
    assert.ok(root.querySelector('[data-focus-key="review:role-filter"]'));

    // 4. Global ? Guide <-> Settings mutual exclusion across tabs
    root.querySelector('[data-focus-key="header:guide"]')?.click();
    assert.match(root.textContent, /Better Call Bot Guide/);
    root.querySelector('[data-focus-key="header:settings"]')?.click();
    assert.equal(root.textContent.includes("Better Call Bot Guide"), false);
    assert.ok(root.querySelector(".bcb-hierarchy-note"));

    // Custom / Local model input in Settings 1. Defaults immediately updates effective effort ceiling bar
    root.querySelector('[data-focus-key="drawer:def-effort:max"]')?.click();
    const defModelSel = root.querySelector('[data-focus-key="drawer:default_model:select"]');
    assert.ok(defModelSel);
    defModelSel.value = "__custom__";
    defModelSel.dispatchEvent(new shim.FakeEvent("change"));
    const defModelCustomInp = root.querySelector('[data-focus-key="drawer:default_model:custom"]');
    assert.ok(defModelCustomInp, "Selecting Custom / Local model... in Settings must reveal custom input");
    defModelCustomInp.value = "gemini-4-argon";
    defModelCustomInp.dispatchEvent(new shim.FakeEvent("input"));
    assert.match(root.textContent, /Gemini 4 Argon ceiling: High/, "Custom Default AI Model input must immediately refresh Thinking Effort ceiling");
    root.querySelector('[data-focus-key="drawer:default_model:select"]').value = "";
    root.querySelector('[data-focus-key="drawer:default_model:select"]')?.dispatchEvent(new shim.FakeEvent("change"));
    root.querySelector('[data-focus-key="drawer:def-effort:default"]')?.click();

    // Expand 3. Smart Features & run Test Connection + Index Memory
    root.querySelector('[data-focus-key="drawer:sec-smart"]')?.click();
    root.querySelector('[data-focus-key="drawer:intel-test"]')?.click();
    await new Promise((r) => setTimeout(r, 15));
    assert.ok(toolCalls.some((c) => c.name === "app_preview_action" && c.args.action === "test_intelligence"));
    assert.match(root.textContent, /Decisions: connected/);

    root.querySelector('[data-focus-key="drawer:intel-index"]')?.click();
    await new Promise((r) => setTimeout(r, 15));
    const idxDialog = root.querySelector('[role="alertdialog"]');
    assert.ok(idxDialog);
    assert.equal(idxDialog.textContent.includes("(rebase:"), false, "index_memory confirm bar must not show rebase status");
    root.querySelector("#bcb-confirm-submit")?.click();
    await new Promise((r) => setTimeout(r, 15));
    assert.ok(toolCalls.some((c) => c.name === "app_confirm_action"));

    // 5. Dirty-drawer guard on switchTab & Escape, clearing on edit, + Discard Changes
    root.querySelector('[data-focus-key="drawer:intel-decision"]')?.click();
    root.querySelector('[data-tab="fleet"]')?.click();
    assert.ok(root.querySelector(".bcb-unsaved-bar"), "Dirty Settings must block switchTab with inline confirmation");
    // Open 2. Verification & Checks and edit Test Command to dismiss .bcb-unsaved-bar cleanly
    root.querySelector('[data-focus-key="drawer:sec-checks"]')?.click();
    const testCmdInp = root.querySelector('[data-focus-key="drawer:Test Command"]');
    assert.ok(testCmdInp, "Settings -> Test Command input must exist when section 2 is expanded");
    testCmdInp.value = "pytest -q -x";
    testCmdInp.dispatchEvent(new shim.FakeEvent("input"));
    assert.equal(root.querySelector(".bcb-unsaved-bar"), null, "Editing Settings input must dismiss .bcb-unsaved-bar");
    root.querySelector('[data-tab="fleet"]')?.click();
    assert.ok(root.querySelector(".bcb-unsaved-bar"));
    root.querySelector('[data-focus-key="drawer:close-keep"]')?.click();
    shim.doc.dispatchEvent(new shim.FakeEvent("keydown", { key: "Escape" }));
    assert.ok(root.querySelector(".bcb-unsaved-bar"), "Escape with dirty draft must prompt Discard Changes");
    root.querySelector('[data-focus-key="drawer:close-discard"]')?.click();
    assert.equal(root.querySelector(".bcb-drawer"), null);

    // 6. Bots-Profile + clamped effort display + auto+read-only validation + endpoint clear on IDE
    root.querySelector('[data-tab="fleet"]')?.click();
    assert.match(root.textContent, /XHigh \(32k\) \(Auto-routed\)/);
    root.querySelector('[data-focus-key="fleet:add-bot"]')?.click();
    const nameInp = root.querySelector('[data-focus-key="drawer:Name"]');
    assert.ok(nameInp);
    nameInp.value = "bad-auditor";
    nameInp.dispatchEvent(new shim.FakeEvent("input"));
    const deptSel = root.querySelector('[data-focus-key="drawer:Department"]');
    deptSel.value = "audit";
    deptSel.dispatchEvent(new shim.FakeEvent("change"));
    const modeSel = root.querySelector('[data-focus-key="drawer:Mode"]');
    modeSel.value = "auto";
    modeSel.dispatchEvent(new shim.FakeEvent("change"));
    // auto + audit switches backend to local_http; switching back to ide clears endpoint
    const epInp = root.querySelector('[data-focus-key="drawer:LLM Endpoint"]');
    assert.ok(epInp, "auto + audit must switch backend to local_http and expose LLM Endpoint");
    epInp.value = "http://127.0.0.1:11434/v1/chat/completions";
    epInp.dispatchEvent(new shim.FakeEvent("input"));
    const prevPreviewCalls = toolCalls.filter((c) => c.name === "app_preview_action").length;
    const previewBtn = root.querySelectorAll(".bcb-drawer button").find((b) => b.textContent === "Preview Changes");
    previewBtn?.click();
    assert.equal(toolCalls.filter((c) => c.name === "app_preview_action").length, prevPreviewCalls, "Client must block auto + audit submit");
    assert.match(root.textContent, /Invalid Auto Mode for Read-Only Bot/);
    const modeSel2 = root.querySelector('[data-focus-key="drawer:Mode"]');
    modeSel2.value = "semi";
    modeSel2.dispatchEvent(new shim.FakeEvent("change"));
    const backendSel = root.querySelector('[data-focus-key="drawer:LLM Backend"]');
    backendSel.value = "ide";
    backendSel.dispatchEvent(new shim.FakeEvent("change"));
    assert.equal(root.querySelector('[data-focus-key="drawer:LLM Endpoint"]'), null, "Switching to ide hides & clears endpoint");

    // Custom / Local model input in + Create New Bot immediately refreshes caption & clamping bar
    root.querySelector('[data-focus-key="drawer:bot-effort:max"]')?.click();
    const botModelSel = root.querySelector('[data-focus-key="drawer:bot-model:select"]');
    assert.ok(botModelSel);
    botModelSel.value = "__custom__";
    botModelSel.dispatchEvent(new shim.FakeEvent("change"));
    const botModelCustomInp = root.querySelector('[data-focus-key="drawer:bot-model:custom"]');
    assert.ok(botModelCustomInp, "Selecting Custom / Local model... in Bot drawer must reveal custom input");
    botModelCustomInp.value = "gemini-4-argon";
    botModelCustomInp.dispatchEvent(new shim.FakeEvent("input"));
    assert.match(root.textContent, /Explicit Bot-Profile choice \(Gemini 4 Argon\)\./);
    assert.match(root.textContent, /Gemini 4 Argon ceiling: High/, "Custom Bot AI Model input must immediately refresh Thinking Effort ceiling");

    root.querySelector('[data-focus-key="drawer:close"]')?.click();
    root.querySelector('[data-focus-key="drawer:close-discard"]')?.click();

    // 7. switchWorkspace to missing repo reloads prior working repo cleanly
    const repoSel = root.querySelector('[data-focus-key="header:repo-switcher"]');
    assert.ok(repoSel);
    repoSel.value = "/tmp/missing-repo";
    repoSel.dispatchEvent(new shim.FakeEvent("change"));
    await new Promise((r) => setTimeout(r, 40));
    const getLoads = toolCalls.filter((c) => c.name === "app_get_dashboard_state").map((c) => c.args.repo_path);
    assert.ok(getLoads.includes("/tmp/missing-repo"));
    assert.equal(getLoads.at(-1), "/tmp/repo-main", "Failed switchWorkspace must reload prevSelected");
  } finally {
    globalThis.dispatchEvent(new shim.FakeEvent("pagehide"));
    await new Promise((r) => setTimeout(r, 25));
    shim.restore();
  }
});

test("FR-P16: Option A 8x8 geometry bounds, 12 Team Pod desks >=1.15, dynamic desks, Auto-Squad + STUCK override, and Spotlight", () => {
  // FR-01: 8x8 floor corners & 52px back wall tops strictly inside [10..950] x [10..530] on 960x540
  assert.equal(GRID_SIZE, 8);
  assert.equal(OFFICE_WALLS.length, 0);
  assert.equal(FLOOR_ZONE_RUGS.length, 4);
  const corners = [
    [0, 0, BACK_WALL_HEIGHT_HD],
    [GRID_SIZE, 0, BACK_WALL_HEIGHT_HD],
    [0, GRID_SIZE, BACK_WALL_HEIGHT_HD],
    [GRID_SIZE, GRID_SIZE, 0],
  ];
  for (const [gx, gy, gzHd] of corners) {
    const p = gridToScreen(gx, gy, 0);
    const sxHd = p.sx * HD_SCALE;
    const syHd = p.sy * HD_SCALE - gzHd;
    assert.ok(sxHd >= 10 && sxHd <= HD_W - 10, `Corner (${gx},${gy}) x=${sxHd} clipped`);
    assert.ok(syHd >= 10 && syHd <= HD_H - 10, `Corner (${gx},${gy}) y=${syHd} clipped`);
  }

  // FR-02: 12 pod desks (4 cmd/res, 4 build, 4 audit), pairwise >= 1.15 tiles, station clearance >= 1.10 tiles
  assert.equal(BOT_HOME_DESKS.length, 12);
  assert.equal(BOT_HOME_DESKS.filter((d) => d.pod === "command_research").length, 4);
  assert.equal(BOT_HOME_DESKS.filter((d) => d.pod === "build").length, 4);
  assert.equal(BOT_HOME_DESKS.filter((d) => d.pod === "audit").length, 4);
  for (let i = 0; i < BOT_HOME_DESKS.length; i++) {
    for (let j = i + 1; j < BOT_HOME_DESKS.length; j++) {
      const dist = Math.hypot(BOT_HOME_DESKS[i].gx - BOT_HOME_DESKS[j].gx, BOT_HOME_DESKS[i].gy - BOT_HOME_DESKS[j].gy);
      assert.ok(dist >= 1.15, `Desk pair (${i},${j}) dist ${dist.toFixed(3)} < 1.15`);
    }
    for (const st of STATIONS) {
      if (st.id === "waiting_couch") continue;
      const sDist = Math.hypot(BOT_HOME_DESKS[i].gx - st.gx, BOT_HOME_DESKS[i].gy - st.gy);
      assert.ok(sDist >= 1.10, `Desk ${i} to station ${st.id} dist ${sDist.toFixed(3)} < 1.10`);
    }
  }

  // FR-03 + FR-04: Auto-Squad filter, Idle enabled-only filter, STUCK safety override, and dynamic desk count
  const elevenBots = [
    { bot_key: "r::pm", name: "project-manager", department: "command", role: "custom", enabled: true, status: "idle", stage: "idle", runs_today: 0, last_run_at: null },
    { bot_key: "r::planner", name: "planner", department: "command", role: "custom", enabled: false, status: "idle", stage: "idle", runs_today: 0, last_run_at: null },
    { bot_key: "r::researcher", name: "researcher", department: "research", role: "project_researcher", enabled: true, status: "idle", stage: "idle", runs_today: 0, last_run_at: null },
    { bot_key: "r::builder", name: "builder", department: "build", role: "custom", enabled: true, status: "active", stage: "worktree", runs_today: 1, last_run_at: null },
    { bot_key: "r::ui", name: "ui-designer", department: "build", role: "custom", enabled: true, status: "active", stage: "worktree", runs_today: 1, last_run_at: null },
    { bot_key: "r::perf", name: "perf-fixer", department: "build", role: "bug_hunter", enabled: true, status: "idle", stage: "idle", runs_today: 0, last_run_at: null },
    { bot_key: "r::docs", name: "docs-writer", department: "build", role: "custom", enabled: false, status: "idle", stage: "idle", runs_today: 0, last_run_at: null },
    { bot_key: "r::logic", name: "logic-auditor", department: "audit", role: "custom", enabled: true, status: "idle", stage: "idle", runs_today: 0, last_run_at: null },
    { bot_key: "r::sec", name: "security-auditor", department: "audit", role: "security_hunter", enabled: true, status: "idle", stage: "idle", runs_today: 0, last_run_at: null },
    { bot_key: "r::ux", name: "ux-qa-auditor", department: "audit", role: "custom", enabled: true, status: "idle", stage: "idle", runs_today: 0, last_run_at: null },
    { bot_key: "r::a11y", name: "a11y-auditor", department: "audit", role: "custom", enabled: false, status: "idle", stage: "idle", runs_today: 0, last_run_at: null },
  ];

  // Idle auto mode: shows 8 enabled bots (3 disabled hidden)
  const idleAuto = filterVisibleWorkshopBots({
    bots: elevenBots.map((b) => ({ ...b, status: "idle", stage: "idle" })),
    sprintState: null,
    proposals: [],
    floorFilter: "auto",
  });
  assert.equal(idleAuto.visibleBots.length, 8);
  assert.equal(idleAuto.totalCount - idleAuto.visibleBots.length, 3);
  assert.equal(idleAuto.isSprintFocus, false);

  // Active sprint auto mode: shows 4 participants ONLY
  const activeSprint = {
    version: 2,
    sprint_id: "sp-ui-polish",
    status: "active",
    goal: "Upgrade Workshop",
    phase: "BUILD",
    current_bot: "builder",
    active_bots: [
      { bot: "builder", department: "build", phase: "BUILD", stage: "worktree", owns: ["src/**"], started_at: "2026-12-21T00:00:00Z" },
      { bot: "ui-designer", department: "build", phase: "BUILD", stage: "worktree", owns: ["ui/**"], started_at: "2026-12-21T00:00:00Z" },
    ],
    participants: ["builder", "ui-designer", "logic-auditor", "ux-qa-auditor"],
    shared_worktree: null,
    shared_branch: null,
    proposal_id: null,
    audit_loop: 0,
    max_audit_loops: 3,
    started_at: "2026-12-21T00:00:00Z",
    updated_at: "2026-12-21T00:00:00Z",
  };
  assert.equal(isSprintFocusActive(activeSprint, []), true);
  const sprintAuto = filterVisibleWorkshopBots({
    bots: elevenBots,
    sprintState: activeSprint,
    proposals: [],
    floorFilter: "auto",
  });
  assert.equal(sprintAuto.visibleBots.length, 4);

  // Safety Override: outside STUCK bot MUST appear as 5th visible bot and route to stuck_alarm
  const withStuck = elevenBots.map((b) =>
    b.name === "perf-fixer"
      ? { ...b, status: "STUCK", stage: "stuck", blocked_reason: "auto_rescue_exhausted", rescue_attempted: true }
      : b,
  );
  const sprintWithStuck = filterVisibleWorkshopBots({
    bots: withStuck,
    sprintState: activeSprint,
    proposals: [],
    floorFilter: "auto",
  });
  assert.equal(sprintWithStuck.visibleBots.length, 5);
  assert.ok(sprintWithStuck.visibleBots.some((b) => b.name === "perf-fixer"));

  // All Bots mode shows all 11
  const allMode = filterVisibleWorkshopBots({
    bots: withStuck,
    sprintState: activeSprint,
    proposals: [],
    floorFilter: "all",
  });
  assert.equal(allMode.visibleBots.length, 11);

  // Dynamic render pass items: exactly N home_desk items for N visible workers
  const synced4 = syncWorkersSnapshot([], sprintAuto.visibleBots, { instant: true });
  const passItems4 = buildRenderPassItems(synced4);
  assert.equal(passItems4.filter((it) => it.kind === "home_desk").length, 4);
  assert.equal(passItems4.filter((it) => it.kind === "wall").length, 0);

  // FR-05 + FR-06: STUCK worker routes to stuck_alarm & Spotlight dims idle parked bots cleanly
  const synced5 = syncWorkersSnapshot([], sprintWithStuck.visibleBots, { instant: true });
  const stuckW = synced5.find((w) => w.name === "perf-fixer");
  assert.ok(stuckW);
  assert.equal(stuckW.station, "stuck_alarm");
  const idleAuditor = synced5.find((w) => w.name === "logic-auditor");
  const activeBuilder = synced5.find((w) => w.name === "builder");
  assert.ok(idleAuditor && activeBuilder);
  assert.equal(SPOTLIGHT_IDLE_ALPHA, 0.58);
  assert.equal(isWorkerDimmedBySpotlight(idleAuditor, { spotlightEnabled: true, selectedTarget: null, hoveredTarget: null }), true);
  assert.equal(isWorkerDimmedBySpotlight(activeBuilder, { spotlightEnabled: true, selectedTarget: null, hoveredTarget: null }), false);
  assert.equal(isWorkerDimmedBySpotlight(stuckW, { spotlightEnabled: true, selectedTarget: null, hoveredTarget: null }), false);
  assert.equal(isWorkerDimmedBySpotlight(idleAuditor, { spotlightEnabled: false, selectedTarget: null, hoveredTarget: null }), false);
  assert.equal(isWorkerDimmedBySpotlight(idleAuditor, { spotlightEnabled: true, selectedTarget: { kind: "worker", workerId: idleAuditor.id, station: idleAuditor.station, sx: 0, sy: 0 }, hoveredTarget: null }), false);

  // FR-17: Retry Stronger callback wiring marker in app.ts + controller.ts
  const controllerTs = fs.readFileSync(path.join(__dirname, "src", "workshop", "controller.ts"), "utf8");
  const appTs = fs.readFileSync(path.join(__dirname, "src", "app.ts"), "utf8");
  assert.ok(controllerTs.includes("Retry Stronger"));
  assert.ok(controllerTs.includes("onRetryStronger"));
  assert.ok(appTs.includes("onRetryStronger"));

  // UI F4: 16-bot overflow desks NEVER enter Painted Island water cove ([6.65..8, 6.65..8])
  assert.equal(OVERFLOW_DESK_BANDS.length, 10);
  for (let i = 0; i < 16; i += 1) {
    const pos = computeOverflowDeskPosition(i);
    assert.ok(
      !(pos.gx > 6.65 && pos.gy > 6.65),
      `Overflow desk #${i} (${pos.gx.toFixed(2)}, ${pos.gy.toFixed(2)}) landed in island water cove`,
    );
    assert.ok(pos.gx >= FLOOR_MIN && pos.gx <= FLOOR_MAX);
    assert.ok(pos.gy >= FLOOR_MIN && pos.gy <= FLOOR_MAX);
  }
});

test("FR-P16-DOM: runtime Squad/All Bots, Spotlight, Bots-Profile unfiltered, Retry Stronger confirm->Run Task & MODEL_RE safety", async () => {
  ensureTsLoaderHooks();
  const shim = installNodeDomShim();
  const { startDashboard, computeRetryStrongerPrefill } = await import("./src/app.ts");
  const MODEL_RE = /\b(deep[- ]?seek|qwen\w*|haiku|sonnet|opus|claude|gemma|mistral|mixtral|gpt-?\d\w*|glm-?\d\w*|kimi|minimax|gemini|grok|llama(?![-.](cpp|server|bench|cli|quantize)))\b/i;

  try {
    // 1. computeRetryStrongerPrefill produces vendor-neutral goal & body across all models (never trips MODEL_RE)
    for (const modelName of ["gemini-4-hydrogen", "gemini-4-neon", "gemini-4-argon", "qwen3:32b", "claude-opus-4"]) {
      const pre = computeRetryStrongerPrefill(
        {
          bot_key: "/tmp/repo-p16::builder",
          name: "builder",
          role: "custom",
          department: "build",
          mode: "semi",
          llm_backend: "ide",
          model_name: modelName,
          thinking_effort: "xhigh",
          enabled: true,
          status: "STUCK",
          stage: "stuck",
          blocked_reason: "auto_rescue_exhausted",
          last_failure_sig: "test_fail_sig",
          rescue_attempted: true,
          runs_today: 2,
          last_run_at: null,
        },
        null,
      );
      assert.equal(MODEL_RE.test(pre.goal), false, `Retry Stronger goal leaked vendor token for ${modelName}: ${pre.goal}`);
      assert.equal(MODEL_RE.test(pre.body), false, `Retry Stronger body leaked vendor token for ${modelName}: ${pre.body}`);
      assert.ok(pre.goal.includes("tier ("));
    }

    // 2. Runtime DOM test: Squad/All Bots, Spotlight, Bots-Profile unfiltered, Alert -> Retry Stronger -> Confirm -> Run Task
    const root = shim.doc.createElement("div");
    root.id = "bcb-p16-dashboard";
    shim.doc.body.appendChild(root);

    let builderCleared = false;
    const toolCalls = [];
    const buildState = () => ({
      repo_path: "/tmp/repo-p16",
      proposals: [],
      exceptions: builderCleared
        ? []
        : [{ kind: "stuck_bot", source: "/tmp/repo-p16::builder", detail: "auto_rescue_exhausted" }],
      sprint_state: {
        version: 2,
        sprint_id: "sp-p16-dom",
        status: "active",
        goal: "Verify Workshop runtime " + "long-goal-clause ".repeat(30) + "TAIL_END",
        phase: "BUILD",
        current_bot: "builder",
        active_bots: [
          { bot: "builder", department: "build", phase: "BUILD", stage: builderCleared ? "idle" : "stuck", owns: ["src/**"], started_at: "2026-12-21T00:00:00Z" },
        ],
        participants: ["builder", "ui-designer"],
        shared_worktree: null,
        shared_branch: null,
        proposal_id: null,
        audit_loop: 0,
        max_audit_loops: 3,
        started_at: "2026-12-21T00:00:00Z",
        updated_at: "2026-12-21T00:00:00Z",
      },
      bots: [
        {
          bot_key: "/tmp/repo-p16::builder",
          name: "builder",
          role: "custom",
          department: "build",
          mode: "semi",
          llm_backend: "ide",
          model_name: "gemini-4-hydrogen",
          thinking_effort: "xhigh",
          enabled: true,
          status: builderCleared ? "idle" : "STUCK",
          stage: builderCleared ? "idle" : "stuck",
          blocked_reason: builderCleared ? null : "auto_rescue_exhausted",
          last_failure_sig: builderCleared ? null : "pytest_fail_abc",
          rescue_attempted: !builderCleared,
          runs_today: 2,
          last_run_at: null,
        },
        {
          bot_key: "/tmp/repo-p16::ui-designer",
          name: "ui-designer",
          role: "custom",
          department: "build",
          mode: "semi",
          llm_backend: "ide",
          model_name: "gemini-4-hydrogen",
          thinking_effort: "high",
          enabled: true,
          status: "idle",
          stage: "idle",
          runs_today: 0,
          last_run_at: null,
        },
        {
          bot_key: "/tmp/repo-p16::off-bot",
          name: "off-bot",
          role: "custom",
          department: "audit",
          mode: "semi",
          llm_backend: "ide",
          model_name: "gemini-4-hydrogen",
          thinking_effort: "high",
          enabled: false,
          status: "idle",
          stage: "idle",
          runs_today: 0,
          last_run_at: null,
        },
      ],
      repo_config: {
        default_mode: "semi",
        default_model: null,
        default_thinking_effort: null,
        min_oracle_score: 0.75,
        test_command: ["pytest", "-q"],
        lint_command: [],
        model_tier_map: {},
      },
      workspaces: [{ repo_path: "/tmp/repo-p16", name: "repo-p16", source: "active", has_bots: true }],
      ui_state: { selected_repo: "/tmp/repo-p16", active_tab: "workshop", expanded_id: null, filter_role: "all", workshop_theme: "studio" },
    });

    const fakeApp = {
      async connect() {},
      getHostContext() { return { theme: "dark" }; },
      getHostCapabilities() { return { message: { text: {} }, updateModelContext: { text: {} } }; },
      async callServerTool({ name, arguments: args }) {
        toolCalls.push({ name, args });
        if (name === "app_get_dashboard_state") {
          return { isError: false, structuredContent: buildState() };
        }
        if (name === "app_preview_action") {
          return {
            isError: false,
            structuredContent: {
              approval_id: "appr-clear-1",
              expires_at: new Date(Date.now() + 300_000).toISOString(),
              action: args.action,
              proposal_id: "",
              preview: { merge_ready: true, rebase_status: "CLEAN", dry_run_ok: true, detail: "Clear STUCK for builder" },
            },
          };
        }
        if (name === "app_confirm_action") {
          builderCleared = true;
          return { isError: false, structuredContent: { outcome: "ok", action: "clear_stuck", detail: "Cleared STUCK for builder" } };
        }
        return { isError: false, structuredContent: { saved: true } };
      },
      async sendMessage() { return { isError: false }; },
      async updateModelContext() {},
    };

    await startDashboard(root, { app: fakeApp });

    // FR-06: Squad (2) vs All Bots (3) + Spotlight toggle
    const sprintStripEl = root.querySelector(".bcb-sprint-strip");
    assert.ok(sprintStripEl, "Active sprint strip must render");
    assert.equal(sprintStripEl.getAttribute("role"), "region");
    assert.equal(sprintStripEl.getAttribute("aria-label"), "Active sprint pipeline");
    const sprintGoalEl = root.querySelector(".bcb-sprint-goal");
    assert.ok(sprintGoalEl, "Active sprint strip must render .bcb-sprint-goal");
    assert.ok(Array.from(sprintGoalEl.textContent).length <= 220, "Sprint strip must truncate long goal cleanly for 380px panes");
    assert.ok(sprintGoalEl.textContent.endsWith("\u2026"), "Truncated sprint strip goal must end with ellipsis");
    assert.match(sprintGoalEl.getAttribute("title") || "", /TAIL_END/, "Full sprint goal must remain in title tooltip");
    const goalDetails = root.querySelector("details.bcb-sprint-goal-details");
    assert.ok(goalDetails, "Truncated sprint goal must be keyboard/touch expandable via <details>");
    assert.match(goalDetails.querySelector("div.bcb-sprint-goal")?.textContent || "", /TAIL_END/, "Expanded <details> body must contain full goal");
    const goalSummary = goalDetails.querySelector("summary");
    assert.equal(goalSummary?.getAttribute("data-focus-key"), "sprint-goal:sp-p16-dom", "Sprint goal <summary> must carry stable data-focus-key");
    // Simulate expanding <details> and verify open state persists across full re-renders (tab switch / poll updates)
    goalDetails.open = true;
    goalDetails.dispatchEvent(new shim.FakeEvent("toggle"));
    root.querySelector('[data-tab="fleet"]')?.click();
    assert.equal(root.querySelector("details.bcb-sprint-goal-details")?.getAttribute("open"), "", "Expanded sprint goal must stay open after re-render");
    root.querySelector('[data-tab="workshop"]')?.click();
    assert.equal(root.querySelector("details.bcb-sprint-goal-details")?.getAttribute("open"), "", "Expanded sprint goal must stay open across Workshop re-render");

    const autoBtn = root.querySelector('[data-focus-key="workshop:filter:auto"]');
    const allBtn = root.querySelector('[data-focus-key="workshop:filter:all"]');
    const spotBtn = root.querySelector('[data-focus-key="workshop:spotlight-toggle"]');
    assert.ok(autoBtn && allBtn && spotBtn);
    assert.equal(autoBtn.getAttribute("aria-pressed"), "true");
    assert.equal(autoBtn.textContent, "Squad (2)");
    assert.equal(allBtn.textContent, "All Bots (3)");

    allBtn.click();
    assert.equal(allBtn.getAttribute("aria-pressed"), "true");
    assert.equal(autoBtn.getAttribute("aria-pressed"), "false");

    spotBtn.click();
    assert.equal(spotBtn.getAttribute("aria-pressed"), "false");
    assert.equal(spotBtn.textContent, "Spotlight: OFF");
    spotBtn.click();
    assert.equal(spotBtn.getAttribute("aria-pressed"), "true");
    autoBtn.click();

    // FR-07: Bots-Profile shows all 3 bots unfiltered even while Workshop is in Squad (2) mode
    root.querySelector('[data-tab="fleet"]')?.click();
    assert.match(root.textContent, /off-bot/);
    assert.match(root.textContent, /builder/);
    assert.match(root.textContent, /ui-designer/);
    root.querySelector('[data-tab="workshop"]')?.click();

    // FR-17: Click Alert legend chip -> Retry Stronger -> Confirm bar notice -> Confirm -> Run Task pre-filled cleanly
    const alertChip = root.querySelector('[data-station-id="stuck_alarm"]');
    assert.ok(alertChip, "Alert station legend chip must have data-station-id=stuck_alarm");
    alertChip.click();
    assert.equal(
      root.querySelector('[data-station-id="stuck_alarm"]')?.getAttribute("aria-pressed"),
      "true",
    );
    assert.ok(root.querySelector(".bcb-workshop-alert-list"), "Alert station must use dedicated non-clipping .bcb-workshop-alert-list");

    const retryBtn = root.querySelector('[data-focus-key="workshop:alert-retry-stronger:/tmp/repo-p16::builder"]');
    assert.ok(retryBtn, "Retry Stronger button must render inside Alert station card");
    retryBtn.click();
    await new Promise((r) => setTimeout(r, 20));

    assert.ok(
      toolCalls.some((c) => c.name === "app_preview_action" && c.args.action === "clear_stuck"),
      "Retry Stronger must preview clear_stuck",
    );
    const confirmBar = root.querySelector(".bcb-confirm-bar");
    assert.ok(confirmBar);
    assert.match(confirmBar.textContent, /Confirming will clear STUCK and open Run Task pre-filled for Retry Stronger/);

    root.querySelector("#bcb-confirm-submit")?.click();
    await new Promise((r) => setTimeout(r, 25));

    assert.ok(toolCalls.some((c) => c.name === "app_confirm_action"));
    const goalInp = root.querySelector('[data-focus-key="drawer:Task Goal"]');
    const bodyInp = root.querySelector('[data-focus-key="drawer:Task Details / Prompt"]');
    assert.ok(goalInp && bodyInp, "Confirming Retry Stronger must open Run Task drawer with pre-filled goal & details");
    assert.match(goalInp.value, /Retry stronger \(Deep Planning tier \(XHigh\)\)/);
    assert.equal(MODEL_RE.test(goalInp.value), false, "Run Task goal must not trigger MODEL_RE");
    assert.equal(MODEL_RE.test(bodyInp.value), false, "Run Task body must not trigger MODEL_RE");
  } finally {
    globalThis.dispatchEvent(new shim.FakeEvent("pagehide"));
    await new Promise((r) => setTimeout(r, 25));
    shim.restore();
  }
});

test("FR-P17-DOM: Sample C Guided Command Rail, Sprint Stepper, Clean Now, Inbox/Detail, Pod Accordions & Settings", async () => {
  const localSrcDir = path.join(path.dirname(fileURLToPath(import.meta.url)), "src");
  const appSrc = fs.readFileSync(path.join(localSrcDir, "app.ts"), "utf8");
  const cssSrc = fs.readFileSync(path.join(localSrcDir, "styles.css"), "utf8");
  assert.match(cssSrc, /@media\(max-width:639px\)\s*\{[^}]*\.bcb-c-shell\s*\{\s*grid-template-columns:\s*minmax\(0,\s*1fr\)/);
  assert.match(cssSrc, /\.bcb-c-rail/);
  assert.match(cssSrc, /\.bcb-slide-inspector\[hidden\]\s*\{\s*display:\s*none\s*!important/);
  assert.match(cssSrc, /\.bcb-inbox-item:focus-visible/);
  assert.match(appSrc, /version: "1\.12\.1"/);

  ensureTsLoaderHooks();
  const shim = installNodeDomShim();
  const { startDashboard } = await import("./src/app.ts");
  try {
    const root = shim.doc.createElement("div");
    root.id = "bcb-test-v112";
    shim.doc.body.appendChild(root);

    const toolCalls = [];
    let currentOrphans = {
      worktree_count: 1,
      cache_count: 1,
      run_dir_count: 1,
      worktrees: ["wt-orphan"],
      caches: ["cache-orphan"],
      run_dirs: ["sp-old"],
      degraded: false,
      error_code: null,
    };
    let currentPhase = "BUILD";
    let currentStatus = "active";
    const fakeApp = {
      getHostContext() { return { theme: "dark" }; },
      getHostCapabilities: () => ({ message: {}, serverTools: {} }),
      async connect() {},
      async callServerTool({ name, arguments: args }) {
        toolCalls.push({ name, args });
        if (name === "app_get_dashboard_state") {
          return {
            isError: false,
            structuredContent: {
              repo_path: "/tmp/repo-v112",
              proposals: [
                {
                  proposal_id: "prop-a",
                  bot_name: "builder",
                  role: "bug_hunter",
                  q_score: 0.92,
                  s_test: 1,
                  rebase_status: "CLEAN",
                  merge_ready: true,
                  integrity_error: null,
                  files_touched: ["src/a.py"],
                  blast_radius_loc: 14,
                  summary: "Tighten parser bounds",
                  patch_diff: "+ok",
                  branch_name: "bcb/prop-a",
                  created_at: "2026-12-23T10:00:00Z",
                },
                {
                  proposal_id: "prop-b",
                  bot_name: "ui-dev",
                  role: "custom",
                  q_score: 0.71,
                  s_test: 0,
                  rebase_status: "DIRTY",
                  merge_ready: false,
                  integrity_error: null,
                  files_touched: ["ui/x.css"],
                  blast_radius_loc: 42,
                  summary: "Adjust spacing",
                  patch_diff: "+css",
                  branch_name: "bcb/prop-b",
                  created_at: "2026-12-23T10:05:00Z",
                },
              ],
              exceptions: [],
              bots: [
                { bot_key: "/tmp/repo-v112::pm", name: "project-manager", department: "command", role: "custom", model_tier: "tier_3_deep", enabled: true, status: "ok", stage: "idle", goal: "Coordinate sprints", runs_today: 1, last_run_at: null },
                { bot_key: "/tmp/repo-v112::builder", name: "builder", department: "build", role: "bug_hunter", model_tier: "tier_2_balanced", enabled: true, status: "ok", stage: "worktree", goal: "Ship features", runs_today: 2, last_run_at: null },
                { bot_key: "/tmp/repo-v112::auditor", name: "logic-auditor", department: "audit", role: "security_hunter", model_tier: "tier_3_deep", enabled: true, status: "ok", stage: "idle", goal: "Review diffs", runs_today: 1, last_run_at: null },
                { bot_key: "/tmp/repo-v112::scout", name: "researcher", department: "research", role: "project_researcher", model_tier: "tier_1_local", enabled: false, status: "ok", stage: "idle", goal: "Read docs", runs_today: 0, last_run_at: null },
              ],
              sprint_state: {
                version: 1,
                sprint_id: "sp-v112",
                status: currentStatus,
                goal: "Build Guided Command Rail",
                phase: currentPhase,
                current_bot: "builder",
                active_bots: [{ bot: "builder", department: "build", phase: currentPhase, stage: "worktree", owns: ["ui/**"], started_at: "2026-12-23T10:00:00Z" }],
                participants: ["builder"],
                shared_worktree: "/tmp/wt/sp-v112",
                shared_branch: "bcb/sp-v112",
                proposal_id: currentStatus === "completed" ? "prop-a" : null,
                audit_loop: 1,
                max_audit_loops: 3,
                started_at: "2026-12-23T10:00:00Z",
                updated_at: "2026-12-23T10:01:00Z",
              },
              orphan_summary: currentOrphans,
              repo_config: {
                default_mode: "semi",
                default_model: "gemini-4-hydrogen",
                default_thinking_effort: "high",
                min_oracle_score: 0.75,
                test_command: ["pytest", "-q"],
                lint_command: [],
                handoff_mode: "full_file",
                max_diff_loc_per_submit: 3000,
                max_changed_files_per_submit: 50,
              },
              ui_state: { selected_repo: "/tmp/repo-v112", active_tab: "workshop", expanded_id: null, filter_role: "all", workshop_theme: "studio" },
            },
          };
        }
        if (name === "app_preview_action") {
          return {
            isError: false,
            structuredContent: {
              approval_id: `tok-${args.action}`,
              expires_at: new Date(Date.now() + 300_000).toISOString(),
              proposal_id: "",
              action: args.action,
              preview: { merge_ready: true, rebase_status: "CLEAN", dry_run_ok: true, detail: `Preview ${args.action}` },
            },
          };
        }
        if (name === "app_confirm_action") {
          if (args.approval_id === "tok-clean_orphans") {
            currentOrphans = { worktree_count: 0, cache_count: 0, run_dir_count: 0, worktrees: [], caches: [], run_dirs: [], degraded: false, error_code: null };
          }
          return { isError: false, structuredContent: { outcome: "ok", action: "clean_orphans", detail: "Removed 3 orphan artifact(s)." } };
        }
        if (name === "app_save_ui_state") return { isError: false, structuredContent: { saved: true } };
        return { isError: false, structuredContent: {} };
      },
      async sendMessage() { return { isError: false }; },
      async updateModelContext() {},
    };

    await startDashboard(root, { app: fakeApp });

    // 1. Sample C left rail & all controls accessible
    assert.ok(root.querySelector(".bcb-c-rail"));
    assert.ok(root.querySelector('[data-focus-key="header:repo-switcher"]'));
    assert.ok(root.querySelector('[data-focus-key="header:settings"]'));
    assert.ok(root.querySelector('[data-focus-key="header:guide"]'));
    assert.ok(root.querySelector(".bcb-workshop-dock"));
    assert.ok(root.querySelector('[data-focus-key="workshop:simulate-toggle"]'));

    // 2. Sprint Stepper maps BUILD -> Step 2 active, Step 1 done, and phases switch cleanly
    const step1 = root.querySelector('[data-step="1"]');
    const step2 = root.querySelector('[data-step="2"]');
    assert.ok(step1?.className.includes("is-done"));
    assert.ok(step2?.className.includes("is-active"));

    // 2b. Opening station inspector via legend chip and closing with Escape hides .bcb-slide-inspector
    const alertChip = root.querySelector('[data-station-id="stuck_alarm"]');
    assert.ok(alertChip);
    alertChip.click();
    const slideInsp = root.querySelector(".bcb-slide-inspector");
    assert.ok(slideInsp && slideInsp.getAttribute("hidden") === null, "Clicking a station must open .bcb-slide-inspector");
    root.querySelector(".bcb-workshop-shell")?.dispatchEvent(new shim.FakeEvent("keydown", { key: "Escape" }));
    assert.equal(slideInsp.getAttribute("hidden"), "hidden", "Escape must close .bcb-slide-inspector");

    // 2c. Verify remaining Sprint Stepper phase transitions (PLAN, AUDIT, SUBMIT, completed, aborted)
    for (const [phase, status, expectActive, expectDone] of [
      ["PLAN", "active", "1", []],
      ["AUDIT", "active", "3", ["1", "2"]],
      ["SUBMIT", "active", "4", ["1", "2", "3"]],
      ["SUBMIT", "completed", null, ["1", "2", "3", "4"]],
      ["ABORT", "aborted", null, []],
    ]) {
      currentPhase = phase;
      currentStatus = status;
      root.querySelector('[data-focus-key="header:refresh"]')?.click();
      await new Promise((r) => setTimeout(r, 20));
      if (expectActive) {
        assert.ok(root.querySelector(`[data-step="${expectActive}"]`)?.className.includes("is-active"), `${phase}/${status} must activate step ${expectActive}`);
      }
      for (const dn of expectDone) {
        assert.ok(root.querySelector(`[data-step="${dn}"]`)?.className.includes("is-done"), `${phase}/${status} must mark step ${dn} done`);
      }
      if (status === "aborted") {
        assert.match(root.querySelector(".bcb-stepper")?.textContent || "", /Aborted/);
      }
    }
    currentPhase = "BUILD";
    currentStatus = "active";
    root.querySelector('[data-focus-key="header:refresh"]')?.click();
    await new Promise((r) => setTimeout(r, 20));

    // 3. Clean Now banner -> preview -> confirm hides banner at 0 orphans
    const cleanBtn = root.querySelector('[data-focus-key="orphan:clean-now"]');
    assert.ok(cleanBtn, "Clean Now banner must appear when orphan_summary total > 0");
    cleanBtn.click();
    await new Promise((r) => setTimeout(r, 20));
    assert.ok(toolCalls.some((c) => c.name === "app_preview_action" && c.args.action === "clean_orphans"));
    root.querySelector("#bcb-confirm-submit")?.click();
    await new Promise((r) => setTimeout(r, 25));
    assert.equal(root.querySelector('[data-focus-key="orphan:clean-now"]'), null, "Clean Now banner must hide when orphan count reaches 0");

    // 4. For Review Inbox/Detail split + j/k navigation + collapsed disclosures
    const tablist = root.querySelector('[role="tablist"]');
    tablist.dispatchEvent(new shim.FakeEvent("keydown", { key: "ArrowDown" }));
    assert.equal(root.querySelector('[data-tab="morning_review"]')?.getAttribute("aria-selected"), "true");
    assert.ok(root.querySelector(".bcb-review-split"));
    assert.match(root.querySelector(".bcb-review-detail")?.textContent || "", /Ready to Merge/);
    assert.match(root.querySelector(".bcb-review-detail")?.textContent || "", /Quality 92%/);
    const disclosures = root.querySelectorAll("details.bcb-disclosure");
    assert.equal(disclosures.length, 2);
    assert.equal(disclosures.every((d) => d.getAttribute("open") === null), true);
    shim.doc.dispatchEvent(new shim.FakeEvent("keydown", { key: "j" }));
    assert.match(root.querySelector(".bcb-review-detail")?.textContent || "", /Needs Quick Check/);

    // 5. Bots tab pod accordions (Command, Build, Audit, Research) & zero raw tier_* labels
    root.querySelector('[data-tab="fleet"]')?.click();
    const pods = root.querySelectorAll(".bcb-pod");
    assert.equal(pods.length, 4);
    assert.equal(/\btier_(1_local|2_balanced|3_deep)\b/.test(root.querySelector("#bcb-fleet-grid-wrap")?.textContent || ""), false);
    root.querySelector('[data-focus-key="fleet:pod:build"]')?.click();
    assert.equal(root.querySelector('[data-focus-key="fleet:pod:build"]')?.getAttribute("aria-expanded"), "false");

    // 6. Settings handoff_mode & watchdog validation + payload
    root.querySelector('[data-focus-key="header:settings"]')?.click();
    const handoffSel = root.querySelector('[data-focus-key="drawer:handoff_mode"]');
    assert.ok(handoffSel);
    handoffSel.value = "balanced";
    handoffSel.dispatchEvent(new shim.FakeEvent("change"));
    root.querySelector('[data-focus-key="drawer:sec-checks"]')?.click();
    const locInp = root.querySelector('[data-focus-key="drawer:max_diff_loc"]');
    assert.ok(locInp);
    locInp.value = "10";
    locInp.dispatchEvent(new shim.FakeEvent("input"));
    const prevCount = toolCalls.filter((c) => c.name === "app_preview_action").length;
    root.querySelectorAll(".bcb-drawer button").find((b) => b.textContent === "Preview Changes")?.click();
    assert.equal(toolCalls.filter((c) => c.name === "app_preview_action").length, prevCount, "Out-of-range max_diff_loc must be blocked");
    assert.match(root.textContent, /Invalid Max Diff Size/);
    root.querySelector('[data-focus-key="drawer:max_diff_loc"]').value = "4500";
    root.querySelector('[data-focus-key="drawer:max_diff_loc"]')?.dispatchEvent(new shim.FakeEvent("input"));
    root.querySelectorAll(".bcb-drawer button").find((b) => b.textContent === "Preview Changes")?.click();
    await new Promise((r) => setTimeout(r, 20));
    const cfgCall = toolCalls.filter((c) => c.name === "app_preview_action" && c.args.action === "update_repo_config").at(-1);
    assert.equal(cfgCall?.args?.payload?.handoff?.mode, "balanced");
    assert.equal(cfgCall?.args?.payload?.watchdog?.max_diff_loc_per_submit, 4500);
    assert.equal(cfgCall?.args?.payload?.watchdog?.max_changed_files_per_submit, 50);
  } finally {
    globalThis.dispatchEvent(new shim.FakeEvent("pagehide"));
    await new Promise((r) => setTimeout(r, 25));
    shim.restore();
  }
});

test("Workshop Simulate pacing uses 5s staggered gaps and realistic per-station dwell", async () => {
  // 1. Pure timing & stagger invariants
  assert.equal(SIM_MOVE_GAP_MS, 5000);
  assert.equal(SIM_SINGLE_BOT_STEP_MS, WALK_DURATION_MS + SIM_MOVE_GAP_MS);
  assert.equal(SIM_SINGLE_BOT_STEP_MS, 7400);
  assert.equal(SIM_MAX_STAGGER_GROUPS, 3);
  assert.equal(getSimulateIntervalMs(1), 7400);
  assert.equal(getSimulateIntervalMs(2), 5000);
  assert.equal(getSimulateIntervalMs(7), 5000);

  // Single bot advances +1 per tick starting on an active station (never skipping)
  assert.equal(computeSimulatedStage(0, 1, 0), SIM_STAGES[0]);
  assert.equal(computeSimulatedStage(0, 1, 1), SIM_STAGES[1]);
  assert.equal(computeSimulatedStage(0, 1, 5), SIM_STAGES[5]);
  assert.equal(computeSimulatedStage(0, 1, 6), SIM_STAGES[0]);

  // N=2 and N=6: on tick 0 only Group 0 leaves idle; each subsequent 5s tick changes ONLY 1 staggered group
  for (const n of [2, 6]) {
    const groups = Math.min(n, SIM_MAX_STAGGER_GROUPS);
    let prev = Array.from({ length: n }, (_, i) => computeSimulatedStage(i, n, 0));
    for (let i = 0; i < n; i += 1) {
      if (i % groups === 0) {
        assert.notEqual(prev[i], "idle", `Group 0 bot ${i} must start moving on tick 0`);
      } else {
        assert.equal(prev[i], "idle", `Later group bot ${i} must wait at desk on tick 0`);
      }
    }
    for (let tick = 1; tick <= 9; tick += 1) {
      const next = Array.from({ length: n }, (_, i) => computeSimulatedStage(i, n, tick));
      const activeGroup = tick % groups;
      for (let i = 0; i < n; i += 1) {
        if (i % groups === activeGroup) {
          assert.notEqual(next[i], prev[i], `Active group bot ${i} must advance on tick ${tick}`);
        } else {
          assert.equal(next[i], prev[i], `Resting group bot ${i} must stay working on tick ${tick}`);
        }
      }
      prev = next;
    }
  }

  // 2. Runtime DOM test: 5000ms interval, STUCK untouched, staggered callouts, clean interval teardown
  ensureTsLoaderHooks();
  const shim = installNodeDomShim();
  const origSetInterval = globalThis.window.setInterval;
  const origClearInterval = globalThis.window.clearInterval;
  const scheduled = [];
  const cleared = [];
  let nextTimerId = 100;
  globalThis.window.setInterval = (fn, ms) => {
    const id = nextTimerId++;
    scheduled.push({ id, fn, ms });
    return id;
  };
  globalThis.window.clearInterval = (id) => {
    cleared.push(id);
  };
  try {
    const { createWorkshopController } = await import("./src/workshop/controller.ts");
    const ctrl = createWorkshopController({
      initialTheme: "dark",
      initialWorkshopTheme: "studio",
      onOpenMorningReview: () => {},
      onOpenFleet: () => {},
      onAddBotInFleet: () => {},
    });
    ctrl.syncSnapshot({
      bots: [
        { bot_key: "r::b0", name: "bot-zero", role: "bug_hunter", enabled: true, status: "ok", stage: "idle", runs_today: 0, last_run_at: null },
        { bot_key: "r::b1", name: "bot-one", role: "security_hunter", enabled: true, status: "ok", stage: "idle", runs_today: 0, last_run_at: null },
        { bot_key: "r::b2", name: "bot-two", role: "project_researcher", enabled: true, status: "ok", stage: "idle", runs_today: 0, last_run_at: null },
        { bot_key: "r::stuck", name: "bot-stuck", role: "bug_hunter", enabled: true, status: "STUCK", stage: "stuck", runs_today: 2, last_run_at: null },
      ],
      proposals: [],
      exceptions: [],
    });

    const simBtn = ctrl.element.querySelector('[data-focus-key="workshop:simulate-toggle"]');
    assert.ok(simBtn);
    simBtn.click();
    assert.equal(simBtn.textContent, "Pause Sim");
    assert.equal(scheduled.length, 1);
    assert.equal(scheduled[0].ms, 5000, "Multi-bot Simulate must tick every 5000ms (not 1500ms)");

    // Tick 0: only bot-zero (Group 0) moves off idle; bot-stuck stays stuck; bot-one & bot-two stay quiet
    const calloutsTick0 = ctrl.element.querySelector(".bcb-workshop-callouts")?.textContent || "";
    assert.match(calloutsTick0, /bot-zero/);
    assert.match(calloutsTick0, /bot-stuck/);
    assert.equal(/bot-one/.test(calloutsTick0), false, "bot-one must wait 5s before moving");
    assert.equal(/bot-two/.test(calloutsTick0), false, "bot-two must wait 10s before moving");

    // Tick 1 (+5s): bot-one activates while bot-zero remains working and bot-two still waits
    scheduled[0].fn();
    const calloutsTick1 = ctrl.element.querySelector(".bcb-workshop-callouts")?.textContent || "";
    assert.match(calloutsTick1, /bot-zero/);
    assert.match(calloutsTick1, /bot-one/);
    assert.equal(/bot-two/.test(calloutsTick1), false, "bot-two must wait until tick 2 (+10s)");

    // Clicking Pause Sim clears the interval cleanly
    simBtn.click();
    assert.equal(simBtn.textContent, "Simulate");
    assert.deepEqual(cleared, [scheduled[0].id]);

    // Restart and confirm dispose() also clears the timer
    simBtn.click();
    assert.equal(scheduled.length, 2);
    ctrl.dispose();
    assert.equal(cleared.includes(scheduled[1].id), true);

    // Clicking Simulate with 0 enabled bots shows a helpful inline hint instead of failing silently
    const ctrlDisabled = createWorkshopController({
      initialTheme: "dark",
      initialWorkshopTheme: "studio",
      onOpenMorningReview: () => {},
      onOpenFleet: () => {},
      onAddBotInFleet: () => {},
    });
    ctrlDisabled.syncSnapshot({
      bots: [
        { bot_key: "r::off", name: "bot-off", role: "bug_hunter", enabled: false, status: "ok", stage: "idle", runs_today: 0, last_run_at: null },
      ],
      proposals: [],
      exceptions: [],
    });
    const offSimBtn = ctrlDisabled.element.querySelector('[data-focus-key="workshop:simulate-toggle"]');
    offSimBtn.click();
    const hintEl = ctrlDisabled.element.querySelector(".bcb-workshop-sim-hint");
    assert.ok(hintEl);
    assert.equal(hintEl.getAttribute("hidden"), null);
    assert.match(hintEl.textContent || "", /Enable at least 1 bot/i);
    ctrlDisabled.dispose();

    // Hygiene & v1.12.1 UX copy checks on compiled dashboard.html
    const compiledHtml = fs.readFileSync(
      path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "src", "better_call_bot", "static", "dashboard.html"),
      "utf-8",
    );
    assert.equal(compiledHtml.includes("/home/" + "ed"), false, "dashboard.html must not contain personal paths");
    assert.ok(compiledHtml.includes("v1.12.1"), "dashboard.html must display v1.12.1");
    assert.ok(compiledHtml.includes("Error Fingerprint"), "dashboard.html must use plain Error Fingerprint label");
    assert.ok(compiledHtml.includes("pod accordions"), "User Guide must reflect Sample C pod accordions");
    assert.ok(compiledHtml.includes("Sprint Stepper"), "User Guide must document Sprint Stepper");
    assert.ok(compiledHtml.includes("/bcb"), "User Guide must document /bcb sprint trigger");
  } finally {
    globalThis.window.setInterval = origSetInterval;
    globalThis.window.clearInterval = origClearInterval;
    shim.restore();
  }
});
