-- The parts of the real session's config that os-bridge depends on; no autostart
hl.config({
    input = { kb_layout = "us", kb_options = "korean:ralt_hangul,korean:rctrl_hanja" },
    general = { gaps_in = 6, gaps_out = 10, border_size = 1, layout = "scrolling", no_focus_fallback = true },
    scrolling = { fullscreen_on_one_column = true, column_width = 0.5, explicit_column_widths = "0.5, 0.75, 1.0" },
    animations = { enabled = false },
    misc = { disable_hyprland_logo = true, disable_splash_rendering = true },
    xwayland = { enabled = false },
    debug = { disable_logs = false },
})
hl.monitor({ output = "", mode = "1920x1200@60", position = "0x0", scale = 1.5 })
for i = 90, 99 do
    hl.workspace_rule({ workspace = tostring(i), layout = "dwindle" })
end
-- Proves that virtual keys reach the compositor's own shortcuts
hl.bind("SUPER + Space", hl.dsp.exec_cmd("touch /tmp/out/super-space"))
