#!/usr/bin/env bash
#
# Desktop Bee installer — 04 §4.7, ticket DB-23.
#
#     desktop/packaging/install.sh [--autostart | --no-autostart] [--dev] [--uninstall]
#
# It creates (or reuses) the project's virtual environment with system site packages, installs
# the project into it editable, writes the launcher entry the portal needs, and installs the
# icons. Every step is safe to run again: nothing is deleted that this script did not write,
# apart from the refreshes the files themselves need.
#
# What it writes, and nothing else:
#   <data home>/applications/org.biflok.DesktopBee.desktop
#   <data home>/icons/hicolor/scalable/apps/org.biflok.DesktopBee.svg
#   <data home>/icons/hicolor/<size>x<size>/apps/org.biflok.DesktopBee.png
#   <config home>/autostart/org.biflok.DesktopBee.desktop        (only with --autostart)
#   the virtual environment, <desktop>/.venv unless BIFLOK_DESKTOP_VENV says otherwise
#
# It never touches config.toml, notes.db, the portal restore token or the KWallet token: the app
# owns those, and the token must stay in the Secret Service (06 §6.5). The launcher entry has to
# exist before the portal will register the app — without it host.portal.Registry.Register fails
# with "App info not found" (desktop-bee-plan/notes/DB-05-calibration.md).
#
# Environment overrides, all optional. The throwaway-HOME check in tests/test_packaging.py uses
# them, so that check can never touch the real ~/.local/share or ~/.config:
#   BIFLOK_DESKTOP_VENV              the virtual environment        (default <desktop>/.venv)
#   BIFLOK_DESKTOP_PYTHON            the interpreter for the venv   (default /usr/bin/python3)
#   BIFLOK_DESKTOP_APPLICATIONS_DIR  where the .desktop file goes
#   BIFLOK_DESKTOP_ICON_THEME_DIR    the icon theme root, i.e. …/icons
#   BIFLOK_DESKTOP_AUTOSTART_DIR     where the autostart copy goes
#   BIFLOK_DESKTOP_SKIP_VENV=1       leave the virtual environment alone (write the files only)
# XDG_DATA_HOME and XDG_CONFIG_HOME are honoured as the XDG base directory specification says.

set -Eeuo pipefail

readonly APP_ID="org.biflok.DesktopBee"
readonly CONSOLE_SCRIPT="biflok-desktop-bee"
readonly DESKTOP_FILE_NAME="${APP_ID}.desktop"
readonly ICON_SIZES=(16 22 24 32 48 64 128 256)

prog="install.sh"

#: install | uninstall
mode="install"
#: yes | no | keep — whether the autostart entry is written, removed or left alone.
autostart_mode="keep"
dev_extras=0

say() { printf '%s\n' "$*"; }
warn() { printf '%s: warning: %s\n' "$prog" "$*" >&2; }
die() { printf '%s: error: %s\n' "$prog" "$*" >&2; exit 1; }

# Fail loudly even for the steps that have no message of their own. -E above is what makes this
# trap reach inside the functions; without it bash drops the trap when it enters one.
trap 'status=$?; printf "%s: stopped at line %s (exit %s) while running: %s\n" \
    "$prog" "$LINENO" "$status" "$BASH_COMMAND" >&2' ERR

usage() {
    cat <<EOF
$prog — install Biflok's Desktop Bee for this user

usage: $prog [--autostart | --no-autostart] [--dev] [--uninstall]

  (no option)      create/reuse the virtual environment, install the project editable,
                   write the launcher entry and the icons
  --autostart      also copy the entry into ${XDG_CONFIG_HOME:-${HOME:-~}/.config}/autostart/
  --no-autostart   remove that copy again
  --dev            install the dev extras (pytest, pytest-asyncio, ruff) too
  --uninstall      remove the launcher entry, the icons and the autostart copy; keep the
                   virtual environment, the configuration, the notes and the token
  -h, --help       this text

Nothing is written outside the locations listed at the top of this script, and the script
never reads or writes the Biflok token.
EOF
}

parse_args() {
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --autostart) autostart_mode="yes" ;;
            --no-autostart) autostart_mode="no" ;;
            --dev) dev_extras=1 ;;
            --uninstall) mode="uninstall" ;;
            -h | --help)
                usage
                exit 0
                ;;
            *)
                usage >&2
                die "unknown argument: $1"
                ;;
        esac
        shift
    done
}

# -- Where things go ------------------------------------------------------------------------

resolve_locations() {
    local script_dir desktop_dir
    script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
    desktop_dir="$(cd -- "$script_dir/.." && pwd -P)"

    template="$script_dir/biflok-desktop-bee.desktop"
    icon_svg="$script_dir/icons/${APP_ID}.svg"
    icon_renderer="$script_dir/icons/render-icons.py"

    project_dir="$desktop_dir"
    venv_dir="${BIFLOK_DESKTOP_VENV:-$desktop_dir/.venv}"
    python_exe="${BIFLOK_DESKTOP_PYTHON:-/usr/bin/python3}"
    console_path="$venv_dir/bin/$CONSOLE_SCRIPT"

    local data_home config_home
    data_home="${XDG_DATA_HOME:-$HOME/.local/share}"
    config_home="${XDG_CONFIG_HOME:-$HOME/.config}"
    applications_dir="${BIFLOK_DESKTOP_APPLICATIONS_DIR:-$data_home/applications}"
    icon_theme_dir="${BIFLOK_DESKTOP_ICON_THEME_DIR:-$data_home/icons}"
    autostart_dir="${BIFLOK_DESKTOP_AUTOSTART_DIR:-$config_home/autostart}"
}

# -- Steps ----------------------------------------------------------------------------------

check_sources() {
    [ -f "$project_dir/pyproject.toml" ] ||
        die "no pyproject.toml in $project_dir; run this from a checkout of desktop/"
    [ -f "$template" ] || die "missing the .desktop template: $template"
    [ -f "$icon_svg" ] || die "missing the icon: $icon_svg"
    [ -x "$python_exe" ] ||
        die "no usable Python at $python_exe (set BIFLOK_DESKTOP_PYTHON to one that works)"
}

install_environment() {
    if [ "${BIFLOK_DESKTOP_SKIP_VENV:-0}" = "1" ]; then
        say "leaving the virtual environment alone (BIFLOK_DESKTOP_SKIP_VENV=1)"
        return 0
    fi
    command -v uv >/dev/null 2>&1 ||
        die "uv is not on PATH; install it from https://docs.astral.sh/uv/ and run this again"

    if [ -x "$venv_dir/bin/python" ]; then
        say "reusing the virtual environment at $venv_dir"
    else
        say "creating the virtual environment at $venv_dir (system site packages, $python_exe)"
        uv venv --system-site-packages --python "$python_exe" "$venv_dir"
    fi

    if [ "$dev_extras" -eq 1 ]; then
        say "installing $project_dir editable, with the dev extras"
        uv pip install --python "$venv_dir/bin/python" -e "$project_dir[dev]"
    else
        say "installing $project_dir editable"
        uv pip install --python "$venv_dir/bin/python" -e "$project_dir"
    fi
}

# Fill the template's @EXEC@ placeholders with the virtual environment's absolute path. Only the
# Exec= and TryExec= values are rewritten, so a comment that mentions the placeholder survives.
render_desktop_file() {
    local line
    while IFS= read -r line; do
        case "$line" in
            Exec=* | TryExec=*) printf '%s\n' "${line//@EXEC@/$console_path}" ;;
            *) printf '%s\n' "$line" ;;
        esac
    done <"$template"
}

install_desktop_file() {
    local rendered first_exec target temp
    rendered="$(render_desktop_file)"
    if printf '%s\n' "$rendered" | grep -Eq '^(Exec|TryExec)=.*@EXEC@'; then
        die "an Exec= or TryExec= line still contains @EXEC@ after rendering: $template"
    fi

    first_exec="$(printf '%s\n' "$rendered" | awk '/^Exec=/ { print substr($0, 6); exit }')"
    [ "$first_exec" = "$console_path" ] ||
        die "the rendered Exec is '$first_exec', expected '$console_path'"

    mkdir -p -- "$applications_dir"
    target="$applications_dir/$DESKTOP_FILE_NAME"
    temp="$target.tmp.$$"
    printf '%s\n' "$rendered" >"$temp"
    chmod 644 -- "$temp"
    mv -f -- "$temp" "$target"
    say "launcher entry: $target"

    if command -v desktop-file-validate >/dev/null 2>&1; then
        desktop-file-validate "$target" ||
            die "desktop-file-validate rejected $target (see the messages above)"
        say "desktop-file-validate: ok"
    else
        warn "desktop-file-validate is not installed, so the entry was not checked by it"
    fi
}

install_icons() {
    local scalable_dir="$icon_theme_dir/hicolor/scalable/apps"
    mkdir -p -- "$scalable_dir"
    install -m 644 -- "$icon_svg" "$scalable_dir/${APP_ID}.svg"
    say "icon: $scalable_dir/${APP_ID}.svg (scalable)"

    if [ ! -f "$icon_renderer" ]; then
        warn "missing $icon_renderer, so no PNG icons were rendered"
        return 0
    fi
    if [ ! -x "$venv_dir/bin/python" ]; then
        warn "no Python in $venv_dir, so no PNG icons were rendered"
        return 0
    fi

    local output
    if output="$(env -u LD_LIBRARY_PATH QT_QPA_PLATFORM=offscreen \
        "$venv_dir/bin/python" "$icon_renderer" \
        "$icon_svg" "$icon_theme_dir/hicolor" "$APP_ID" "${ICON_SIZES[@]}" 2>&1)"; then
        say "icons: PNGs at ${ICON_SIZES[*]} px in $icon_theme_dir/hicolor/<size>x<size>/apps/"
    else
        warn "the virtual environment could not render the PNG icons, so only the SVG is"
        warn "installed ($(printf '%s\n' "$output" | tail -n 1)); KDE reads the SVG, so the"
        warn "launcher icon is still right; fix the venv and run this again for the PNGs"
    fi
}

apply_autostart() {
    local target="$autostart_dir/$DESKTOP_FILE_NAME"
    case "$autostart_mode" in
        yes)
            mkdir -p -- "$autostart_dir"
            install -m 644 -- "$applications_dir/$DESKTOP_FILE_NAME" "$target"
            say "autostart: $target (the bee starts when you log in)"
            ;;
        no)
            if [ -e "$target" ]; then
                rm -f -- "$target"
                say "autostart: removed $target"
            else
                say "autostart: nothing to remove at $target"
            fi
            ;;
        keep)
            if [ -e "$target" ]; then
                say "autostart: $target is already there and was left as it is"
            else
                say "autostart: not set up (add it with --autostart)"
            fi
            ;;
    esac
}

print_next_steps() {
    local who
    who="${USER:-$(id -un 2>/dev/null || echo "this account")}"
    say ""
    say "Desktop Bee is installed for $who."
    say "  start it      : $console_path"
    say "                  or pick \"Desktop Bee\" in the launcher (one start with --fake-platform"
    say "                  needs no permissions at all)"
    say "  launcher entry: $applications_dir/$DESKTOP_FILE_NAME"
    say "  icons         : $icon_theme_dir/hicolor/"
    say "  config        : ${XDG_CONFIG_HOME:-$HOME/.config}/biflok-desktop-bee/config.toml"
    say "                  (created by the app, holds no secrets)"
    say "  data          : ${XDG_DATA_HOME:-$HOME/.local/share}/biflok-desktop-bee/"
    say "                  (notes.db, portal-restore-token, logs/)"
    say "  token         : stays in the Secret Service (KWallet); this script never reads it"
    say ""
    say "The first real start asks for screen capture and remote control permission once;"
    say "approve it with the mouse, then later starts reuse the saved consent."
    say "KDE picks the new entry up by itself; if the launcher is slow, run kbuildsycoca6."
}

uninstall() {
    local path removed=0 size
    for path in \
        "$applications_dir/$DESKTOP_FILE_NAME" \
        "$autostart_dir/$DESKTOP_FILE_NAME" \
        "$icon_theme_dir/hicolor/scalable/apps/${APP_ID}.svg"; do
        if [ -e "$path" ]; then
            rm -f -- "$path"
            say "removed $path"
            removed=$((removed + 1))
        fi
    done
    for size in "${ICON_SIZES[@]}"; do
        path="$icon_theme_dir/hicolor/${size}x${size}/apps/${APP_ID}.png"
        if [ -e "$path" ]; then
            rm -f -- "$path"
            say "removed $path"
            removed=$((removed + 1))
        fi
    done

    if [ "$removed" -eq 0 ]; then
        say "nothing of $APP_ID was installed in $applications_dir, $icon_theme_dir or"
        say "$autostart_dir, so there was nothing to remove"
    fi

    say ""
    say "Left in place on purpose — remove these yourself if you mean to:"
    say "  the virtual environment : rm -rf -- $venv_dir"
    say "  the local notes         : rm -rf -- ${XDG_DATA_HOME:-$HOME/.local/share}/biflok-desktop-bee"
    say "  the configuration       : rm -rf -- ${XDG_CONFIG_HOME:-$HOME/.config}/biflok-desktop-bee"
    say "  the Biflok token        : remove the 'biflok-desktop-bee' entry in KWalletManager"
    say "(the token is in the Secret Service, not in a file this script could reach)"
}

main() {
    local printed
    parse_args "$@"
    [ -n "${HOME:-}" ] || die "HOME is not set, so the install locations cannot be worked out"
    resolve_locations

    if [ "$mode" = "uninstall" ]; then
        uninstall
        return 0
    fi

    check_sources
    install_environment
    [ -x "$console_path" ] ||
        die "there is no executable $console_path; the editable install did not create it"
    # A cheap end-to-end proof that the entry point runs; it prints the version before it touches
    # PySide6, the portal or the config, so it cannot open a window or ask for a permission.
    printed="$("$console_path" --version 2>&1)" ||
        die "$console_path did not answer --version: $printed"
    say "environment: $printed"
    install_desktop_file
    install_icons
    apply_autostart
    print_next_steps
}

main "$@"
