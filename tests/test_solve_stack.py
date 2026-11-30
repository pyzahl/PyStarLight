"""Solve stack: stop at a camera's ROI windows (black boxes), hot pixels removed before solving."""

from types import SimpleNamespace

import numpy as np

from pystarlight.stacking import remove_hot_pixels
from pystarlight.wcs import solve


class Frames:
    """A reader of given images (only what stack_frames uses)."""

    def __init__(self, images):
        self.images = images

    def __len__(self):
        return len(self.images)

    def frames(self, start, stop):
        for i in range(start, stop + 1):
            yield SimpleNamespace(image=self.images[i])


def sky(seed, shape=(60, 80)):
    img = np.random.default_rng(seed).normal(1500, 20, shape)
    img[30:33, 40:43] += 2000                                    # a star
    return np.clip(img, 0, None).astype(np.uint16)


def test_black_boxes_ignore_single_zeros():
    img = sky(0)
    img[5, 5] = img[20, 60] = 0                                  # clipped background: not boxes
    assert not solve.black_boxes(img).any()
    img[:, 50:] = 0                                              # a ROI window ends here
    box = solve.black_boxes(img)
    assert box[:, 50:].all() and not box[:, :49].any()


def test_stack_stops_when_the_black_boxes_change():
    full = [sky(i) for i in range(3)]
    roi = []
    for i in range(3, 8):
        r = sky(i)
        r[:, 50:] = 0
        roi.append(r)
    info = {}
    st = solve.stack_frames(Frames(full + roi), 0, 16, info)
    assert info == {'frames': 3, 'black_px': 0}
    st = solve.stack_frames(Frames(roi + full), 0, 16, info)
    assert info['frames'] == 5 and info['black_px'] == 60 * 30
    assert abs(float(st[:, 50:].mean()) - 1500) < 10             # filled with the background: no edge


def test_hot_pixels_go_faint_sharp_stars_stay():
    img = sky(1).astype(np.float32)
    img[10, 10] += 3000                                          # a hot pixel
    img[45, 20] += 200                                           # a faint star: 10 sigma peak ...
    img[44:47, 19:22] += 60                                      # ... with 3 sigma neighbours
    img[45, 20] -= 60
    out = remove_hot_pixels(img, k=6.0, k_neighbour=2.5, neighbour_share=0.2)
    assert abs(out[10, 10] - 1500) < 100
    assert out[45, 20] == img[45, 20] and out[31, 41] == img[31, 41]
    assert remove_hot_pixels(img, k=6.0)[45, 20] != img[45, 20]  # the old rule took it for a hot pixel
