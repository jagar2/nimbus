import { SHORTCUTS, setShortcutOverlay, useShortcutOverlay } from './keyboard';

/** The `?` list. A glass cluster over the console, dismissed with Esc or a click. */
export default function ShortcutOverlay() {
  const open = useShortcutOverlay();
  if (!open) return null;

  return (
    <div
      className="scrim"
      role="presentation"
      onClick={() => setShortcutOverlay(false)}
    >
      <div
        className="glass"
        role="dialog"
        aria-modal="true"
        aria-label="Keyboard shortcuts"
        onClick={(ev) => ev.stopPropagation()}
      >
        <span className="panel-eyebrow">Keyboard</span>
        <dl className="shortcuts">
          {SHORTCUTS.map((s) => (
            <div className="shortcut" key={s.keys}>
              <dt>
                <kbd>{s.keys}</kbd>
              </dt>
              <dd>{s.what}</dd>
            </div>
          ))}
        </dl>
        <p className="glass-note">
          Driving keys work only while you hold the pen in this tab and the frame is not stale;
          acquiring and pausing need the pen but not a fresh frame. Held keys step at most five times a
          second, and pause while commands are still in flight. This list absorbs the keyboard
          while it is open.
        </p>
      </div>
    </div>
  );
}
