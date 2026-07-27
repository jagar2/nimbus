/**
 * Scale bar geometry. The bar length is a physical 1/2/5 x 10^n metres value
 * chosen so the bar lands in a comfortable 80-120 CSS px on screen.
 */

export interface ScaleBar {
  /** On-screen length of the bar, in CSS pixels. */
  lengthPx: number;
  /** e.g. "200 nm". */
  label: string;
}

const TARGET_MIN = 80;
const TARGET_MAX = 120;
const TARGET_IDEAL = 100;

const UNITS: ReadonlyArray<readonly [number, string]> = [
  [1, 'm'],
  [1e-3, 'mm'],
  [1e-6, 'µm'],
  [1e-9, 'nm'],
  [1e-12, 'pm'],
];

function formatLength(metres: number): string {
  let factor = 1e-12;
  let unit = 'pm';
  for (const [f, u] of UNITS) {
    if (metres >= f * 0.999) {
      factor = f;
      unit = u;
      break;
    }
  }
  const value = metres / factor;
  // Values are always 1/2/5 x 10^n, so at most one decimal is ever meaningful.
  const text = value >= 10 ? String(Math.round(value)) : String(Math.round(value * 10) / 10);
  return `${text} ${unit}`;
}

/**
 * @param pixelSizeM      metres per source-array pixel
 * @param viewWidthPx     CSS width of the image box (the array laid out at zoom 1)
 * @param zoom            current client-side zoom factor (1 = fit)
 * @param sourceWidthPx   width of the source array in pixels; defaults to
 *                        `viewWidthPx`, i.e. a 1:1 layout
 */
export function scaleBar(
  pixelSizeM: number,
  viewWidthPx: number,
  zoom: number,
  sourceWidthPx?: number,
): ScaleBar {
  const source = sourceWidthPx && sourceWidthPx > 0 ? sourceWidthPx : viewWidthPx;
  const cssPerSourcePx = (viewWidthPx / source) * zoom;
  const metresPerCssPx = pixelSizeM / cssPerSourcePx;

  if (!(metresPerCssPx > 0) || !isFinite(metresPerCssPx)) {
    return { lengthPx: 0, label: '' };
  }

  // Walk 1/2/5 x 10^n upward from well below the target and keep the best fit.
  const idealMetres = TARGET_IDEAL * metresPerCssPx;
  const startExp = Math.floor(Math.log10(idealMetres)) - 1;

  let bestMetres = 0;
  let bestPx = 0;
  let bestScore = Infinity;

  for (let exp = startExp; exp <= startExp + 3; exp++) {
    for (const mantissa of [1, 2, 5]) {
      const metres = mantissa * Math.pow(10, exp);
      const px = metres / metresPerCssPx;
      const inRange = px >= TARGET_MIN && px <= TARGET_MAX;
      // In-range candidates always beat out-of-range ones; otherwise take the
      // one closest to the ideal length.
      const score = (inRange ? 0 : 1000) + Math.abs(px - TARGET_IDEAL);
      if (score < bestScore) {
        bestScore = score;
        bestMetres = metres;
        bestPx = px;
      }
    }
  }

  return { lengthPx: bestPx, label: formatLength(bestMetres) };
}
