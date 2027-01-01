#ifndef GFX_H
#define GFX_H
#include "font_data.h"
#define SCR_W 480
#define SCR_H 272
/* Colours are 0xAABBGGRR. */
#define COL_TEXT 0xFFFBEEE9
#define COL_DIM 0xFFBB9B8D
#define COL_HI 0xFFFFC24C
#define COL_OK 0xFF9CD64F
#define COL_WARN 0xFF57C8FF
#define COL_BAD 0xFF7B7BFF
void gfx_init(void);
void gfx_begin(void);                                   /* start a frame with the menu background */
void gfx_begin_video(const void *rgba512);              /* start a frame with a 480x272 picture, pitch 512 */
void gfx_finish(void);                                  /* close the display list (needed before a Sony dialog) */
void gfx_swap(int vsync);
void gfx_rect(int x, int y, int w, int h, unsigned colour);
void gfx_gradient(int x, int y, int w, int h, unsigned top, unsigned bottom);
int gfx_text(int font, int x, int y, unsigned colour, const char *text);    /* returns the end x */
int gfx_textw(int font, const char *text);
#endif
