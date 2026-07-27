/**
 * Pure rendering helpers for the live viewport.
 *
 * A frame is a raw detector array (uint8/uint16/int32/float32/float64). Nothing
 * here touches React or the stores: given an array and a window, produce pixels.
 */

import type { TypedArray } from '../store';
import type { Windowing } from '../windowStore';
import { getLut } from './colormaps';

/**
 * Window `data` (w x h, row-major) through `win` and blit it into `canvas`.
 * The canvas is sized to the array; scaling is the caller's job (CSS).
 *
 * Gamma is applied in floating point on the normalised value, before the 256
 * entry colormap lookup. Quantising first would band badly: at gamma 0.25 a
 * full-range uint16 frame maps its whole first 256 counts onto one index, so
 * the shadows collapse into flat steps. Math.pow per pixel costs ~2 ms per
 * 512² frame, which at a couple of frames a second is not worth the artefact.
 */
export function renderFrame(
  canvas: HTMLCanvasElement,
  data: TypedArray,
  w: number,
  h: number,
  win: Windowing,
): void {
  if (w <= 0 || h <= 0) return;
  if (canvas.width !== w) canvas.width = w;
  if (canvas.height !== h) canvas.height = h;

  const ctx = canvas.getContext('2d');
  if (!ctx) return;

  const n = Math.min(data.length, w * h);
  const image = ctx.createImageData(w, h);
  const out = image.data;
  const lut = getLut(win.colormap);

  const black = win.black;
  const span = win.white - win.black;
  // A degenerate or inverted window would divide by zero or flip the ramp;
  // render everything at the black point instead.
  const scale = span > 0 ? 1 / span : 0;
  // Display convention: gamma > 1 brightens the mid-tones, so the exponent is
  // 1/gamma — an input at 50 % leaves at ~71 % for gamma 2, not 25 %.
  const gamma = win.gamma;
  const useGamma = gamma !== 1 && Number.isFinite(gamma) && gamma > 0;
  const exponent = useGamma ? 1 / gamma : 1;

  for (let i = 0; i < n; i++) {
    let t = (data[i] - black) * scale;
    if (!(t > 0)) t = 0; // also catches NaN: a non-finite pixel reads as black
    else if (t > 1) t = 1;
    if (useGamma) t = Math.pow(t, exponent);
    const idx = ((t * 255 + 0.5) | 0) * 3;
    const o = i << 2;
    out[o] = lut[idx];
    out[o + 1] = lut[idx + 1];
    out[o + 2] = lut[idx + 2];
    out[o + 3] = 255;
  }

  ctx.putImageData(image, 0, 0);
}

export interface Histogram {
  counts: Uint32Array;
  min: number;
  max: number;
}

/**
 * 256-bin (by default) histogram over the full value range of `data`.
 * Non-finite samples are excluded throughout: a single Infinity would otherwise
 * swallow the range and leave every real value in one bin, and NaN would count
 * as a zero it is not.
 */
export function histogram(data: TypedArray, bins = 256): Histogram {
  const counts = new Uint32Array(bins);
  const n = data.length;
  if (n === 0) return { counts, min: 0, max: 0 };

  let min = Infinity;
  let max = -Infinity;
  let finite = 0;
  for (let i = 0; i < n; i++) {
    const v = data[i];
    if (!Number.isFinite(v)) continue;
    finite++;
    if (v < min) min = v;
    if (v > max) max = v;
  }
  if (finite === 0) return { counts, min: 0, max: 0 };

  if (max === min) {
    counts[0] = finite;
    return { counts, min, max };
  }

  const scale = bins / (max - min);
  for (let i = 0; i < n; i++) {
    const v = data[i];
    if (!Number.isFinite(v)) continue;
    let b = ((v - min) * scale) | 0;
    if (b < 0) b = 0;
    else if (b >= bins) b = bins - 1;
    counts[b]++;
  }
  return { counts, min, max };
}

/**
 * Percentiles of `data` (fractions in 0..1), computed on a strided sample of at
 * most `maxSamples` values — at 512^2 that is the whole frame, and it keeps the
 * sort cheap if 2k frames ever show up.
 *
 * Two guards against aliasing on periodic specimens. The stride is forced odd,
 * so it stays coprime with the power-of-two row lengths detectors produce — an
 * even stride of 16 on a 2048-wide frame would sample the same 128 columns
 * forever. `phase` then shifts where that walk starts, so consecutive frames do
 * not all sample the same pixels. Non-finite values are dropped rather than
 * counted as zero.
 */
export function percentiles(
  data: TypedArray,
  fractions: number[],
  maxSamples = 262144,
  phase = 0,
): number[] {
  const n = data.length;
  if (n === 0) return fractions.map(() => 0);

  let stride = Math.max(1, Math.ceil(n / maxSamples));
  if (stride > 1 && stride % 2 === 0) stride += 1;
  const count = Math.ceil(n / stride);
  const start = stride === 1 ? 0 : (((phase | 0) % stride) + stride) % stride;
  const sample = new Float64Array(count);
  let k = 0;
  for (let i = start; i < n; i += stride) {
    const v = data[i];
    if (Number.isFinite(v)) sample[k++] = v;
  }
  if (k === 0) return fractions.map(() => 0);
  const view = k === count ? sample : sample.subarray(0, k);
  view.sort();

  return fractions.map((f) => {
    const pos = Math.min(view.length - 1, Math.max(0, Math.round(f * (view.length - 1))));
    return view[pos];
  });
}
