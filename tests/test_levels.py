"""Display levels: the star field without an OSD (plot.osd_rows / field), the brightest star's peak
(plot.peak), and the viewer's levels slider up to that peak, not the OSD's text or a hot pixel."""

import numpy as np
import pytest

from pystarlight import plot


def frame(h=310, w=408, sky=1600.0, noise=40.0, star=6000.0, seed=0, osd='bar'):
    """A sky with three stars (one near the bottom edge band), a hot pixel, and an OSD at the bottom:
    'bar' = a black strip with white text (DVTI), 'text' = white text over the sky, None = none."""
    rng = np.random.default_rng(seed)
    img = sky + rng.normal(0, noise, (h, w))
    yy, xx = np.mgrid[:h, :w]
    for (y, x, f) in ((100, 120, star), (200, 300, 0.5 * star), (h - 40, 60, 0.3 * star)):
        img += f * np.exp(-((yy - y) ** 2 + (xx - x) ** 2) / (2 * 1.2 ** 2))
    img[150, 200] = 60000.0                      # a hot pixel
    if osd:
        band = slice(h - 16, h)
        if osd == 'bar':
            img[band] = rng.normal(5, 2, (16, w))
        text = rng.random((10, w)) < 0.3                 # characters: about a third of the pixels
        img[h - 13:h - 3][text] = 65520.0
    return np.clip(img, 0, 65535)


@pytest.mark.parametrize('osd', ['bar', 'text'])
def test_osd_found_and_left_out(osd):
    img = frame(osd=osd)
    first, stop = plot.osd_rows(img)
    assert first == 0 and 288 <= stop <= 295             # bar from row 294, text from 297; 2 rows more
    rows, cols = plot.field(img)
    assert rows.stop <= 295 and cols.start >= 4 and cols.stop <= 404
    assert img[rows, cols].max() < 65000                 # the text is gone (the hot pixel stays)


def test_no_osd_no_rows_lost():
    img = frame(osd=None)                                # a star in the bottom band is no OSD
    assert plot.osd_rows(img) == (0, img.shape[0])
    rows, _ = plot.field(img)
    assert rows.start == max(4, int(plot.EDGE_MARGIN * img.shape[0]))


def test_peak_ignores_a_hot_pixel():
    img = frame(osd=None)
    assert 1600 + 0.4 * 6000 < plot.peak(img) < 1600 + 6000 + 200    # 2x2 core of a 1.2 px star
    assert img.max() == 60000.0


def test_viewer_slider_ends_at_the_brightest_star(tmp_path):
    from pystarlight.viewer import Viewer
    from test_pipeline import write_ser
    p = tmp_path / 'faint.ser'
    write_ser(p, [frame(h=240, w=320, seed=i) for i in range(6)])      # the test writer's size
    v = Viewer(str(p))
    bottom, top = v._lev_range
    assert 1600 + 0.4 * 6000 < top < 1600 + 6000 + 300   # the star's peak, not 65520 (OSD) or 60000
    assert v.hi < top and v.lo > 1000                     # zscale of the field: not pulled by the bar
    a, b = v.levels.val                                   # log scale: the knobs are well apart
    assert (b - a) / (v.levels.valmax - v.levels.valmin) > 0.1
    assert (b - a) / (v.levels.valmax - v.levels.valmin) > 2 * (v.hi - v.lo) / (top - bottom)
    assert v._from_u(a) == pytest.approx(v.lo) and v._from_u(b) == pytest.approx(v.hi)


def test_upper_level_as_a_magnitude(tmp_path):
    """Once stars with magnitudes are identified, the levels text names the magnitude of a star whose
    peak reaches the upper level: zero point from the stars' peaks above the local sky."""
    from pystarlight.viewer import Viewer
    from pystarlight.wcs.identify import FieldStar
    from test_pipeline import write_ser
    p = tmp_path / 'faint.ser'
    write_ser(p, [frame(h=240, w=320, osd=None, seed=i) for i in range(3)])
    v = Viewer(str(p))
    assert 'G' not in v.levels.valtext.get_text()        # nothing identified yet
    peak = plot.peak(v.image[90:111, 110:131]) - np.median(v.image)
    v.ap_stars = {'ref1': FieldStar(x=120, y=100, flux=1.0, fwhm=2.8, saturated=False, gmag=10.0)}
    v.draw_stars()
    text = v.levels.valtext.get_text()
    band, m = v._peak_mag(v.hi)
    assert band == 'G' and text.endswith(f'G{m:.1f}')
    assert v._peak_mag(1600 + peak) == ('G', pytest.approx(10.0, abs=0.1))   # the star's own peak: G 10
    assert v._peak_mag(1000) is None                     # below the sky: no magnitude
