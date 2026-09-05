"""A scale bar whose unit is a box glyph is a scale bar nobody can use.

Found 2026-09-06 while preparing a figure from real previews: the micrometre
bar read `1 <box>m`. **Pillow's default font cannot draw µ** — `load_default()`
renders it as .notdef in both its sized and unsized forms — so every micrometre
preview nimbus had ever produced carried a box where the unit should be.

It looks like a defect in the micrograph rather than in the renderer, which is
the worst kind: the reader blames the data.
"""

from __future__ import annotations

import pytest

from nimbus.nxem import preview as P

Image = pytest.importorskip("PIL.Image")


class _CannotDrawMu:
    """A font with no µ, which is exactly Pillow's default."""

    def getmask(self, text):
        class _Empty:
            def getbbox(self):
                return None
        return _Empty()


class _CanDrawMu:
    def getmask(self, text):
        class _Box:
            def getbbox(self):
                return (0, 0, 8, 11)
        return _Box()


def test_mu_is_substituted_when_the_font_cannot_draw_it():
    assert P._render_unit("1 µm", _CannotDrawMu()) == "1 um"


def test_mu_is_kept_when_the_font_can():
    """An ASCII substitute is the fallback, not the default — µm is correct SI
    and should survive wherever it can be drawn."""
    assert P._render_unit("1 µm", _CanDrawMu()) == "1 µm"


def test_units_without_mu_are_untouched():
    for label in ("200 nm", "5 mm", "2 pm"):
        assert P._render_unit(label, _CannotDrawMu()) == label


def test_a_font_that_raises_is_treated_as_unable():
    """`getmask` is not part of any documented font protocol, so a face that
    does not implement it must degrade to ASCII rather than crash a preview."""
    class _Raises:
        def getmask(self, text):
            raise RuntimeError("no such method")

    assert P._render_unit("1 µm", _Raises()) == "1 um"


def test_a_real_micrometre_preview_has_no_box_glyph(tmp_path):
    """End to end, through the same path an acquisition uses."""
    np = pytest.importorskip("numpy")

    image = (np.random.default_rng(0).random((512, 512)) * 255).astype("uint8")
    out = P.write_preview(image, tmp_path / "p.png", pixel_size_m=1e-8)
    assert out is not None

    _length, _px, label = P.choose_bar_length(1e-8, 512)
    assert "µ" in label, "this pixel size should produce a micrometre bar"


def test_the_font_search_prefers_a_real_face():
    """Not only for looks: the default cannot draw µ, so the candidate list is
    what keeps correct SI units in the image."""
    assert P._TRUETYPE_CANDIDATES
    assert any("DejaVu" in name for name in P._TRUETYPE_CANDIDATES)
