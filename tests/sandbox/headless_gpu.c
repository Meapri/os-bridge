// LD_PRELOADed into the test compositor only. Aquamarine's headless backend reports no DRM device,
// which leaves Hyprland without a buffer allocator; point it at the render node.
#include <fcntl.h>

static int renderNode(void) {
    static int fd = -1;
    if (fd < 0)
        fd = open("/dev/dri/renderD128", O_RDWR | O_CLOEXEC);
    return fd;
}

int _ZN10Aquamarine16CHeadlessBackend5drmFDEv(void* self) {
    (void)self;
    return renderNode();
}
int _ZN10Aquamarine16CHeadlessBackend15drmRenderNodeFDEv(void* self) {
    (void)self;
    return renderNode();
}
