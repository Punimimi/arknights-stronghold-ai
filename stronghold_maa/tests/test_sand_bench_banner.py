"""Synthetic sand, warning text and short bench units. No game images needed."""
import cv2
import numpy as np
import pytest

from agent.geometry import StrongholdGeometry
from agent.onnx_brain import resolve_data_dir
from agent.vision import StrongholdVision

SAND = (105, 155, 201)
GROUND = (85, 100, 116)
ORANGE = (35, 80, 164)


def _draw_bench(crop, hole=None):
    h, w = crop.shape[:2]
    crop[:] = GROUND
    crop[round(.42*h):round(.59*h)] = SAND
    crop[round(.84*h):] = ORANGE
    for i in range(10):
        if i == hole:
            continue
        x, end = int((i+.2)*w/10), int((i+.8)*w/10)
        # The last slot only has a short silhouette below the sand seam.
        top = round(h * (.49 if i == 9 else .12))
        body = crop[top:round(.76*h), x:end]
        body[:] = (15, 25, 35)
        body[:, 0::4] = body[:, 1::4] = (180, 207, 183)


@pytest.fixture(scope="module")
def vision():
    data = resolve_data_dir()
    geo = StrongholdGeometry(data, roi_config_path=None)
    # Fixed bench geometry: synthetic stripes have no battlefield or camera cues.
    geo.update_viewport_from_image = lambda *args, **kw: None
    return StrongholdVision(geo, data)


@pytest.mark.parametrize("width", [960, 1280])
@pytest.mark.parametrize("hole", [None, *range(10)])
def test_sand_with_separate_banner_requires_ten_real_slots(vision, width, hole):
    vis = vision
    h = width * 9 // 16
    frame = np.full((h, width, 3), 56, np.uint8)
    area = vis.geo.roi_hand_area(width, h, .9)
    _draw_bench(frame[area.y:area.y+area.h, area.x:area.x+area.w], hole)
    expected = [i for i in reversed(range(10)) if i != hole]
    assert vis.detect_occupied_bench_slots(frame, k=.9) == expected
    assert vis.is_hand_full(frame, .9) is (hole is None)
    assert [s.slot for s in vis.scan_bench_slots(frame, k=.9) if s.occupied] == expected[::-1]


@pytest.mark.parametrize("bottom", [34, 36, 39, 43])
@pytest.mark.parametrize("shifted", [True, False])
def test_two_tone_warning_does_not_add_units(bottom, shifted):
    image = np.full((51, 603, 3), GROUND, np.uint8)
    image[22:bottom] = (35, 100, 145)
    image[bottom:] = ORANGE
    cv2.putText(image, "WARNING  TEXT  +  WARNING  TEXT  +  WARNING  TEXT  +  WARNING",
                (1, bottom-2), cv2.FONT_HERSHEY_SIMPLEX, .45, (233, 233, 233), 1, cv2.LINE_AA)
    assert StrongholdVision._occupied_bench_slots_from_crop(image, shifted=shifted) == []


@pytest.mark.parametrize("case", [
    "solid", "no_gap", "white_text", "weak", "three_rows", "interrupted", "narrow", "no_banner",
])
def test_later_cutoff_needs_an_unambiguous_orange_edge(case):
    crop = np.empty((51, 600, 3), np.uint8)
    _draw_bench(crop)
    if case == "no_gap":
        crop[30:43, :240] = SAND
    if case == "white_text":
        crop[29, :12] = 255
    if case == "weak":
        crop[43:] = (35, 100, 159)
    if case == "three_rows":
        crop[46:] = GROUND
    if case == "interrupted":
        crop[45] = GROUND
    if case == "narrow":
        crop[43:, 179:] = GROUND
    if case == "no_banner":
        crop[43:] = GROUND
    slots = StrongholdVision._occupied_bench_slots_from_crop(crop, shifted=False)
    assert (9 in slots) is (case == "solid")
