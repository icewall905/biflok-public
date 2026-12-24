"""The frame → stream coordinate mapping and the calibration report it produces (04 §4.2.3).

The model always sees a 1280×720 letterboxed frame and gives coordinates in it; the portal wants
stream pixels, at a scale factor nobody has measured yet. These are the pure functions for it,
checked at 100 % and 150 % and with 16:9 and non-16:9 letterboxes, so the mapping can be trusted
before a live session ever exists. `derive_pointer_scale` is how `--calibrate` turns a measured
table into the factor, and `format_calibration_report` is the note the lead pastes into
`desktop-bee-plan/notes/DB-05-calibration.md`.
"""

from __future__ import annotations

import pytest

from biflok_desktop_bee.__main__ import (
    CalibrationResult,
    Measurement,
    describe_cursor_modes,
    describe_pointer_units,
    format_calibration_report,
)
from biflok_desktop_bee.platform.base import FRAME_HEIGHT, FRAME_WIDTH, Rect
from biflok_desktop_bee.platform.kde_wayland import (
    CALIBRATION_POINTS,
    CALIBRATION_TOLERANCE_PX,
    derive_pointer_scale,
    letterbox_point,
    letterbox_rect,
    map_frame_to_stream,
    point_error,
)
from biflok_desktop_bee.platform.portal import (
    CURSOR_EMBEDDED,
    CURSOR_MODES_EMBEDDED,
    CURSOR_MODES_HIDDEN,
    CURSOR_MODES_METADATA,
    StreamGeometry,
)


# -- Letterbox ---------------------------------------------------------------------------


def test_a_16_9_screen_fills_the_frame():
    assert letterbox_rect(1920, 1080) == Rect(0.0, 0.0, 1280.0, 720.0)
    assert letterbox_rect(2560, 1440) == Rect(0.0, 0.0, 1280.0, 720.0)
    assert letterbox_rect(3840, 2160) == Rect(0.0, 0.0, 1280.0, 720.0)


def test_a_16_10_screen_gets_side_bars():
    # 1920x1200 scaled by min(1280/1920, 720/1200) = 0.6 -> 1152x720, centred in x.
    assert letterbox_rect(1920, 1200) == Rect(64.0, 0.0, 1152.0, 720.0)


def test_a_21_9_screen_gets_bars_above_and_below():
    # 2560x1080 scaled by 0.5 -> 1280x540, centred in y.
    assert letterbox_rect(2560, 1080) == Rect(0.0, 90.0, 1280.0, 540.0)


def test_a_portrait_or_square_screen_still_fits():
    square = letterbox_rect(1080, 1080)
    assert square == Rect(280.0, 0.0, 720.0, 720.0)
    assert letterbox_rect(1080, 1920) == Rect(437.5, 0.0, 405.0, 720.0)


@pytest.mark.parametrize(("width", "height"), [(0, 1080), (1920, 0), (-1, 1080)])
def test_a_nonsensical_screen_size_is_rejected(width, height):
    with pytest.raises(ValueError):
        letterbox_rect(width, height)


# -- Mapping table -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("scale", "stream_width", "stream_height", "letterbox", "frame", "expected"),
    [
        # 16:9, 100 %: the frame is the screen, so frame pixels are one third of stream pixels.
        (1.0, 1920, 1080, Rect(0.0, 0.0, 1280.0, 720.0), (0.0, 0.0), (0.0, 0.0)),
        (1.0, 1920, 1080, Rect(0.0, 0.0, 1280.0, 720.0), (640.0, 360.0), (960.0, 540.0)),
        (1.0, 1920, 1080, Rect(0.0, 0.0, 1280.0, 720.0), (1280.0, 720.0), (1920.0, 1080.0)),
        # 16:9, 150 %: the portal wants physical pixels, so everything grows by 1.5.
        (1.5, 1920, 1080, Rect(0.0, 0.0, 1280.0, 720.0), (0.0, 0.0), (0.0, 0.0)),
        (1.5, 1920, 1080, Rect(0.0, 0.0, 1280.0, 720.0), (640.0, 360.0), (1440.0, 810.0)),
        (1.5, 1920, 1080, Rect(0.0, 0.0, 1280.0, 720.0), (1280.0, 720.0), (2880.0, 1620.0)),
        # 21:9 in a 16:9 frame: the visible area is 1280x540 at y=90.
        (1.0, 2560, 1080, Rect(0.0, 90.0, 1280.0, 540.0), (0.0, 90.0), (0.0, 0.0)),
        (1.0, 2560, 1080, Rect(0.0, 90.0, 1280.0, 540.0), (640.0, 360.0), (1280.0, 540.0)),
        (1.0, 2560, 1080, Rect(0.0, 90.0, 1280.0, 540.0), (1280.0, 630.0), (2560.0, 1080.0)),
        (1.5, 2560, 1080, Rect(0.0, 90.0, 1280.0, 540.0), (640.0, 360.0), (1920.0, 810.0)),
        # 16:10 in a 16:9 frame: the visible area is 1152x720 at x=64.
        (1.0, 1920, 1200, Rect(64.0, 0.0, 1152.0, 720.0), (64.0, 0.0), (0.0, 0.0)),
        (1.0, 1920, 1200, Rect(64.0, 0.0, 1152.0, 720.0), (640.0, 360.0), (960.0, 600.0)),
        (1.5, 1920, 1200, Rect(64.0, 0.0, 1152.0, 720.0), (640.0, 360.0), (1440.0, 900.0)),
    ],
)
def test_the_mapping_table(scale, stream_width, stream_height, letterbox, frame, expected):
    mapped = map_frame_to_stream(
        frame[0],
        frame[1],
        letterbox=letterbox,
        stream_width=stream_width,
        stream_height=stream_height,
        scale=scale,
    )

    assert mapped == pytest.approx(expected)


def test_points_in_the_letterbox_bars_are_clamped_to_the_screen_edge():
    letterbox = Rect(0.0, 90.0, 1280.0, 540.0)

    above = map_frame_to_stream(
        640.0, 10.0, letterbox=letterbox, stream_width=2560, stream_height=1080
    )
    below = map_frame_to_stream(
        640.0, 700.0, letterbox=letterbox, stream_width=2560, stream_height=1080
    )
    left = map_frame_to_stream(
        -50.0, 360.0, letterbox=Rect(64.0, 0.0, 1152.0, 720.0), stream_width=1920, stream_height=1200
    )

    assert above == (1280.0, 0.0)
    assert below == (1280.0, 1080.0)
    assert left == (0.0, 600.0)


def test_the_default_letterbox_maps_the_frame_corners_to_the_stream_corners():
    letterbox = letterbox_rect(1920, 1080)

    assert map_frame_to_stream(
        0.0, 0.0, letterbox=letterbox, stream_width=1920, stream_height=1080
    ) == (0.0, 0.0)
    assert map_frame_to_stream(
        float(FRAME_WIDTH),
        float(FRAME_HEIGHT),
        letterbox=letterbox,
        stream_width=1920,
        stream_height=1080,
    ) == (1920.0, 1080.0)


@pytest.mark.parametrize(
    ("kwargs"),
    [
        {"letterbox": Rect(0.0, 0.0, 0.0, 720.0)},
        {"stream_width": 0},
        {"stream_height": -1},
        {"scale": 0.0},
    ],
)
def test_degenerate_mapping_inputs_are_rejected(kwargs):
    arguments = {
        "letterbox": Rect(0.0, 0.0, 1280.0, 720.0),
        "stream_width": 1920,
        "stream_height": 1080,
        "scale": 1.0,
    }
    arguments.update(kwargs)

    with pytest.raises(ValueError):
        map_frame_to_stream(10.0, 10.0, **arguments)


def test_a_letterbox_point_is_a_relative_position_inside_the_visible_area():
    letterbox = Rect(64.0, 0.0, 1152.0, 720.0)

    assert letterbox_point(letterbox, 0.0, 0.0) == (64.0, 0.0)
    assert letterbox_point(letterbox, 0.5, 0.5) == (640.0, 360.0)
    assert letterbox_point(letterbox, 1.0, 1.0) == (1216.0, 720.0)


# -- Calibration maths -------------------------------------------------------------------


def test_the_calibration_points_are_four_corners_and_a_centre_inside_the_screen():
    assert len(CALIBRATION_POINTS) == 5
    assert CALIBRATION_POINTS[4] == (0.5, 0.5)
    corners = set(CALIBRATION_POINTS[:4])
    assert corners == {(0.1, 0.1), (0.9, 0.1), (0.1, 0.9), (0.9, 0.9)}
    assert all(0.0 < u < 1.0 and 0.0 < v < 1.0 for u, v in CALIBRATION_POINTS)


def test_the_calibration_targets_land_where_the_calibration_click_expects_them():
    # `--calibrate` clicks the mapped point and expects the window's local pixel at u/l of its
    # size. On a 16:9 screen with scale 1.0 those two must be the same number.
    letterbox = letterbox_rect(1920, 1080)
    for u, v in CALIBRATION_POINTS:
        frame_x, frame_y = letterbox_point(letterbox, u, v)
        stream = map_frame_to_stream(
            frame_x, frame_y, letterbox=letterbox, stream_width=1920, stream_height=1080
        )
        assert stream == pytest.approx((u * 1920.0, v * 1080.0))


def test_an_identity_run_implies_a_scale_of_one():
    requested = [(192.0, 108.0), (1728.0, 108.0), (960.0, 540.0)]

    assert derive_pointer_scale(requested, requested) == pytest.approx(1.0)


def test_a_run_that_lands_short_by_the_monitor_scale_implies_that_scale():
    # The portal treated our numbers as physical pixels, so every point landed at 1/1.5.
    requested = [(300.0, 300.0), (1500.0, 900.0), (960.0, 540.0)]
    measured = [(x / 1.5, y / 1.5) for x, y in requested]

    assert derive_pointer_scale(requested, measured) == pytest.approx(1.5)


def test_the_derived_scale_uses_the_median_and_ignores_the_origin():
    requested = [(0.0, 0.0), (400.0, 400.0), (1200.0, 1200.0)]
    measured = [(0.0, 0.0), (398.0, 401.0), (1197.0, 1199.0)]  # three pixel jitter

    assert derive_pointer_scale(requested, measured) == pytest.approx(1.0, abs=0.005)


def test_a_wild_measurement_is_clamped_and_an_empty_run_is_neutral():
    assert derive_pointer_scale([(500.0, 500.0)], [(5.0, 5.0)]) == 4.0
    assert derive_pointer_scale([], []) == 1.0
    assert derive_pointer_scale([(1.0, 1.0)], [(1.0, 1.0)]) == 1.0  # too close to the origin


def test_point_error_is_the_plain_distance():
    assert point_error((10.0, 10.0), (13.0, 14.0)) == pytest.approx(5.0)
    assert point_error((10.0, 10.0), (10.0, 10.0)) == 0.0


# -- The report --------------------------------------------------------------------------


def complete_result(max_error: float = 1.0) -> CalibrationResult:
    stream = StreamGeometry(node_id=42, width=1920, height=1080, position=(0, 0))
    measurements = tuple(
        Measurement(
            expected=(u * 1920.0, v * 1080.0),
            requested=(u * 1920.0, v * 1080.0),
            measured=(u * 1920.0 + max_error, v * 1080.0),
        )
        for u, v in CALIBRATION_POINTS
    )
    return CalibrationResult(
        stream=stream,
        letterbox=letterbox_rect(1920, 1080),
        scale=1.0,
        monitor_scale=1.0,
        versions=(
            ("org.freedesktop.portal.RemoteDesktop", 2),
            ("org.freedesktop.portal.ScreenCast", 5),
        ),
        registered_with_host=True,
        cursor_modes=CURSOR_MODES_HIDDEN | CURSOR_MODES_EMBEDDED | CURSOR_MODES_METADATA,
        requested_cursor_mode=CURSOR_EMBEDDED,
        token_reused=True,
        token_saved=True,
        token_path="/tmp/data/portal-restore-token",
        pipewire_fd=23,
        measurements=measurements,
    )


def test_the_report_states_the_geometry_the_scale_and_the_cursor_situation():
    text = format_calibration_report(complete_result())

    assert "## Portal calibration (DB-05)" in text
    assert "RemoteDesktop 2, ScreenCast 5" in text
    assert "registered as our app id" in text
    assert "node 42, 1920x1080 at (0, 0)" in text
    assert "1280x720 at (0.0, 0.0) inside 1280x720" in text
    assert "monitor scale factor: 1" in text
    assert "mapping scale factor used: 1" in text
    assert "asked for embedded" in text
    assert "portal offers hidden|embedded|metadata" in text
    assert "the pointer should be drawn into the frames" in text
    assert "reused the saved one" in text
    assert "pipewire fd: opened (fd 23)".lower() in text.lower()


def test_the_report_says_when_the_error_is_within_tolerance():
    text = format_calibration_report(complete_result(max_error=1.5))

    assert "max error: 1.5 px at scale 1 (within tolerance)" in text
    assert "pointer scale implied by this run: 1.00" in text
    assert "logical (stream) pixels" in text


def test_the_report_says_when_the_error_is_outside_tolerance():
    text = format_calibration_report(complete_result(max_error=CALIBRATION_TOLERANCE_PX + 2.0))

    assert "outside tolerance" in text


def test_the_report_never_contains_the_restore_token_itself():
    text = format_calibration_report(complete_result())

    assert "portal-restore-token" in text  # the file path is useful
    assert "restore_token=" not in text


def test_the_report_survives_a_run_without_clicks():
    result = CalibrationResult(scale=1.0, measurements=(Measurement(expected=(1.0, 1.0), requested=(1.0, 1.0)),))

    text = format_calibration_report(result)

    assert "no click" in text
    assert "could not be measured" in text


def test_pointer_units_are_described_relative_to_the_monitor_scale():
    assert "logical (stream) pixels" in describe_pointer_units(1.0, 1.5)
    assert "--scale 1.50" in describe_pointer_units(1.5, 1.5)
    assert "--scale 1.20" in describe_pointer_units(1.2, 1.5)
    assert "neither logical pixels nor the monitor scale" in describe_pointer_units(1.2, None)


def test_cursor_modes_are_listed_by_name():
    # `AvailableCursorModes` is a bitmask (1, 2, 4); the `cursor_mode` option is an enum
    # (0, 1, 2). Mixing them up would ask for "hidden" while meaning "embedded".
    assert describe_cursor_modes(7) == "hidden|embedded|metadata"
    assert describe_cursor_modes(CURSOR_MODES_EMBEDDED) == "embedded"
    assert CURSOR_EMBEDDED == 1
    assert describe_cursor_modes(None) == "unknown (the portal did not report AvailableCursorModes)"
