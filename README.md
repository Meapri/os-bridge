# os-bridge

Lets AI agents see and operate this desktop (Hyprland with a Lua config, os-shell, hanul-ime).

| Program | What it is |
| --- | --- |
| `os-input` | Native pointer and keyboard input over Wayland. No root, no X11, no daemon. |
| `os-ctl` | Everything else, and `os-input` too. One JSON object per command. |
| `os-bridge-mcp` | The same actions as an MCP server on stdio, 14 tools. Python standard library only. |

```sh
make && make install          # ~/.local/bin and ~/.config/os-agent/mcp-config.json
make test                     # unit and MCP tests, change nothing on the desktop
make -j3 -k sandbox-test      # real input, windows and accessibility in private headless Hyprlands
```

`os-ctl` and `os-bridge-mcp` are self-contained zips: the installed copies do not need this directory.

## os-ctl

```sh
os-ctl state snapshot                       # start here
os-ctl context read                         # active window, selection, clipboard
os-ctl screen capture --window ADDR         # also works for covered and hidden windows
os-ctl a11y find "Save" --app kate          # exact boxes, far cheaper than a screenshot
os-ctl a11y act kate "Save"                 # click it without moving the pointer
os-ctl a11y act ADDR "Save"                 # exactly this window, if several match

ws=$(os-ctl agent-space alloc | jq .workspace)
os-ctl agent-space launch $ws kitty -e htop # the user's focus stays where it is
os-ctl agent-space bring ADDR               # show the result to the user
os-ctl agent-space cleanup $ws
```

`os-ctl DOMAIN --help` lists the rest. Exit codes: 0 when `"ok": true`, 1 when not, 2 for a wrong command line.

## Good to know

- **Positions are global logical pixels everywhere.** Screenshots report `origin` and `scale`:
  position = origin + pixel / scale. With `--scale 1` (the MCP default) the scale drops out.
- **Pointer and keyboard belong to the user too.** They act on what is visible and focused. For windows
  in agent spaces use `a11y act`, which needs neither.
- **Typing**: ASCII goes in as key presses, with hanul-ime switched to English meanwhile. Everything
  else is pasted (Ctrl+Shift+V in terminals) and the previous clipboard is put back.
- **Agent spaces**: `alloc` reserves a space for 5 minutes, so two agents never get the same one. An app
  that is already running opens its window from the old process; it can appear on the user's
  workspace for an instant before it is moved (`"corrected": true`).
- **The shell** is reached through `os-shell-ctl`. The bar's edge and auto-hide have no command: `system bar` writes the
  settings file that os-shell watches. `ui open` looks at `os-shell-ctl status` first, because the commands are toggles.
  `ui peek-bar` calls `os-shell-ctl peekBar`.
- **Audit log**: every action goes to `~/.local/state/os-agent-audit.jsonl`. Typed and copied text is
  logged as its length only, because it may be a password.
- **Rollback** restores files one by one, reloads Hyprland and first saves the current state (`undo`).

## Accessibility

`os-ctl a11y status` tells what is wrong when the tree is empty or unavailable.

- GTK apps always publish their tree. Qt, Electron and Chromium only do while
  `gsettings set org.gnome.desktop.interface toolkit-accessibility true` is set.
- GTK4 refuses focus requests; the error then contains the pointer command to use instead.
- Never start a second at-spi bus with the real `XDG_RUNTIME_DIR` (a plain `dbus-run-session` with a
  GTK app is enough). It replaces the session's bus socket and all apps become unreachable until
  `systemctl --user restart at-spi-dbus-bus.service`.

## Layout

- `src/os-input.c`, `protocols/`: the native binary
- `os_bridge/cli.py`, `os_bridge/mcp.py`: the two front ends over the same modules
- `os_bridge/hypr.py`: all Hyprland Lua. Classic `hyprctl dispatch` strings do not work in Lua mode
- `os_bridge/a11y_worker.py`: a separate process, because libatspi aborts when its bus is gone
- `tests/sandbox/`: the headless Hyprland sandbox and the tests that run in it
