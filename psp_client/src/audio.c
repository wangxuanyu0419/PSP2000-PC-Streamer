/* 16 kHz mono ring buffer (one writer, one reader, no lock) -> 44.1 kHz stereo hardware channel. */
#include <pspkernel.h>
#include <pspaudio.h>
#include "audio.h"

#define RING 8192                       /* power of two, 512 ms */
#define OUT 512                         /* output samples per block, 11.6 ms */
#define PREFILL 1120                    /* 70 ms before playback starts */
#define TOO_MUCH 2880                   /* 180 ms buffered: jump back to PREFILL to cut the delay */

static short ring[RING];
static volatile unsigned head, tail, played;    /* free running; head: writer, tail: reader */
static volatile int enabled;
static short __attribute__((aligned(64))) out[2][OUT * 2];

void audio_push(const short *samples, int count) {
    unsigned h = head;
    if (!enabled) return;
    for (; count > 0 && h - tail < RING - 1; count--) ring[h++ & (RING - 1)] = *samples++;
    __sync_synchronize();
    head = h;
}

void audio_enable(int on) { enabled = on; }
unsigned audio_played(void) { return played; }

static int audio_thread(SceSize args, void *argp) {
    (void)args; (void)argp;
    int channel = sceAudioChReserve(PSP_AUDIO_NEXT_CHANNEL, OUT, PSP_AUDIO_FORMAT_STEREO);
    unsigned pos = 0;                   /* 16.16 fraction between ring[tail] and the next sample */
    int block = 0, playing = 0;
    if (channel < 0) return 0;
    for (;; block ^= 1) {
        short *o = out[block];
        unsigned fill = head - tail, t = tail;
        __sync_synchronize();
        if (!enabled) { t = head; playing = 0; }
        else if (!playing && fill >= PREFILL) playing = 1;
        else if (fill > TOO_MUCH) t = head - PREFILL;
        fill = head - t;
        /* 16000/44100 in 16.16, +-0.4 % so that the PC and PSP clocks do not drift apart */
        unsigned step = 23777 + (fill > PREFILL + 480 ? 95 : fill < PREFILL - 480 ? -95 : 0);
        unsigned start = t;
        for (int i = 0; i < OUT; i++) {
            int s = 0;
            if (playing && head - t < 2) playing = 0;   /* underrun: silence until refilled */
            if (playing) {
                int a = ring[t & (RING - 1)], b = ring[(t + 1) & (RING - 1)];
                s = a + (((b - a) * (int)(pos >> 1)) >> 15);
                pos += step;
                t += pos >> 16;
                pos &= 0xFFFF;
            }
            o[2 * i] = o[2 * i + 1] = s;
        }
        if (enabled) played += t - start;
        tail = t;
        sceAudioOutputBlocking(channel, PSP_AUDIO_VOLUME_MAX, o);
    }
    return 0;
}

void audio_init(void) {
    SceUID id = sceKernelCreateThread("audio", audio_thread, 0x12, 0x1000, PSP_THREAD_ATTR_USER, NULL);
    if (id >= 0) sceKernelStartThread(id, 0, NULL);
}
