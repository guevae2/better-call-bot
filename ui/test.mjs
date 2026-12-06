import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { WorkshopEngine } from "./src/workshop/engine.ts";
import {
  CORRIDOR_WAYPOINT,
  FLOOR_MAX,
  FLOOR_MIN,
  LOGICAL_H,
  LOGICAL_W,
  STATION_SLOT_OFFSETS,
  STATIONS,
  computeIntegerScale,
  computeSlotPosition,
  getPropDrawCoords,
  getStationDef,
  gridToScreen,
  screenToGrid,
} from "./src/workshop/geometry.ts";
import { hitTestWorkshop } from "./src/workshop/hitTest.ts";
import { DARK_PALETTE, LIGHT_PALETTE } from "./src/workshop/palettes.ts";
import { buildRenderPassItems, resolveBotAppearance } from "./src/workshop/renderer.ts";
import {
  BUBBLE_DURATION_MS,
  WALK_DURATION_MS,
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
  assert.equal(stuckAlarm.clickable, false);
  assert.equal(stuckAlarm.gx, 5.8);
  assert.equal(stuckAlarm.gy, 1.2);

  for (const id of [
    "inbox_bench",
    "work_terminal",
    "test_rig",
    "judge_desk",
    "ready_shelf",
    "waiting_couch",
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
    ["stuck", "waiting_couch"],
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

  // Verify floor clamping AND >= 7.8px separation across ALL 6 stations (clamped positions)
  assert.equal(FLOOR_MIN, 0.45);
  assert.equal(FLOOR_MAX, 6.25);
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

test("FR-P7-08: hitTestWorkshop prioritizes frontmost worker and ignores stuck_alarm", () => {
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

  // stuck_alarm MUST NOT be clickable
  const alarm = getStationDef("stuck_alarm");
  const alarmPos = gridToScreen(alarm.gx, alarm.gy);
  assert.equal(hitTestWorkshop(alarmPos.sx, alarmPos.sy - 8, []), null);
});

test("FR-P7-01 & FR-P7-09: UI integration markers and security scan compliance", () => {
  const appTs = fs.readFileSync(path.join(__dirname, "src", "app.ts"), "utf8");
  assert.ok(appTs.includes('"workshop"'));
  assert.ok(appTs.includes('dataset: { tab: t.id }'));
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
  assert.match(appSrc, /version: "1\.8\.1"/);
  // Workshop onRunBot must NOT kick user to Fleet tab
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
  assert.equal(defaultModelForBotName("project-manager"), "gemini-4-neon-high");
  assert.equal(defaultModelForBotName("planner"), "gemini-4-neon-high");
  assert.equal(defaultModelForBotName("tester"), "gemini-4-neon-high");
  assert.equal(defaultModelForBotName("game-tester"), "gemini-4-neon-high");
  assert.equal(defaultModelForBotName("ui-designer"), "gemini-4-hydrogen-high");
  assert.equal(defaultModelForBotName("builder"), "gemini-4-hydrogen-high");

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

  // Custom model mode helper
  assert.equal(isCustomModelValue(""), false);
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
  assert.match(appSrc, /No bots in the \$\{activeDeptFilter\} department/);
  assert.equal(/\binnerHTML\b|\bouterHTML\b|\beval\s*\(|\blocalStorage\b/.test(appSrc), false);
  assert.equal(/\binnerHTML\b|\bouterHTML\b|\beval\s*\(|\blocalStorage\b/.test(deptSrc), false);
});

test("FR-P14: v1.8.1 plain UX helpers, presets, dirty guards, team trigger prompt, and static security", async () => {
  const {
    BOT_QUICK_TEMPLATES,
    DEPARTMENT_LABELS,
    FIELD_HELP_TIPS,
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
    serializeBotDraft,
    serializeRepoConfigDraft,
  } = await import("./src/departments.ts");

  assert.equal(DEPARTMENT_LABELS.command, "Command");
  assert.equal(DEPARTMENT_LABELS.audit, "Audit");
  assert.deepEqual(THINKING_EFFORT_OPTIONS.map(([k]) => k), ["tier_1_local", "tier_2_balanced", "tier_3_deep"]);
  assert.equal(formatThinkingEffort("tier_1_local"), "Low (Fast)");
  assert.equal(formatThinkingEffort("tier_2_balanced"), "Medium (Balanced)");
  assert.equal(formatThinkingEffort("tier_3_deep"), "High (Deep)");
  assert.equal(formatPlainMode("semi"), "Review First");
  assert.equal(formatPlainMode("auto"), "Full Auto");

  assert.ok(BOT_QUICK_TEMPLATES.length >= 4);
  assert.ok(WORKSHOP_ROOM_GUIDE.length >= 7);
  assert.ok(Object.keys(FIELD_HELP_TIPS).length >= 18);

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
  assert.equal(formatPlainStage("idle", "idle"), "Waiting on couch");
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

  // Dirty draft guards (bot & repo_config, including manual round-trip cleanliness)
  const baseBotDraft = {
    createOnly: true,
    name: "ui-designer",
    role: "custom",
    department: "build",
    mode: "semi",
    llm_backend: "ide",
    llm_endpoint: "",
    model_tier: "tier_2_balanced",
    model_name: "gemini-4-hydrogen-high",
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
    showAdvanced: false,
    departmentTouched: false,
    modelTouched: false,
    initialSignature: "",
    confirmDiscardClose: false,
  };
  baseBotDraft.initialSignature = serializeBotDraft(baseBotDraft);
  assert.equal(isBotDraftDirty(baseBotDraft), false);
  assert.equal(isBotDraftDirty({ ...baseBotDraft, goal: "Changed goal" }), true);
  assert.equal(isBotDraftDirty({ ...baseBotDraft, trigger_type: "manual", cron: "0 * * * *", watch_globs: "src/**" }), false);

  const baseRepoDraft = {
    default_mode: "",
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
    showAdvanced: false,
    initialSignature: "",
    confirmDiscardClose: false,
  };
  baseRepoDraft.initialSignature = serializeRepoConfigDraft(baseRepoDraft);
  assert.equal(isRepoConfigDraftDirty(baseRepoDraft), false);
  assert.equal(isRepoConfigDraftDirty({ ...baseRepoDraft, decision_enabled: true }), true);

  // Verify v1.8.1 UI markers & strict DOM security across all TS sources
  const appSrc = fs.readFileSync(path.resolve(__dirname, "./src/app.ts"), "utf-8");
  const ctrlSrc = fs.readFileSync(path.resolve(__dirname, "./src/workshop/controller.ts"), "utf-8");
  const cssSrc = fs.readFileSync(path.resolve(__dirname, "./src/styles.css"), "utf-8");
  assert.match(appSrc, /bcb-tip-btn/);
  assert.match(appSrc, /bcb-tpl-bar/);
  assert.match(appSrc, /bcb-adv-toggle/);
  assert.match(appSrc, /bcb-intel-box/);
  assert.match(appSrc, /bcb-unsaved-bar/);
  assert.match(appSrc, /Trigger \$\{DEPARTMENT_LABELS\[activeDept\]\} Team/);
  assert.match(ctrlSrc, /bcb-workshop-room-guide/);
  assert.match(ctrlSrc, /\? Rooms/);
  assert.match(cssSrc, /\.bcb-tip-pop/);
  for (const rel of ["./src/app.ts", "./src/departments.ts", "./src/workshop/controller.ts", "./src/types.ts"]) {
    const src = fs.readFileSync(path.resolve(__dirname, rel), "utf-8");
    assert.equal(/\binnerHTML\b|\bouterHTML\b|\beval\s*\(|\blocalStorage\b/.test(src), false, `Forbidden API in ${rel}`);
  }
});
