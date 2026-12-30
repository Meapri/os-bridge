PREFIX  ?= $(HOME)/.local
CONFDIR ?= $(HOME)/.config/os-agent
BUILD   ?= build

CC      ?= gcc
CFLAGS  ?= -O2
PKGS    := wayland-client xkbcommon
override CPPFLAGS += -I$(BUILD) $(shell pkg-config --cflags $(PKGS))
# Appended after the user's flags, so `make CFLAGS=-g` keeps the standard and the warnings
override CFLAGS += -std=gnu17 -Wall -Wextra
LDLIBS  := $(shell pkg-config --libs $(PKGS)) -lm

WP      := $(shell pkg-config --variable=pkgdatadir wayland-protocols)
SCANNER := $(shell pkg-config --variable=wayland_scanner wayland-scanner)
PROTOS  := wlr-virtual-pointer-unstable-v1 virtual-keyboard-unstable-v1 xdg-output-unstable-v1
vpath %.xml protocols $(WP)/unstable/xdg-output

PY      := $(wildcard os_bridge/*.py)

.PHONY: all test sandbox-test install uninstall clean
.SECONDARY:

all: $(BUILD)/os-input $(BUILD)/os-ctl $(BUILD)/os-bridge-mcp

$(BUILD)/os-input: src/os-input.c $(PROTOS:%=$(BUILD)/%-protocol.o) | $(PROTOS:%=$(BUILD)/%-client-protocol.h)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(LDFLAGS) -o $@ $^ $(LDLIBS)

$(BUILD)/%-client-protocol.h: %.xml | $(BUILD)
	$(SCANNER) client-header $< $@

$(BUILD)/%-protocol.c: %.xml | $(BUILD)
	$(SCANNER) private-code $< $@

$(BUILD)/%-protocol.o: $(BUILD)/%-protocol.c
	$(CC) $(CFLAGS) -c -o $@ $<

# Each Python program is one self-contained executable zip, so the installed copy does not depend
# on this directory. Modules are precompiled, because Python cannot cache bytecode for zips.
$(BUILD)/os-ctl: ENTRY := os_bridge.cli:main
$(BUILD)/os-bridge-mcp: ENTRY := os_bridge.mcp:main
$(BUILD)/os-ctl $(BUILD)/os-bridge-mcp: $(PY) build_zip.py | $(BUILD)
	python3 build_zip.py $@ $(ENTRY)

$(BUILD):
	mkdir -p $@

# Unit tests and the MCP protocol tests. Nothing here changes the desktop.
test: all
	python3 -m unittest discover -s tests -v

# Real input, window and accessibility tests on private headless Hyprlands (needs bwrap). Every
# test class has a sandbox of its own; `make -j3 -k sandbox-test` runs them side by side.
E2E := Pointer Keyboard Typing Accessibility Windows AgentSpaces Screen Mcp
sandbox-test: $(E2E:%=sandbox-%)
$(E2E:%=sandbox-%): sandbox-%: all $(BUILD)/headless_gpu.so
	@tests/sandbox/run.sh $(BUILD)/sandbox-out/$* python3 tests/sandbox/e2e.py $* > $(BUILD)/$*.log 2>&1; code=$$?; \
	 echo "== $*"; sed -n '/^\(FAIL\|ERROR\|Ran\|OK\|Traceback\|  File\|AssertionError\|[a-zA-Z.]*Error\)/p' $(BUILD)/sandbox-out/$*/stderr.log | cut -c1-900; exit $$code

$(BUILD)/headless_gpu.so: tests/sandbox/headless_gpu.c | $(BUILD)
	$(CC) $(CFLAGS) -shared -fPIC -o $@ $<

install: all
	install -Dm755 $(BUILD)/os-input $(PREFIX)/bin/os-input
	install -Dm755 $(BUILD)/os-ctl $(PREFIX)/bin/os-ctl
	install -Dm755 $(BUILD)/os-bridge-mcp $(PREFIX)/bin/os-bridge-mcp
	mkdir -p $(CONFDIR)
	printf '{\n  "mcpServers": {\n    "os-bridge": {\n      "command": "%s",\n      "args": []\n    }\n  }\n}\n' '$(PREFIX)/bin/os-bridge-mcp' > $(CONFDIR)/mcp-config.json

uninstall:
	rm -f $(PREFIX)/bin/os-input $(PREFIX)/bin/os-ctl $(PREFIX)/bin/os-bridge-mcp

clean:
	rm -rf $(BUILD)
