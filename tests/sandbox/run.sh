#!/usr/bin/env bash
# Runs a command against a private, headless Hyprland. Nothing here can reach the real session:
# /run (Wayland, D-Bus, systemd), /tmp, $HOME and the PID namespace are all private, and only the
# GPU render node is exposed.
#
#   tests/sandbox/run.sh OUTDIR COMMAND...
set -euo pipefail
root=$(realpath "$(dirname "$0")/../..")
out=$(realpath -m "${1:?usage: run.sh OUTDIR COMMAND...}"); shift
mkdir -p "$out"

inner='
set -u
mkdir -p "$XDG_RUNTIME_DIR" ~/.local/state && chmod 700 "$XDG_RUNTIME_DIR"
LD_PRELOAD="$ROOT/build/headless_gpu.so" Hyprland -c "$ROOT/tests/sandbox/hyprland.lua" > /tmp/out/hyprland.log 2>&1 &
for _ in $(seq 100); do
    sock=$(find "$XDG_RUNTIME_DIR" -maxdepth 1 -name "wayland-*" -type s | head -1)
    [ -n "$sock" ] && break; sleep 0.1
done
[ -n "$sock" ] || { echo "Hyprland did not start"; tail -n 30 /tmp/out/hyprland.log "$XDG_RUNTIME_DIR"/hypr/*/hyprland.log; exit 1; }
export WAYLAND_DISPLAY=$(basename "$sock")
export HYPRLAND_INSTANCE_SIGNATURE=$(ls "$XDG_RUNTIME_DIR/hypr" | head -1)
# The socket exists before Hyprland is ready to add a monitor, and without one no window ever maps
for _ in $(seq 20); do
    hyprctl output create headless > /dev/null
    sleep 0.5
    hyprctl -j monitors | grep -q "\"name\"" && break
done
"$@"
code=$?
hyprctl eval "hl.dispatch(hl.dsp.exit())" > /dev/null 2>&1
exit $code
'

exec bwrap \
    --ro-bind / / --dev /dev --dev-bind /dev/dri/renderD128 /dev/dri/renderD128 --proc /proc \
    --tmpfs /run --tmpfs /tmp --tmpfs /home --dir /home/test --ro-bind "$root" "$root" --bind "$out" /tmp/out \
    --ro-bind-try "$HOME/.local/bin/hanul-ime" /home/test/.local/bin/hanul-ime --ro-bind-try "$HOME/.local/bin/hanul-ctl" /home/test/.local/bin/hanul-ctl \
    --unshare-pid --unshare-ipc --unshare-net --die-with-parent --new-session \
    --clearenv --setenv PATH "$root/build:/usr/bin" --setenv HOME /home/test --setenv LANG C.UTF-8 --setenv ATSPI_DBUS_IMPLEMENTATION dbus-daemon --setenv GDK_DEBUG no-portals --setenv ROOT "$root" \
    --perms 0700 --dir /run/user/test --setenv XDG_RUNTIME_DIR /run/user/test --setenv HYPRLAND_NO_SD_VARS 1 --setenv HYPRLAND_NO_SD_NOTIFY 1 \
    --chdir "$root" \
    dbus-run-session -- bash -c "$inner" bash "$@" 2> "$out/stderr.log"
