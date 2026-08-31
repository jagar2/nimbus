import { useEffect, useId, useRef, type ReactNode, type RefObject } from 'react';
import { setModalOpen } from '../keyboard';

export interface ConfirmModalProps {
  title: string;
  children: ReactNode;
  cancelLabel: string;
  confirmLabel: string;
  confirmClass?: string;
  busy?: boolean;
  fallbackFocus?: RefObject<HTMLElement | null>;
  onCancel: () => void;
  onConfirm: () => void;
}

export default function ConfirmModal({
  title,
  children,
  cancelLabel,
  confirmLabel,
  confirmClass = 'btn btn--danger btn--danger-solid btn--md',
  busy = false,
  fallbackFocus,
  onCancel,
  onConfirm,
}: ConfirmModalProps) {
  const dialog = useRef<HTMLDivElement | null>(null);
  const cancel = useRef<HTMLButtonElement | null>(null);
  const fallback = useRef(fallbackFocus);
  fallback.current = fallbackFocus;
  const titleId = useId();

  useEffect(() => {
    setModalOpen(true);
    const restore = document.activeElement as HTMLElement | null;
    cancel.current?.focus();
    return () => {
      setModalOpen(false);
      if (restore?.isConnected) restore.focus?.();
      const landed = document.activeElement;
      if (landed === null || landed === document.body) {
        fallback.current?.current?.focus?.();
      }
    };
  }, []);

  function onKeyDown(ev: React.KeyboardEvent): void {
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      onCancel();
      return;
    }
    // Tab is trapped inside the dialog: if focus escaped the scrim, the
    // operator could drive the scope through a decision they haven't made.
    if (ev.key !== 'Tab') return;
    const root = dialog.current;
    if (!root) return;
    const items = Array.from(
      root.querySelectorAll<HTMLElement>('button:not([disabled]), [tabindex]:not([tabindex="-1"])'),
    );
    if (items.length === 0) return;
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    const outside = !root.contains(active);
    if (ev.shiftKey && (active === first || outside)) {
      ev.preventDefault();
      last.focus();
    } else if (!ev.shiftKey && (active === last || outside)) {
      ev.preventDefault();
      first.focus();
    }
  }

  return (
    <div className="scrim" role="presentation" onClick={onCancel} onKeyDown={onKeyDown}>
      <div
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        ref={dialog}
        onClick={(ev) => ev.stopPropagation()}
      >
        <h2 className="modal__title" id={titleId}>
          {title}
        </h2>
        {children}
        <div className="modal__actions">
          <button type="button" className="btn btn--ghost btn--md" ref={cancel} onClick={onCancel}>
            {cancelLabel}
          </button>
          <button type="button" className={confirmClass} disabled={busy} onClick={onConfirm}>
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
