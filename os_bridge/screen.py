"""os-ctl screen: screenshots through grim."""

import os

from . import hypr
from .core import BridgeError, run


def png_size(path):
    import struct

    with open(path, "rb") as f:
        head = f.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        raise BridgeError(f"{path} is not a PNG")
    return struct.unpack(">II", head[16:24])


def capture(output=None, window=None, region=None, scale=None):
    """origin + image pixel / scale = global logical position, the space every pointer command uses"""
    import time

    if window and region:
        raise BridgeError("choose either a window or a region")
    path = os.path.abspath(os.path.expanduser(output or f"/tmp/os-bridge-cap-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() // 1000 % 1000000:06d}.png"))
    argv = ["grim", "-t", "png", "-l", "1"]  # low compression is several times faster
    if scale:
        argv += ["-s", f"{scale:g}"]

    if window:
        box = _capture_window(argv, hypr.normalize(window), path, scale)
    elif region:
        box = _region(region)
        run([*argv, "-g", f"{box[0]},{box[1]} {box[2]}x{box[3]}", path], timeout=10)
    else:
        boxes = [m["box"] for m in hypr.logical_monitors()]
        left, top = min(b[0] for b in boxes), min(b[1] for b in boxes)
        box = [left, top, max(b[0] + b[2] for b in boxes) - left, max(b[1] + b[3] for b in boxes) - top]
        run([*argv, path], timeout=10)

    os.chmod(path, 0o600)
    w, h = png_size(path)
    return {"path": path, "width": w, "height": h, "origin": box[:2], "scale": round(w / box[2], 4)}


def _region(region):
    import re

    parts = re.split(r"[,\s]+", region.strip()) if isinstance(region, str) else region
    try:
        x, y, w, h = (round(float(p)) for p in parts)
    except (TypeError, ValueError):
        raise BridgeError("a region is X,Y,W,H in logical pixels") from None
    if w < 1 or h < 1:
        raise BridgeError("the region is empty")
    return [x, y, w, h]


def _resize(path, width, height):
    import sys

    if "site" not in sys.modules:
        import site

        site.main()
    import gi  # only here: importing it takes longer than most commands

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    GdkPixbuf.Pixbuf.new_from_file_at_scale(path, width, height, False).savev(path, "png", ["compression"], ["1"])


def _capture_window(argv, address, path, scale):
    import time

    client = hypr.get_client(address)
    box = [*client["at"], *client["size"]]
    hidden = client["workspace"]["address"] not in hypr.visible_workspaces()
    try:
        # Captures the window itself: also behind other windows and on hidden workspaces
        run([*argv, "-T", client["stableId"], path], timeout=10)
        if hidden:  # it was not being drawn; the first capture only wakes it up
            time.sleep(0.15)
            run([*argv, "-T", client["stableId"], path], timeout=10)
        if scale:  # grim ignores -s for single windows
            _resize(path, max(1, round(box[2] * scale)), max(1, round(box[3] * scale)))
    except (BridgeError, KeyError) as e:
        if hidden:
            raise BridgeError(f"the window is on hidden workspace {client['workspace']['name']} and cannot be captured: {e}") from None
        run([*argv, "-g", f"{box[0]},{box[1]} {box[2]}x{box[3]}", path], timeout=10)
    return box
