import { useEffect, useRef, type CSSProperties } from 'react';
import type { Frame } from '../../store';
import { renderFrame } from '../../viewport/render';
import { frameKey, maybeAutoWindow, useWindowing, windowStore } from '../../windowStore';

/** Pixel index into an axis of `length`, never one past its end. */
function clamp(value: number, length: number): number {
  return Math.min(length - 1, Math.max(0, value));
}

export interface SurveyPoint {
  id: number;
  x: number;
  y: number;
  manual: boolean;
}

export interface SurveyPickerProps {
  frame: Frame | null;
  points: SurveyPoint[];
  caption: string;
  hint: string;
  picking: boolean;
  onAdd?: (x: number, y: number) => void;
  onRemove?: (id: number) => void;
  empty: string;
}

export function SurveyPicker({
  frame,
  points,
  caption,
  hint,
  picking,
  onAdd,
  onRemove,
  empty,
}: SurveyPickerProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const windowing = useWindowing();

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !frame) return;
    maybeAutoWindow(frame.data, frameKey(frame.meta));
    const [h, w] = frame.meta.shape;
    renderFrame(canvas, frame.data, w, h, windowStore.get());
  }, [frame, windowing]);

  if (frame === null) {
    return (
      <div className="roi-picker roi-picker--empty">
        <p className="roi-picker__empty">{empty}</p>
      </div>
    );
  }

  const [rows, cols] = frame.meta.shape;

  return (
    <div className="roi-picker">
      <div className="roi-picker__box">
        <div
          className="roi-picker__stage"
          style={{ '--roi-aspect': String(cols / rows) } as CSSProperties}
          data-picking={picking}
          onClick={(ev) => {
            if (!picking || !onAdd) return;
            if (ev.target !== ev.currentTarget) return;
            const rect = ev.currentTarget.getBoundingClientRect();
            if (rect.width <= 0 || rect.height <= 0) return;
            const x = ((ev.clientX - rect.left) / rect.width) * cols;
            const y = ((ev.clientY - rect.top) / rect.height) * rows;
            // A click in the last half pixel rounds up to `cols`, which is one
            // past the last column of the array the study indexes with it.
            onAdd(clamp(Math.round(x), cols), clamp(Math.round(y), rows));
          }}
        >
          <canvas ref={canvasRef} className="roi-picker__canvas" />
          <span className="roi-picker__caption mono">{caption}</span>
          {points.map((p, i) => (
            <button
              key={p.id}
              type="button"
              className="roi-picker__marker"
              data-manual={p.manual}
              style={{ left: `${(p.x / cols) * 100}%`, top: `${(p.y / rows) * 100}%` }}
              title={
                onRemove
                  ? `R${i + 1} at ${Math.round(p.x)}, ${Math.round(p.y)} — click to drop it`
                  : `R${i + 1} at ${Math.round(p.x)}, ${Math.round(p.y)}`
              }
              disabled={!onRemove}
              onClick={() => onRemove?.(p.id)}
            >
              R{i + 1}
            </button>
          ))}
        </div>
      </div>
      <p className="roi-picker__hint">{hint}</p>
    </div>
  );
}
