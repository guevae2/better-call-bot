import type { ThemeMode, WorkshopPalette } from "./types.ts";

/**
 * 16-color sprite index legend:
 *  0: transparent
 *  1: crisp ink outline
 *  2: dark slate shadow / boots
 *  3: skin tone
 *  4: skin shade
 *  5: bright white highlight
 *  6: mid slate / trousers
 *  7: light steel / tool metal
 *  8: scanner cyan
 *  9: cobalt blue
 * 10: fixer amber / brass
 * 11: dark oak / leather
 * 12: tester emerald
 * 13: deep emerald
 * 14: reviewer violet
 * 15: crimson alert
 */
export const DARK_PALETTE: WorkshopPalette = {
  mode: "dark",
  spritePalette: [
    "",
    "#090d16",
    "#1e293b",
    "#f3c6a5",
    "#d49a73",
    "#f8fafc",
    "#64748b",
    "#cbd5e1",
    "#38bdf8",
    "#0284c7",
    "#f5a623",
    "#b45309",
    "#34d399",
    "#059669",
    "#a78bfa",
    "#f87171",
  ],
  bg: "#0d111a",
  wallLeft: "#182032",
  wallRight: "#1e273d",
  wallTrim: "#334155",
  wallBaseboard: "#26314a",
  windowFrame: "#3b4a68",
  windowGlass: "#13294b",
  windowGlow: "#38bdf8",
  floorA: "#161b26",
  floorB: "#1c2333",
  floorEdge: "#263044",
  floorDepth: "#0f141e",
  rugOuter: "#232f46",
  rugInner: "#2d3c59",
  rugTrim: "#3f5378",
  matBorder: "#334155",
  woodDark: "#5c3d28",
  woodMid: "#85583a",
  woodLight: "#ad7751",
  metalDark: "#334155",
  metalMid: "#475569",
  metalLight: "#94a3b8",
  amber: "#f5a623",
  crt: "#38bdf8",
  crtDark: "#0c4a6e",
  emerald: "#34d399",
  alarm: "#f87171",
  violet: "#a78bfa",
  couch: "#3b4b6b",
  couchLight: "#556a94",
  paper: "#e2e8f0",
  shadow: "rgba(4, 7, 14, 0.48)",
  selectionRing: "#38bdf8",
  hoverRing: "#f5a623",
  bubbleBg: "#111827",
  bubbleBorder: "#475569",
  bubbleText: "#f8fafc",
  badgeBg: "#1e293b",
  badgeText: "#f8fafc",
};

export const LIGHT_PALETTE: WorkshopPalette = {
  mode: "light",
  spritePalette: [
    "",
    "#111827",
    "#334155",
    "#f2be99",
    "#cf8e67",
    "#ffffff",
    "#475569",
    "#94a3b8",
    "#0891b2",
    "#0369a1",
    "#d97706",
    "#92400e",
    "#059669",
    "#047857",
    "#7c3aed",
    "#dc2626",
  ],
  bg: "#f1f5f9",
  wallLeft: "#cbd5e1",
  wallRight: "#d8e1ec",
  wallTrim: "#94a3b8",
  wallBaseboard: "#b0becf",
  windowFrame: "#64748b",
  windowGlass: "#bae6fd",
  windowGlow: "#ffffff",
  floorA: "#e8eef7",
  floorB: "#dbe4f0",
  floorEdge: "#c2cfe0",
  floorDepth: "#94a3b8",
  rugOuter: "#c4d2e5",
  rugInner: "#b2c4dc",
  rugTrim: "#7c93b5",
  matBorder: "#94a3b8",
  woodDark: "#6d472b",
  woodMid: "#96643f",
  woodLight: "#bd8559",
  metalDark: "#475569",
  metalMid: "#64748b",
  metalLight: "#cbd5e1",
  amber: "#d97706",
  crt: "#0284c7",
  crtDark: "#075985",
  emerald: "#059669",
  alarm: "#dc2626",
  violet: "#7c3aed",
  couch: "#4f668c",
  couchLight: "#6b84ad",
  paper: "#ffffff",
  shadow: "rgba(15, 23, 42, 0.24)",
  selectionRing: "#0284c7",
  hoverRing: "#d97706",
  bubbleBg: "#ffffff",
  bubbleBorder: "#334155",
  bubbleText: "#0f172a",
  badgeBg: "#0f172a",
  badgeText: "#ffffff",
};

export function getPalette(theme: ThemeMode): WorkshopPalette {
  return theme === "light" ? LIGHT_PALETTE : DARK_PALETTE;
}
