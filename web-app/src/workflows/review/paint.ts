import { getLut } from '../../viewport/colormaps';
import type { Rgb } from './hues';
import type { FlatArray } from './types';

export interface MixLayer {
  element: string;
  rgb: Rgb;
  data: number[];
  max: number;
}

const GROUND: Rgb = [10, 16, 22];

function dims(shape: number[]): [number, number] {
  const rows = shape[0] ?? 0;
  const cols = shape[1] ?? 0;
  return [rows, cols];
}

export type MapScale = 'smooth' | 'blocky';

export interface MapCompose {
  shape: number[];
  layers: MixLayer[];
  base: FlatArray | null;
  baseWeight: number;
  total: boolean;
  scale: MapScale;
  haadf: ImageBitmap | null;
}

const EXTENT_TARGET = 512;
const EXTENT_MAX_FACTOR = 64;

export function mapExtent(shape: number[]): [number, number] {
  const [rows, cols] = dims(shape);
  if (rows <= 0 || cols <= 0) return [0, 0];
  const longest = Math.max(rows, cols);
  const factor = Math.max(1, Math.min(EXTENT_MAX_FACTOR, Math.ceil(EXTENT_TARGET / longest)));
  return [rows * factor, cols * factor];
}

interface Taps {
  lo: Int32Array;
  hi: Int32Array;
  frac: Float32Array;
}

function taps(source: number, target: number, smooth: boolean): Taps {
  const lo = new Int32Array(target);
  const hi = new Int32Array(target);
  const frac = new Float32Array(target);
  const step = source / target;
  const last = source - 1;
  for (let i = 0; i < target; i++) {
    const at = (i + 0.5) * step - 0.5;
    if (!smooth) {
      const nearest = Math.max(0, Math.min(last, Math.round(at)));
      lo[i] = nearest;
      hi[i] = nearest;
      frac[i] = 0;
      continue;
    }
    const floor = Math.floor(at);
    const t = at - floor;
    lo[i] = Math.max(0, Math.min(last, floor));
    hi[i] = Math.max(0, Math.min(last, floor + 1));
    frac[i] = t < 0 ? 0 : t > 1 ? 1 : t;
  }
  return { lo, hi, frac };
}

function finite(value: number): number {
  return Number.isFinite(value) ? value : 0;
}

function bilinear(
  data: number[],
  cols: number,
  x0: number,
  x1: number,
  tx: number,
  y0: number,
  y1: number,
  ty: number,
): number {
  const top = y0 * cols;
  const bottom = y1 * cols;
  const a = finite(data[top + x0]);
  const b = finite(data[top + x1]);
  const c = finite(data[bottom + x0]);
  const d = finite(data[bottom + x1]);
  const upper = a + (b - a) * tx;
  const lower = c + (d - c) * tx;
  return upper + (lower - upper) * ty;
}

export function paintMapScaled(canvas: HTMLCanvasElement, spec: MapCompose): boolean {
  const [rows, cols] = dims(spec.shape);
  if (rows <= 0 || cols <= 0) return false;
  const ctx = canvas.getContext('2d');
  if (ctx === null) return false;
  const haadf = spec.total ? null : spec.haadf;
  const [height, width] =
    haadf === null ? mapExtent(spec.shape) : [haadf.height, haadf.width];
  if (height <= 0 || width <= 0) return false;
  canvas.width = width;
  canvas.height = height;

  const n = rows * cols;
  const smooth = spec.scale === 'smooth';
  const across = taps(cols, width, smooth);
  const down = taps(rows, height, smooth);
  const base = spec.base !== null && spec.base.data.length === n ? spec.base : null;
  const baseLo = base?.min ?? 0;
  const baseHi = base?.max ?? 1;
  const baseSpan = baseHi > baseLo ? baseHi - baseLo : 1;
  const layers = spec.layers.filter((layer) => layer.data.length === n);
  const lut = getLut('grayscale');
  let img: ImageData;
  if (haadf === null) {
    img = ctx.createImageData(width, height);
  } else {
    ctx.clearRect(0, 0, width, height);
    ctx.drawImage(haadf, 0, 0);
    img = ctx.getImageData(0, 0, width, height);
  }

  let out = 0;
  for (let y = 0; y < height; y++) {
    const y0 = down.lo[y];
    const y1 = down.hi[y];
    const ty = down.frac[y];
    for (let x = 0; x < width; x++) {
      const x0 = across.lo[x];
      const x1 = across.hi[x];
      const tx = across.frac[x];
      if (spec.total) {
        const value = base === null ? 0 : bilinear(base.data, cols, x0, x1, tx, y0, y1, ty);
        const t = Math.max(0, Math.min(1, (value - baseLo) / baseSpan));
        const idx = Math.round(t * 255) * 3;
        img.data[out] = lut[idx];
        img.data[out + 1] = lut[idx + 1];
        img.data[out + 2] = lut[idx + 2];
        img.data[out + 3] = 255;
        out += 4;
        continue;
      }
      let r = GROUND[0];
      let g = GROUND[1];
      let b = GROUND[2];
      if (haadf !== null) {
        const grey = img.data[out] * spec.baseWeight;
        r += grey;
        g += grey;
        b += grey;
      } else if (base !== null && spec.baseWeight > 0) {
        const value = bilinear(base.data, cols, x0, x1, tx, y0, y1, ty);
        const t = Math.max(0, Math.min(1, (value - baseLo) / baseSpan));
        const grey = t * 255 * spec.baseWeight;
        r += grey;
        g += grey;
        b += grey;
      }
      for (const layer of layers) {
        const value = bilinear(layer.data, cols, x0, x1, tx, y0, y1, ty);
        if (value <= 0) continue;
        const t = Math.max(0, Math.min(1, value / (layer.max > 0 ? layer.max : 1)));
        r += layer.rgb[0] * t;
        g += layer.rgb[1] * t;
        b += layer.rgb[2] * t;
      }
      img.data[out] = r > 255 ? 255 : r;
      img.data[out + 1] = g > 255 ? 255 : g;
      img.data[out + 2] = b > 255 ? 255 : b;
      img.data[out + 3] = 255;
      out += 4;
    }
  }
  ctx.putImageData(img, 0, 0);
  return true;
}

export function paintThumb(canvas: HTMLCanvasElement, flat: FlatArray, rgb: Rgb): boolean {
  const [rows, cols] = dims(flat.shape);
  if (rows <= 0 || cols <= 0) return false;
  const ctx = canvas.getContext('2d');
  if (ctx === null) return false;
  canvas.width = cols;
  canvas.height = rows;
  const hi = flat.max ?? 1;
  const span = hi > 0 ? hi : 1;
  const img = ctx.createImageData(cols, rows);
  for (let i = 0; i < rows * cols; i++) {
    const value = flat.data[i];
    const t = Number.isFinite(value) && value > 0 ? Math.min(1, value / span) : 0;
    img.data[i * 4] = GROUND[0] + rgb[0] * t;
    img.data[i * 4 + 1] = GROUND[1] + rgb[1] * t;
    img.data[i * 4 + 2] = GROUND[2] + rgb[2] * t;
    img.data[i * 4 + 3] = 255;
  }
  ctx.putImageData(img, 0, 0);
  return true;
}

export interface SpectrumBand {
  element: string;
  rgb: Rgb;
  lo: number;
  hi: number;
}

export function paintSpectrum(
  canvas: HTMLCanvasElement,
  energies: number[] | null,
  counts: number[],
  bands: SpectrumBand[],
): boolean {
  const ctx = canvas.getContext('2d');
  if (ctx === null || counts.length === 0) return false;
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(canvas.clientWidth * dpr));
  const h = Math.max(1, Math.round(canvas.clientHeight * dpr));
  if (w <= 1 || h <= 1) return false;
  canvas.width = w;
  canvas.height = h;

  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = '#0a1016';
  ctx.fillRect(0, 0, w, h);

  const eLo = energies !== null && energies.length > 0 ? energies[0] : 0;
  const eHi =
    energies !== null && energies.length > 0 ? energies[energies.length - 1] : counts.length - 1;
  const eSpan = eHi > eLo ? eHi - eLo : 1;

  let peak = 0;
  for (const value of counts) if (Number.isFinite(value) && value > peak) peak = value;
  if (peak <= 0) peak = 1;

  const xOf = (i: number): number => {
    const energy = energies !== null && i < energies.length ? energies[i] : eLo + (i / counts.length) * eSpan;
    return ((energy - eLo) / eSpan) * w;
  };

  for (const band of bands) {
    const x0 = ((band.lo - eLo) / eSpan) * w;
    const x1 = ((band.hi - eLo) / eSpan) * w;
    if (!Number.isFinite(x0) || !Number.isFinite(x1)) continue;
    ctx.fillStyle = `rgba(${band.rgb[0]}, ${band.rgb[1]}, ${band.rgb[2]}, 0.22)`;
    ctx.fillRect(Math.min(x0, x1), 0, Math.max(1, Math.abs(x1 - x0)), h);
    ctx.fillStyle = `rgba(${band.rgb[0]}, ${band.rgb[1]}, ${band.rgb[2]}, 0.7)`;
    ctx.fillRect(Math.min(x0, x1), 0, 1, h);
    ctx.fillRect(Math.max(x0, x1) - 1, 0, 1, h);
  }

  ctx.beginPath();
  for (let i = 0; i < counts.length; i++) {
    const value = counts[i];
    const y = h - (Number.isFinite(value) ? Math.max(0, value) / peak : 0) * (h - 2) - 1;
    const x = xOf(i);
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  }
  ctx.strokeStyle = 'rgba(220, 232, 244, 0.9)';
  ctx.lineWidth = Math.max(1, dpr);
  ctx.stroke();
  return true;
}
