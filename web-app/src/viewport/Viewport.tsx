import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties, PointerEvent as ReactPointerEvent } from 'react';
import { useAppState } from '../store';
import type { Frame } from '../store';
import { frameKey, maybeAutoWindow, useWindowing, windowStore } from '../windowStore';
import type { Windowing } from '../windowStore';
import { renderFrame } from './render';
import { scaleBar } from './scalebar';
import { formatAge, useFrameAge } from './staleness';
import './Viewport.css';

const ZOOM_MIN = 0.25;
const ZOOM_MAX = 16;
const PIXELATED_ABOVE = 4;
const MINUS = '−';

interface View {
  zoom: number;
  panX: number;
  panY: number;
}

const FIT: View = { zoom: 1, panX: 0, panY: 0 };

function fixed(value: number, digits: number): string {
  return value.toFixed(digits).replace('-', MINUS);
}

function signed(value: number, digits: number): string {
  const text = Math.abs(value).toFixed(digits);
  return `${value < 0 ? MINUS : '+'}${text}`;
}

function wallClock(ts: number): string {
  if (!Number.isFinite(ts)) return '--:--:--';
  const d = new Date(ts * 1000);
  const pad = (n: number) => n.toString().padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/** "live polling · dwell 4 µs" — what produced this frame, in the operator's words. */
function acquisitionContext(frame: Frame): string {
  const { title, source, dwellUs } = frame.meta;
  let base = title;
  if (!base) base = source === 'live_view' ? 'live polling' : `${source} frames`;
  if (dwellUs != null) {
    const dwell = dwellUs >= 10 ? dwellUs.toFixed(0) : dwellUs.toFixed(1).replace(/\.0$/, '');
    return `${base} · dwell ${dwell} µs`;
  }
  return base;
}

export default function Viewport() {
  const { frame, stage } = useAppState();
  const windowing = useWindowing();
  const { ageSec, level } = useFrameAge();

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const squareRef = useRef<HTMLDivElement | null>(null);

  const [view, setView] = useState<View>(FIT);
  const [dragging, setDragging] = useState(false);
  const [boxWidth, setBoxWidth] = useState(0);
  const dragRef = useRef<{ x: number; y: number; panX: number; panY: number } | null>(null);
  const viewRef = useRef(view);
  viewRef.current = view;

  // Painted signature, so a windowing change that produced no actual change
  // (auto-window landing on the same values) does not repaint.
  const paintedRef = useRef<{ frame: Frame; win: Windowing } | null>(null);

  useEffect(() => {
    if (!frame) {
      paintedRef.current = null;
      return;
    }
    maybeAutoWindow(frame.data, frameKey(frame.meta));
    const canvas = canvasRef.current;
    if (!canvas) return;
    const win = windowStore.get();
    const painted = paintedRef.current;
    if (painted && painted.frame === frame && painted.win === win) return;
    const [h, w] = frame.meta.shape;
    renderFrame(canvas, frame.data, w, h, win);
    paintedRef.current = { frame, win };
  }, [frame, windowing]);

  // Track the on-screen size of the image box so the scale bar is honest.
  useLayoutEffect(() => {
    const el = squareRef.current;
    if (!el) {
      setBoxWidth(0);
      return;
    }
    const measure = () => setBoxWidth(el.getBoundingClientRect().width);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [frame != null]);

  // Wheel zoom needs a non-passive listener to suppress page scroll.
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const square = squareRef.current;
      if (!square) return;
      const rect = square.getBoundingClientRect();
      const mx = e.clientX - (rect.left + rect.width / 2);
      const my = e.clientY - (rect.top + rect.height / 2);
      const current = viewRef.current;
      const factor = Math.exp(-e.deltaY * 0.0015);
      const zoom = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, current.zoom * factor));
      if (zoom === current.zoom) return;
      const ratio = zoom / current.zoom;
      setView({
        zoom,
        panX: mx - (mx - current.panX) * ratio,
        panY: my - (my - current.panY) * ratio,
      });
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [frame != null]);

  const onPointerDown = useCallback((e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    const current = viewRef.current;
    dragRef.current = { x: e.clientX, y: e.clientY, panX: current.panX, panY: current.panY };
    e.currentTarget.setPointerCapture(e.pointerId);
    setDragging(true);
  }, []);

  const onPointerMove = useCallback((e: ReactPointerEvent<HTMLDivElement>) => {
    const start = dragRef.current;
    if (!start) return;
    setView((v) => ({
      ...v,
      panX: start.panX + (e.clientX - start.x),
      panY: start.panY + (e.clientY - start.y),
    }));
  }, []);

  const endDrag = useCallback((e: ReactPointerEvent<HTMLDivElement>) => {
    if (!dragRef.current) return;
    dragRef.current = null;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
    setDragging(false);
  }, []);

  // Losing the capture (browser gesture, device removal) never fires pointerup,
  // so without this the stage would stay stuck in grabbing mode.
  const onLostCapture = useCallback(() => {
    if (!dragRef.current) return;
    dragRef.current = null;
    setDragging(false);
  }, []);

  const onDoubleClick = useCallback(() => setView(FIT), []);

  const bar = useMemo(() => {
    if (!frame || boxWidth <= 0) return null;
    const { pixelSizeM, shape } = frame.meta;
    if (!pixelSizeM || !isFinite(pixelSizeM) || pixelSizeM <= 0) return null;
    const result = scaleBar(pixelSizeM, boxWidth, view.zoom, shape[1]);
    return result.lengthPx > 0 ? result : null;
  }, [frame, boxWidth, view.zoom]);

  if (!frame) {
    return (
      <section className="vp">
        <header className="vp-head">
          <span className="vp-detector">HAADF</span>
          <span className="vp-context">no frames yet</span>
          <span className="vp-spacer" />
        </header>
        <div className="vp-stage">
          <p className="vp-empty">
            waiting for the first frame — start a publisher in the kernel
          </p>
        </div>
      </section>
    );
  }

  const meta = frame.meta;
  const [height, width] = meta.shape;
  const pixelated = view.zoom > PIXELATED_ABOVE;
  // The letterbox follows the detector, not the panel: a 1024x512 scan is wide,
  // and squaring it would stretch every feature two-to-one vertically.
  const aspect = height > 0 && width > 0 ? width / height : 1;

  const zoomText =
    view.zoom === 1
      ? '1.0× · scroll to zoom'
      : `${view.zoom.toFixed(1)}× · ${width === height ? `${width}²` : `${width}×${height}`} source`;

  return (
    <section className="vp">
      <header className="vp-head">
        <span className="vp-detector">HAADF</span>
        <span className="vp-context">{acquisitionContext(frame)}</span>
        <span className="vp-spacer" />
        {ageSec != null && level != null && (
          <span className="vp-agechip" data-level={level}>
            <span className="vp-dot" />
            {formatAge(ageSec)}
          </span>
        )}
        <span className="vp-frameid">
          #{meta.frameId} · {wallClock(meta.ts)}
        </span>
      </header>

      <div
        ref={stageRef}
        className="vp-stage vp-grab"
        data-dragging={dragging ? 'true' : 'false'}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onLostPointerCapture={onLostCapture}
        onDoubleClick={onDoubleClick}
      >
        <div
          ref={squareRef}
          className="vp-square"
          style={{ '--vp-aspect': String(aspect) } as CSSProperties}
        >
          <div
            className="vp-pan"
            data-level={level ?? 'fresh'}
            style={{
              transform: `translate(${view.panX}px, ${view.panY}px) scale(${view.zoom})`,
            }}
          >
            <canvas ref={canvasRef} className="vp-canvas" data-pixelated={String(pixelated)} />
          </div>

          <div className="vp-ring" data-level={level ?? 'fresh'} />

          <div className="vp-overlay vp-tl">
            <div className="vp-magline">
              {meta.magKx != null ? (
                <>
                  <span className="vp-mag">{`${meta.magKx.toFixed(0)} kx`}</span>
                  <span className="vp-unconf">unconfirmed</span>
                </>
              ) : (
                <span className="vp-nomag">mag unknown</span>
              )}
            </div>
            <div className="vp-sub">
              {width} × {height}
              {meta.dwellUs != null ? ` · dwell ${meta.dwellUs} µs` : ''}
            </div>
            {stage && (
              <div className="vp-stageline">
                {`x ${fixed(stage.x * 1e6, 3)}  y ${fixed(stage.y * 1e6, 3)}  ` +
                  `z ${fixed(stage.z * 1e6, 3)}  α ${signed((stage.alpha * 180) / Math.PI, 1)}°`}
              </div>
            )}
          </div>

          {bar && (
            <div className="vp-overlay vp-bl">
              <div className="vp-bar" style={{ width: `${Math.round(bar.lengthPx)}px` }} />
              <div className="vp-barlabel">{bar.label}</div>
            </div>
          )}

          <div className="vp-overlay vp-br">{zoomText}</div>

          {level === 'aging' && (
            <div className="vp-aging-badge">AGING — LOOK BEFORE YOU CLICK</div>
          )}

        </div>

        {level === 'stale' && ageSec != null && (
          <div className="vp-stale-banner">
            <span className="vp-stale-word">STALE</span>
            <span className="vp-stale-text">
              no frame for <code>{Number.isFinite(ageSec) ? `${Math.round(ageSec)} s` : 'an unknown time'}</code> —
              this is not what the microscope is looking at now
            </span>
            <span className="vp-stale-id">frame #{meta.frameId.toLocaleString('en-US')}</span>
          </div>
        )}
      </div>
    </section>
  );
}
