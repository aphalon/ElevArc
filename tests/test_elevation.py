"""Tests for AWS Terrarium RGB elevation decoding and deadband ascent calculation."""

from io import BytesIO
import numpy as np
from PIL import Image
import pytest

from backend.elevation import (
    calculate_ascent_descent,
    decode_terrarium_png_bytes,
    decode_terrarium_rgb,
    sample_tile_bilinear,
)


def test_decode_terrarium_rgb():
    # Sea level: (128 * 256 + 0 + 0/256) - 32768 = 0.0
    assert decode_terrarium_rgb(128, 0, 0) == pytest.approx(0.0)
    # 500m: 32768 + 500 = 33268 -> R = 129 (129*256=33024), G = 244, B = 0
    assert decode_terrarium_rgb(129, 244, 0) == pytest.approx(500.0)
    # Fractional meters: 130*256 + 10 + 128/256 - 32768 = 522.5
    assert decode_terrarium_rgb(130, 10, 128) == pytest.approx(522.5)
    # Below sea level: -1.0m -> (127 * 256 + 255 + 0) - 32768 = -1.0
    assert decode_terrarium_rgb(127, 255, 0) == pytest.approx(-1.0)


def test_decode_terrarium_png_bytes_and_bilinear_sampling():
    arr = np.zeros((256, 256, 3), dtype=np.uint8)
    arr[:, :] = [128, 100, 0]  # 100m baseline
    arr[10, 20] = [128, 200, 0]  # 200m at (y=10, x=20)
    arr[10, 21] = [128, 200, 0]
    arr[11, 20] = [128, 200, 0]
    arr[11, 21] = [128, 200, 0]

    buf = BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    grid = decode_terrarium_png_bytes(buf.getvalue())

    assert grid.shape == (256, 256)
    assert sample_tile_bilinear(grid, 0.0, 0.0) == pytest.approx(100.0)
    assert sample_tile_bilinear(grid, 20.5, 10.5) == pytest.approx(200.0)


def test_calculate_ascent_descent_deadband_filter():
    # DEM noise oscillating within +-1.0m (< 1.5m deadband) should yield 0m ascent/descent
    noisy_flat = [100.0, 101.0, 99.6, 100.8, 99.9, 100.4]
    asc, desc = calculate_ascent_descent(noisy_flat, deadband_m=1.5)
    assert asc == 0.0
    assert desc == 0.0

    # Real climb + descent exceeding 1.5m deadband:
    # 100 -> 102 (+2.0, ref=102) -> 101 (-1.0, ignored) -> 105 (+3.0, ref=105) -> 103 (-2.0, ref=103)
    profile = [100.0, 102.0, 101.0, 105.0, 103.0]
    asc2, desc2 = calculate_ascent_descent(profile, deadband_m=1.5)
    assert asc2 == pytest.approx(5.0)
    assert desc2 == pytest.approx(2.0)
