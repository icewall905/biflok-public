"""The command line: `--version`, `--exit-after`, and the DB-05 mode wiring."""

from __future__ import annotations

from biflok_desktop_bee import __version__
from biflok_desktop_bee.__main__ import build_parser, main


def test_version_prints_the_version_and_exits_zero(capsys):
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == f"biflok-desktop-bee {__version__}"


def test_exit_after_is_parsed_as_seconds():
    args = build_parser().parse_args(["--fake-platform", "--exit-after", "1.5"])

    assert args.exit_after == 1.5
    assert args.fake_platform is True


def test_plain_startup_has_no_exit_timer():
    args = build_parser().parse_args([])

    assert args.exit_after is None
    assert args.fake_platform is False
    assert args.calibrate is False
    assert args.reset_portal is False


def test_calibrate_is_wired_to_the_calibration_mode(monkeypatch):
    # `--calibrate` opens a real portal session (DB-05), so it must never run inside the test
    # suite: the wiring is checked with the calibration run stubbed out.
    from biflok_desktop_bee import __main__ as cli

    seen = []
    monkeypatch.setattr(cli, "run_calibration", lambda args: seen.append(args) or 0)

    assert cli.main(["--calibrate"]) == 0
    assert len(seen) == 1
    assert seen[0].calibrate is True


def test_a_broken_config_is_reported_before_anything_starts(tmp_path, monkeypatch, capsys):
    broken = tmp_path / "config.toml"
    broken.write_text('token = "rtn_nope"\n', encoding="utf-8")
    monkeypatch.setenv("BIFLOK_DESKTOP_CONFIG", str(broken))

    assert main(["--fake-platform"]) == 2
    assert "unknown setting" in capsys.readouterr().err
