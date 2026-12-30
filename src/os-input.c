// os-input: synthetic pointer and keyboard input for wlroots-style compositors (Hyprland).
//
// Talks zwlr_virtual_pointer_v1 and zwp_virtual_keyboard_v1 directly: no root, no X11, no daemon.
// Coordinates are global logical pixels, the same space as `hyprctl clients` and `hyprctl cursorpos`.
#define _GNU_SOURCE
#include <errno.h>
#include <getopt.h>
#include <linux/input-event-codes.h>
#include <math.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon-keysyms.h>
#include <xkbcommon/xkbcommon.h>

#include "virtual-keyboard-unstable-v1-client-protocol.h"
#include "wlr-virtual-pointer-unstable-v1-client-protocol.h"
#include "xdg-output-unstable-v1-client-protocol.h"

#define XKB_OFFSET 8 // evdev keycode -> XKB keycode
#define MAX_OUTPUTS 16
#define WHEEL_STEP 15.0 // axis units per wheel notch, as libinput reports it

enum { EXIT_USAGE = 2 };

static const char USAGE[] =
    "Usage: os-input COMMAND [OPTIONS] [ARGS]\n"
    "\n"
    "  move X Y                      move the pointer (global logical pixels)\n"
    "  click [X Y]                   click, optionally moving there first\n"
    "      --button left|right|middle   --double\n"
    "  drag X1 Y1 X2 Y2              press at 1, travel to 2, release\n"
    "      --button left|right|middle   --steps N (12)\n"
    "  scroll DX DY [X Y]            wheel notches; positive DY scrolls down, DX right\n"
    "  key COMBO...                  Return, Escape, Ctrl+c, Super+Space, Alt+Tab, ctrl++\n"
    "      --repeat N   --hold MS\n"
    "  type TEXT | type -            type text; - reads it from stdin\n"
    "      --delay MS (2)\n"
    "\n"
    "Pointer commands also take:\n"
    "  --mods Ctrl+Shift             hold modifiers meanwhile\n"
    "  --extent WxH                  treat coordinates as a position inside WxH, mapped onto the\n"
    "                                active monitor, instead of global logical pixels\n"
    "\n"
    "The keyboard layout comes from XKB_DEFAULT_LAYOUT / _VARIANT / _OPTIONS (default: us).\n";

static _Noreturn void die(int code, const char* fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fputs("os-input: ", stderr);
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
    exit(code);
}

static void sleep_ms(long ms) {
    struct timespec ts = {.tv_sec = ms / 1000, .tv_nsec = (ms % 1000) * 1000000L};
    while (nanosleep(&ts, &ts) < 0 && errno == EINTR) {}
}

static uint32_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)(ts.tv_sec * 1000 + ts.tv_nsec / 1000000);
}

// ---- Wayland connection -------------------------------------------------------------------------

struct output {
    struct wl_output*      wl;
    struct zxdg_output_v1* xdg;
    int32_t                x, y, w, h; // logical
};

static struct {
    struct wl_display*                      display;
    struct wl_seat*                         seat;
    uint32_t                                capabilities;
    struct zwlr_virtual_pointer_manager_v1* pointers;
    struct zwp_virtual_keyboard_manager_v1* keyboards;
    struct zxdg_output_manager_v1*          xdg_outputs;
    struct output                           outputs[MAX_OUTPUTS];
    int                                     n_outputs;
} wl;

static void on_capabilities(void* data, struct wl_seat* seat, uint32_t caps) {
    (void)data, (void)seat;
    wl.capabilities = caps;
}
static const struct wl_seat_listener seat_listener = {.capabilities = on_capabilities};

static void on_global(void* data, struct wl_registry* reg, uint32_t name, const char* iface, uint32_t version) {
    (void)data;
    if (!strcmp(iface, wl_seat_interface.name) && !wl.seat)
        wl.seat = wl_registry_bind(reg, name, &wl_seat_interface, 1);
    else if (!strcmp(iface, zwlr_virtual_pointer_manager_v1_interface.name))
        wl.pointers = wl_registry_bind(reg, name, &zwlr_virtual_pointer_manager_v1_interface, version < 2 ? version : 2);
    else if (!strcmp(iface, zwp_virtual_keyboard_manager_v1_interface.name))
        wl.keyboards = wl_registry_bind(reg, name, &zwp_virtual_keyboard_manager_v1_interface, 1);
    else if (!strcmp(iface, zxdg_output_manager_v1_interface.name))
        wl.xdg_outputs = wl_registry_bind(reg, name, &zxdg_output_manager_v1_interface, version < 3 ? version : 3);
    else if (!strcmp(iface, wl_output_interface.name) && wl.n_outputs < MAX_OUTPUTS)
        wl.outputs[wl.n_outputs++].wl = wl_registry_bind(reg, name, &wl_output_interface, 1);
}
static void on_global_remove(void* data, struct wl_registry* reg, uint32_t name) {
    (void)data, (void)reg, (void)name;
}
static const struct wl_registry_listener registry_listener = {on_global, on_global_remove};

static void on_position(void* data, struct zxdg_output_v1* xdg, int32_t x, int32_t y) {
    (void)xdg;
    struct output* o = data;
    o->x = x, o->y = y;
}
static void on_size(void* data, struct zxdg_output_v1* xdg, int32_t w, int32_t h) {
    (void)xdg;
    struct output* o = data;
    o->w = w, o->h = h;
}
static void on_done(void* data, struct zxdg_output_v1* xdg) { (void)data, (void)xdg; }
static void on_text(void* data, struct zxdg_output_v1* xdg, const char* text) { (void)data, (void)xdg, (void)text; }
static const struct zxdg_output_v1_listener xdg_output_listener = {on_position, on_size, on_done, on_text, on_text};

// Waits until the compositor has handled everything sent so far
static void sync_display(void) {
    if (wl_display_roundtrip(wl.display) >= 0) return;
    const struct wl_interface* iface = NULL;
    uint32_t                   id    = 0;
    const int                  err   = wl_display_get_error(wl.display);
    if (err == EPROTO) {
        const uint32_t code = wl_display_get_protocol_error(wl.display, &iface, &id);
        die(1, "protocol error %u on %s", code, iface ? iface->name : "unknown object");
    }
    die(1, "lost the compositor connection: %s", strerror(err));
}

static void connect_display(void) {
    wl.display = wl_display_connect(NULL);
    if (!wl.display) die(1, "cannot connect to the Wayland display (WAYLAND_DISPLAY=%s)", getenv("WAYLAND_DISPLAY") ? getenv("WAYLAND_DISPLAY") : "unset");
    wl_registry_add_listener(wl_display_get_registry(wl.display), &registry_listener, NULL);
    sync_display();
    if (!wl.seat) die(1, "the compositor has no seat");
    wl_seat_add_listener(wl.seat, &seat_listener, NULL);
    sync_display();
}

// Call after creating a device. On a machine without a physical mouse or keyboard the seat only
// gains the capability now, and clients miss everything sent before they have reacted to that.
static bool announce_device(uint32_t capability) {
    const bool had = wl.capabilities & capability;
    sync_display();
    if (!had) sleep_ms(150);
    return !had;
}

static void load_outputs(void) {
    if (!wl.xdg_outputs) die(1, "the compositor lacks xdg-output; use --extent WxH");
    for (int i = 0; i < wl.n_outputs; i++) {
        struct output* o = &wl.outputs[i];
        o->xdg           = zxdg_output_manager_v1_get_xdg_output(wl.xdg_outputs, o->wl);
        zxdg_output_v1_add_listener(o->xdg, &xdg_output_listener, o);
    }
    sync_display();
}

// ---- keyboard -----------------------------------------------------------------------------------

enum { SHIFT = 1, ALTGR = 2, CTRL = 4, ALT = 8, SUPER = 16 };
static const struct {
    int         bit;
    uint32_t    code;
    const char* names[4];
} MODS[] = {
    {CTRL, KEY_LEFTCTRL, {"ctrl", "control", "ctl"}},
    {SHIFT, KEY_LEFTSHIFT, {"shift"}},
    {ALT, KEY_LEFTALT, {"alt", "option", "mod1"}},
    {SUPER, KEY_LEFTMETA, {"super", "win", "meta", "mod4"}},
    {ALTGR, KEY_RIGHTALT, {"altgr", "ralt"}},
};
#define N_MODS (sizeof MODS / sizeof *MODS)

static struct {
    struct zwp_virtual_keyboard_v1* vk;
    struct xkb_context*             ctx;
    struct xkb_keymap*              layout; // the user's layout
    struct xkb_keymap*              active; // what was uploaded last
    struct xkb_state*               state;
} kb;

struct stroke {
    uint32_t code; // evdev, 0 = none
    int      mods;
};

static void upload_keymap(struct xkb_keymap* keymap) {
    if (kb.active == keymap) return;
    char* text = xkb_keymap_get_as_string(keymap, XKB_KEYMAP_FORMAT_TEXT_V1);
    if (!text) die(1, "cannot serialize the keymap");
    const size_t size = strlen(text) + 1;
    const int    fd   = memfd_create("os-input-keymap", MFD_CLOEXEC);
    if (fd < 0) die(1, "memfd: %s", strerror(errno));
    for (size_t done = 0; done < size;) {
        const ssize_t n = write(fd, text + done, size - done);
        if (n <= 0) die(1, "cannot write the keymap: %s", strerror(errno));
        done += (size_t)n;
    }
    free(text);
    zwp_virtual_keyboard_v1_keymap(kb.vk, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1, fd, (uint32_t)size);
    close(fd);
    xkb_state_unref(kb.state);
    kb.state  = xkb_state_new(keymap);
    kb.active = keymap;
    sync_display();
}

static void open_keyboard(void) {
    if (kb.vk) return;
    if (!wl.keyboards) die(1, "the compositor lacks zwp_virtual_keyboard_manager_v1");
    kb.ctx    = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    kb.layout = kb.ctx ? xkb_keymap_new_from_names(kb.ctx, NULL, XKB_KEYMAP_COMPILE_NO_FLAGS) : NULL; // NULL: XKB_DEFAULT_*
    if (!kb.layout) die(1, "cannot compile the keyboard layout");
    kb.vk = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(wl.keyboards, wl.seat);
    announce_device(WL_SEAT_CAPABILITY_KEYBOARD);
    upload_keymap(kb.layout);
}

static void send_key(uint32_t code, bool down) {
    zwp_virtual_keyboard_v1_key(kb.vk, now_ms(), code, down ? WL_KEYBOARD_KEY_STATE_PRESSED : WL_KEYBOARD_KEY_STATE_RELEASED);
    // The compositor does not derive modifiers from virtual keys, they have to be sent as well
    if (xkb_state_update_key(kb.state, code + XKB_OFFSET, down ? XKB_KEY_DOWN : XKB_KEY_UP) & (XKB_STATE_MODS_EFFECTIVE | XKB_STATE_LAYOUT_EFFECTIVE))
        zwp_virtual_keyboard_v1_modifiers(kb.vk, xkb_state_serialize_mods(kb.state, XKB_STATE_MODS_DEPRESSED),
                                          xkb_state_serialize_mods(kb.state, XKB_STATE_MODS_LATCHED), xkb_state_serialize_mods(kb.state, XKB_STATE_MODS_LOCKED),
                                          xkb_state_serialize_layout(kb.state, XKB_STATE_LAYOUT_EFFECTIVE));
}

static void hold_mods(int mods, bool down) {
    for (size_t i = 0; i < N_MODS; i++) {
        const size_t k = down ? i : N_MODS - 1 - i;
        if (mods & MODS[k].bit) send_key(MODS[k].code, down);
    }
}

static void press(struct stroke s, long hold) {
    hold_mods(s.mods, true);
    send_key(s.code, true);
    if (hold > 0) {
        wl_display_flush(wl.display);
        sleep_ms(hold);
    }
    send_key(s.code, false);
    hold_mods(s.mods, false);
}

static void close_keyboard(void) {
    if (!kb.vk) return;
    sync_display();
    // Clients see the seat's keyboard change once this one goes away; let them drain the keys first
    sleep_ms(20);
    zwp_virtual_keyboard_v1_destroy(kb.vk);
    sync_display();
}

// Which key, with which of Shift and AltGr, produces `sym` on the user's layout
static struct stroke find_stroke(xkb_keysym_t sym) {
    static const int LEVELS[] = {0, SHIFT, ALTGR, SHIFT | ALTGR};
    const xkb_keycode_t max = xkb_keymap_max_keycode(kb.layout);
    for (size_t l = 0; l < sizeof LEVELS / sizeof *LEVELS; l++) {
        struct xkb_state* st = xkb_state_new(kb.layout);
        if (LEVELS[l] & SHIFT) xkb_state_update_key(st, KEY_LEFTSHIFT + XKB_OFFSET, XKB_KEY_DOWN);
        if (LEVELS[l] & ALTGR) xkb_state_update_key(st, KEY_RIGHTALT + XKB_OFFSET, XKB_KEY_DOWN);
        struct stroke hit = {0, 0};
        for (xkb_keycode_t c = XKB_OFFSET + 1; c <= max && !hit.code; c++)
            if (xkb_state_key_get_one_sym(st, c) == sym) hit = (struct stroke){c - XKB_OFFSET, LEVELS[l]};
        xkb_state_unref(st);
        if (hit.code) return hit;
    }
    return (struct stroke){0, 0};
}

static int mod_index(const char* name, size_t len) {
    for (size_t i = 0; i < N_MODS; i++)
        for (size_t n = 0; n < 4 && MODS[i].names[n]; n++)
            if (strlen(MODS[i].names[n]) == len && !strncasecmp(MODS[i].names[n], name, len)) return (int)i;
    return -1;
}

static int parse_mods(const char* text) {
    int mods = 0;
    for (const char* p = text; *p;) {
        const size_t len = strcspn(p, "+");
        const int    i   = mod_index(p, len);
        if (i < 0) die(EXIT_USAGE, "unknown modifier in \"%s\"", text);
        mods |= MODS[i].bit;
        p += len;
        if (*p == '+') p++;
    }
    return mods;
}

static uint32_t next_codepoint(const char** text) {
    const unsigned char* s = (const unsigned char*)*text;
    const int            n = *s < 0x80 ? 1 : *s >= 0xF0 && *s < 0xF5 ? 4 : *s >= 0xE0 && *s < 0xF0 ? 3 : *s >= 0xC2 && *s < 0xE0 ? 2 : 0;
    if (!n) die(EXIT_USAGE, "the text is not valid UTF-8");
    uint32_t cp = n == 1 ? *s : *s & (0xFFu >> (n + 1));
    for (int i = 1; i < n; i++) {
        if ((s[i] & 0xC0) != 0x80) die(EXIT_USAGE, "the text is not valid UTF-8");
        cp = cp << 6 | (s[i] & 0x3F);
    }
    *text += n;
    return cp;
}

static xkb_keysym_t named_sym(const char* name) {
    static const struct {
        const char*  alias;
        xkb_keysym_t sym;
    } ALIASES[] = {
        {"enter", XKB_KEY_Return},   {"esc", XKB_KEY_Escape},      {"del", XKB_KEY_Delete},      {"ins", XKB_KEY_Insert},
        {"bksp", XKB_KEY_BackSpace}, {"pgup", XKB_KEY_Page_Up},    {"pageup", XKB_KEY_Page_Up},  {"pgdn", XKB_KEY_Page_Down},
        {"pgdown", XKB_KEY_Page_Down}, {"pagedown", XKB_KEY_Page_Down}, {"hanguel", XKB_KEY_Hangul}, {"printscreen", XKB_KEY_Print},
    };
    for (size_t i = 0; i < sizeof ALIASES / sizeof *ALIASES; i++)
        if (!strcasecmp(ALIASES[i].alias, name)) return ALIASES[i].sym;
    const xkb_keysym_t exact = xkb_keysym_from_name(name, XKB_KEYSYM_NO_FLAGS);
    return exact != XKB_KEY_NoSymbol ? exact : xkb_keysym_from_name(name, XKB_KEYSYM_CASE_INSENSITIVE);
}

// "Ctrl+Shift+t", "Return", "?", "Super", "ctrl++"
static struct stroke parse_combo(const char* combo) {
    int         mods = 0;
    const char* p    = combo;
    for (;;) {
        const char* plus = strchr(p, '+');
        if (!plus || plus == p || !plus[1]) break; // last token, which may itself be "+"
        const int i = mod_index(p, (size_t)(plus - p));
        if (i < 0) die(EXIT_USAGE, "unknown modifier in \"%s\"", combo);
        mods |= MODS[i].bit;
        p = plus + 1;
    }
    if (!*p) die(EXIT_USAGE, "empty key");
    const int mod = mod_index(p, strlen(p));
    if (mod >= 0) return (struct stroke){MODS[mod].code, mods & ~MODS[mod].bit};

    const char*    rest = p;
    const uint32_t cp   = next_codepoint(&rest);
    xkb_keysym_t   sym  = *rest ? named_sym(p) : xkb_utf32_to_keysym(cp);
    if (!*rest && mods) sym = xkb_keysym_to_lower(sym); // Ctrl+C is Ctrl+c, not Ctrl+Shift+c
    if (sym == XKB_KEY_NoSymbol) die(EXIT_USAGE, "unknown key \"%s\"", p);
    struct stroke s = find_stroke(sym);
    if (!s.code) die(EXIT_USAGE, "no key produces \"%s\" on this keyboard layout", p);
    s.mods |= mods;
    return s;
}

// Ordinary character keys, so that applications looking at keycodes see nothing special
static const uint8_t FREE_KEYS[] = {
    KEY_Q, KEY_W, KEY_E, KEY_R, KEY_T, KEY_Y, KEY_U, KEY_I, KEY_O, KEY_P, KEY_A, KEY_S, KEY_D, KEY_F, KEY_G, KEY_H,
    KEY_J, KEY_K, KEY_L, KEY_Z, KEY_X, KEY_C, KEY_V, KEY_B, KEY_N, KEY_M, KEY_1, KEY_2, KEY_3, KEY_4, KEY_5, KEY_6,
    KEY_7, KEY_8, KEY_9, KEY_0, KEY_MINUS, KEY_EQUAL, KEY_LEFTBRACE, KEY_RIGHTBRACE, KEY_SEMICOLON, KEY_APOSTROPHE,
    KEY_GRAVE, KEY_BACKSLASH, KEY_COMMA, KEY_DOT, KEY_SLASH,
};
#define N_FREE (sizeof FREE_KEYS)

static bool same_on_every_keymap(struct stroke s) {
    return !s.mods && (s.code == KEY_SPACE || s.code == KEY_ENTER || s.code == KEY_TAB);
}

// A keymap in which every free key types one of `chars`. It keeps the usual whitespace keys, so
// that running text does not switch keymaps at every space.
static struct xkb_keymap* unicode_keymap(const uint32_t* chars, size_t n) {
    char*  text = NULL;
    size_t size = 0;
    FILE*  f    = open_memstream(&text, &size);
    if (!f) die(1, "out of memory");
    fputs("xkb_keymap {\nxkb_keycodes \"os-input\" {\nminimum = 8;\nmaximum = 255;\n", f);
    for (size_t i = 0; i < n; i++) fprintf(f, "<U%zu> = %d;\n", i, FREE_KEYS[i] + XKB_OFFSET);
    fprintf(f, "<SPCE> = %d;\n<RTRN> = %d;\n<TAB> = %d;\n", KEY_SPACE + XKB_OFFSET, KEY_ENTER + XKB_OFFSET, KEY_TAB + XKB_OFFSET);
    fputs("};\nxkb_types \"os-input\" { include \"complete\" };\nxkb_compatibility \"os-input\" { include \"complete\" };\n"
          "xkb_symbols \"os-input\" {\nkey <SPCE> { [ space ] };\nkey <RTRN> { [ Return ] };\nkey <TAB> { [ Tab ] };\n", f);
    for (size_t i = 0; i < n; i++) {
        char name[64];
        if (xkb_keysym_get_name(xkb_utf32_to_keysym(chars[i]), name, sizeof name) <= 0) die(1, "cannot type U+%04X", chars[i]);
        fprintf(f, "key <U%zu> { [ %s ] };\n", i, name);
    }
    fputs("};\n};\n", f);
    fclose(f);
    struct xkb_keymap* keymap = xkb_keymap_new_from_string(kb.ctx, text, XKB_KEYMAP_FORMAT_TEXT_V1, XKB_KEYMAP_COMPILE_NO_FLAGS);
    if (!keymap) die(1, "cannot build a keymap for this text");
    free(text);
    return keymap;
}

static struct stroke char_stroke(uint32_t cp) {
    if (cp == '\n') return (struct stroke){KEY_ENTER, 0};
    if (cp == '\t') return (struct stroke){KEY_TAB, 0};
    const xkb_keysym_t sym = xkb_utf32_to_keysym(cp);
    if (cp < 0x20 || cp == 0x7F || sym == XKB_KEY_NoSymbol) die(EXIT_USAGE, "cannot type the control character U+%04X", cp);
    return find_stroke(sym);
}

static void type_text(const char* text, long delay) {
    // Resolve everything first, so bad input types nothing at all
    const size_t   cap     = strlen(text) + 1;
    uint32_t*      cps     = calloc(cap, sizeof *cps);
    struct stroke* strokes = calloc(cap, sizeof *strokes);
    if (!cps || !strokes) die(1, "out of memory");
    struct stroke ascii[128] = {0};
    size_t        n          = 0;
    for (const char* p = text; *p; n++) {
        while (p[0] == '\r' && p[1] == '\n') p++;
        const uint32_t cp = next_codepoint(&p);
        cps[n]            = cp;
        if (cp < 128 && ascii[cp].code) strokes[n] = ascii[cp];
        else strokes[n] = char_stroke(cp);
        if (cp < 128) ascii[cp] = strokes[n];
    }

    struct xkb_keymap* custom = NULL;
    uint32_t           chars[N_FREE];
    size_t             n_chars = 0;
    for (size_t i = 0; i < n; i++) {
        struct stroke s = strokes[i];
        if (s.code) {
            if (!same_on_every_keymap(s)) upload_keymap(kb.layout);
        } else {
            size_t slot = 0;
            while (slot < n_chars && chars[slot] != cps[i]) slot++;
            if (slot == n_chars) { // fill the next keymap with as much of the coming text as fits
                n_chars = 0;
                for (size_t j = i; j < n && n_chars < N_FREE; j++) {
                    size_t k = 0;
                    while (k < n_chars && chars[k] != cps[j]) k++;
                    if (!strokes[j].code && k == n_chars) chars[n_chars++] = cps[j];
                }
                struct xkb_keymap* next = unicode_keymap(chars, n_chars);
                upload_keymap(next);
                xkb_keymap_unref(custom);
                custom = next;
                slot   = 0;
            }
            upload_keymap(custom);
            s.code = FREE_KEYS[slot];
        }
        press(s, 0);
        wl_display_flush(wl.display);
        if (delay > 0) sleep_ms(delay);
        if (i % 64 == 63) sync_display();
    }
    upload_keymap(kb.layout);
    xkb_keymap_unref(custom);
    free(cps);
    free(strokes);
}

// ---- pointer ------------------------------------------------------------------------------------

// One device per monitor, because that is what maps absolute positions onto it. All of them stay
// alive until the end: destroying one while its button is down would release the button.
static struct {
    struct zwlr_virtual_pointer_v1* devices[MAX_OUTPUTS + 1]; // the last one follows the active monitor
    struct zwlr_virtual_pointer_v1* current;
    struct zwlr_virtual_pointer_v1* holding;            // the one whose button is down
    uint32_t                        extent_w, extent_h; // from --extent
} ptr;

static void use_pointer(const struct output* o) {
    if (!wl.pointers) die(1, "the compositor lacks zwlr_virtual_pointer_manager_v1");
    struct zwlr_virtual_pointer_v1** slot = &ptr.devices[o ? o - wl.outputs : MAX_OUTPUTS];
    if (!*slot) {
        *slot = o && wl_proxy_get_version((struct wl_proxy*)wl.pointers) >= 2
                    ? zwlr_virtual_pointer_manager_v1_create_virtual_pointer_with_output(wl.pointers, wl.seat, o->wl)
                    : zwlr_virtual_pointer_manager_v1_create_virtual_pointer(wl.pointers, wl.seat);
        if (announce_device(WL_SEAT_CAPABILITY_POINTER)) { // nothing is hovered until the pointer moves
            for (int d = 1; d >= -1; d -= 2) {
                zwlr_virtual_pointer_v1_motion(*slot, now_ms(), wl_fixed_from_int(d), 0);
                zwlr_virtual_pointer_v1_frame(*slot);
                sync_display();
            }
        }
    }
    ptr.current = *slot;
}

static void close_pointers(void) {
    for (int i = 0; i <= MAX_OUTPUTS; i++)
        if (ptr.devices[i]) zwlr_virtual_pointer_v1_destroy(ptr.devices[i]);
    sync_display();
}

static const struct output* output_at(double x, double y) {
    for (int i = 0; i < wl.n_outputs; i++) {
        const struct output* o = &wl.outputs[i];
        if (x >= o->x && y >= o->y && x < o->x + o->w && y < o->y + o->h) return o;
    }
    return NULL;
}

struct point {
    double x, y;
};

static void check_point(struct point p) {
    if (ptr.extent_w) {
        if (p.x < 0 || p.y < 0 || p.x > ptr.extent_w || p.y > ptr.extent_h) die(EXIT_USAGE, "%g,%g is outside the extent", p.x, p.y);
    } else if (!output_at(p.x, p.y)) {
        die(EXIT_USAGE, "%g,%g is not on any monitor", p.x, p.y);
    }
}

static void move_to(struct point p) {
    enum { SUB = 64 }; // sub-pixel precision, the protocol only takes integers
    if (ptr.extent_w) {
        use_pointer(NULL);
        zwlr_virtual_pointer_v1_motion_absolute(ptr.current, now_ms(), (uint32_t)lround(p.x * SUB), (uint32_t)lround(p.y * SUB), ptr.extent_w * SUB, ptr.extent_h * SUB);
    } else {
        const struct output* o = output_at(p.x, p.y);
        if (!o) return; // a drag crossing the gap between two monitors
        use_pointer(o);
        zwlr_virtual_pointer_v1_motion_absolute(ptr.current, now_ms(), (uint32_t)lround((p.x - o->x) * SUB), (uint32_t)lround((p.y - o->y) * SUB), (uint32_t)o->w * SUB,
                                                (uint32_t)o->h * SUB);
    }
    zwlr_virtual_pointer_v1_frame(ptr.current);
    sync_display();
}

static void send_button(uint32_t button, bool down) {
    if (down) ptr.holding = ptr.current;
    zwlr_virtual_pointer_v1_button(ptr.holding, now_ms(), button, down ? WL_POINTER_BUTTON_STATE_PRESSED : WL_POINTER_BUTTON_STATE_RELEASED);
    zwlr_virtual_pointer_v1_frame(ptr.holding);
    sync_display();
}

static void scroll_axis(uint32_t axis, double notches) {
    const int    whole = (int)fabs(notches);
    const double sign  = notches < 0 ? -1 : 1, rest = fabs(notches) - whole;
    for (int i = 0; i < whole; i++) {
        zwlr_virtual_pointer_v1_axis_source(ptr.current, WL_POINTER_AXIS_SOURCE_WHEEL);
        zwlr_virtual_pointer_v1_axis_discrete(ptr.current, now_ms(), axis, wl_fixed_from_double(sign * WHEEL_STEP), (int32_t)sign);
        zwlr_virtual_pointer_v1_frame(ptr.current);
        sync_display();
        sleep_ms(8);
    }
    if (rest > 0.001) {
        zwlr_virtual_pointer_v1_axis_source(ptr.current, WL_POINTER_AXIS_SOURCE_CONTINUOUS);
        zwlr_virtual_pointer_v1_axis(ptr.current, now_ms(), axis, wl_fixed_from_double(sign * rest * WHEEL_STEP));
        zwlr_virtual_pointer_v1_frame(ptr.current);
        sync_display();
    }
}

// ---- command line -------------------------------------------------------------------------------

static double number(const char* text) {
    char*        end;
    const double v = strtod(text, &end);
    if (end == text || *end || !isfinite(v)) die(EXIT_USAGE, "\"%s\" is not a number", text);
    return v;
}

static long integer(const char* text, long min, long max) {
    char*      end;
    const long v = strtol(text, &end, 10);
    if (end == text || *end || v < min || v > max) die(EXIT_USAGE, "\"%s\" is not a number from %ld to %ld", text, min, max);
    return v;
}

static char* read_stdin(void) {
    size_t size = 0, cap = 4096;
    char*  text = malloc(cap);
    while (text) {
        const size_t n = fread(text + size, 1, cap - size - 1, stdin);
        size += n;
        if (!n) break;
        if (cap - size < 2) text = realloc(text, cap *= 2);
    }
    if (!text) die(1, "out of memory");
    if (memchr(text, 0, size)) die(EXIT_USAGE, "the text contains a NUL byte");
    text[size] = 0;
    return text;
}

int main(int argc, char** argv) {
    enum { BUTTON = 256, DOUBLE, STEPS, EXTENT, MODIFIERS, REPEAT, HOLD, DELAY };
    static const struct option OPTIONS[] = {
        {"button", required_argument, NULL, BUTTON}, {"double", no_argument, NULL, DOUBLE},       {"steps", required_argument, NULL, STEPS},
        {"extent", required_argument, NULL, EXTENT}, {"mods", required_argument, NULL, MODIFIERS}, {"repeat", required_argument, NULL, REPEAT},
        {"hold", required_argument, NULL, HOLD},     {"delay", required_argument, NULL, DELAY},   {"help", no_argument, NULL, 'h'},
        {0},
    };
    if (argc < 2) {
        fputs(USAGE, stderr);
        return EXIT_USAGE;
    }
    if (!strcmp(argv[1], "--help") || !strcmp(argv[1], "-h") || !strcmp(argv[1], "help")) {
        fputs(USAGE, stdout);
        return 0;
    }

    const char* cmd    = argv[1];
    uint32_t    button = BTN_LEFT;
    bool        twice  = false;
    long        steps = 12, repeat = 1, hold = 0, delay = 2;
    int         mods = 0;

    // Negative numbers are arguments, not options, so options are only looked for while they start with "--"
    int i = 2;
    char* args[256];
    int   n = 0;
    bool  literal = false;
    for (; i < argc; i++) {
        if (literal || strncmp(argv[i], "--", 2) != 0) {
            if (n == 256) die(EXIT_USAGE, "too many arguments");
            args[n++] = argv[i];
            continue;
        }
        if (!argv[i][2]) {
            literal = true;
            continue;
        }
        const char*          eq  = strchr(argv[i], '=');
        const size_t         len = eq ? (size_t)(eq - argv[i] - 2) : strlen(argv[i] + 2);
        const struct option* o   = OPTIONS;
        while (o->name && (strlen(o->name) != len || strncmp(o->name, argv[i] + 2, len) != 0)) o++;
        if (!o->name) die(EXIT_USAGE, "unknown option %s (put -- before literal text)", argv[i]);
        const char* value = eq ? eq + 1 : NULL;
        if (o->has_arg && !value && !(value = argv[++i])) die(EXIT_USAGE, "--%s needs a value", o->name);
        switch (o->val) {
            case BUTTON:
                if (!strcmp(value, "left")) button = BTN_LEFT;
                else if (!strcmp(value, "right")) button = BTN_RIGHT;
                else if (!strcmp(value, "middle")) button = BTN_MIDDLE;
                else die(EXIT_USAGE, "unknown button \"%s\"", value);
                break;
            case DOUBLE: twice = true; break;
            case STEPS: steps = integer(value, 1, 1000); break;
            case EXTENT: {
                char tail;
                if (sscanf(value, "%5ux%5u%c", &ptr.extent_w, &ptr.extent_h, &tail) != 2 || !ptr.extent_w || !ptr.extent_h) die(EXIT_USAGE, "--extent wants WxH");
                break;
            }
            case MODIFIERS: mods = parse_mods(value); break;
            case REPEAT: repeat = integer(value, 1, 1000); break;
            case HOLD: hold = integer(value, 0, 60000); break;
            case DELAY: delay = integer(value, 0, 1000); break;
            case 'h': fputs(USAGE, stdout); return 0;
        }
    }

    const bool is_click = !strcmp(cmd, "click"), is_drag = !strcmp(cmd, "drag"), is_scroll = !strcmp(cmd, "scroll");
    if (!strcmp(cmd, "move") || is_click || is_drag || is_scroll) {
        const int lead = is_scroll ? 2 : 0; // DX DY come first
        if (is_drag ? n != 4 : is_click ? n != 0 && n != 2 : is_scroll ? n != 2 && n != 4 : n != 2) die(EXIT_USAGE, "wrong number of arguments for %s, see --help", cmd);
        double v[4] = {0};
        for (int k = 0; k < n; k++) v[k] = number(args[k]);
        if (is_scroll && (fabs(v[0]) > 200 || fabs(v[1]) > 200)) die(EXIT_USAGE, "scroll at most 200 notches at a time");
        const struct point at = {v[lead], v[lead + 1]}, to = {v[2], v[3]};
        const bool         has_at = n > lead;

        connect_display();
        if (has_at) {
            if (!ptr.extent_w) load_outputs();
            check_point(at);
            if (is_drag) check_point(to);
            move_to(at);
        } else {
            use_pointer(NULL);
        }
        if (mods) {
            open_keyboard();
            hold_mods(mods, true);
            sync_display();
        }
        if (is_click) {
            for (int k = 0; k < (twice ? 2 : 1); k++) {
                if (has_at || k) sleep_ms(k ? 60 : 15); // let the hover settle
                send_button(button, true);
                sleep_ms(20);
                send_button(button, false);
            }
        } else if (is_drag) {
            sleep_ms(15);
            send_button(button, true);
            sleep_ms(40);
            for (long s = 1; s <= steps; s++) {
                const double t = (double)s / (double)steps;
                move_to((struct point){at.x + (to.x - at.x) * t, at.y + (to.y - at.y) * t});
                sleep_ms(12);
            }
            sleep_ms(40); // drop targets react to the resting position
            send_button(button, false);
        } else if (is_scroll) {
            scroll_axis(WL_POINTER_AXIS_HORIZONTAL_SCROLL, v[0]);
            scroll_axis(WL_POINTER_AXIS_VERTICAL_SCROLL, v[1]);
        }
        if (mods) hold_mods(mods, false);
        close_keyboard();
        close_pointers();
    } else if (!strcmp(cmd, "key")) {
        if (n < 1) die(EXIT_USAGE, "key wants at least one key, see --help");
        connect_display();
        open_keyboard();
        struct stroke strokes[256];
        for (int k = 0; k < n; k++) strokes[k] = parse_combo(args[k]);
        for (long r = 0; r < repeat; r++)
            for (int k = 0; k < n; k++) {
                press(strokes[k], hold ? hold : 8);
                sync_display();
                sleep_ms(8);
            }
        close_keyboard();
    } else if (!strcmp(cmd, "type")) {
        if (n != 1) die(EXIT_USAGE, "type wants exactly one TEXT argument");
        char* input = !literal && !strcmp(args[0], "-") ? read_stdin() : NULL;
        connect_display();
        open_keyboard();
        type_text(input ? input : args[0], delay);
        close_keyboard();
        free(input);
    } else {
        die(EXIT_USAGE, "unknown command \"%s\", see --help", cmd);
    }
    wl_display_disconnect(wl.display);
    return 0;
}
