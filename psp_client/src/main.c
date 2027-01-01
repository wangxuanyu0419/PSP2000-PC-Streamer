/* PSP2000 PC Streamer: fullscreen 480x272 streaming with Media Engine sceJpeg + delta rects + START overlay menu. */
#include <pspkernel.h>
#include <pspctrl.h>
#include <pspdisplay.h>
#include <pspjpeg.h>
#include <psppower.h>
#include <psputility.h>
#include <pspwlan.h>
#include <pspnet_apctl.h>
#include <pspgu.h>
#include <malloc.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <turbojpeg.h>
#include "audio.h"
#include "config.h"
#include "gfx.h"
#include "net.h"

PSP_MODULE_INFO("PSPStream", 0, 2, 1);
PSP_MAIN_THREAD_ATTR(PSP_THREAD_ATTR_USER | PSP_THREAD_ATTR_VFPU);
PSP_MAIN_THREAD_STACK_SIZE_KB(128);
PSP_HEAP_SIZE_KB(-2048);
/* Leave 8 MB for kernel-side Wi-Fi, AV codec modules, and Sony's Netconf dialog. */
PSP_HEAP_THRESHOLD_SIZE_KB(8192);

#define CHORD (PSP_CTRL_LTRIGGER | PSP_CTRL_RTRIGGER)
#define PAD_MASK (PSP_CTRL_SELECT | PSP_CTRL_START | PSP_CTRL_UP | PSP_CTRL_RIGHT | PSP_CTRL_DOWN | PSP_CTRL_LEFT | \
                  CHORD | PSP_CTRL_TRIANGLE | PSP_CTRL_CIRCLE | PSP_CTRL_CROSS | PSP_CTRL_SQUARE)
#define FRAME_BYTES (512 * SCR_H * 4)
#define YCBCR_MAX (256 * 1024)

static volatile int quit;
static char notice[64];                         /* last problem, shown in the menu */

static void say(const char *fmt, ...) {         /* goes to the PPSSPP log or PSPLINK */
    char line[320];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    sceIoWrite(sceKernelStdout(), line, n < (int)sizeof line ? n : (int)sizeof line - 1);
}

/* ------------------------------------------------------------------ HOME button */
static int on_exit(int a, int b, void *c) { (void)a; (void)b; (void)c; quit = 1; return 0; }
static int callback_thread(SceSize args, void *argp) {
    (void)args; (void)argp;
    sceKernelRegisterExitCallback(sceKernelCreateCallback("exit", on_exit, NULL));
    sceKernelSleepThreadCB();
    return 0;
}

/* ------------------------------------------------------------------ pad */
static unsigned pad_now, pad_pressed;
static SceCtrlData pad;
static int script_ms = -1;                      /* automated test: time in the stream, -1 = real buttons */

static void scripted_pad(void) {
    int t = script_ms, phase = t / 500 % 4;
    pad.Buttons = 0;
    pad.Lx = pad.Ly = 128;
    if (cfg.test_exit_s && t >= cfg.test_exit_s * 1000) pad.Buttons = CHORD | PSP_CTRL_START;
    else if (t >= 2000 && t < 4000) {
        if (t < 2150 || (t >= 2600 && t < 2750)) pad.Buttons = CHORD | PSP_CTRL_SELECT;
        if ((t >= 3000 && t < 3120) || (t >= 3500 && t < 3620)) pad.Buttons = PSP_CTRL_START;   /* open/close START menu */
    } else if (phase == 0) pad.Buttons = PSP_CTRL_CROSS;
    else if (phase == 2) { pad.Buttons = PSP_CTRL_SQUARE; pad.Lx = 255; }
}

static void read_pad(void) {
    static unsigned held_since;
    unsigned before = pad_now;
    sceCtrlPeekBufferPositive(&pad, 1);
    if (script_ms >= 0) scripted_pad();
    pad_now = pad.Buttons & PAD_MASK;
    pad_pressed = pad_now & ~before;
    if (pad_now != before) held_since = now_ms();
    else if (pad_now && now_ms() - held_since > 400) {
        pad_pressed = pad_now & (PSP_CTRL_UP | PSP_CTRL_DOWN | CHORD);
        held_since += 60;
    }
}

/* ------------------------------------------------------------------ screens */
static void header(const char *right) {
    gfx_rect(0, 0, SCR_W, 40, 0x50000000);
    gfx_rect(0, 40, SCR_W, 1, 0x40FFFFFF);
    int x = gfx_text(FONT_L, 16, 8, COL_TEXT, "PSP2000 ");
    gfx_text(FONT_L, x, 8, COL_HI, "PC Streamer");
    if (right) gfx_text(FONT_S, SCR_W - 16 - gfx_textw(FONT_S, right), 14, COL_DIM, right);
}

static void footer(const char *help) {
    gfx_rect(0, 246, SCR_W, 26, 0x50000000);
    gfx_text(FONT_S, 16, 252, COL_DIM, help);
}

static void centre(int font, int y, unsigned colour, const char *text) {
    gfx_text(font, (SCR_W - gfx_textw(font, text)) / 2, y, colour, text);
}

static void present(void) {
    gfx_finish();
    gfx_swap(1);
}

/* Sony's own Wi-Fi picker. Returns 1 once the PSP has an address. */
static int wifi_dialog(void) {
    pspUtilityNetconfData d;
    struct pspUtilityNetconfAdhoc adhoc;
    memset(&d, 0, sizeof d);
    memset(&adhoc, 0, sizeof adhoc);
    d.base.size = sizeof d;
    if (sceUtilityGetSystemParamInt(PSP_SYSTEMPARAM_ID_INT_LANGUAGE, &d.base.language) < 0)
        d.base.language = PSP_SYSTEMPARAM_LANGUAGE_ENGLISH;
    d.base.buttonSwap = PSP_UTILITY_ACCEPT_CROSS;
    d.base.graphicsThread = 0x11;
    d.base.accessThread = 0x13;
    d.base.fontThread = 0x12;
    d.base.soundThread = 0x10;
    d.action = PSP_NETCONF_ACTION_CONNECTAP;
    d.adhocparam = &adhoc;
    if (sceUtilityNetconfInitStart(&d) < 0) return 0;
    for (int done = 0; !done && !quit;) {
        gfx_begin();
        gfx_finish();
        switch (sceUtilityNetconfGetStatus()) {
            case PSP_UTILITY_DIALOG_VISIBLE: sceUtilityNetconfUpdate(1); break;
            case PSP_UTILITY_DIALOG_QUIT: sceUtilityNetconfShutdownStart(); break;
            case PSP_UTILITY_DIALOG_FINISHED:
            case PSP_UTILITY_DIALOG_NONE: done = 1; break;
            default: break;
        }
        gfx_swap(1);
    }
    return net_wifi_state() == PSP_NET_APCTL_STATE_GOT_IP;
}

static int wifi_up(void) {
    int r = net_init();
    if (r < 0) {
        snprintf(notice, sizeof notice, "Network start failed (0x%08X)", r);
        return 0;
    }
    if (net_wifi_state() == PSP_NET_APCTL_STATE_GOT_IP) return 1;
    if (!sceWlanGetSwitchState()) {
        snprintf(notice, sizeof notice, "Turn on the WLAN switch of the PSP");
        return 0;
    }
    if (!cfg.test_autostart && !cfg.auto_connect) {
        if (wifi_dialog()) return 1;
        snprintf(notice, sizeof notice, "Wi-Fi is not connected");
        return 0;
    }
    r = sceNetApctlConnect(1);
    say("[pspstream] apctl connect: 0x%08X\n", r);
    read_pad();
    for (int i = 0; i < 600 && !quit; i++) {
        read_pad();
        if (net_wifi_state() == PSP_NET_APCTL_STATE_GOT_IP) return 1;
        if (!cfg.test_autostart && (pad_pressed & PSP_CTRL_CIRCLE)) {
            sceNetApctlDisconnect();
            break;
        }
        gfx_begin();
        header(NULL);
        centre(FONT_M, 124, COL_TEXT, "Auto-joining saved Wi-Fi ...");
        if (!cfg.test_autostart) footer(GL_CIRCLE " Pick Wi-Fi manually");
        present();
    }
    if (!cfg.test_autostart && wifi_dialog()) return 1;
    snprintf(notice, sizeof notice, "Wi-Fi is not connected");
    return 0;
}

/* Waiting screen for both directions. Returns a connected socket or -1. */
static int open_connection(void) {
    char ip[16] = "", target[32];
    int listener = -1, sock = -1, result = -1;
    unsigned started = 0, retry = 0, beacon_at = 0;
    if (!wifi_up()) return -1;
    snprintf(target, sizeof target, "%u.%u.%u.%u", cfg.ip[0], cfg.ip[1], cfg.ip[2], cfg.ip[3]);
    if (cfg.mode == MODE_PSP_LISTEN && (listener = net_listen(cfg.test_autostart ? cfg.ip : NULL, cfg.port)) < 0) {
        snprintf(notice, sizeof notice, "Port %d could not be opened", cfg.port);
        return -1;
    }
    read_pad();
    while (!quit) {
        char line[64];
        int dots = (now_ms() / 400) % 4;
        read_pad();
        scePowerTick(0);
        if (pad_pressed & PSP_CTRL_CIRCLE) break;
        if (!net_local_ip(ip)) { snprintf(notice, sizeof notice, "Wi-Fi connection lost"); break; }
        if (listener >= 0) {
            if ((result = net_accept(listener)) >= 0) break;
            if (now_ms() >= beacon_at) {
                net_broadcast_hello(ip, cfg.port);
                beacon_at = now_ms() + 600;
            }
        } else if (sock < 0) {
            if (now_ms() >= retry) { sock = net_connect_start(cfg.ip, cfg.port); started = now_ms(); }
            if (sock < 0 && now_ms() >= retry) retry = now_ms() + 1000;
        } else {
            int r = net_connect_poll(sock);
            if (r > 0) { result = sock; sock = -1; break; }
            if (r < 0 || now_ms() - started > 4000) { net_close(sock); sock = -1; retry = now_ms() + 1000; }
        }
        gfx_begin();
        header(NULL);
        if (listener >= 0) {
            centre(FONT_M, 62, COL_DIM, "Enter this address on the PC");
            centre(FONT_XL, 92, COL_TEXT, ip);
            snprintf(line, sizeof line, "Port %d", cfg.port);
        } else {
            centre(FONT_M, 62, COL_DIM, "Connecting to the PC");
            centre(FONT_XL, 92, COL_TEXT, target);
            snprintf(line, sizeof line, "Port %d, this PSP is %s", cfg.port, ip);
        }
        centre(FONT_M, 146, COL_DIM, line);
        for (int i = 0; i < 3; i++) gfx_rect(SCR_W / 2 - 22 + i * 18, 190, 8, 8, i < dots ? COL_HI : 0x40FFFFFF);
        footer(GL_CIRCLE " Cancel");
        present();
    }
    net_close(sock);
    net_close(listener);
    return result;
}

/* ------------------------------------------------------------------ hardware + software pipelined decoder */
static unsigned *picture[3];
static unsigned char *ycbcr_buf;
static int hw_jpeg_ok;
static tjhandle jpeg;

typedef struct __attribute__((packed)) {
    unsigned short x, y, w, h;
} RectHdr;

static SceUID dec_lock = -1, dec_thread_id = -1;
static volatile int dec_running;
static volatile int dec_display_idx = -1, dec_ready_idx = -1, dec_last_idx = -1;
static volatile unsigned dec_ack_seq, dec_have_ack;
static volatile unsigned dec_window_frames, dec_all_frames, dec_delta_frames;
static volatile int dec_ms, dec_used_hw, dec_last_bytes, dec_bad;
static volatile unsigned long long dec_total_us;
static volatile unsigned shared_buttons, shared_axes;

static void init_hw_jpeg(void) {
    int r = sceUtilityLoadModule(PSP_MODULE_AV_AVCODEC);
    if (r < 0 && r != (int)SCE_ERROR_MODULE_ALREADY_LOADED) {
        say("[pspstream] avcodec load: 0x%08X\n", r);
        return;
    }
    if (sceJpegInitMJpeg() < 0) return;
    if (sceJpegCreateMJpeg(SCR_W, SCR_H) < 0) {
        sceJpegFinishMJpeg();
        return;
    }
    ycbcr_buf = memalign(64, YCBCR_MAX);
    if (!ycbcr_buf) {
        sceJpegDeleteMJpeg();
        sceJpegFinishMJpeg();
        return;
    }
    hw_jpeg_ok = 1;
}

static int decode_full(const unsigned char *jpg, int size, unsigned *out, int *used_hw) {
    *used_hw = 0;
    if (hw_jpeg_ok) {
        int cinfo = 0;
        sceKernelDcacheWritebackRange(jpg, (size + 63) & ~63);
        int need = sceJpegGetOutputInfo((u8 *)jpg, size, &cinfo, 0);
        if (need > 0 && need <= YCBCR_MAX) {
            int wh = sceJpegDecodeMJpegYCbCr((u8 *)jpg, size, ycbcr_buf, YCBCR_MAX, 0);
            if (wh == ((SCR_W << 16) | SCR_H) && sceJpegCsc((u8 *)out, ycbcr_buf, wh, 512, cinfo) >= 0) {
                sceKernelDcacheWritebackInvalidateRange(out, FRAME_BYTES);
                *used_hw = 1;
                return 0;
            }
        }
    }
    int w, h, sub, space;
    if (tjDecompressHeader3(jpeg, jpg, size, &w, &h, &sub, &space) < 0 || w != SCR_W || h != SCR_H) return -1;
    if (tjDecompress2(jpeg, jpg, size, (unsigned char *)out, SCR_W, 512 * 4, SCR_H, TJPF_RGBX,
                      TJFLAG_FASTDCT | TJFLAG_FASTUPSAMPLE) < 0 && tjGetErrorCode(jpeg) == TJERR_FATAL) return -1;
    sceKernelDcacheWritebackRange(out, FRAME_BYTES);
    return 0;
}

static int decode_rect(const Frame *f, const unsigned *prev, unsigned *out, int *used_hw) {
    *used_hw = 0;
    if (!prev || f->size <= (int)sizeof(RectHdr)) return -1;
    RectHdr r;
    memcpy(&r, f->data, sizeof r);
    if (r.w == 0 || r.h == 0 || (int)r.x + (int)r.w > SCR_W || (int)r.y + (int)r.h > SCR_H) return -1;
    const unsigned char *jpg = f->data + sizeof r;
    int jpg_size = f->size - (int)sizeof r;
    if (r.x == 0 && r.y == 0 && r.w == SCR_W && r.h == SCR_H)
        return decode_full(jpg, jpg_size, out, used_hw);

    if (out != prev) memcpy(out, prev, FRAME_BYTES);
    int w, h, sub, space;
    if (tjDecompressHeader3(jpeg, jpg, jpg_size, &w, &h, &sub, &space) < 0 || w != r.w || h != r.h) return -1;
    unsigned char *dst = (unsigned char *)(out + (int)r.y * 512 + (int)r.x);
    if (tjDecompress2(jpeg, jpg, jpg_size, dst, r.w, 512 * 4, r.h, TJPF_RGBX,
                      TJFLAG_FASTDCT | TJFLAG_FASTUPSAMPLE) < 0 && tjGetErrorCode(jpeg) == TJERR_FATAL) return -1;
    sceKernelDcacheWritebackRange(out + (int)r.y * 512, (int)r.h * 512 * 4);
    return 0;
}

static int pick_work_buffer(void) {
    for (int i = 0; i < 3; i++)
        if (i != dec_display_idx && i != dec_ready_idx) return i;
    return 0;
}

static int decode_thread(SceSize args, void *argp) {
    (void)args; (void)argp;
    while (dec_running && net.connected) {
        Frame f;
        if (!net_take_frame(&f)) {
            sceKernelDelayThread(1000);
            continue;
        }
        unsigned long long t0 = sceKernelGetSystemTimeWide();
        dec_ack_seq = f.seq;
        dec_have_ack = 1;
        unsigned b = shared_buttons, ax = shared_axes;
        net_send_input(b, ax & 255, ax >> 8, f.seq, 1);

        sceKernelWaitSema(dec_lock, 1, NULL);
        int work = pick_work_buffer();
        int prev = dec_last_idx;
        sceKernelSignalSema(dec_lock, 1);

        int hw = 0, rc;
        if (f.kind == MSG_VIDEO_RECT) rc = decode_rect(&f, prev >= 0 ? picture[prev] : NULL, picture[work], &hw);
        else rc = decode_full(f.data, f.size, picture[work], &hw);

        unsigned us = (unsigned)(sceKernelGetSystemTimeWide() - t0);
        if (rc == 0) {
            sceKernelWaitSema(dec_lock, 1, NULL);
            dec_ready_idx = work;
            dec_last_idx = work;
            sceKernelSignalSema(dec_lock, 1);
            dec_window_frames++;
            dec_all_frames++;
            if (f.kind == MSG_VIDEO_RECT) dec_delta_frames++;
            dec_used_hw = hw;
            dec_last_bytes = f.size;
            dec_total_us += us;
            dec_ms = (us + 500) / 1000;
        } else if (++dec_bad == 1) {
            say("[pspstream] bad JPEG (kind=%d): %s\n", f.kind, tjGetErrorStr2(jpeg));
        }
    }
    return 0;
}

/* ------------------------------------------------------------------ START overlay menu */
static void draw_start_overlay(int sel, int fps, int kbps, int decode_ms, int hw, int last_bytes, int sound) {
    char buf[96], bat[20];
    const int px = 48, py = 20, pw = SCR_W - 96, ph = SCR_H - 40;

    /* Dim backdrop + crisp bordered panel */
    gfx_rect(0, 0, SCR_W, SCR_H, 0x78000000);
    gfx_rect(px, py, pw, ph, 0xE61E140E);
    gfx_rect(px, py, pw, 2, COL_HI);
    gfx_rect(px, py + ph - 1, pw, 1, 0x50FFFFFF);

    gfx_text(FONT_M, px + 16, py + 10, COL_HI, "Stream Menu");
    int pct = scePowerIsBatteryExist() ? scePowerGetBatteryLifePercent() : -1;
    if (pct >= 0) {
        snprintf(bat, sizeof bat, "Battery %d%%", pct);
        gfx_text(FONT_S, px + pw - 16 - gfx_textw(FONT_S, bat), py + 13, COL_DIM, bat);
    }
    gfx_rect(px + 14, py + 36, pw - 28, 1, 0x35FFFFFF);

    /* Connection & Quality Telemetry Box (only visible inside START menu!) */
    gfx_rect(px + 14, py + 43, pw - 28, 56, 0x55000000);

    snprintf(buf, sizeof buf, "Refresh: %d Hz", fps);
    gfx_text(FONT_S, px + 24, py + 49, fps >= 30 ? COL_OK : fps >= 20 ? COL_WARN : COL_BAD, buf);

    snprintf(buf, sizeof buf, "Rate: %d KB/s (%.1f KB)", kbps, last_bytes / 1024.0f);
    gfx_text(FONT_S, px + 142, py + 49, COL_TEXT, buf);

    if (net.rtt_ms >= 0) snprintf(buf, sizeof buf, "RTT: %d ms", net.rtt_ms);
    else strcpy(buf, "RTT: -- ms");
    gfx_text(FONT_S, px + 24, py + 73, COL_TEXT, buf);

    snprintf(buf, sizeof buf, "Decode: %s %d ms", hw ? "HW" : "SW", decode_ms);
    gfx_text(FONT_S, px + 142, py + 73, decode_ms <= 25 ? COL_OK : COL_WARN, buf);

    if (net.profile[0]) {
        gfx_text(FONT_S, px + pw - 24 - gfx_textw(FONT_S, net.profile), py + 73, COL_HI, net.profile);
    }

    /* Interactive Menu Items */
    const char *labels[4] = {
        "Resume Fullscreen",
        "Send START Key to PC",
        "PC Sound",
        "Disconnect to Main Menu"
    };
    const char *values[4] = {
        "START",
        "",
        (!sound || !net.pc_audio) ? (sound ? "Off on PC" : "Muted") : "On",
        ""
    };
    for (int i = 0; i < 4; i++) {
        int ry = py + 107 + i * 25;
        gfx_rect(px + 14, ry, pw - 28, 22, i == sel ? 0x58FFC24C : 0x1AFFFFFF);
        if (i == sel) gfx_rect(px + 14, ry, 3, 22, COL_HI);
        gfx_text(FONT_S, px + 26, ry + 4, COL_TEXT, labels[i]);
        if (values[i][0]) {
            gfx_text(FONT_S, px + pw - 24 - gfx_textw(FONT_S, values[i]), ry + 4,
                     i == 2 && sound && net.pc_audio ? COL_OK : COL_DIM, values[i]);
        }
    }

    const char *hint = GL_CROSS "/" GL_CIRCLE " Select     START Resume";
    gfx_text(FONT_S, px + (pw - gfx_textw(FONT_S, hint)) / 2, py + ph - 19, COL_DIM, hint);
}

static void stream(int sock) {
    int sound = cfg.audio, overlay = 0, menu_sel = 0, chord = 0, leave = 0, menu_toggles = 0;
    int fps = 0, kbps = 0;
    unsigned chord_at = 0, pulse_start_until = 0, sent_at = 0, ping_at = 0;
    unsigned start = now_ms(), window = start, old_bytes = 0, sent_buttons = ~0u, sent_axes = 0x8080;

    if (dec_lock < 0) dec_lock = sceKernelCreateSema("dec", 0, 1, 1, NULL);
    dec_display_idx = dec_ready_idx = dec_last_idx = -1;
    dec_ack_seq = dec_have_ack = 0;
    dec_window_frames = dec_all_frames = dec_delta_frames = 0;
    dec_ms = dec_used_hw = dec_last_bytes = dec_bad = 0;
    dec_total_us = 0;
    shared_buttons = 0;
    shared_axes = 0x8080;

    if (net_session_start(sock) < 0) { strcpy(notice, "Could not start the network thread"); return; }
    dec_running = 1;
    dec_thread_id = sceKernelCreateThread("decode", decode_thread, 0x1E, 0x8000,
                                          PSP_THREAD_ATTR_USER | PSP_THREAD_ATTR_VFPU, NULL);
    if (dec_thread_id < 0 || sceKernelStartThread(dec_thread_id, 0, NULL) < 0) {
        dec_running = 0;
        net_session_stop(0);
        strcpy(notice, "Could not start the decode thread");
        return;
    }

    audio_enable(sound);
    net_send_control(CTRL_AUDIO, sound);
    net_send_control(CTRL_CAPS, CAP_VIDEO_RECT);

    while (net.connected && !quit && !leave) {
        unsigned t = now_ms(), buttons = 0, axes = 0x8080;
        if (cfg.test_autostart) script_ms = t - start;
        read_pad();
        scePowerTick(0);

        /* L+R+SELECT shortcut toggles sound anytime; L+R+START held 1.5s also exits (for automated tests). */
        if (!chord && (pad_now & CHORD) == CHORD && (pad_now & (PSP_CTRL_START | PSP_CTRL_SELECT))) {
            chord = (pad_now & PSP_CTRL_START) ? 1 : 2;
            chord_at = t;
            if (chord == 2) {
                sound = !sound;
                audio_enable(sound);
                net_send_control(CTRL_AUDIO, sound);
            }
        } else if (chord == 1) {
            if (!(pad_now & PSP_CTRL_START)) chord = 3;
            else if (t - chord_at >= 1500) leave = 1;
        }
        if (chord >= 2 && !(pad_now & (CHORD | PSP_CTRL_START | PSP_CTRL_SELECT))) chord = 0;

        /* START button opens/closes the in-stream menu (no top bar during fullscreen play!). */
        if (!chord && (pad_pressed & PSP_CTRL_START)) {
            overlay = !overlay;
            menu_sel = 0;
            menu_toggles++;
        } else if (overlay) {
            if (pad_pressed & PSP_CTRL_DOWN) menu_sel = (menu_sel + 1) % 4;
            if (pad_pressed & PSP_CTRL_UP) menu_sel = (menu_sel + 3) % 4;
            if (pad_pressed & (PSP_CTRL_LEFT | PSP_CTRL_RIGHT)) {
                if (menu_sel == 2) {
                    sound = !sound;
                    audio_enable(sound);
                    net_send_control(CTRL_AUDIO, sound);
                }
            }
            if (pad_pressed & (PSP_CTRL_CROSS | PSP_CTRL_CIRCLE)) {
                if (menu_sel == 0) overlay = 0;
                else if (menu_sel == 1) { overlay = 0; pulse_start_until = t + 80; }
                else if (menu_sel == 2) {
                    sound = !sound;
                    audio_enable(sound);
                    net_send_control(CTRL_AUDIO, sound);
                } else if (menu_sel == 3) leave = 1;
            }
        }

        if (!overlay && !chord) {
            buttons = pad_now & ~PSP_CTRL_START;
            axes = pad.Lx | (pad.Ly << 8);
        }
        if (t < pulse_start_until) buttons |= PSP_CTRL_START;
        shared_buttons = buttons;
        shared_axes = axes;

        if (buttons != sent_buttons || (axes != sent_axes && t - sent_at >= 16) || t - sent_at >= 50) {
            net_send_input(buttons, axes & 255, axes >> 8, dec_ack_seq, dec_have_ack);
            sent_buttons = buttons;
            sent_axes = axes;
            sent_at = t;
        }
        if (t - ping_at >= 1000) { net_send_ping(); ping_at = t; }
        if (t - window >= 1000) {
            unsigned bytes = net.bytes, wf = dec_window_frames;
            dec_window_frames = 0;
            fps = (wf * 1000 + 500) / (t - window);
            kbps = (int)((unsigned long long)(bytes - old_bytes) * 1000 / 1024 / (t - window));
            old_bytes = bytes;
            window = t;
        }

        sceKernelWaitSema(dec_lock, 1, NULL);
        if (dec_ready_idx >= 0) {
            dec_display_idx = dec_ready_idx;
            dec_ready_idx = -1;
        }
        int show = dec_display_idx;
        sceKernelSignalSema(dec_lock, 1);

        if (show >= 0) gfx_begin_video(picture[show]);
        else { gfx_begin(); centre(FONT_M, 128, COL_TEXT, "Waiting for the picture ..."); }

        if (overlay) {
            draw_start_overlay(menu_sel, fps, kbps, dec_ms, dec_used_hw, dec_last_bytes, sound);
        }
        gfx_finish();
        gfx_swap(1);
    }

    dec_running = 0;
    if (dec_thread_id >= 0) {
        sceKernelWaitThreadEnd(dec_thread_id, NULL);
        sceKernelDeleteThread(dec_thread_id);
        dec_thread_id = -1;
    }
    unsigned ms = now_ms() - start;
    say("[pspstream] session: %u ms, received %u, decoded %u (delta %u, hw %d), bad %d, avg decode %u us, "
        "%u bytes, rtt %d ms, audio samples %u, menu toggles %d, profile '%s', end: %s\n",
        ms, net.frames, dec_all_frames, dec_delta_frames, dec_used_hw, dec_bad,
        dec_all_frames ? (unsigned)(dec_total_us / dec_all_frames) : 0, net.bytes, net.rtt_ms,
        audio_played(), menu_toggles, net.profile, leave || quit ? "user" : net.error);
    if (!leave && !quit) snprintf(notice, sizeof notice, "%s", net.error[0] ? net.error : "Connection lost");
    audio_enable(0);
    cfg.audio = sound;
    net_session_stop(leave || quit);
    while ((read_pad(), pad_now) && !quit && !cfg.test_autostart) sceDisplayWaitVblankStart();
}

/* ------------------------------------------------------------------ menu */
static void edit_address(void) {
    unsigned char ip[4];
    int at = 3;
    memcpy(ip, cfg.ip, 4);
    while (!quit) {
        read_pad();
        if (pad_pressed & PSP_CTRL_LEFT) at = (at + 3) % 4;
        if (pad_pressed & PSP_CTRL_RIGHT) at = (at + 1) % 4;
        if (pad_pressed & PSP_CTRL_UP) ip[at]++;
        if (pad_pressed & PSP_CTRL_DOWN) ip[at]--;
        if (pad_pressed & PSP_CTRL_RTRIGGER) ip[at] += 10;
        if (pad_pressed & PSP_CTRL_LTRIGGER) ip[at] -= 10;
        if (pad_pressed & PSP_CTRL_CIRCLE) return;
        if (pad_pressed & PSP_CTRL_CROSS) { memcpy(cfg.ip, ip, 4); config_save(); return; }
        gfx_begin();
        header("PC address");
        for (int i = 0; i < 4; i++) {
            char n[4];
            int x = 64 + i * 92;
            snprintf(n, sizeof n, "%u", ip[i]);
            gfx_rect(x, 104, 76, 52, i == at ? 0x60FFC24C : 0x30FFFFFF);
            if (i == at) gfx_rect(x, 154, 76, 2, COL_HI);
            gfx_text(FONT_XL, x + (76 - gfx_textw(FONT_XL, n)) / 2, 110, COL_TEXT, n);
            if (i < 3) gfx_text(FONT_XL, x + 80, 110, COL_DIM, ".");
        }
        footer("D-pad Change    L/R 10 steps    " GL_CROSS " Save    " GL_CIRCLE " Cancel");
        present();
    }
}

static int menu(void) {                         /* returns 1 to open a connection, 0 to leave */
    static int at = -1;
    if (at < 0) at = cfg.mode == MODE_PC_LISTEN;
    while (!quit) {
        char address[40], battery[16];
        const char *label[6] = {"Wait for the PC", "Connect to the PC", "Auto-start on launch", "PC address", "Sound", "Exit"};
        const char *value[6] = {"auto-discovered", "", cfg.auto_connect ? "On" : "Off", address, cfg.audio ? "On" : "Off", ""};
        read_pad();
        if (pad_pressed & PSP_CTRL_DOWN) at = (at + 1) % 6;
        if (pad_pressed & PSP_CTRL_UP) at = (at + 5) % 6;
        if (pad_pressed & (PSP_CTRL_CROSS | PSP_CTRL_LEFT | PSP_CTRL_RIGHT)) {
            int cross = pad_pressed & PSP_CTRL_CROSS;
            if (at < 2 && cross) { cfg.mode = at ? MODE_PC_LISTEN : MODE_PSP_LISTEN; notice[0] = 0; config_save(); return 1; }
            if (at == 2) { cfg.auto_connect = !cfg.auto_connect; config_save(); }
            if (at == 3 && cross) { edit_address(); continue; }
            if (at == 4) { cfg.audio = !cfg.audio; config_save(); }
            if (at == 5 && cross) return 0;
        }
        snprintf(address, sizeof address, "%u.%u.%u.%u:%d", cfg.ip[0], cfg.ip[1], cfg.ip[2], cfg.ip[3], cfg.port);
        int percent = scePowerIsBatteryExist() ? scePowerGetBatteryLifePercent() : -1;
        if (percent >= 0) snprintf(battery, sizeof battery, "%d%%", percent); else battery[0] = 0;
        gfx_begin();
        header(battery[0] ? battery : NULL);
        for (int i = 0; i < 6; i++) {
            int y = 50 + i * 29 + (i > 1) * 6;
            gfx_rect(16, y, SCR_W - 32, 26, i == at ? 0x50FFC24C : 0x18FFFFFF);
            if (i == at) gfx_rect(16, y, 3, 26, COL_HI);
            gfx_text(FONT_M, 30, y + 3, COL_TEXT, label[i]);
            gfx_text(FONT_M, SCR_W - 30 - gfx_textw(FONT_M, value[i]), y + 3, i ? COL_DIM : COL_OK, value[i]);
        }
        if (notice[0]) {
            gfx_rect(0, 246, SCR_W, 26, 0xC0202060);
            centre(FONT_S, 252, COL_TEXT, notice);
        } else {
            const char *keys = "In stream: START  Menu & Stats     L+R+SELECT  Sound";
            footer(GL_CROSS " Select");
            gfx_text(FONT_S, SCR_W - 16 - gfx_textw(FONT_S, keys), 252, COL_DIM, keys);
        }
        present();
        scePowerTick(0);
    }
    return 0;
}

int main(int argc, char **argv) {
    SceUID cb = sceKernelCreateThread("callbacks", callback_thread, 0x11, 0x1000, PSP_THREAD_ATTR_USER, NULL);
    if (cb >= 0) sceKernelStartThread(cb, 0, NULL);
    int clock = scePowerSetClockFrequency(333, 333, 166);
    unsigned free_at_start = sceKernelTotalFreeMemSize();
    config_load(argc, argv);
    sceCtrlSetSamplingCycle(0);
    sceCtrlSetSamplingMode(PSP_CTRL_MODE_ANALOG);
    gfx_init();
    audio_init();
    init_hw_jpeg();
    jpeg = tjInitDecompress();
    for (int i = 0; i < 3; i++) {
        picture[i] = memalign(64, FRAME_BYTES);
        if (picture[i]) memset(picture[i], 0, FRAME_BYTES);
    }
    say("[pspstream] clock %d MHz (0x%08X), hw_jpeg %d, free %u -> %u, mode %d\n",
        scePowerGetCpuClockFrequencyInt(), clock, hw_jpeg_ok, free_at_start,
        (unsigned)sceKernelTotalFreeMemSize(), cfg.mode);
    if (!jpeg || !picture[0] || !picture[1] || !picture[2]) { sceKernelExitGame(); return 0; }

    int go = cfg.test_autostart || cfg.auto_connect;
    while (!quit && (go || menu())) {
        int sock = open_connection();
        go = 0;
        if (sock >= 0) stream(sock);
        if (cfg.test_autostart) { say("[pspstream] test finished: %s\n", notice[0] ? notice : "ok"); break; }
    }
    if (hw_jpeg_ok) {
        sceJpegDeleteMJpeg();
        sceJpegFinishMJpeg();
    }
    sceKernelExitGame();
    return 0;
}
