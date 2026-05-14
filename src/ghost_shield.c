/*
 * ghost_shield.c — LD_PRELOAD screen-capture shield for Ghost Assistant.
 *
 * On a composited X11 desktop (Muffin/Cinnamon), browsers capture the screen
 * from the XComposite overlay window, NOT the root window.  This library
 * intercepts both XGetImage and XShmGetImage on either drawable and blanks
 * Ghost's region in the returned pixel buffer before the browser reads it.
 *
 * Build:
 *   gcc -shared -fPIC -O2 -o ghost_shield.so src/ghost_shield.c \
 *       -ldl -lX11 -lXext -lXcomposite
 *
 * Use:
 *   LD_PRELOAD=/path/to/ghost_shield.so chromium
 *   LD_PRELOAD=/path/to/ghost_shield.so firefox
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <X11/Xlib.h>
#include <X11/extensions/XShm.h>
#include <X11/extensions/Xcomposite.h>
#include <string.h>
#include <stdio.h>
#include <time.h>

#define GHOST_POS_FILE  "/tmp/.ghost-bounds"
#define CACHE_NS        100000000L   /* refresh bounds at most every 100 ms */

typedef struct { int x, y, w, h; } GhostBounds;

static GhostBounds  g_bounds  = {0, 0, 0, 0};
static long long    g_last_ns = 0;

/* Root window and composite overlay — both are valid capture drawables. */
static Drawable g_root    = 0;
static Drawable g_overlay = 0;   /* 0 = no compositor or XComposite unavailable */

/* ------------------------------------------------------------------ */
/* Library initialiser — runs once when the .so is loaded.             */
/* ------------------------------------------------------------------ */

__attribute__((constructor))
static void _shield_init(void)
{
    Display *dpy = XOpenDisplay(NULL);
    if (!dpy) return;

    int screen  = DefaultScreen(dpy);
    g_root      = RootWindow(dpy, screen);

    /* Grab the composite overlay window ID so we recognise it in intercepts. */
    int ev, err;
    if (XCompositeQueryExtension(dpy, &ev, &err)) {
        g_overlay = XCompositeGetOverlayWindow(dpy, g_root);
        /* Release our reference — the compositor holds its own. */
        XCompositeReleaseOverlayWindow(dpy, g_root);
    }

    XCloseDisplay(dpy);
}

/* ------------------------------------------------------------------ */
/* Bounds helpers                                                       */
/* ------------------------------------------------------------------ */

static long long _now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static void _refresh_bounds(void)
{
    long long now = _now_ns();
    if (now - g_last_ns < CACHE_NS) return;
    g_last_ns = now;

    FILE *f = fopen(GHOST_POS_FILE, "r");
    if (!f) { g_bounds = (GhostBounds){0, 0, 0, 0}; return; }
    int r = fscanf(f, "%d %d %d %d",
                   &g_bounds.x, &g_bounds.y, &g_bounds.w, &g_bounds.h);
    fclose(f);
    if (r != 4) g_bounds = (GhostBounds){0, 0, 0, 0};
}

static void _blank_region(char *data,
                           int img_x, int img_y,
                           int img_w, int img_h,
                           int bytes_per_pixel,
                           int bytes_per_line)
{
    _refresh_bounds();
    if (g_bounds.w <= 0 || g_bounds.h <= 0) return;

    int x0 = g_bounds.x - img_x;
    int y0 = g_bounds.y - img_y;
    int x1 = x0 + g_bounds.w;
    int y1 = y0 + g_bounds.h;

    if (x0 < 0)     x0 = 0;
    if (y0 < 0)     y0 = 0;
    if (x1 > img_w) x1 = img_w;
    if (y1 > img_h) y1 = img_h;
    if (x0 >= x1 || y0 >= y1) return;

    for (int row = y0; row < y1; row++) {
        memset(data + (long)row * bytes_per_line
                     + (long)x0  * bytes_per_pixel,
               0,
               (size_t)(x1 - x0) * bytes_per_pixel);
    }
}

/* Returns 1 if this drawable is a screen-capture source. */
static int _is_capture_drawable(Drawable d)
{
    return d == g_root || (g_overlay && d == g_overlay);
}

/* ------------------------------------------------------------------ */
/* XGetImage intercept                                                  */
/* ------------------------------------------------------------------ */

XImage *XGetImage(Display *dpy, Drawable d,
                  int x, int y, unsigned int w, unsigned int h,
                  unsigned long plane_mask, int format)
{
    static typeof(&XGetImage) real = NULL;
    if (!real) real = dlsym(RTLD_NEXT, "XGetImage");

    XImage *img = real(dpy, d, x, y, w, h, plane_mask, format);
    if (img && _is_capture_drawable(d)) {
        int bpp = img->bits_per_pixel / 8;
        _blank_region(img->data, x, y, (int)w, (int)h,
                      bpp, img->bytes_per_line);
    }
    return img;
}

/* ------------------------------------------------------------------ */
/* XShmGetImage intercept (used by all modern browsers for performance) */
/* ------------------------------------------------------------------ */

Bool XShmGetImage(Display *dpy, Drawable d, XImage *img,
                  int x, int y, unsigned long plane_mask)
{
    static typeof(&XShmGetImage) real = NULL;
    if (!real) real = dlsym(RTLD_NEXT, "XShmGetImage");

    Bool result = real(dpy, d, img, x, y, plane_mask);
    if (result && img && _is_capture_drawable(d)) {
        int bpp = img->bits_per_pixel / 8;
        _blank_region(img->data, x, y,
                      img->width, img->height,
                      bpp, img->bytes_per_line);
    }
    return result;
}
