#include <pspkernel.h>
#include <pspdisplay.h>
#include <pspge.h>
#include <pspgu.h>
#include "gfx.h"

static unsigned int __attribute__((aligned(16))) list[32 * 1024];
static unsigned int __attribute__((aligned(16))) font_clut[256];
typedef struct { unsigned short u, v; unsigned colour; short x, y, z, pad; } TexVertex;
typedef struct { unsigned colour; short x, y, z, pad; } ColVertex;

#define FRAME_BYTES (512 * SCR_H * 4)

void gfx_init(void) {
    for (int i = 0; i < 256; i++) font_clut[i] = ((unsigned)i << 24) | 0xFFFFFF;
    sceKernelDcacheWritebackAll();
    sceGuInit();
    sceGuStart(GU_DIRECT, list);
    sceGuDrawBuffer(GU_PSM_8888, (void *)0, 512);
    sceGuDispBuffer(SCR_W, SCR_H, (void *)FRAME_BYTES, 512);
    sceGuOffset(2048 - SCR_W / 2, 2048 - SCR_H / 2);
    sceGuViewport(2048, 2048, SCR_W, SCR_H);
    sceGuScissor(0, 0, SCR_W, SCR_H);
    sceGuEnable(GU_SCISSOR_TEST);
    sceGuDisable(GU_DEPTH_TEST);
    sceGuBlendFunc(GU_ADD, GU_SRC_ALPHA, GU_ONE_MINUS_SRC_ALPHA, 0, 0);
    sceGuShadeModel(GU_SMOOTH);
    sceGuClearColor(0xFF000000);
    sceGuClear(GU_COLOR_BUFFER_BIT);
    sceGuFinish();
    sceGuSync(0, 0);
    sceDisplayWaitVblankStart();
    sceGuDisplay(GU_TRUE);
}

void gfx_gradient(int x, int y, int w, int h, unsigned top, unsigned bottom) {
    ColVertex *v = sceGuGetMemory(4 * sizeof *v);
    for (int i = 0; i < 4; i++) {
        v[i].colour = i < 2 ? top : bottom;
        v[i].x = x + (i & 1) * w;
        v[i].y = y + (i >> 1) * h;
        v[i].z = 0;
    }
    sceGuDisable(GU_TEXTURE_2D);
    sceGuEnable(GU_BLEND);
    sceGuDrawArray(GU_TRIANGLE_STRIP, GU_COLOR_8888 | GU_VERTEX_16BIT | GU_TRANSFORM_2D, 4, 0, v);
}

void gfx_rect(int x, int y, int w, int h, unsigned colour) { gfx_gradient(x, y, w, h, colour, colour); }

void gfx_begin(void) {
    sceGuStart(GU_DIRECT, list);
    sceGuDisable(GU_BLEND);
    gfx_gradient(0, 0, SCR_W, SCR_H, 0xFF3A2413, 0xFF170D08);
}

void gfx_begin_video(const void *rgba512) {
    sceGuStart(GU_DIRECT, list);
    sceGuDisable(GU_BLEND);
    sceGuEnable(GU_TEXTURE_2D);
    sceGuTexMode(GU_PSM_8888, 0, 0, 0);
    sceGuTexImage(0, 512, 512, 512, rgba512);
    sceGuTexFunc(GU_TFX_REPLACE, GU_TCC_RGB);
    sceGuTexFilter(GU_LINEAR, GU_LINEAR);
    sceGuTexFlush();
    /* 32-pixel strips stay inside the texture cache: much faster than one full-screen sprite */
    TexVertex *v = sceGuGetMemory(2 * (SCR_W / 32) * sizeof *v);
    for (int i = 0; i < 2 * (SCR_W / 32); i++) {
        int x = (i / 2 + (i & 1)) * 32, y = (i & 1) * SCR_H;
        v[i].u = v[i].x = x;
        v[i].v = v[i].y = y;
        v[i].z = 0;
        v[i].colour = 0xFFFFFFFF;
    }
    sceGuDrawArray(GU_SPRITES, GU_TEXTURE_16BIT | GU_COLOR_8888 | GU_VERTEX_16BIT | GU_TRANSFORM_2D,
                   2 * (SCR_W / 32), 0, v);
}

int gfx_textw(int font, const char *text) {
    int w = 0;
    for (; *text; text++) {
        int c = (unsigned char)*text;
        if (c < FONT_FIRST || c > FONT_LAST) c = '?';
        w += font_glyphs[font][c - FONT_FIRST].advance;
    }
    return w;
}

int gfx_text(int font, int x, int y, unsigned colour, const char *text) {
    int n = 0;
    const char *p;
    for (p = text; *p; p++) n++;
    if (!n) return x;
    TexVertex *v = sceGuGetMemory(2 * n * sizeof *v), *o = v;
    for (p = text; *p; p++) {
        int c = (unsigned char)*p;
        if (c < FONT_FIRST || c > FONT_LAST) c = '?';
        const Glyph *g = &font_glyphs[font][c - FONT_FIRST];
        o[0].u = g->u; o[0].v = g->v; o[1].u = g->u + g->w; o[1].v = g->v + g->h;
        o[0].x = x + g->ox; o[0].y = y + g->oy; o[1].x = o[0].x + g->w; o[1].y = o[0].y + g->h;
        o[0].z = o[1].z = 0;
        o[0].colour = o[1].colour = colour;
        x += g->advance;
        o += 2;
    }
    sceGuEnable(GU_TEXTURE_2D);
    sceGuEnable(GU_BLEND);
    sceGuClutMode(GU_PSM_8888, 0, 0xFF, 0);
    sceGuClutLoad(32, font_clut);
    sceGuTexMode(GU_PSM_T8, 0, 0, 0);
    sceGuTexImage(0, FONT_ATLAS_W, FONT_ATLAS_H, FONT_ATLAS_W, font_atlas);
    sceGuTexFunc(GU_TFX_MODULATE, GU_TCC_RGBA);
    sceGuTexFilter(GU_NEAREST, GU_NEAREST);
    sceGuTexFlush();
    sceGuDrawArray(GU_SPRITES, GU_TEXTURE_16BIT | GU_COLOR_8888 | GU_VERTEX_16BIT | GU_TRANSFORM_2D, 2 * n, 0, v);
    return x;
}

void gfx_finish(void) {
    sceGuFinish();
    sceGuSync(0, 0);
}

void gfx_swap(int vsync) {
    if (vsync) sceDisplayWaitVblankStart();
    sceGuSwapBuffers();
}
