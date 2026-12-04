import type { RoleId, WorkshopPalette } from "./types.ts";

export const SPRITE_W = 16;
export const SPRITE_H = 20;
export const SPRITE_PIXEL_COUNT = SPRITE_W * SPRITE_H; // 320
export const MAX_SPRITE_PAYLOAD_BYTES = 4096;

/**
 * 1-byte packed RLE sprite frames (16x20 = 320 pixels each).
 * Byte layout: ((runLen - 1) << 4) | (paletteIdx & 0x0f), where runLen is 1..16.
 */
export const ROLE_SPRITES: Record<RoleId, readonly [Uint8Array, Uint8Array]> = {
  scanner: [
    Uint8Array.from([
      96, 17, 192, 1, 24, 1, 160, 1, 56, 1, 128, 1, 88, 1, 112, 1, 2, 33, 24, 1,
      112, 1, 72, 5, 1, 112, 1, 19, 4, 35, 1, 112, 1, 3, 4, 3, 20, 3, 1, 128, 1,
      51, 1, 128, 17, 57, 17, 96, 1, 25, 5, 24, 5, 25, 1, 80, 1, 25, 56, 25, 1,
      0, 17, 32, 1, 3, 9, 50, 9, 3, 17, 8, 1, 48, 1, 82, 17, 5, 8, 1, 48, 1, 18,
      17, 18, 1, 0, 17, 64, 1, 18, 16, 18, 1, 112, 1, 22, 16, 22, 1, 112, 1, 18,
      16, 18, 1, 112, 33, 16, 33, 240, 48,
    ]),
    Uint8Array.from([
      96, 21, 192, 1, 24, 1, 160, 1, 56, 1, 128, 1, 88, 1, 112, 1, 2, 33, 24, 1,
      112, 1, 24, 5, 24, 5, 1, 112, 1, 19, 4, 35, 1, 112, 1, 3, 4, 3, 20, 3, 1,
      128, 1, 51, 1, 128, 17, 57, 17, 96, 1, 25, 5, 24, 5, 25, 1, 0, 17, 32, 1,
      25, 56, 25, 17, 8, 1, 32, 1, 3, 9, 50, 9, 3, 1, 5, 8, 1, 48, 1, 82, 1, 0,
      17, 64, 1, 18, 17, 18, 1, 96, 1, 18, 1, 16, 1, 18, 1, 80, 1, 22, 1, 16, 1,
      22, 1, 64, 1, 18, 1, 48, 1, 18, 1, 48, 33, 80, 33, 240, 16,
    ]),
  ],
  fixer: [
    Uint8Array.from([
      240, 64, 81, 128, 1, 90, 1, 96, 1, 26, 1, 23, 1, 26, 1, 80, 1, 26, 1, 21,
      1, 26, 1, 96, 113, 112, 1, 83, 1, 112, 1, 3, 4, 3, 20, 3, 1, 128, 1, 51,
      1, 112, 33, 75, 33, 64, 1, 11, 90, 27, 1, 7, 48, 1, 11, 26, 21, 26, 43, 1,
      7, 32, 1, 3, 11, 74, 11, 3, 1, 23, 48, 1, 86, 1, 0, 1, 7, 1, 48, 1, 22, 17,
      22, 1, 0, 1, 7, 64, 1, 22, 16, 22, 1, 112, 1, 27, 16, 27, 1, 112, 1, 18,
      16, 18, 1, 112, 33, 16, 33, 240, 48,
    ]),
    Uint8Array.from([
      240, 64, 81, 128, 1, 90, 1, 96, 1, 26, 1, 21, 1, 26, 1, 80, 1, 26, 1, 23,
      1, 26, 1, 96, 113, 112, 1, 83, 1, 112, 1, 3, 4, 3, 20, 3, 1, 128, 1, 51,
      1, 112, 33, 75, 17, 7, 1, 48, 1, 11, 90, 27, 1, 7, 48, 1, 11, 26, 21, 26,
      27, 1, 7, 48, 1, 3, 11, 74, 11, 3, 17, 64, 1, 86, 1, 112, 1, 22, 17, 22, 1,
      96, 1, 22, 1, 16, 1, 22, 1, 80, 1, 27, 1, 16, 1, 27, 1, 64, 1, 18, 1, 48,
      1, 18, 1, 48, 33, 80, 33, 240, 16,
    ]),
  ],
  tester: [
    Uint8Array.from([
      240, 64, 81, 128, 1, 92, 1, 96, 1, 12, 93, 12, 1, 80, 1, 2, 81, 2, 1, 80,
      1, 2, 1, 51, 1, 2, 1, 96, 1, 3, 33, 4, 3, 1, 112, 1, 3, 4, 3, 20, 3, 1,
      128, 1, 51, 1, 128, 17, 53, 17, 96, 1, 21, 60, 21, 1, 80, 1, 21, 12, 29,
      21, 17, 0, 17, 32, 1, 3, 85, 3, 17, 8, 1, 48, 1, 21, 17, 21, 17, 5, 12, 1,
      48, 1, 18, 17, 18, 1, 0, 17, 64, 1, 18, 16, 18, 1, 112, 1, 28, 16, 28, 1,
      112, 1, 18, 16, 18, 1, 112, 33, 16, 33, 240, 48,
    ]),
    Uint8Array.from([
      240, 64, 81, 128, 1, 92, 1, 96, 1, 12, 93, 12, 1, 80, 1, 2, 81, 2, 1, 80,
      1, 2, 1, 51, 1, 2, 1, 96, 1, 3, 33, 4, 3, 1, 112, 1, 3, 4, 3, 20, 3, 1,
      128, 1, 51, 1, 128, 17, 53, 17, 0, 21, 48, 1, 21, 60, 21, 1, 8, 1, 48, 1,
      21, 12, 29, 21, 17, 12, 1, 48, 1, 3, 85, 3, 33, 64, 1, 21, 17, 21, 1, 112,
      1, 18, 17, 18, 1, 96, 1, 18, 1, 16, 1, 18, 1, 80, 1, 28, 1, 16, 1, 28, 1,
      64, 1, 18, 1, 48, 1, 18, 1, 48, 33, 80, 33, 240, 16,
    ]),
  ],
  reviewer: [
    Uint8Array.from([
      240, 48, 97, 112, 1, 110, 17, 80, 1, 126, 1, 96, 113, 112, 1, 83, 1, 96,
      1, 2, 17, 3, 17, 2, 1, 96, 17, 5, 3, 1, 3, 5, 17, 128, 1, 51, 1, 128, 17,
      62, 17, 96, 1, 30, 5, 26, 5, 30, 1, 27, 48, 1, 46, 26, 46, 1, 5, 11, 48,
      1, 3, 94, 3, 1, 5, 10, 11, 48, 1, 30, 17, 30, 17, 27, 64, 1, 18, 17, 18,
      1, 112, 1, 18, 16, 18, 1, 112, 1, 30, 16, 30, 1, 112, 1, 18, 16, 18, 1,
      112, 33, 16, 33, 240, 48,
    ]),
    Uint8Array.from([
      240, 48, 97, 112, 1, 110, 17, 80, 1, 126, 1, 96, 113, 112, 1, 83, 1, 96,
      1, 2, 17, 3, 17, 2, 1, 96, 17, 5, 3, 1, 3, 5, 17, 128, 1, 51, 1, 128, 17,
      62, 17, 0, 27, 48, 1, 30, 5, 26, 5, 30, 1, 5, 11, 48, 1, 46, 26, 46, 1, 5,
      12, 11, 32, 1, 3, 94, 3, 1, 27, 64, 1, 30, 17, 30, 1, 112, 1, 18, 17, 18,
      1, 96, 1, 18, 1, 16, 1, 18, 1, 80, 1, 30, 1, 16, 1, 30, 1, 64, 1, 18, 1,
      48, 1, 18, 1, 48, 33, 80, 33, 240, 16,
    ]),
  ],
  worker: [
    Uint8Array.from([
      240, 64, 81, 128, 1, 90, 1, 96, 1, 10, 21, 74, 1, 64, 177, 80, 1, 83, 1,
      112, 1, 3, 4, 3, 20, 3, 1, 112, 1, 83, 1, 128, 1, 51, 1, 128, 17, 57, 17,
      96, 1, 121, 1, 80, 1, 121, 1, 80, 1, 3, 9, 11, 26, 11, 9, 3, 1, 96, 1, 22,
      17, 22, 1, 112, 1, 22, 17, 22, 1, 112, 1, 22, 16, 22, 1, 112, 1, 27, 16,
      27, 1, 112, 1, 18, 16, 18, 1, 112, 33, 16, 33, 240, 48,
    ]),
    Uint8Array.from([
      240, 64, 81, 128, 1, 90, 1, 96, 1, 10, 21, 74, 1, 64, 177, 80, 1, 83, 1,
      112, 1, 3, 4, 3, 20, 3, 1, 112, 1, 83, 1, 128, 1, 51, 1, 128, 17, 57, 17,
      96, 1, 121, 1, 80, 1, 121, 1, 80, 1, 3, 9, 11, 26, 11, 9, 3, 1, 96, 1, 22,
      17, 22, 1, 112, 1, 22, 17, 22, 1, 96, 1, 22, 1, 16, 1, 22, 1, 80, 1, 27,
      1, 16, 1, 27, 1, 64, 1, 18, 1, 48, 1, 18, 1, 48, 33, 80, 33, 240, 16,
    ]),
  ],
};

export const TOTAL_SPRITE_PAYLOAD_BYTES: number = Object.values(ROLE_SPRITES).reduce(
  (sum, frames) => sum + frames[0].byteLength + frames[1].byteLength,
  0,
);

function buildFallbackSilhouette(): Uint8Array {
  const out = new Uint8Array(SPRITE_PIXEL_COUNT);
  for (let y = 2; y < SPRITE_H - 1; y++) {
    for (let x = 4; x < SPRITE_W - 4; x++) {
      const border = y === 2 || y === SPRITE_H - 2 || x === 4 || x === SPRITE_W - 5;
      out[y * SPRITE_W + x] = border ? 1 : 6;
    }
  }
  return out;
}

export function encodeRleSprite(pixels: Uint8Array): Uint8Array {
  const out: number[] = [];
  let i = 0;
  while (i < pixels.length) {
    const val = pixels[i] & 0x0f;
    let run = 1;
    while (i + run < pixels.length && (pixels[i + run] & 0x0f) === val && run < 16) {
      run++;
    }
    out.push(((run - 1) << 4) | val);
    i += run;
  }
  return Uint8Array.from(out);
}

export function decodeRleSprite(encoded: Uint8Array): Uint8Array {
  if (!(encoded instanceof Uint8Array) || encoded.length === 0) {
    return buildFallbackSilhouette();
  }
  const out = new Uint8Array(SPRITE_PIXEL_COUNT);
  let cursor = 0;
  for (let i = 0; i < encoded.length; i++) {
    const byte = encoded[i];
    const runLen = ((byte >> 4) & 0x0f) + 1; // guaranteed 1..16
    const paletteIdx = byte & 0x0f;
    if (cursor + runLen > SPRITE_PIXEL_COUNT) {
      return buildFallbackSilhouette();
    }
    out.fill(paletteIdx, cursor, cursor + runLen);
    cursor += runLen;
  }
  if (cursor !== SPRITE_PIXEL_COUNT) {
    return buildFallbackSilhouette();
  }
  return out;
}

export class SpriteCache {
  private readonly decodedCache = new Map<string, Uint8Array>();
  private readonly canvasCache = new Map<string, HTMLCanvasElement>();

  getDecodedPixels(role: RoleId, frame: number): Uint8Array {
    const f = frame & 1;
    const key = `${role}:${f}`;
    let px = this.decodedCache.get(key);
    if (!px) {
      const pair = ROLE_SPRITES[role] ?? ROLE_SPRITES.worker;
      px = decodeRleSprite(pair[f]);
      this.decodedCache.set(key, px);
    }
    return px;
  }

  getSpriteCanvas(
    role: RoleId,
    frame: number,
    facingLeft: boolean,
    palette: WorkshopPalette,
  ): HTMLCanvasElement | null {
    if (typeof document === "undefined") return null;
    const f = frame & 1;
    const key = `${palette.mode}:${role}:${f}:${facingLeft ? "L" : "R"}`;
    const cached = this.canvasCache.get(key);
    if (cached) return cached;

    const canvas = document.createElement("canvas");
    canvas.width = SPRITE_W;
    canvas.height = SPRITE_H;
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    ctx.imageSmoothingEnabled = false;

    const pixels = this.getDecodedPixels(role, f);
    for (let y = 0; y < SPRITE_H; y++) {
      const rowOffset = y * SPRITE_W;
      for (let x = 0; x < SPRITE_W; x++) {
        const idx = pixels[rowOffset + x];
        if (idx === 0) continue;
        const color = palette.spritePalette[idx];
        if (!color) continue;
        ctx.fillStyle = color;
        ctx.fillRect(facingLeft ? SPRITE_W - 1 - x : x, y, 1, 1);
      }
    }
    this.canvasCache.set(key, canvas);
    return canvas;
  }

  get cacheSize(): number {
    return this.canvasCache.size;
  }
}
