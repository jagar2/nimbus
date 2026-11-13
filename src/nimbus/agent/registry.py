"""What an agent may request: the experiment registry and its validator.

One entry per experiment an agent can ask for. Each says what it runs, which
parameters it takes and within which bounds, what it needs from the
instrument, what it does physically, and which permission it needs. The MCP
tools are generated from these entries, so adding an experiment never means
hand-writing a tool, and a bound cannot be stated in a tool and forgotten in
the validator.

**Two kinds of limit, kept apart.**

- **Bounds** on a parameter are this interface's *policy*: what an agent may
  ask for at all. They are the same on every instrument and are part of the
  tool schema, so a malformed call is refused before it reaches the
  coordinator.
- **Instrument ceilings** come from a *limits profile* for the instrument the
  session drives (or, on the simulator, stands in for). Each one names the
  measurement behind it. They are narrower than the bounds and never wider.

The shared experiment layer deliberately imposes no instrument ceiling
(``run_eds_map``: one vendor's limit must not cap another's hardware), and the
JEOL server treats its 90 ms EDS ceiling as one instrument's measurement. An
agent is held to the profile anyway: refusing a request the hardware might
have taken costs a retry by a person; accepting one that collects nothing, or
worse, costs the specimen. Scripts are unaffected.

Validation is strict: unknown parameters, wrong types (``True`` is not a
number, ``"128"`` is not an integer) and non-finite numbers are refused, not
coerced.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Mapping

from ..metadata.conventions import canonical_sample_id

Permission = Literal["read", "acquire", "workflow"]
Kind = Literal["integer", "number", "string"]

_REQUIRED = object()


class Refusal(ValueError):
    """A request the registry will not pass on. ``code`` is stable for tools."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class Param:
    name: str
    kind: Kind
    doc: str
    default: Any = _REQUIRED
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[Any, ...] = ()
    unit: str | None = None

    @property
    def required(self) -> bool:
        return self.default is _REQUIRED

    def schema(self) -> dict[str, Any]:
        schema: dict[str, Any] = {"type": self.kind, "description": self.describe()}
        if self.choices:
            schema["enum"] = list(self.choices)
        if self.minimum is not None:
            schema["minimum"] = self.minimum
        if self.maximum is not None:
            schema["maximum"] = self.maximum
        if not self.required:
            schema["default"] = self.default
        return schema

    def describe(self) -> str:
        unit = f" [{self.unit}]" if self.unit else ""
        return f"{self.doc}{unit}"

    def check(self, value: Any) -> Any:
        if self.kind == "string":
            if type(value) is not str:
                raise Refusal("invalid_parameters", f"{self.name} must be a string")
        elif self.kind == "integer":
            if type(value) is not int:
                raise Refusal("invalid_parameters", f"{self.name} must be an integer")
        else:
            if type(value) not in (int, float) or not math.isfinite(value):
                raise Refusal("invalid_parameters", f"{self.name} must be a finite number")
            value = float(value)
        if self.choices and value not in self.choices:
            raise Refusal("invalid_parameters",
                          f"{self.name} must be one of {list(self.choices)}")
        if self.minimum is not None and value < self.minimum:
            raise Refusal("invalid_parameters", f"{self.name} must be at least {self.minimum}")
        if self.maximum is not None and value > self.maximum:
            raise Refusal("invalid_parameters", f"{self.name} must be at most {self.maximum}")
        return value

    def public(self) -> dict[str, Any]:
        out = {k: v for k, v in self.schema().items() if k != "description"}
        return {"name": self.name, "doc": self.doc, "unit": self.unit, **out}


@dataclass(frozen=True)
class Limit:
    """One instrument ceiling, with the measurement that justifies it."""

    experiment: str
    parameter: str
    maximum: float
    unit: str
    source: str


@dataclass(frozen=True)
class Profile:
    id: str
    description: str
    limits: tuple[Limit, ...] = ()

    def for_experiment(self, experiment: str) -> tuple[Limit, ...]:
        return tuple(limit for limit in self.limits if limit.experiment == experiment)

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "description": self.description,
                "limits": [vars(limit) for limit in self.limits]}


#: Runs an experiment on the instrument. Gets the scope, the validated
#: arguments, the index of the run within the request, and the archiving
#: arguments every entry point takes. Must archive through ``archived_run``.
Runner = Callable[..., Any]


@dataclass(frozen=True)
class Experiment:
    id: str
    doc: str
    permission: Permission
    params: tuple[Param, ...]
    #: Instrument methods the experiment calls; checked against the scope.
    requires: tuple[str, ...]
    #: What happens physically. Shown to the agent and to the operator.
    effects: tuple[str, ...]
    #: Reversibility class: ``beam`` means beam exposure only -- no optics,
    #: stage or detector state is left changed.
    reversibility: str
    runner: Runner = field(repr=False, compare=False)
    #: Beam-on seconds per run, for the session budget. An estimate of scan
    #: and dwell time, not a dose.
    beam_seconds: Callable[[Mapping[str, Any]], float] = field(repr=False, compare=False)
    #: How many archived runs one request produces.
    runs: int = 1
    #: How an agent asks for it, when not through its generated tool: the
    #: frame experiments predate the registry and keep their hand-written
    #: tools. Empty means the generated ``request_<id>``.
    via: tuple[str, ...] = ()

    @property
    def tool(self) -> str:
        """The name of the tool generated for this entry."""
        return f"request_{self.id}"

    @property
    def tools(self) -> tuple[str, ...]:
        """Every way an agent can request it, as it would call it."""
        return self.via or (self.tool,)

    def validate(self, arguments: Mapping[str, Any], profile: Profile) -> dict[str, Any]:
        if not isinstance(arguments, Mapping):
            raise Refusal("invalid_parameters", "arguments must be an object")
        known = {p.name for p in self.params}
        unknown = set(arguments) - known
        if unknown:
            raise Refusal("invalid_parameters", f"unknown parameter(s): {sorted(unknown)}")
        out: dict[str, Any] = {}
        for param in self.params:
            if param.name in arguments:
                out[param.name] = param.check(arguments[param.name])
            elif param.required:
                raise Refusal("invalid_parameters", f"{param.name} is required")
            else:
                out[param.name] = param.default
        if "sample_id" in out:
            try:
                out["sample_id"] = canonical_sample_id(out["sample_id"])
            except ValueError as exc:
                raise Refusal("invalid_parameters", str(exc)) from None
        for limit in profile.for_experiment(self.id):
            value = out.get(limit.parameter)
            if value is not None and value > limit.maximum:
                raise Refusal(
                    "instrument_limit",
                    f"{limit.parameter}={value} {limit.unit} is above the "
                    f"{limit.maximum} {limit.unit} ceiling of the {profile.id} "
                    f"profile ({limit.source})",
                )
        return out

    def schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {p.name: p.schema() for p in self.params},
            "required": [p.name for p in self.params if p.required],
            "additionalProperties": False,
        }

    def describe(self, profile: Profile) -> str:
        lines = [self.doc, "Effects: " + "; ".join(self.effects) + "."]
        for limit in profile.for_experiment(self.id):
            lines.append(f"On this instrument ({profile.id}) {limit.parameter} "
                         f"is at most {limit.maximum} {limit.unit}.")
        lines.append("Requires separate local operator approval.")
        return " ".join(lines)

    def public(self, profile: Profile) -> dict[str, Any]:
        return {
            "id": self.id, "tools": list(self.tools), "doc": self.doc,
            "permission": self.permission, "runs": self.runs,
            "effects": list(self.effects), "reversibility": self.reversibility,
            "requires": list(self.requires),
            "parameters": [p.public() for p in self.params],
            "instrument_limits": [vars(limit) for limit in profile.for_experiment(self.id)],
        }


# --- the entries ------------------------------------------------------------------

_SAMPLE = Param("sample_id", "string", "Sample identifier, e.g. fkf-au-20261112-01")
_SURVEY_SIZE = Param("survey_size", "integer", "HAADF survey frame edge, pixels",
                     default=128, choices=(64, 128, 256))
_SURVEY_DWELL = Param("survey_dwell_s", "number", "HAADF survey dwell per pixel",
                      default=1e-6, minimum=1e-7, maximum=1e-5, unit="s")


def _frame_seconds(size: int, dwell: float) -> float:
    return size * size * dwell


def _run_frame(scope, args, index, *, data_root, run_id, decisions):
    from ..experiments.single_frame import run_single_frame

    return run_single_frame(
        scope, sample_id=args["sample_id"], dwell=args["dwell_s"],
        shape=(args["size"], args["size"]), data_root=data_root, run_id=run_id,
        decisions=decisions,
    )


_FRAME_PARAMS = (
    _SAMPLE,
    Param("size", "integer", "Frame edge, pixels", default=128, choices=(64, 128, 256)),
    Param("dwell_s", "number", "Dwell per pixel", default=1e-6,
          minimum=1e-7, maximum=1e-5, unit="s"),
)


def _position(scope, args) -> tuple[tuple[float, float], tuple[float, float]]:
    """Survey-field fractions -> (beam position in metres, beam fraction).

    Through the shared geometry helpers, so orientation follows the same
    convention as the particle loop. The pixel size is the simulator's fixed
    one: a hardware adapter needs the survey's real calibration instead.
    """
    from ..microscopes.geometry import pixel_to_beam_position_m, pixel_to_normalised

    pixel_size = getattr(scope, "HAADF_PIXEL_SIZE_M", None)
    if pixel_size is None:
        raise Refusal("capability_unavailable",
                      "this instrument has no fixed survey pixel size; point "
                      "positions need a calibrated survey (hardware adapter)")
    n = args["survey_size"]
    pixel = (round((args["row_fraction"] + 1) / 2 * (n - 1)),
             round((args["col_fraction"] + 1) / 2 * (n - 1)))
    rot = int(getattr(scope, "HAADF_ROT90_K", 0))
    metres = pixel_to_beam_position_m(pixel, (n, n), pixel_size, rot)
    fraction = pixel_to_normalised(pixel, (n, n), rot)
    return metres, fraction


def _run_point_eds(scope, args, index, *, data_root, run_id, decisions):
    from ..experiments.point_eds import run_point_eds

    metres, fraction = _position(scope, args)
    n = args["survey_size"]
    return run_point_eds(
        scope, sample_id=args["sample_id"], beam_position_m=metres,
        beam_fraction=fraction, eds_dwell=args["eds_dwell_s"],
        haadf_dwell=args["survey_dwell_s"], shape=(n, n),
        data_root=data_root, run_id=run_id, decisions=decisions,
    )


def _run_eds_map(scope, args, index, *, data_root, run_id, decisions):
    from ..experiments.eds_map import run_eds_map

    n = args["survey_size"]
    return run_eds_map(
        scope, sample_id=args["sample_id"], method="native",
        scan_shape=(args["rows"], args["cols"]),
        eds_dwell_per_pixel=args["dwell_per_pixel_s"], sweeps=args["sweeps"],
        haadf_shape=(n, n), haadf_dwell=args["survey_dwell_s"],
        data_root=data_root, run_id=run_id, decisions=decisions,
    )


_FRACTION_DOC = ("Position in the survey field as a fraction from the centre "
                 "(-1 = one edge, 0 = centre, +1 = the other edge)")

EXPERIMENTS: dict[str, Experiment] = {e.id: e for e in (
    Experiment(
        id="single_frame",
        doc="Acquire one HAADF frame.",
        permission="acquire",
        params=_FRAME_PARAMS,
        requires=("acquire_haadf",),
        effects=("one HAADF scan", "one archived NXem run (acquisition.nxs)"),
        reversibility="beam",
        runner=_run_frame,
        beam_seconds=lambda a: _frame_seconds(a["size"], a["dwell_s"]),
        via=("acquire_single_frame", 'request_workflow(workflow="single_frame")'),
    ),
    Experiment(
        id="preview_pair",
        doc="Acquire two HAADF frames with the same settings.",
        permission="workflow",
        params=_FRAME_PARAMS,
        requires=("acquire_haadf",),
        effects=("two HAADF scans", "two archived NXem runs"),
        reversibility="beam",
        runner=_run_frame,
        beam_seconds=lambda a: _frame_seconds(a["size"], a["dwell_s"]),
        runs=2,
        via=('request_workflow(workflow="preview_pair")',),
    ),
    Experiment(
        id="point_eds",
        doc=("HAADF survey, beam parked at one position, then one EDS "
             "spectrum. No diffraction."),
        permission="acquire",
        params=(
            _SAMPLE,
            Param("row_fraction", "number", _FRACTION_DOC, default=0.0,
                  minimum=-0.95, maximum=0.95),
            Param("col_fraction", "number", _FRACTION_DOC, default=0.0,
                  minimum=-0.95, maximum=0.95),
            Param("eds_dwell_s", "number", "EDS collection time at the point",
                  minimum=0.01, maximum=30.0, unit="s"),
            _SURVEY_SIZE, _SURVEY_DWELL,
        ),
        requires=("acquire_haadf", "acquire_eds"),
        effects=("one HAADF survey scan", "beam parked at one point for the EDS dwell",
                 "one archived NXem run"),
        reversibility="beam",
        runner=_run_point_eds,
        beam_seconds=lambda a: (_frame_seconds(a["survey_size"], a["survey_dwell_s"])
                                + a["eds_dwell_s"]),
    ),
    Experiment(
        id="eds_map",
        doc=("HAADF survey, then a spectrum image over a rows x cols grid, "
             "acquired natively by the spectrometer in repeated sweeps."),
        permission="acquire",
        params=(
            _SAMPLE,
            Param("rows", "integer", "Map rows", default=16, minimum=4, maximum=64),
            Param("cols", "integer", "Map columns", default=16, minimum=4, maximum=64),
            Param("dwell_per_pixel_s", "number", "EDS dwell per map pixel per sweep",
                  minimum=0.001, maximum=1.0, unit="s"),
            Param("sweeps", "integer", "Passes over the whole grid", default=1,
                  minimum=1, maximum=50),
            _SURVEY_SIZE, _SURVEY_DWELL,
        ),
        requires=("acquire_haadf", "acquire_eds_map"),
        effects=("one HAADF survey scan",
                 "beam rastered over the map grid for sweeps x pixels x dwell",
                 "one archived NXem run"),
        reversibility="beam",
        runner=_run_eds_map,
        beam_seconds=lambda a: (_frame_seconds(a["survey_size"], a["survey_dwell_s"])
                                + a["sweeps"] * a["rows"] * a["cols"]
                                * a["dwell_per_pixel_s"]),
    ),
)}

#: Experiments nimbus has that an agent may not request, and why. Listed so an
#: agent can say why a request is refused rather than guess at a near miss.
EXCLUDED: dict[str, str] = {
    "point_ed": ("diffraction on a bottom-mounted camera is a hardware risk and "
                 "needs a scientist beside the column"),
    "saed": "diffraction on a bottom-mounted camera; needs a scientist beside the column",
    "point_multimodal": "includes diffraction; needs a scientist beside the column",
    "tilt_series": "moves the stage through a long series; not a single acquisition",
    "particle_loop": "a closed loop; an agent requests one acquisition at a time",
    "nanobeam_alignment": "writes optics; the alignment engine runs only under the operator",
}

PROFILES: dict[str, Profile] = {p.id: p for p in (
    Profile(
        id="jeol-f200",
        description="JEOL JEM-F200 with FEMTUS EDS, as measured on the column.",
        limits=(
            Limit(
                experiment="eds_map", parameter="dwell_per_pixel_s", maximum=0.09,
                unit="s",
                source=("measured on the JEM-F200, 2026-08-25: FEMTUS accepts "
                        "over-range DwellTime and collects nothing (5 s reached "
                        "0 of 64 pixels twice); its server refuses above 90 ms"),
            ),
        ),
    ),
    Profile(
        id="unprofiled",
        description=("No instrument ceilings recorded. Only the interface's own "
                     "bounds apply."),
    ),
)}
