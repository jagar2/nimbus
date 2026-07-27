/**
 * Image colormaps as 256-entry RGB lookup tables.
 *
 * Only three exist and they are never themed: grayscale, inferno, viridis.
 * The inferno/viridis anchors are matplotlib's own data sampled at 17 evenly
 * spaced stops and linearly interpolated back up to 256 entries — visually
 * indistinguishable from the full table at 8-bit output depth.
 */

export type ColormapName = 'grayscale' | 'inferno' | 'viridis';

type Anchors = ReadonlyArray<readonly [number, number, number]>;

const VIRIDIS: Anchors = [
  [68, 1, 84], [72, 24, 106], [71, 45, 123], [66, 64, 134],
  [59, 82, 139], [51, 99, 141], [44, 114, 142], [38, 130, 142],
  [33, 145, 140], [31, 160, 136], [40, 174, 128], [63, 188, 115],
  [94, 201, 98], [132, 212, 75], [173, 220, 48], [216, 226, 25],
  [253, 231, 37],
];

const INFERNO: Anchors = [
  [0, 0, 4], [11, 7, 36], [33, 12, 74], [61, 9, 101],
  [87, 16, 110], [113, 25, 110], [138, 34, 106], [163, 44, 97],
  [188, 55, 84], [210, 70, 68], [228, 90, 49], [241, 115, 29],
  [249, 142, 9], [252, 172, 17], [249, 203, 53], [242, 234, 105],
  [252, 255, 164],
];

/** Expand evenly spaced RGB anchors to a 256 * 3 byte table. */
function interpolate(anchors: Anchors): Uint8Array {
  const lut = new Uint8Array(256 * 3);
  const segments = anchors.length - 1;
  for (let i = 0; i < 256; i++) {
    const pos = (i / 255) * segments;
    let lo = Math.floor(pos);
    if (lo >= segments) lo = segments - 1;
    const f = pos - lo;
    const a = anchors[lo];
    const b = anchors[lo + 1];
    lut[i * 3] = Math.round(a[0] + (b[0] - a[0]) * f);
    lut[i * 3 + 1] = Math.round(a[1] + (b[1] - a[1]) * f);
    lut[i * 3 + 2] = Math.round(a[2] + (b[2] - a[2]) * f);
  }
  return lut;
}

function grayscale(): Uint8Array {
  const lut = new Uint8Array(256 * 3);
  for (let i = 0; i < 256; i++) {
    lut[i * 3] = i;
    lut[i * 3 + 1] = i;
    lut[i * 3 + 2] = i;
  }
  return lut;
}

const TABLES: Record<ColormapName, Uint8Array> = {
  grayscale: grayscale(),
  inferno: interpolate(INFERNO),
  viridis: interpolate(VIRIDIS),
};

/** The 256 * 3 RGB table for a colormap. Do not mutate the returned array. */
export function getLut(name: ColormapName): Uint8Array {
  return TABLES[name] ?? TABLES.grayscale;
}

/**
 * A CSS `linear-gradient(...)` string approximating a colormap, for the
 * swatches in the windowing panel. Nine stops is plenty at 38x12 px.
 */
export function gradientCss(name: ColormapName, stops = 9): string {
  const lut = getLut(name);
  const parts: string[] = [];
  for (let i = 0; i < stops; i++) {
    const t = i / (stops - 1);
    const idx = Math.round(t * 255) * 3;
    parts.push(`rgb(${lut[idx]}, ${lut[idx + 1]}, ${lut[idx + 2]}) ${(t * 100).toFixed(1)}%`);
  }
  return `linear-gradient(to right, ${parts.join(', ')})`;
}
