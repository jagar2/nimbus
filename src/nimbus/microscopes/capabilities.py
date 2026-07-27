from __future__ import annotations

from typing import Protocol, runtime_checkable

from .types import (
    DiffractionFrame,
    EDSMap,
    EDSSpectrum,
    HAADFFrame,
    ScreenPosition,
    StagePosition,
)


@runtime_checkable
class STEMImager(Protocol):
    def acquire_haadf(
        self,
        dwell: float,
        shape: tuple[int, int],
        offset: tuple[float, float] = (0.0, 0.0),
        park_beam_at: tuple[float, float] | None = None,
    ) -> HAADFFrame: ...


@runtime_checkable
class EDSSpectrometer(Protocol):
    def acquire_eds(
        self,
        beam_position: tuple[float, float],
        dwell: float,
        dispersion_index: int = ...,
        spot_size: int = ...,
    ) -> EDSSpectrum: ...


@runtime_checkable
class EDSMapper(Protocol):
    """Native spectrum-imaging capability: acquire a full EDS map in one call.

    Distinct from the software-rastered ``eds_map_scan`` workflow (which only
    needs ``STEMImager + EDSSpectrometer``); this marks instruments that drive
    the whole grid server-side (e.g. TIA ``AcquireSet`` over a full
    ``PositionCollection``).
    """

    def acquire_eds_map(
        self,
        scan_shape: tuple[int, int],
        eds_dwell: float,
        haadf_dwell: float,
        haadf_shape: tuple[int, int],
        offset: tuple[float, float] = (0.0, 0.0),
        dispersion_index: int = ...,
        spot_size: int = ...,
    ) -> EDSMap: ...


@runtime_checkable
class Diffractor(Protocol):
    def acquire_ed(
        self,
        exposure: float,
        image_size: int = ...,
        binning: int = ...,
        spot_size: int = ...,
    ) -> DiffractionFrame: ...


@runtime_checkable
class Tiltable(Protocol):
    def move_stage_by(
        self,
        dx: float = 0.0,
        dy: float = 0.0,
        dz: float = 0.0,
        da: float = 0.0,
        db: float = 0.0,
        speed: float | None = None,
    ) -> StagePosition: ...

    def get_stage_position(self) -> StagePosition: ...


class DualTiltable(Tiltable, Protocol):
    """Both alpha and beta tilt usable. Runtime detection (via Stage.Holder)
    lands in PR 2; for now this is a marker subclass of Tiltable."""


@runtime_checkable
class LiveScannable(Protocol):
    def start_live_scan(
        self,
        dwell: float,
        shape: tuple[int, int],
        offset: tuple[float, float] = (0.0, 0.0),
    ) -> None: ...

    def stop_live_scan(self) -> None: ...


@runtime_checkable
class FocusControl(Protocol):
    def set_defocus(self, df_m: float) -> float: ...

    def change_defocus(self, df_m: float) -> float: ...


@runtime_checkable
class BeamShiftable(Protocol):
    """Backlash-free fine field-of-view corrector via ``Illumination.Shift``.

    In STEM a static probe deflection translates the whole FOV on the sample.
    Values are native TIA shift units; the image-metres mapping is calibrated
    per session (see the beam-shift calibration workflow), not assumed.
    """

    def get_beam_shift(self) -> dict[str, float]: ...

    def set_beam_shift(self, x: float, y: float) -> dict[str, float]: ...

    def add_beam_shift(self, dx: float, dy: float) -> dict[str, float]: ...


@runtime_checkable
class BeamBlankable(Protocol):
    """Explicit beam-blanker control via ``Illumination.BeamBlanked``.

    Blanking deflects the beam off the sample without closing the column
    valves — the cheap dose guard between acquisitions. Instruments that only
    blank implicitly around exposures do not satisfy this protocol.

    Scope: this is a **client-side shape check only**. ``isinstance`` against a
    remote wrapper (``TFSMicroscopeBase``) passes as soon as the methods exist
    locally — including when the server at the other end of the socket predates
    the ``blank_beam`` route. For remote truth call
    ``TFSMicroscopeBase.probe_beam_blank()``, which makes one real round trip.
    """

    def set_beam_blank(self, on: bool) -> bool: ...

    def get_beam_blank(self) -> bool: ...


@runtime_checkable
class MagnificationReadable(Protocol):
    """STEM magnification read-back (``Illumination.StemMagnification``).

    Separate from ``set_stem_magnification``: a client may be able to command
    a magnification on a server that predates the read-back route, so the
    remote view can't assume one implies the other.

    Scope: client-side shape check only, as for :class:`BeamBlankable` — the
    remote answer comes from
    ``TFSMicroscopeBase.probe_stem_magnification()``.
    """

    def get_stem_magnification(self) -> float: ...


@runtime_checkable
class ScreenControl(Protocol):
    def screen_up(self) -> None: ...

    def screen_down(self) -> None: ...

    def get_screen_position(self) -> ScreenPosition: ...
