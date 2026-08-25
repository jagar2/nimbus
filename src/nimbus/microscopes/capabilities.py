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
        #: Seconds at each pixel, once per pass, and the number of passes over
        #: the grid. These are the two numbers that determine a map on any
        #: instrument, so they belong here; ``eds_dwell`` is then the resulting
        #: total, recorded rather than divided up into a sweep count.
        #:
        #: FEMTUS's ``collection_mode`` is deliberately **absent** — it is one
        #: vendor's notion of how to terminate, and an instrument that has only
        #: one way to collect should not have to accept an argument naming it.
        dwell_per_pixel: float = ...,
        sweep_count: int = ...,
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

    def get_defocus(self) -> float:
        """Current defocus in metres.

        Read-only companion to the two setters, which already had to read the
        value in order to return it. Note the unit: NXem types ``defocus`` as
        NX_LENGTH, so a vendor exposing only a raw lens DAC cannot satisfy this
        without a calibration.
        """
        ...


@runtime_checkable
class InstrumentState(Protocol):
    """Read the instrument's scalar state in a **single** round trip.

    Deliberately one method returning a dict rather than a dozen individual
    getters, for two reasons.

    *Clock skew.* The hard constraint is one full snapshot per acquisition,
    taken at acquisition time and never reconciled from separate logs. Twelve
    getters over a network transport are twelve round trips at twelve different
    moments; one call is one moment. On JEOL this matters more still, because
    column state, detector settings and EDS status live behind three separate
    services.

    *Partial support is the norm.* Vendors differ per field, not per group —
    JEOL exposes high tension but may expose no beam current at all, and its
    defocus is a raw DAC. A twelve-method protocol nobody can fully implement
    is not a contract. Implementations return every key in
    ``INSTRUMENT_STATE_FIELDS`` and set unavailable ones to ``None``, so a gap
    is visible rather than absent.
    """

    def get_instrument_state(self) -> dict[str, object]: ...


@runtime_checkable
class ScreenReadable(Protocol):
    """Can report where the fluorescent screen is.

    Split out from ``ScreenControl`` when JEOL arrived, because the two are
    genuinely separate capabilities and bundling them made the metadata lie.
    JEOL can read the screen position but must never move it —
    ``Detector3.SetScreen`` is on the ``SAFETY.md`` DO NOT TOUCH list — so an
    instrument that satisfied only half of a combined protocol was recorded by
    ``acquisition_snapshot`` as unable to read it at all.

    Read capability is what the snapshot needs; drive capability is a
    different question and belongs to ``ScreenControl`` below.
    """

    def get_screen_position(self) -> ScreenPosition: ...


@runtime_checkable
class ScreenControl(ScreenReadable, Protocol):
    """Can also drive the screen. Strictly stronger than ``ScreenReadable``.

    TFS satisfies this; JEOL deliberately does not.
    """

    def screen_up(self) -> None: ...

    def screen_down(self) -> None: ...


@runtime_checkable
class BeamBlanker(Protocol):
    """Read and set the beam blanker.

    Optional: not every instrument exposes it, and an acquisition on one that
    does not is still valid. Gate with ``isinstance`` like the other
    capabilities.

    The contract is **state-restoring**, and that is the whole design. A
    caller unblanks to acquire and puts back what it found, so an operator who
    blanked deliberately — a beam-sensitive specimen, or stepping away — does
    not return to an irradiated sample. Leaving the beam on is the risk;
    reading the blanker never was.
    """

    def get_beam_blanked(self) -> bool: ...

    def set_beam_blanked(self, blanked: bool) -> bool: ...


@runtime_checkable
class DetectorMechanics(Protocol):
    """Can move the HAADF detector in and out of the beam path.

    Optional and vendor-specific: JEOL exposes it, TFS does not. Gate with
    ``isinstance`` like every other optional capability here.

    Separate from ``STEMImager`` on purpose. Acquiring a HAADF frame and moving
    the detector that acquires it are different powers, and a vendor may have
    the first without the second — the same reason ``ScreenReadable`` was split
    from ``ScreenControl`` when JEOL arrived.

    **This exists because the modalities conflict.** An inserted HAADF sits in
    the beam path, so the camera cannot see past it and diffraction requires
    retracting it first. Any workflow acquiring both has to sequence that, and
    sequencing is the workflow's decision — this protocol only provides the
    means.
    """

    def get_detector_inserted(self) -> bool: ...

    def insert_detector(self) -> bool: ...

    def retract_detector(self) -> bool: ...
