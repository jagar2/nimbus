"""Kernel-side relay loop: publish frames, pull commands, drive the scope.

``attend()`` is ``mirror()`` with a return path. Same single thread, same one
frame at a time, but between frames it asks the companion whether the browser
has queued anything and, if so, executes it here — in the kernel, on the thread
that already owns the microscope's REQ socket.

That last point is the whole design. The ZMQ transport to the microscope server
enforces strict send/recv alternation, and COM on the scope PC is not
re-entrant; a command executed from the companion's event loop, or from a
background thread, would interleave with an acquisition and corrupt the REQ/REP
state machine on hardware nobody can power-cycle remotely. So the companion
never touches the scope: it holds a queue, and this loop drains it between
frames. The cost is latency (up to one frame time plus ``poll_wait``), which is
the right trade for a live view of a microscope.

Failure rules, all of them deliberate:

* **The companion is optional.** Every HTTP call is best-effort with a short
  timeout and swallows *all* errors: connection refused, timeout, garbage JSON,
  wrong status. A companion that was never started, or that died mid-session,
  must degrade this loop into plain ``mirror()`` behaviour, not stop a
  tilt series.
* **A failing command is not a failing loop.** Microscope exceptions during
  command execution are caught per command and reported back as
  ``status: 'error'`` with the message, so the operator sees it in the browser
  and the loop keeps acquiring. Acquisition failures are *not* caught — those
  mean the scope or the server is broken and the notebook should say so. The
  one exception is ``InstrumentBusyError``: another process holding the run
  lock is a state to wait out, not a breakage, so the loop pauses, says who
  holds the instrument, and retries at the paused cadence. A busy *command*
  is reported as ``status: 'rejected'`` rather than ``'error'`` — nothing
  went wrong; someone else has the instrument.
* **KeyboardInterrupt always wins.** It is never converted into a command
  error; it propagates out of ``attend()`` after the loop has published
  ``beam_on: false`` and said goodbye.

See ``CONTRACT2.md`` for the wire shapes; they are frozen.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Optional

import numpy as np

from ..microscopes.capabilities import (
    EDSMapper,
    EDSSpectrometer,
    STEMImager,
    Tiltable,
)
from ..microscopes.geometry import pixel_to_beam_position_m
from ..microscopes.tfs.transport import InstrumentBusyError
from .control import (
    DEFAULT_BLOB_MAX_SIGMA,
    DEFAULT_BLOB_MIN_SIGMA,
    DEFAULT_BLOB_THRESHOLD,
    MAX_STUDY_POINTS,
    is_number,
    normalize_roi,
    scan_shape_for,
    teach_alphas_deg,
    tilt_alphas_deg,
    validate_params,
)
from .publisher import DEFAULT_ADDRESS, CompanionView
from .tokens import KERNEL_TOKEN_HEADER, read_kernel_token

DEFAULT_HTTP = "http://127.0.0.1:8641"

# Short by design: this budget is spent inside a microscope loop, and a slow
# companion must cost a frame, not a series.
HTTP_TIMEOUT = 2.0

# Most bytes read from one companion response. The only large thing on this
# wire is a batch of command rows, which are text and bounded at both ends;
# anything at this size is a wrong server, a proxy error page or something
# hostile, and reading it into a kernel's memory is not a service to anyone.
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

log = logging.getLogger("nimbus.companion.attend")

# Magnification is a COM round-trip through the server, so it is refreshed
# every Nth frame rather than every frame. Unlike the ``mag_kx`` a caller
# passes in — which is only ever "what I last set" — this is a real readback.
MAG_REFRESH_EVERY = 10

# How often the capability set is re-announced on the state channel.
#
# ``hello`` carries it, but ZMQ PUB drops everything published before a
# subscriber's handshake completes, so the ``hello`` of a kernel starting
# against a running companion is *routinely* lost — and the browser then spends
# the whole session with a greyed-out beam blanker on a scope that has one.
# Re-announcing costs a few hundred bytes every thirtieth frame and closes that
# hole, along with the other one it shares: a companion restarted underneath a
# live loop starts with no capabilities at all.
CAPABILITY_REFRESH_EVERY = 30

# How long one iteration of the *paused* loop takes. With acquisition switched
# off there is nothing to pace the loop, so stage and dose go out at roughly
# this cadence and the relay keeps draining commands at the same rate. One
# second is fast enough that a resume feels immediate and slow enough that a
# paused view costs the scope PC nothing.
PAUSED_PERIOD = 1.0

# ``Illumination.Shift`` units are metres to within a few percent (measured at
# 105 nm per 1e-7 units on the Themis), so beam-shift deltas cross the wire in
# metres and are passed through unscaled. Revisit if a calibration lands.
BEAM_SHIFT_UNITS_PER_M = 1.0

_BUSY_HOLDER = re.compile(r"(?:in use|held) by '([^']+)'")

NOT_ARCHIVED_REASON = (
    "not archived — attend() was started without a sample_id"
)

# EDS refuses outright where acquire_frame merely degrades: a spectrum or
# map with no sample identity is exactly the unarchived orphan the runs
# machinery exists to prevent, and minutes of dose deserve a record.
EDS_NEEDS_SAMPLE_ID_REASON = (
    "refused — attend() was started without a sample_id, and an EDS study is "
    "archived by definition"
)

# Pixel coordinates mean nothing without the frame they were clicked on —
# its shape, pixel size and rotation are the conversion to metres.
NO_FRAME_REASON = (
    "no frame to aim at — the live view has not published one yet"
)

# Taken verbatim from the experiments' own defaults. 50 s of beam on one
# spot is a real dose commitment for one click — the browser shows the
# dwell before arming, and the operator owns the number.
DEFAULT_POINT_EDS_DWELL_S = 50.0
DEFAULT_MAP_EDS_DWELL_S = 1.0

BLOB_DETECTION_FEATURE = "Blob detection"

BLOB_ANALYSIS_ABSENT_REASON = (
    "refused — blob detection needs the optional 'analysis' dependencies "
    "(opencv, scikit-image, scipy), which are not installed on this kernel. "
    "Install them with: pip install 'nimbus[analysis]'"
)

BLOB_NUM_SIGMA = 10
BLOB_OVERLAP = 0.5

MAX_BLOBS = MAX_STUDY_POINTS

STUDY_NEEDS_POINTS_REASON = (
    "refused — a point study needs at least one confirmed point"
)

TILT_SERIES_NEEDS_SAMPLE_ID_REASON = (
    "refused — attend() was started without a sample_id, and a tilt series is "
    "archived by definition"
)

TEACH_PASS_NEEDS_SAMPLE_ID_REASON = (
    "refused — attend() was started without a sample_id, and a teach pass is "
    "archived by definition"
)

NO_TEACH_MODEL_REASON = "no teach model — run a teach pass first"

TEACH_MAG_TOLERANCE = 0.1

TEACH_SETTLE_S = 2.0
TEACH_FRAME_S = 4.0
TEACH_AUTOFOCUS_S = 20.0

WORKFLOW_RUNNING_REASON = "a tilt series is running — abort it first"

NO_WORKFLOW_REASON = "no workflow is running"

#: Floor between mid-row progress publications during an EDS map. Row
#: boundaries always publish; inside a long row this keeps the publisher
#: audible (well under the 15 s companion timeout) without flooding the state
#: topic at short dwells.
PROGRESS_MIN_INTERVAL = 2.0


class KernelRelay:
    """The HTTP half of the relay: poll for commands, report results.

    Stdlib ``urllib`` only — this runs in whatever kernel the scope PC has, and
    the companion is not worth a dependency. Injectable so the loop can be
    tested without a server (see ``tests/test_companion_relay.py``).

    Every method is silent on failure: no exception escapes, and nothing is
    logged per call. The browser already shows ``kernel: detached`` when this
    loop stops reaching the companion, which is the signal that matters.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_HTTP,
        timeout: float = HTTP_TIMEOUT,
        kernel_id: Optional[str] = None,
        token: Optional[str] = None,
    ):
        self.base_url = str(base_url).rstrip("/")
        self.timeout = float(timeout)
        self.kernel_id = kernel_id
        self.token = token
        self.failures = 0
        # Set once the companion has told us a newer relay loop has taken over.
        # Sticky: nothing this loop does afterwards can win the relay back, and
        # a flapping flag would mean commands executed by two kernels at once.
        self.displaced = False

    def poll(self, wait: float = 0.0) -> list[dict[str, Any]]:
        """Return the commands the companion has queued, marked executing.

        ``wait`` is the companion's long-poll budget; the socket timeout is
        that plus :attr:`timeout`, so a held-open request is not mistaken for
        a dead companion.
        """
        try:
            wait = max(0.0, float(wait))
        except (TypeError, ValueError):
            wait = 0.0
        query: dict[str, str] = {"wait": f"{wait:g}"}
        if self.kernel_id:
            query["kernel_id"] = self.kernel_id
        payload = self._request(
            "/api/kernel/commands", query=query, timeout=self.timeout + wait
        )
        if not isinstance(payload, dict):
            return []
        if payload.get("displaced"):
            self.displaced = True
            return []
        commands = payload.get("commands")
        if not isinstance(commands, list):
            return []
        return [row for row in commands if isinstance(row, dict)]

    def report(
        self,
        cmd_id: str,
        status: str,
        ms: Optional[float] = None,
        reason: Optional[str] = None,
    ) -> None:
        """Tell the companion how a command ended.

        Retried once, on a fresh connection, and then given up on. A result is
        the only thing on this wire the operator cannot reconstruct — a lost
        one leaves a row spinning in the browser over a move that has already
        happened — and one retry covers the common loss (a companion restarted
        between the poll and the report, a connection reaped mid-idle) without
        turning a dead companion into a stall inside the acquire loop.
        """
        body: dict[str, Any] = {"id": cmd_id, "status": status}
        if ms is not None:
            try:
                body["ms"] = float(ms)
            except (TypeError, ValueError):
                pass
        if reason:
            body["reason"] = str(reason)[:500]
        if self.kernel_id:
            body["kernel_id"] = self.kernel_id
        for attempt in (0, 1):
            payload = self._request(
                "/api/kernel/result", body=body, timeout=self.timeout
            )
            if payload is not None:
                return
            if attempt == 0:
                # No sleep: the loop owes the sample its next frame, and a
                # companion that refused a connection once will refuse it again
                # in a microsecond or accept it now.
                continue

    # -- transport ---------------------------------------------------------

    def _request(
        self,
        path: str,
        body: Optional[dict[str, Any]] = None,
        query: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        """One JSON round trip, or ``None``. Never raises anything but
        ``KeyboardInterrupt``.

        *Everything* is inside the guard, request construction included: a
        non-finite ``wait``, a base URL the operator typed wrong, a body with a
        numpy scalar in it — each of those raises before a socket is ever
        opened, and none of them may reach the acquire loop.

        The wall-clock bound is the socket timeout, which applies per read
        rather than to the whole response. A companion that trickled bytes
        forever could therefore hold this call open; the size cap below is what
        actually bounds that case, and both together are as far as stdlib
        ``urllib`` goes without a thread.
        """
        try:
            url = self.base_url + path
            if query:
                url = f"{url}?{urllib.parse.urlencode(query)}"
            data = None
            headers = {"Accept": "application/json"}
            if self.token:
                headers[KERNEL_TOKEN_HEADER] = self.token
            if body is not None:
                data = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(
                url, data=data, headers=headers,
                method="POST" if data is not None else "GET",
            )
            with urllib.request.urlopen(
                req, timeout=self.timeout if timeout is None else timeout
            ) as resp:
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                self.failures += 1
                return None
            return json.loads(raw.decode("utf-8"))
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:  # noqa: BLE001 — a dead companion is not an error here
            self.failures += 1
            return None


def probe_capabilities(microscope: Any) -> dict[str, bool]:
    """What this microscope client can do, as the browser needs to know it.

    Shape checks only — ``hasattr``, plus ``isinstance`` against the
    runtime-checkable EDS Protocols, which for single-method protocols is
    the same check with a name. The alternative is a probe call per capability at loop
    start, and calling the beam blanker to find out whether it exists is not a
    reasonable thing to do to someone's sample. A method that exists but whose
    server route does not will surface as a command error instead — visible,
    and one command late rather than never.
    """
    images = isinstance(microscope, STEMImager)
    spectra = isinstance(microscope, EDSSpectrometer)
    return {
        "beam_blank": callable(getattr(microscope, "set_beam_blanked", None)),
        "mag_read": callable(getattr(microscope, "get_stem_magnification", None)),
        "eds_point": images and spectra,
        "eds_map": isinstance(microscope, EDSMapper) or (images and spectra),
        "detect_blobs": images and analysis_available(),
        "point_study": images and spectra,
        "tilt_series": images and isinstance(microscope, Tiltable),
    }


_analysis_ok: Optional[bool] = None


def analysis_available() -> bool:
    global _analysis_ok
    if _analysis_ok is None:
        try:
            from ..processing.particle_finding import ParticleFinding  # noqa: F401
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:  # noqa: BLE001 — an absent extra is not an error here
            _analysis_ok = False
        else:
            _analysis_ok = True
    return _analysis_ok


class _LoopState:
    """The loop's mutable state; ``live`` and ``blanked`` are command-driven.

    ``live`` is whether the loop is acquiring. ``busy`` is set by the loop
    itself, not by commands: the reason string while another RunLock client
    holds the instrument, ``None`` otherwise — it keeps acquisition retrying
    at the paused cadence without overriding an operator-commanded pause
    (``_set_live`` and ``_acquire_on_request`` clear it). ``blanked`` is what this loop
    believes the beam blanker is set to — a belief, not a readback: the client
    has no ``get_beam_blanked``, and asking the scope every second for something
    only this loop changes would cost a COM round trip per iteration. It starts
    ``False`` (a loop is started with the beam on the sample by definition) and
    is updated by every path that drives the blanker, including a manual
    ``set_blank`` from the browser, so an operator who unblanks by hand is not
    unblanked twice on the next resume.
    """

    __slots__ = (
        "live", "blanked", "busy", "frame", "scan_dwell", "scan_shape", "teach",
    )

    def __init__(
        self,
        live: bool = True,
        blanked: bool = False,
        dwell: float = 1e-6,
        shape: tuple[int, int] = (512, 512),
    ) -> None:
        self.live = bool(live)
        self.blanked = bool(blanked)
        self.busy: Optional[str] = None
        self.frame: Any = None
        self.scan_dwell = float(dwell)
        self.scan_shape = (int(shape[0]), int(shape[1]))
        self.teach: Optional[dict[str, Any]] = None


def attend(
    microscope: Any,
    *,
    address: str = DEFAULT_ADDRESS,
    http: str = DEFAULT_HTTP,
    dwell: float = 1e-6,
    shape: tuple[int, int] = (512, 512),
    offset: tuple[float, float] = (0.0, 0.0),
    mag_kx: Optional[float] = None,
    max_seconds: Optional[float] = None,
    poll_wait: float = 0.5,
    publish_stage: bool = True,
    capabilities: Optional[dict[str, bool]] = None,
    relay: Optional[KernelRelay] = None,
    token: Optional[str] = None,
    source: str = "attend",
    sample_id: Optional[str] = None,
    data_root: Optional[str | Path] = None,
    calibration: Any = None,
):
    """Stream frames to the companion and execute the commands it queues.

    The M2 successor to :func:`~nimbus.companion.mirror.mirror`: one loop of
    acquire → publish → publish stage → poll → execute → report, forever, or
    until ``max_seconds`` elapses or the cell is interrupted. Returns the last
    :class:`~nimbus.microscopes.types.HAADFFrame`.

    ``max_seconds`` is the dose guardrail, not a convenience: while this loop
    runs the beam is on the sample, and the browser shows a countdown taken
    from the ``dose`` state published with every frame. When it expires the
    loop stops acquiring, publishes ``beam_on: false`` and says goodbye.

    **Live and paused.** The loop starts live. ``set_live {on: false}`` — and
    ``acquire_frame``, which pauses on purpose so a single commanded frame does
    not restart a continuous scan — stops acquisition without stopping the
    relay: commands are still polled and executed, and stage and dose still go
    out at roughly 1 Hz, so the browser keeps a working stage readout and a
    working set of buttons over a picture that is visibly ageing. That ageing
    is the design; the frame is old and the operator should see that it is.

    The dose rule while paused is deliberately the simple, honest one. The
    deadline keeps running — it still ends the loop, publishes ``beam_on:
    false`` and says goodbye at ``max_seconds`` regardless of how the time was
    spent — but the ``dose`` state published while paused carries ``beam_on:
    false`` and no countdown, because with the blanker closed there is no beam
    on the sample to count down against. So the guardrail bounds the session,
    and the number in the browser only ever counts time the beam was actually
    on. It does not "bank" paused time for later.

    ``sample_id`` is what decides whether a commanded ``acquire_frame`` is a
    *run* or just pixels: with it set, every browser-commanded frame is
    archived through ``run_single_frame`` (under ``data_root``, with any
    ``note`` the browser sent); without it, commanded frames are published
    and lost, and the audit row says so. Set it whenever the session is about
    a sample — which is to say, almost always.

    ``capabilities`` overrides the probe (see :func:`probe_capabilities`) if
    you know better than ``hasattr`` — for example when a client method exists
    but the deployed server predates its route. ``relay`` replaces the HTTP
    layer wholesale, which is how this is tested. ``token`` is the companion's
    kernel token; leave it unset on the workstation, where the companion writes
    it to a file this loop reads by itself.

    Two loops on one companion is a mistake with a defined outcome: each
    ``attend()`` mints a ``kernel_id``, the newest one takes the relay, and the
    displaced loop stops relaying (one warning, no more commands) while
    continuing to publish frames. A live view from an orphaned cell is
    harmless; two kernels executing the same operator's clicks is not.
    """
    caps = probe_capabilities(microscope)
    caps["beam_calibrated"] = calibration is not None
    if capabilities:
        caps.update({str(k): bool(v) for k, v in dict(capabilities).items()})
    kernel_id = uuid.uuid4().hex
    if relay is None:
        # Zero-config on the machine the companion runs on: the token file is
        # written by the companion under the same account. When it is not there
        # (no companion, or --no-kernel-auth) we send nothing, and a loopback
        # companion accepts us anyway.
        link = KernelRelay(
            http,
            kernel_id=kernel_id,
            token=token if token is not None else read_kernel_token(),
        )
    else:
        link = relay

    view = CompanionView(address, source=source, mag_kx=mag_kx, capabilities=caps)
    view.dwell_us = float(dwell) * 1e6
    budget = None if max_seconds is None else float(max_seconds)
    read_mag = bool(caps.get("mag_read"))
    relaying = True
    try:
        poll_wait = max(0.0, float(poll_wait))
    except (TypeError, ValueError):
        poll_wait = 0.0

    frame = None
    n = 0
    ticks = 0
    state = _LoopState(live=True, dwell=dwell, shape=shape)
    # What the browser was last told the live flag is, so a change made by a
    # command is announced the moment it happens rather than at the next
    # periodic re-announce.
    announced_live: Optional[bool] = None
    # Set when a relay call failed: the companion may have restarted, and the
    # next successful poll re-announces the capability set to whatever is
    # listening now.
    caps_unheard = False
    t0 = time.monotonic()
    try:
        while True:
            tick = time.monotonic()
            if budget is not None and tick - t0 >= budget:
                break
            ticks += 1

            if state.live or state.busy is not None:
                if read_mag and n % MAG_REFRESH_EVERY == 0:
                    # Before the acquisition it labels, so the frame meta
                    # carries the magnification the pixels were taken at.
                    read_mag = _refresh_mag(microscope, view)
                    if not read_mag:
                        # The readback is gone for this session; say so instead
                        # of leaving the browser labelling frames with a
                        # magnification that has quietly stopped being read.
                        caps["mag_read"] = False
                        view.mag_kx = None
                        view.publish_capabilities(caps)

                try:
                    frame = microscope.acquire_haadf(
                        state.scan_dwell, state.scan_shape, offset
                    )
                except InstrumentBusyError as exc:
                    reason = _busy_reason(exc)
                    if reason != state.busy:
                        log.warning(
                            "companion paused live acquisition: %s", reason
                        )
                        _publish_live(view, False, reason)
                        announced_live = False
                    state.busy = reason
                    state.live = False
                else:
                    if state.busy is not None:
                        state.busy = None
                        state.live = True
                    n += 1
                    state.frame = frame
                    elapsed = time.monotonic() - t0
                    fps = n / elapsed if elapsed > 0 else 0.0
                    view.publish_frame(
                        frame,
                        title=f"attend · frame {n}",
                        info=f"{elapsed:5.1f}s · {fps:4.1f} fps",
                    )

            if publish_stage:
                try:
                    view.publish_stage(microscope.get_stage_position())
                except (KeyboardInterrupt, SystemExit):
                    raise
                except Exception:  # noqa: BLE001 — no stage is not a failure
                    publish_stage = False
            # Paused *and* blanked is the state acquire_frame and set_live
            # leave behind, and there is no beam on the sample to count down
            # against — see the dose rule in the docstring.
            _publish_dose(
                view, budget, t0, beam_on=state.live or not state.blanked
            )
            if ticks == 1 or ticks % CAPABILITY_REFRESH_EVERY == 0:
                # The first one is the important one: it lands on the state
                # channel *after* the subscription has certainly been
                # established, which the ``hello`` cannot be relied on to do.
                view.publish_capabilities(caps)
                _publish_live(view, state.live)
                _publish_scan(view, state)
                _publish_teach_model(view, state)
                announced_live = state.live
            elif state.live != announced_live:
                _publish_live(view, state.live)
                announced_live = state.live

            if relaying:
                relaying, caps_unheard = _relay_once(
                    microscope, view, link,
                    offset=offset, caps=caps, state=state, budget=budget,
                    t0=t0, poll_wait=poll_wait, caps_unheard=caps_unheard,
                    sample_id=sample_id, data_root=data_root, frame=frame,
                    calibration=calibration,
                )
                if state.frame is not None:
                    frame = state.frame
            if state.live != announced_live:
                # A command flipped it; the browser hears about it before the
                # next frame would have arrived — which, if it was paused, is
                # never.
                _publish_live(view, state.live)
                announced_live = state.live
            if not state.live:
                _pause_sleep(t0, budget, tick)
    finally:
        # The countdown must end at zero even when the loop ends early: a
        # browser left showing "beam on" after an interrupt is a lie about a
        # sample. The live flag goes down with it: no loop, no live view.
        _publish_dose(view, budget, t0, beam_on=False)
        _publish_live(view, False)
        view.close()
    return frame


# -- internals -------------------------------------------------------------


def _relay_once(
    microscope: Any,
    view: CompanionView,
    link: Any,
    *,
    offset: tuple[float, float],
    caps: dict[str, bool],
    state: "_LoopState",
    budget: Optional[float],
    t0: float,
    poll_wait: float,
    caps_unheard: bool,
    sample_id: Optional[str] = None,
    data_root: Optional[str | Path] = None,
    frame: Any = None,
    calibration: Any = None,
) -> tuple[bool, bool]:
    """One poll-and-execute pass. Returns ``(still relaying, caps unheard)``.

    Lifted out of the loop body because it runs identically whether the loop is
    acquiring or paused — a paused view keeps its buttons — and because the
    paused branch needs to pace itself *after* this has run rather than around
    a ``continue``.
    """
    # Never wait past the dose deadline. Long-polling for 30 s with one second
    # of budget left would leave the beam on the sample for thirty times as
    # long as the operator asked for — the guardrail has to bound the *wait*,
    # not just the acquisitions.
    wait = poll_wait
    if budget is not None:
        wait = min(wait, max(0.0, budget - (time.monotonic() - t0)))
    failures_before = _failures(link)
    try:
        rows = link.poll(wait)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:  # noqa: BLE001 — an injected relay may be anything
        rows = []
    if _failures(link) > failures_before:
        # A call that did not get through. The cheapest explanation that
        # matters is a companion that has been restarted, and a fresh companion
        # knows nothing about this kernel — so the next poll that *does* get
        # through re-announces what we can do.
        caps_unheard = True
    elif caps_unheard and not getattr(link, "displaced", False):
        view.publish_capabilities(caps)
        _publish_live(view, state.live)
        caps_unheard = False
    if getattr(link, "displaced", False):
        log.warning(
            "companion relay taken over by a newer attend() loop; this "
            "one keeps publishing frames but will not execute commands"
        )
        return False, caps_unheard

    for row in rows:
        if budget is not None and time.monotonic() - t0 >= budget:
            # Past the deadline the beam is supposed to be off the sample.
            # Everything still queued is answered rather than dropped, so the
            # browser sees why nothing moved.
            _report(link, row, "rejected", "dose budget exhausted")
            continue
        _publish_busy(view, row)
        try:
            _run_one(microscope, view, link, row, dwell=state.scan_dwell,
                     shape=state.scan_shape,
                     offset=offset, caps=caps, state=state, sample_id=sample_id,
                     data_root=data_root, frame=frame, budget=budget, t0=t0,
                     calibration=calibration)
        finally:
            _clear_busy(view)
    return True, caps_unheard


def _pause_sleep(t0: float, budget: Optional[float], tick: float) -> None:
    """Pace a paused iteration to :data:`PAUSED_PERIOD`, never past the dose
    deadline — the loop still has to end on time even with the beam off."""
    slack = PAUSED_PERIOD - (time.monotonic() - tick)
    if budget is not None:
        slack = min(slack, budget - (time.monotonic() - t0))
    if slack > 0:
        time.sleep(slack)


def _publish_live(
    view: CompanionView, on: bool, reason: Optional[str] = None
) -> None:
    if reason is None:
        view.publish_state("live", on=bool(on))
    else:
        view.publish_state("live", on=bool(on), reason=reason)


def _publish_scan(view: CompanionView, state: "_LoopState") -> None:
    view.publish_state(
        "scan",
        dwell_us=float(state.scan_dwell) * 1e6,
        size=int(state.scan_shape[0]),
    )


def _publish_teach_model(view: CompanionView, state: "_LoopState") -> None:
    teach = state.teach
    if teach is None:
        return
    view.publish_state(
        "teach_model",
        run_id=teach["run_id"],
        n_anchors=int(teach["n_anchors"]),
        alpha_min_deg=float(teach["alpha_min_deg"]),
        alpha_max_deg=float(teach["alpha_max_deg"]),
        direction=teach["direction"],
        taught_at=float(teach["taught_at"]),
        mag_kx=teach["mag_kx"],
    )


def _busy_reason(exc: BaseException) -> str:
    found = _BUSY_HOLDER.search(str(exc))
    if found:
        return f"instrument held by {found.group(1)}"
    return "instrument held by another client"


def _failures(link: Any) -> int:
    """The relay's failure counter, for anything that has one.

    An injected test relay need not, and a missing counter simply means "no
    evidence of a restart" — the periodic re-announce covers it anyway.
    """
    try:
        return int(getattr(link, "failures", 0))
    except (TypeError, ValueError):
        return 0


def _refresh_mag(microscope: Any, view: CompanionView) -> bool:
    """Read the STEM magnification into the publisher. Returns whether to keep
    trying: one failure (an old server without the route) disables the
    readback for the rest of the session rather than paying for it every tenth
    frame."""
    try:
        mag = float(microscope.get_stem_magnification())
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:  # noqa: BLE001
        return False
    # ``Illumination.StemMagnification`` is absolute (160000 ×); the wire
    # carries kilo-x, which is what the browser labels the view with.
    view.mag_kx = mag / 1000.0
    return True


def _publish_busy(view: CompanionView, row: dict[str, Any]) -> None:
    kind = str(row.get("kind") or "command")
    params = row.get("params")
    view.publish_state(
        "busy",
        busy=True,
        command=kind,
        cmd_id=str(row.get("id") or ""),
        expected_s=_expected_seconds(kind, params if isinstance(params, dict) else {}),
    )


def _clear_busy(view: CompanionView) -> None:
    view.publish_state("busy", busy=False)


def _expected_seconds(kind: str, params: dict[str, Any]) -> Optional[float]:
    """Rough duration of the acquisition itself, for the busy declaration.

    Deliberately just dwell x points: the survey, archive and report are
    covered by the companion's grace margin, and an estimate that is merely
    low costs nothing for hooked commands (the map re-arms per row). None
    means "no idea" — the companion then grants the bare margin.
    """
    try:
        if kind == "point_eds":
            dwell = params.get("eds_dwell_s")
            return float(DEFAULT_POINT_EDS_DWELL_S if dwell is None else dwell)
        if kind == "eds_map":
            dwell = params.get("eds_dwell_s")
            dwell = float(DEFAULT_MAP_EDS_DWELL_S if dwell is None else dwell)
            rows, cols = scan_shape_for(params)
            return dwell * rows * cols
        if kind == "point_study":
            dwell = params.get("eds_dwell_s")
            dwell = float(DEFAULT_POINT_EDS_DWELL_S if dwell is None else dwell)
            points = params.get("x_px")
            return dwell * len(points if isinstance(points, list) else ())
        if kind == "teach_pass":
            anchors = len(teach_alphas_deg(params))
            autofocus = params.get("autofocus")
            per_anchor = TEACH_SETTLE_S + TEACH_FRAME_S
            if autofocus is None or bool(autofocus):
                per_anchor += TEACH_AUTOFOCUS_S
            return anchors * per_anchor
    except (TypeError, ValueError, KeyError):
        return None
    return None


def _publish_dose(
    view: CompanionView, budget: Optional[float], t0: float, *, beam_on: bool
) -> None:
    remaining: Optional[float] = None
    if budget is not None:
        remaining = max(0.0, budget - (time.monotonic() - t0))
    view.publish_state(
        "dose",
        auto_stop_in_sec=None if not beam_on else remaining,
        beam_on=bool(beam_on),
    )


def _run_one(
    microscope: Any,
    view: CompanionView,
    link: KernelRelay,
    row: dict[str, Any],
    *,
    dwell: float,
    shape: tuple[int, int],
    offset: tuple[float, float],
    caps: dict[str, bool],
    state: "_LoopState",
    sample_id: Optional[str] = None,
    data_root: Optional[str | Path] = None,
    frame: Any = None,
    budget: Optional[float] = None,
    t0: Optional[float] = None,
    calibration: Any = None,
) -> None:
    """Execute one command row and report the outcome.

    The whole body is guarded: a command is a message from a browser, and no
    combination of kind and params may end the loop. ``KeyboardInterrupt`` is
    the exception — the operator asking to stop outranks the queue.
    """
    try:
        cmd_id = str(row.get("id") or "")
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:  # noqa: BLE001 — not even a readable row
        return
    if not cmd_id:
        return
    started = time.monotonic()
    try:
        status, reason = _dispatch(
            microscope, view, link, row, dwell=dwell, shape=shape,
            offset=offset, caps=caps, state=state, sample_id=sample_id,
            data_root=data_root, frame=frame, budget=budget, t0=t0,
            calibration=calibration,
        )
    except (KeyboardInterrupt, SystemExit):
        raise
    except InstrumentBusyError as exc:
        status, reason = "rejected", _busy_reason(exc)
    except Exception as exc:  # noqa: BLE001 — surfaced to the operator, not raised
        status, reason = "error", f"{type(exc).__name__}: {exc}"
    _report(link, row, status, reason, ms=(time.monotonic() - started) * 1000.0)


def _report(
    link: KernelRelay,
    row: dict[str, Any],
    status: str,
    reason: Optional[str],
    ms: Optional[float] = None,
) -> None:
    """Report one outcome, tolerating a relay that misbehaves.

    ``report`` is best-effort by contract, but ``link`` may be an injected
    object of any shape; a raise here would end the acquire loop over a
    bookkeeping call.
    """
    try:
        link.report(str(row.get("id") or ""), status, ms=ms, reason=reason)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:  # noqa: BLE001
        pass


def _dispatch(
    microscope: Any,
    view: CompanionView,
    link: KernelRelay,
    row: dict[str, Any],
    *,
    dwell: float,
    shape: tuple[int, int],
    offset: tuple[float, float],
    caps: dict[str, bool],
    state: "_LoopState",
    sample_id: Optional[str] = None,
    data_root: Optional[str | Path] = None,
    frame: Any = None,
    budget: Optional[float] = None,
    t0: Optional[float] = None,
    calibration: Any = None,
) -> tuple[str, Optional[str]]:
    """Map one command row onto microscope calls. Raises on instrument errors;
    the caller turns those into ``status: 'error'`` — except
    ``InstrumentBusyError``, which it reports as ``'rejected'`` naming the
    lock holder.

    Parameters are *parsed*, never coerced. The companion validates the same
    rules at intake, but it is a separate process on a separate release
    schedule, and this is the last checkpoint before a number reaches the
    stage: a field that is not a finite number is a rejection with the field
    named, not a silently substituted zero. A defaulted ``0.0`` looks like a
    successful command that did nothing, which is the worst possible reading
    for someone watching a sample drift.
    """
    kind = row.get("kind")
    params = row.get("params")
    if not isinstance(params, dict):
        params = {}
    if kind not in ("move_stage_by", "move_stage_z", "change_defocus",
                    "add_beam_shift", "acquire_frame", "point_eds", "eds_map",
                    "detect_blobs", "point_study",
                    "set_blank", "set_live", "set_scan", "restore_bookmark",
                    "tilt_series", "teach_pass", "abort_workflow"):
        return "rejected", f"unknown command kind {kind!r}"
    bad = validate_params(str(kind), params)
    if bad is not None:
        return "rejected", f"invalid parameters — {bad}"
    if state.frame is not None:
        frame = state.frame

    if kind == "move_stage_by":
        microscope.move_stage_by(
            dx=_axis(params, "dx_m"),
            dy=_axis(params, "dy_m"),
            dz=_axis(params, "dz_m"),
        )
    elif kind == "move_stage_z":
        microscope.move_stage_by(dz=_axis(params, "dz_m"))
    elif kind == "change_defocus":
        microscope.change_defocus(float(params["delta_m"]))
    elif kind == "add_beam_shift":
        microscope.add_beam_shift(
            float(params["dx_m"]) * BEAM_SHIFT_UNITS_PER_M,
            float(params["dy_m"]) * BEAM_SHIFT_UNITS_PER_M,
        )
    elif kind == "acquire_frame":
        _acquired, archived = _acquire_on_request(
            microscope, view, params, dwell=dwell, shape=shape, offset=offset,
            caps=caps, state=state, sample_id=sample_id, data_root=data_root,
        )
        return "done", archived
    elif kind == "point_eds":
        if not caps.get("eds_point"):
            return "rejected", "this microscope client has no EDS spectrometer"
        return _point_eds_on_request(
            microscope, view, params, dwell=dwell, shape=shape, offset=offset,
            caps=caps, state=state, frame=frame, sample_id=sample_id,
            data_root=data_root,
        )
    elif kind == "eds_map":
        if not caps.get("eds_map"):
            return "rejected", "this microscope client cannot acquire an EDS map"
        return _eds_map_on_request(
            microscope, view, params, dwell=dwell, shape=shape, offset=offset,
            caps=caps, state=state, frame=frame, sample_id=sample_id,
            data_root=data_root, budget=budget, t0=t0,
        )
    elif kind == "detect_blobs":
        if not caps.get("detect_blobs"):
            if not analysis_available():
                return "rejected", BLOB_ANALYSIS_ABSENT_REASON
            return "rejected", "this microscope client cannot acquire a frame"
        return _detect_blobs_on_request(
            microscope, view, params, dwell=dwell, shape=shape, offset=offset,
            caps=caps, state=state, sample_id=sample_id, data_root=data_root,
        )
    elif kind == "point_study":
        if not caps.get("point_study"):
            return "rejected", "this microscope client has no EDS spectrometer"
        return _point_study_on_request(
            microscope, view, params, dwell=dwell, shape=shape, offset=offset,
            caps=caps, state=state, frame=frame, sample_id=sample_id,
            data_root=data_root, budget=budget, t0=t0,
        )
    elif kind == "tilt_series":
        if not caps.get("tilt_series"):
            return "rejected", "this microscope client cannot tilt and image"
        return _tilt_series_on_request(
            microscope, view, link, params, dwell=dwell, shape=shape,
            offset=offset, caps=caps, state=state, sample_id=sample_id,
            data_root=data_root, calibration=calibration,
        )
    elif kind == "teach_pass":
        if not caps.get("tilt_series"):
            return "rejected", "this microscope client cannot tilt and image"
        return _teach_pass_on_request(
            microscope, view, link, params, dwell=dwell, shape=shape,
            offset=offset, caps=caps, state=state, sample_id=sample_id,
            data_root=data_root,
        )
    elif kind == "abort_workflow":
        return "rejected", NO_WORKFLOW_REASON
    elif kind == "set_blank":
        if not caps.get("beam_blank"):
            return "rejected", "this microscope client has no beam blanker"
        microscope.set_beam_blanked(params["on"])
        state.blanked = bool(params["on"])
    elif kind == "set_live":
        _set_live(microscope, params, caps=caps, state=state)
    elif kind == "set_scan":
        return _set_scan(view, params, state=state)
    elif kind == "restore_bookmark":
        return _restore_bookmark(microscope, params)
    return "done", None


def _acquire_on_request(
    microscope: Any,
    view: CompanionView,
    params: dict[str, Any],
    *,
    dwell: float,
    shape: tuple[int, int],
    offset: tuple[float, float],
    caps: dict[str, bool],
    state: "_LoopState",
    sample_id: Optional[str] = None,
    data_root: Optional[str | Path] = None,
) -> tuple[Any, Optional[str]]:
    """One frame at the settings the operator asked for, then stop.

    ``dwell_us`` and ``size`` are optional overrides of whatever the loop was
    started with; absent means "the same as the live view", which is what the
    keyboard shortcut sends. The published meta carries the settings the pixels
    were *actually* taken at rather than the loop's — a browser told 1 µs while
    looking at a 16 µs frame has no way to notice.

    Single-shot by design: the loop is paused *before* the acquisition and the
    beam is blanked after it. One deliberate frame is what a beam-sensitive
    sample can afford, and leaving a continuous scan running afterwards would
    quietly undo that. The blank is attempted even when the acquisition failed
    — an acquire that errored is exactly the case where nobody knows what the
    beam is doing — but a blank that fails on top of a failed acquire does not
    replace the error the operator needs to read.

    A commanded frame is also a *record*. When ``attend()`` was started with a
    ``sample_id``, the acquisition goes through ``run_single_frame`` — run
    directory, ``run.json``, NXem archive, quick-look preview — with the
    optional ``note`` from the command params attached (whitespace-only means
    absent, the repo-wide rule). Without one, it is today's publish-only
    behaviour. Either way the returned reason string says which happened —
    ``"archived as run <id> …"`` or :data:`NOT_ARCHIVED_REASON` — and rides
    the command report into the audit row: the only click→record link the
    operator gets.
    """
    state.live = False
    state.busy = None
    dwell_us = params.get("dwell_us")
    seconds = dwell if dwell_us is None else float(dwell_us) * 1e-6
    size = params.get("size")
    frame_shape = shape if size is None else (int(size), int(size))
    note = params.get("note")
    note = note if isinstance(note, str) and note.strip() else None
    previous = view.dwell_us
    view.dwell_us = seconds * 1e6
    try:
        try:
            if sample_id is None:
                frame = microscope.acquire_haadf(seconds, frame_shape, offset)
                archived = NOT_ARCHIVED_REASON
            else:
                from ..experiments.single_frame import run_single_frame

                result = run_single_frame(
                    microscope,
                    sample_id=sample_id,
                    note=note,
                    dwell=seconds,
                    shape=frame_shape,
                    offset=offset,
                    # A live loop's detector is already in; if someone
                    # retracted it, re-inserting on a browser click would be
                    # unrequested physical motion. The loop's optical state
                    # stays the operator's; the archive records the readback.
                    insert_detector=False,
                    data_root=data_root,
                )
                frame = result.haadf
                archived = f"archived as run {result.run_id}"
                if result.directory is not None:
                    archived = f"{archived} in {result.directory}"
            state.frame = frame
            view.publish_frame(frame, title="attend · acquired on request")
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException:
            _blank_quietly(microscope, caps, state)
            raise
        # Only now, on the success path, may a blanker failure be the thing
        # reported: an unblanked beam over a sample nobody is watching is worth
        # an error row of its own.
        _blank(microscope, caps, state)
    finally:
        # The live view goes back to its own dwell for the frames that follow;
        # only the commanded one is labelled with the override.
        view.dwell_us = previous
    return frame, archived


def _point_eds_on_request(
    microscope: Any,
    view: CompanionView,
    params: dict[str, Any],
    *,
    dwell: float,
    shape: tuple[int, int],
    offset: tuple[float, float],
    caps: dict[str, bool],
    state: "_LoopState",
    frame: Any = None,
    sample_id: Optional[str] = None,
    data_root: Optional[str | Path] = None,
) -> tuple[str, Optional[str]]:
    """One spectrum at the clicked pixel, archived as a run.

    The click converts to metres from the PUBLISHED frame's geometry —
    shape, pixel size, ``rot90_k`` — because rotation is a property of the
    array the operator saw, not of the client. Pause-then-blank discipline
    and busy handling follow :func:`_acquire_on_request`; the survey HAADF
    the experiment takes is published so the view is not left stale.
    """
    if sample_id is None:
        return "rejected", EDS_NEEDS_SAMPLE_ID_REASON
    if frame is None:
        return "rejected", NO_FRAME_REASON
    state.live = False
    state.busy = None
    x_px = float(params["x_px"])
    y_px = float(params["y_px"])
    eds_dwell = params.get("eds_dwell_s")
    eds_dwell = (
        DEFAULT_POINT_EDS_DWELL_S if eds_dwell is None else float(eds_dwell)
    )
    note = params.get("note")
    note = note if isinstance(note, str) and note.strip() else None
    beam_position_m = _beam_position_m(frame, x_px, y_px)

    from ..runs.sink import new_run_id

    run_id = new_run_id()
    try:
        from ..experiments.point_eds import run_point_eds

        result = run_point_eds(
            microscope,
            sample_id=sample_id,
            note=note,
            beam_position_m=beam_position_m,
            haadf_dwell=dwell,
            shape=shape,
            offset=offset,
            eds_dwell=eds_dwell,
            data_root=data_root,
            run_id=run_id,
        )
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException:
        _blank_quietly(microscope, caps, state)
        raise
    _blank(microscope, caps, state)
    view.publish_frame(result.haadf, title="attend · point EDS")
    view.publish_state(
        "eds_spectrum",
        run_id=run_id,
        x_px=x_px,
        y_px=y_px,
        eds_dwell_s=eds_dwell,
        counts=_counts(getattr(result.eds, "counts", ())),
        energy_start_ev=_energy(getattr(result.eds, "offset_ev", None)),
        energy_per_channel_ev=_energy(
            getattr(result.eds, "dispersion_ev", None)
        ),
    )
    return "done", f"archived as run {run_id}"


def _eds_map_on_request(
    microscope: Any,
    view: CompanionView,
    params: dict[str, Any],
    *,
    dwell: float,
    shape: tuple[int, int],
    offset: tuple[float, float],
    caps: dict[str, bool],
    state: "_LoopState",
    frame: Any = None,
    sample_id: Optional[str] = None,
    data_root: Optional[str | Path] = None,
    budget: Optional[float] = None,
    t0: Optional[float] = None,
) -> tuple[str, Optional[str]]:
    """One EDS map, archived as a run; blocks the loop while it runs.

    Single-threaded on purpose — the "running" state message published
    before the acquisition and the audit row's executing status are the
    whole progress story, and the staleness ladder says why frames paused.
    """
    if sample_id is None:
        return "rejected", EDS_NEEDS_SAMPLE_ID_REASON
    if frame is None:
        return "rejected", NO_FRAME_REASON
    state.live = False
    state.busy = None
    x0_px, y0_px, x1_px, y1_px = normalize_roi(params)
    rows, cols = scan_shape_for(params)
    eds_dwell = params.get("eds_dwell_s")
    eds_dwell = (
        DEFAULT_MAP_EDS_DWELL_S if eds_dwell is None else float(eds_dwell)
    )
    note = params.get("note")
    note = note if isinstance(note, str) and note.strip() else None
    # ASPIRATIONAL: neither map mechanism crops to the ROI today — the
    # rastered grid spans the whole HAADF and the server ignores offset —
    # so the acquisition covers the full field of view. The centre is
    # passed anyway and the corners ride the done message, recording the
    # operator's intent for when the server honours offset.
    roi_offset_m = _beam_position_m(
        frame, (x0_px + x1_px) / 2.0, (y0_px + y1_px) / 2.0
    )
    method = "native" if isinstance(microscope, EDSMapper) else "rastered"

    from ..runs.sink import new_run_id

    run_id = new_run_id()
    view.publish_state(
        "eds_map",
        status="running",
        scan_w=cols,
        scan_h=rows,
        eta_s=cols * rows * eds_dwell,
    )
    last_published = [time.monotonic()]

    def on_progress(completed: int, total: int) -> None:
        if (
            completed % cols
            and completed != total
            and time.monotonic() - last_published[0] < PROGRESS_MIN_INTERVAL
        ):
            return
        last_published[0] = time.monotonic()
        view.publish_state(
            "eds_map",
            status="running",
            run_id=run_id,
            i=int(completed),
            n=int(total),
            scan_w=cols,
            scan_h=rows,
            eta_s=max(0, int(total) - int(completed)) * eds_dwell,
        )
        _publish_dose(
            view, budget, time.monotonic() if t0 is None else t0,
            beam_on=not state.blanked,
        )

    try:
        from ..experiments.eds_map import run_eds_map

        eds_map = run_eds_map(
            microscope,
            sample_id=sample_id,
            note=note,
            method=method,
            scan_shape=(rows, cols),
            eds_dwell=eds_dwell,
            haadf_dwell=dwell,
            haadf_shape=shape,
            offset=roi_offset_m,
            data_root=data_root,
            run_id=run_id,
            on_progress=on_progress,
        )
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException:
        _blank_quietly(microscope, caps, state)
        raise
    _blank(microscope, caps, state)
    view.publish_frame(eds_map.haadf, title="attend · EDS map survey")
    view.publish_state(
        "eds_map",
        status="done",
        run_id=run_id,
        scan_w=cols,
        scan_h=rows,
        total_counts=_total_counts(eds_map),
        x0_px=x0_px,
        y0_px=y0_px,
        x1_px=x1_px,
        y1_px=y1_px,
    )
    return "done", f"archived as run {run_id}"


def _detect_blobs_on_request(
    microscope: Any,
    view: CompanionView,
    params: dict[str, Any],
    *,
    dwell: float,
    shape: tuple[int, int],
    offset: tuple[float, float],
    caps: dict[str, bool],
    state: "_LoopState",
    sample_id: Optional[str] = None,
    data_root: Optional[str | Path] = None,
) -> tuple[str, Optional[str]]:
    """Acquire a fresh frame and publish the particles found on it.

    Detection only — the beam does nothing beyond the frame itself, and the
    candidates go to the browser as a ``blobs`` state for the operator to
    confirm or prune before any ``point_study`` fires. The frame is acquired
    through the same path as ``acquire_frame`` and published, so what the
    operator confirms on is literally what detection saw.
    """
    min_sigma = params.get("min_sigma")
    min_sigma = (
        DEFAULT_BLOB_MIN_SIGMA if min_sigma is None else float(min_sigma)
    )
    max_sigma = params.get("max_sigma")
    max_sigma = (
        DEFAULT_BLOB_MAX_SIGMA if max_sigma is None else float(max_sigma)
    )
    threshold = params.get("threshold")
    threshold = (
        DEFAULT_BLOB_THRESHOLD if threshold is None else float(threshold)
    )

    frame, archived = _acquire_on_request(
        microscope, view, params, dwell=dwell, shape=shape, offset=offset,
        caps=caps, state=state, sample_id=sample_id, data_root=data_root,
    )

    blobs = _log_blobs(
        frame, min_sigma=min_sigma, max_sigma=max_sigma, threshold=threshold
    )
    found = len(blobs)
    blobs = blobs[:MAX_BLOBS]

    view.publish_state(
        "blobs",
        status="done",
        n=len(blobs),
        found=found,
        x_px=[float(x) for _y, x, _r in blobs],
        y_px=[float(y) for y, _x, _r in blobs],
        r_px=[float(r) * 1.4142135623730951 for _y, _x, r in blobs],
        min_sigma=min_sigma,
        max_sigma=max_sigma,
        threshold=threshold,
    )
    detected = f"{len(blobs)} candidates"
    if found > len(blobs):
        detected = f"{detected} (of {found}, capped at {MAX_BLOBS})"
    return "done", f"{detected} — {archived}"


def _log_blobs(
    frame: Any, *, min_sigma: float, max_sigma: float, threshold: float
) -> list[tuple[int, int, int]]:
    from ..processing.particle_finding import ParticleFinding

    finder = ParticleFinding(np.asarray(frame.image))
    return finder.log_blob_detection(
        min_sigma=min_sigma,
        max_sigma=max_sigma,
        num_sigma=BLOB_NUM_SIGMA,
        threshold=threshold,
        overlap=BLOB_OVERLAP,
    )


def _point_study_on_request(
    microscope: Any,
    view: CompanionView,
    params: dict[str, Any],
    *,
    dwell: float,
    shape: tuple[int, int],
    offset: tuple[float, float],
    caps: dict[str, bool],
    state: "_LoopState",
    frame: Any = None,
    sample_id: Optional[str] = None,
    data_root: Optional[str | Path] = None,
    budget: Optional[float] = None,
    t0: Optional[float] = None,
) -> tuple[str, Optional[str]]:
    """Point EDS at every confirmed point, archived as one run.

    The published frame the points were picked on becomes the study's survey
    (no extra dose), each spectrum records its pixel and beam position, and a
    per-point ``point_study`` state marks blobs visited as the beam reaches
    them. Blocks the loop like ``eds_map``; audibility comes from the same
    busy declaration plus per-point progress and fresh dose state.
    """
    if sample_id is None:
        return "rejected", EDS_NEEDS_SAMPLE_ID_REASON
    if frame is None:
        return "rejected", NO_FRAME_REASON
    xs = [float(v) for v in params["x_px"]]
    ys = [float(v) for v in params["y_px"]]
    if not xs:
        return "rejected", STUDY_NEEDS_POINTS_REASON
    state.live = False
    state.busy = None
    eds_dwell = params.get("eds_dwell_s")
    eds_dwell = (
        DEFAULT_POINT_EDS_DWELL_S if eds_dwell is None else float(eds_dwell)
    )
    note = params.get("note")
    note = note if isinstance(note, str) and note.strip() else None
    points = [(int(round(y)), int(round(x))) for x, y in zip(xs, ys)]
    total = len(points)

    from ..runs.sink import new_run_id

    run_id = new_run_id()
    progress = {"done": 0}
    view.publish_state(
        "point_study",
        status="running",
        run_id=run_id,
        i=0,
        n=total,
        eta_s=total * eds_dwell,
    )
    last_published = [time.monotonic()]

    def on_point(completed: int, _total: int, _pixel: tuple[int, int]) -> None:
        progress["done"] = int(completed)
        view.publish_state(
            "point_study",
            status="running",
            run_id=run_id,
            i=int(completed),
            n=total,
            x_px=xs[completed - 1],
            y_px=ys[completed - 1],
            eta_s=max(0, total - int(completed)) * eds_dwell,
        )
        if (
            completed == total
            or time.monotonic() - last_published[0] >= PROGRESS_MIN_INTERVAL
        ):
            last_published[0] = time.monotonic()
            _publish_dose(
                view, budget, time.monotonic() if t0 is None else t0,
                beam_on=not state.blanked,
            )

    try:
        from ..experiments.point_study import run_point_study

        result = run_point_study(
            microscope,
            sample_id=sample_id,
            note=note,
            points_pixel=points,
            survey=frame,
            haadf_dwell=dwell,
            shape=shape,
            offset=offset,
            eds_dwell=eds_dwell,
            data_root=data_root,
            run_id=run_id,
            on_point=on_point,
        )
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException:
        view.publish_state(
            "point_study", status="error", run_id=run_id,
            i=progress["done"], n=total,
        )
        _blank_quietly(microscope, caps, state)
        raise
    _blank(microscope, caps, state)
    view.publish_frame(result.survey, title="attend · point study survey")
    view.publish_state(
        "point_study",
        status="done",
        run_id=run_id,
        i=total,
        n=total,
        x_px=xs,
        y_px=ys,
        total_counts=[_sum_counts(p.eds) for p in result.points],
    )
    return "done", f"archived as run {run_id}"


def _sum_counts(spectrum: Any) -> int:
    return int(round(float(np.asarray(getattr(spectrum, "counts", ())).sum())))


def _tilt_series_on_request(
    microscope: Any,
    view: CompanionView,
    link: KernelRelay,
    params: dict[str, Any],
    *,
    dwell: float,
    shape: tuple[int, int],
    offset: tuple[float, float],
    caps: dict[str, bool],
    state: "_LoopState",
    sample_id: Optional[str] = None,
    data_root: Optional[str | Path] = None,
    calibration: Any = None,
) -> tuple[str, Optional[str]]:
    """One tracked tilt series, archived as a run; blocks the loop throughout.

    Absolute degrees off the wire become the experiment's delta-radian steps,
    anchored on a stage read so the series starts at ``alpha_start_deg``
    rather than wherever the stage sat. ``live=view`` streams every tilt's
    frame with the experiment's own "track i/n" titles; the between-tilt
    relay poll inside ``should_stop`` is the entire abort mechanism — an
    ``abort_workflow`` row stops at the next step boundary and anything else
    polled mid-run is rejected with the running reason.
    """
    if sample_id is None:
        return "rejected", TILT_SERIES_NEEDS_SAMPLE_ID_REASON
    alphas_deg = tilt_alphas_deg(params)
    total = len(alphas_deg)
    model = None
    if bool(params.get("use_teach")):
        model, refusal = _teach_model_for(state, view, alphas_deg)
        if refusal is not None:
            return "rejected", refusal
    state.live = False
    state.busy = None
    dwell_us = params.get("dwell_us")
    seconds = dwell if dwell_us is None else float(dwell_us) * 1e-6
    af_dwell_us = params.get("af_dwell_us")
    af_seconds = None if af_dwell_us is None else float(af_dwell_us) * 1e-6
    autofocus = params.get("autofocus")
    autofocus = True if autofocus is None else bool(autofocus)
    note = params.get("note")
    note = note if isinstance(note, str) and note.strip() else None

    start = microscope.get_stage_position()
    step_rad = (
        float(np.deg2rad(alphas_deg[1] - alphas_deg[0])) if total > 1 else 0.0
    )
    first_rad = float(np.deg2rad(alphas_deg[0]) - float(start.alpha))
    tilt_steps_rad = [first_rad] + [step_rad] * (total - 1)

    from ..runs.sink import new_run_id

    run_id = new_run_id()
    progress = {"done": 0}

    def on_tilt(completed: int, alpha_rad: float) -> None:
        progress["done"] = int(completed)
        view.publish_state(
            "tilt_series",
            status="running",
            i=int(completed),
            n=total,
            alpha_deg=float(np.rad2deg(alpha_rad)),
            run_id=run_id,
        )

    def should_stop() -> bool:
        # A displaced relay can neither receive a real abort nor honestly
        # refuse other rows — letting the series finish and archive beats
        # killing an hour of dose on a relay handover.
        if getattr(link, "displaced", False):
            return False
        try:
            rows = link.poll(0.0)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:  # noqa: BLE001 — an injected relay may be anything
            return False
        stop = False
        for row in rows:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            if row.get("kind") == "abort_workflow":
                _report(
                    link, row, "done",
                    f"tilt series aborted at tilt {progress['done']}/{total}",
                )
                stop = True
            else:
                _report(link, row, "rejected", WORKFLOW_RUNNING_REASON)
        return stop

    view.publish_state(
        "tilt_series",
        status="running",
        i=0,
        n=total,
        alpha_deg=float(alphas_deg[0]),
        run_id=run_id,
    )
    try:
        from ..experiments.tomography import run_tracked_tilt_series

        result = run_tracked_tilt_series(
            microscope,
            sample_id=sample_id,
            note=note,
            tilt_steps_rad=tilt_steps_rad,
            dwell=seconds,
            shape=shape,
            offset=offset,
            use_live_scan=False,
            calibration=calibration,
            model=model,
            stage_feedforward=model is not None,
            autofocus=autofocus,
            af_dwell=af_seconds,
            data_root=data_root,
            run_id=run_id,
            live=view,
            should_stop=should_stop,
            on_tilt=on_tilt,
        )
    except (KeyboardInterrupt, SystemExit):
        raise
    # Deliberately broad: _require refuses with TypeError and that refusal
    # must reach the browser verbatim — accepting that a genuine TypeError
    # bug inside the experiment would be mislabelled as a rejection.
    except TypeError as exc:
        view.publish_state(
            "tilt_series", status="error", run_id=run_id,
            i=progress["done"], n=total,
        )
        return "rejected", str(exc)
    except BaseException:
        view.publish_state(
            "tilt_series", status="error", run_id=run_id,
            i=progress["done"], n=total,
        )
        _blank_quietly(microscope, caps, state)
        raise
    _blank(microscope, caps, state)
    frames = len(result.acquisitions)
    view.publish_state(
        "tilt_series",
        status="aborted" if result.aborted else "done",
        run_id=run_id,
        i=frames,
        n=total,
    )
    if result.aborted:
        return "done", (
            f"aborted at tilt {frames}/{total} — archived as run {run_id}"
        )
    return "done", f"archived as run {run_id}"


def _tilt_direction(alphas_deg: list[float]) -> str:
    return "up" if alphas_deg[-1] >= alphas_deg[0] else "down"


def _mag_kx(view: Any) -> Optional[float]:
    try:
        mag = getattr(view, "mag_kx", None)
        return None if mag is None else float(mag)
    except (TypeError, ValueError):
        return None


def _teach_model_for(
    state: "_LoopState", view: Any, alphas_deg: list[float]
) -> tuple[Any, Optional[str]]:
    """The retained teach model, or the reason a taught series must refuse.

    Three gates, all cheap and all before anything moves: a model must exist,
    the requested sweep must run in the taught direction (the hysteresis a
    teach pass measures is one-directional), and the magnification must be
    within 10% of the taught one (the anchors' pixel scale is meaningless at
    a different mag). Refusing here costs a sentence; refusing mid-series
    costs a sample.
    """
    teach = state.teach
    if teach is None:
        return None, NO_TEACH_MODEL_REASON
    direction = _tilt_direction(alphas_deg)
    if direction != teach["direction"]:
        return None, (
            f"the teach pass ran {teach['direction']}wards and this series runs "
            f"{direction}wards — the stage hysteresis a teach pass measures is "
            "direction-specific, so re-teach in the acquisition direction"
        )
    taught_mag = teach.get("mag_kx")
    mag_now = _mag_kx(view)
    if taught_mag is not None and mag_now is not None and taught_mag > 0.0:
        if abs(mag_now - taught_mag) > TEACH_MAG_TOLERANCE * taught_mag:
            return None, (
                f"the teach pass was taught at {taught_mag:g} kx and the scope "
                f"is at {mag_now:g} kx — the taught positions no longer "
                "describe this field of view, so re-teach at this "
                "magnification"
            )
    return teach["model"], None


def _teach_pass_on_request(
    microscope: Any,
    view: CompanionView,
    link: KernelRelay,
    params: dict[str, Any],
    *,
    dwell: float,
    shape: tuple[int, int],
    offset: tuple[float, float],
    caps: dict[str, bool],
    state: "_LoopState",
    sample_id: Optional[str] = None,
    data_root: Optional[str | Path] = None,
) -> tuple[str, Optional[str]]:
    """One automated teach pass, then the model is retained for use_teach.

    Publishes ``teach`` state three times per anchor — tilt-start, settled,
    landed — because settle plus autofocus plus a frame can outlast the 15 s
    publisher timeout, and an anchor boundary is too coarse a heartbeat. An
    abort archives the partial pass but discards its model: a model missing
    the range's far end clamps there, and clamped feed-forward drives the
    stage confidently to the wrong place.
    """
    if sample_id is None:
        return "rejected", TEACH_PASS_NEEDS_SAMPLE_ID_REASON
    state.live = False
    state.busy = None
    alphas_deg = teach_alphas_deg(params)
    total = len(alphas_deg)
    dwell_us = params.get("dwell_us")
    seconds = dwell if dwell_us is None else float(dwell_us) * 1e-6
    af_dwell_us = params.get("af_dwell_us")
    af_seconds = seconds if af_dwell_us is None else float(af_dwell_us) * 1e-6
    autofocus = params.get("autofocus")
    autofocus = True if autofocus is None else bool(autofocus)
    note = params.get("note")
    note = note if isinstance(note, str) and note.strip() else None

    from ..runs.sink import new_run_id

    run_id = new_run_id()
    progress = {"done": 0}

    def publish(status: str, alpha_deg: Optional[float]) -> None:
        view.publish_state(
            "teach",
            status=status,
            i=progress["done"],
            n=total,
            alpha_deg=alpha_deg,
            run_id=run_id,
        )

    def on_anchor(i: int, _n: int, alpha_rad: float, _pos: Any) -> None:
        progress["done"] = int(i) + 1
        publish("running", float(np.rad2deg(alpha_rad)))

    def on_settled(_i: int, _n: int, alpha_rad: float) -> None:
        publish("running", float(np.rad2deg(alpha_rad)))

    def should_stop() -> bool:
        publish("running", alphas_deg[min(progress["done"], total - 1)])
        if getattr(link, "displaced", False):
            return False
        try:
            rows = link.poll(0.0)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:  # noqa: BLE001 — an injected relay may be anything
            return False
        stop = False
        for row in rows:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            if row.get("kind") == "abort_workflow":
                _report(
                    link, row, "done",
                    f"teach pass aborted at anchor {progress['done']}/{total}",
                )
                stop = True
            else:
                _report(link, row, "rejected", WORKFLOW_RUNNING_REASON)
        return stop

    publish("running", float(alphas_deg[0]))
    try:
        from ..experiments.tomography import run_teach_pass

        model, result = run_teach_pass(
            microscope,
            sample_id=sample_id,
            note=note,
            teach_alphas_rad=[float(np.deg2rad(a)) for a in alphas_deg],
            dwell=seconds,
            shape=shape,
            offset=offset,
            af_dwell=af_seconds,
            autofocus=autofocus,
            data_root=data_root,
            run_id=run_id,
            live=view,
            should_stop=should_stop,
            on_settled=on_settled,
            on_anchor=on_anchor,
        )
    except (KeyboardInterrupt, SystemExit):
        raise
    except TypeError as exc:
        publish("error", None)
        return "rejected", str(exc)
    except BaseException:
        publish("error", None)
        _blank_quietly(microscope, caps, state)
        raise
    _blank(microscope, caps, state)
    anchors = len(result.anchors)
    progress["done"] = anchors
    publish("aborted" if result.aborted else "done", None)
    if result.aborted:
        return "done", (
            f"aborted at anchor {anchors}/{total} — archived as run {run_id}, "
            "and the partial model was discarded"
        )
    state.teach = {
        "model": model,
        "run_id": run_id,
        "n_anchors": anchors,
        "alpha_min_deg": float(min(alphas_deg)),
        "alpha_max_deg": float(max(alphas_deg)),
        "direction": _tilt_direction(alphas_deg),
        "taught_at": time.time(),
        "mag_kx": _mag_kx(view),
    }
    _publish_teach_model(view, state)
    return "done", f"taught {anchors} anchors — archived as run {run_id}"


def _beam_position_m(frame: Any, x_px: float, y_px: float) -> tuple[float, float]:
    return pixel_to_beam_position_m(
        (int(round(y_px)), int(round(x_px))),
        tuple(int(n) for n in frame.image.shape),
        float(frame.pixel_size_m),
        rot90_k=int(getattr(frame, "rot90_k", 0) or 0),
    )


def _counts(values: Any) -> list[int]:
    return np.asarray(values).ravel().round().astype(np.int64).tolist()


def _total_counts(eds_map: Any) -> list[int]:
    cube = np.asarray(eds_map.cube)
    return cube.sum(axis=-1).round().astype(np.int64).ravel().tolist()


def _energy(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _blank(microscope: Any, caps: dict[str, bool], state: "_LoopState") -> None:
    """Close the blanker, if this client has one. Raises what the scope raises."""
    if not caps.get("beam_blank"):
        return
    microscope.set_beam_blanked(True)
    state.blanked = True


def _blank_quietly(
    microscope: Any, caps: dict[str, bool], state: "_LoopState"
) -> None:
    """Same, best-effort, for the path that is already reporting a failure."""
    try:
        _blank(microscope, caps, state)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:  # noqa: BLE001 — the acquire error is the one to report
        log.warning("companion could not blank the beam after a failed acquire")


def _set_live(
    microscope: Any,
    params: dict[str, Any],
    *,
    caps: dict[str, bool],
    state: "_LoopState",
) -> None:
    """Resume or stop the live view, taking the beam with it.

    Ordering is the safety argument in both directions. Resuming unblanks
    *before* setting ``live``, so a blanker that refuses leaves the loop paused
    rather than scanning into a closed blanker and publishing black frames as
    if they were data. Stopping clears ``live`` *before* blanking, so a blanker
    that refuses still leaves acquisition stopped — the failure can only ever
    make the beam less exposed than the operator asked for, never more.

    Unblanking is conditional on this loop believing the beam is blanked: an
    operator who unblanked by hand should not have the blanker driven again
    underneath them, and a scope with no blanker at all simply resumes.
    """
    on = bool(params["on"])
    state.busy = None
    if on:
        if caps.get("beam_blank") and state.blanked:
            microscope.set_beam_blanked(False)
            state.blanked = False
        state.live = True
    else:
        state.live = False
        _blank(microscope, caps, state)


def _set_scan(
    view: CompanionView,
    params: dict[str, Any],
    *,
    state: "_LoopState",
) -> tuple[str, Optional[str]]:
    dwell_us = params.get("dwell_us")
    if dwell_us is not None:
        state.scan_dwell = float(dwell_us) * 1e-6
        view.dwell_us = float(dwell_us)
    size = params.get("size")
    if size is not None:
        state.scan_shape = (int(size), int(size))
    _publish_scan(view, state)
    return "done", (
        f"live view now {state.scan_dwell * 1e6:g} µs · "
        f"{state.scan_shape[0]}×{state.scan_shape[1]}"
    )


def _restore_bookmark(
    microscope: Any, params: dict[str, Any]
) -> tuple[str, Optional[str]]:
    """Drive the stage back to a bookmarked pose.

    The pose arrives embedded in the command (the companion resolved the id
    before queuing it), so this is the same call a notebook would make —
    :func:`nimbus.workflows.stage_bookmark.restore_state`, which already knows
    the ordering and backlash discipline the tilt series uses. Imported lazily:
    the workflows package pulls in the analysis stack, and a relay loop that
    never restores a bookmark should not pay for it at import time.

    v1 restores the stage only. Beta stays where it is (a single-tilt holder
    has none, and knocking it is worse than not restoring it) and so do beam
    shift and defocus, neither of which the companion records — silently
    undoing an autofocus is not something a click on a thumbnail should do.
    """
    from nimbus.workflows.stage_bookmark import StageBookmark, restore_state

    pose: dict[str, float] = {}
    for field in ("x", "y", "z", "alpha", "beta"):
        value = params.get(field)
        if not is_number(value):
            return "rejected", (
                f"restore_bookmark needs a finite {field} — the companion did "
                "not resolve the bookmark"
            )
        # float() is load-bearing on the wire to the scope PC: its server runs
        # numpy<2 and cannot unpickle a numpy 2.x scalar.
        pose[field] = float(value)

    bookmark = StageBookmark(
        **pose,
        beam_shift=None,
        defocus=None,
        label=str(params.get("name") or params.get("bookmark_id") or "bookmark"),
        timestamp=time.time(),
    )
    restore_state(
        microscope,
        bookmark,
        restore_xy=True,
        restore_z=True,
        restore_alpha=True,
        restore_beta=False,
        restore_beam_shift=False,
        restore_defocus=False,
        verbose=False,
    )
    return "done", None


def _axis(params: dict[str, Any], key: str) -> float:
    """One validated axis of a move, as a plain Python float.

    Absent means "do not move this axis" — the only default in the dispatcher,
    and a safe one, because :func:`validate_params` has already refused a
    *present* value that is not a finite number. The ``float()`` cast is
    load-bearing on the wire to the scope PC: its server runs numpy<2 and
    cannot unpickle a numpy 2.x scalar (see the numpy wire-version note).
    """
    value = params.get(key)
    return 0.0 if value is None else float(value)
