"""The MDP reports PixelsPerMeter per field, not per raster pixel.

Measured on the F200 on 2026-08-24 by acquiring one field through both
controllers. They showed the same field; the scale bars differed by exactly the
raster width, which is the whole finding:

    TEM  512 px, mag 30000  ->  ppm    2560,  1.302e-08 m/px
    MDP  512 px, mag 30000  ->  ppm 1310720,  2.543e-11 m/px

1310720 / 2560 = 512 = N. So the MDP value must be multiplied by the number of
samples across the field — which makes the field of view independent of how
finely it is sampled, as a field of view has to be.
"""

from __future__ import annotations

import types

import pytest

zmq = pytest.importorskip("zmq", reason="the server module imports pyzmq")

from nimbus.servers.jeol.server import JEOLControl  # noqa: E402

TEM_PPM = 2560.0


def _pixel_size(ppm, magnification, n, samples_per_field=1):
    control = JEOLControl.__new__(JEOLControl)
    control._eos = types.SimpleNamespace(GetMagValue=lambda: (magnification,))
    detector = types.SimpleNamespace(
        get_detectorsetting=lambda: {
            "OutputImageInformation": {
                "PixelsPerMeter": {"Horizontal": ppm, "Vertical": ppm}
            }
        }
    )
    return control._pixel_size_m(
        (n, n), det=detector, samples_per_field=samples_per_field
    )


def test_the_tem_detector_is_unchanged():
    """Its calibration reproduces FEMTUS's own numbers and must not move."""
    assert _pixel_size(TEM_PPM, 30000, 512) == pytest.approx(1.3020833333e-08)


@pytest.mark.parametrize(
    "ppm,magnification,n,expected_field",
    [
        pytest.param(1310720.0, 30000, 512, 6.6667e-06, id="today_512_30k"),
        # An independent earlier reading, at a different raster and a different
        # magnification. It has to land on the same rule or the rule is a
        # coincidence fitted to one measurement.
        pytest.param(81920.0, 300000, 128, 6.6667e-07, id="earlier_128_300k"),
    ],
)
def test_the_mdp_field_matches_the_tem_field(ppm, magnification, n,
                                             expected_field):
    pixel = _pixel_size(ppm, magnification, n, samples_per_field=n)
    assert pixel * n == pytest.approx(expected_field, rel=1e-4)

    # And the same field the validated TEM calibration gives at that
    # magnification — which is the actual claim, not just internal consistency.
    tem_field = 512 / (TEM_PPM * magnification)
    assert pixel * n == pytest.approx(tem_field, rel=1e-4)


def test_the_two_controllers_agree_at_one_field():
    """The measurement that produced the rule: same field, same scale."""
    tem = _pixel_size(TEM_PPM, 30000, 512)
    mdp = _pixel_size(1310720.0, 30000, 512, samples_per_field=512)

    assert mdp == pytest.approx(tem, rel=1e-9)


def test_the_correction_is_the_raster_width_not_a_constant():
    """512 was the frame size, not a magic number.

    Hard-coding 512 would be right today and wrong at every other raster — the
    same mistake as baking one instrument's sweep time into a shared path.
    """
    coarse = _pixel_size(1310720.0, 30000, 256, samples_per_field=256)
    fine = _pixel_size(1310720.0, 30000, 512, samples_per_field=512)

    assert fine == pytest.approx(coarse * 2), (
        "halving the sampling must halve the pixel pitch for a fixed ppm"
    )


def test_sampling_does_not_change_the_field_for_the_tem_path():
    """samples_per_field defaults to 1, so nothing that was correct moves."""
    assert _pixel_size(TEM_PPM, 30000, 256) == _pixel_size(TEM_PPM, 30000, 512)
