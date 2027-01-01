#include <pspkernel.h>
#include <pspnet.h>
#include <pspnet_inet.h>
#include <pspnet_apctl.h>
#include <psputility.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <errno.h>
#include <malloc.h>
#include <stdio.h>
#include <string.h>
#include "audio.h"
#include "net.h"

typedef struct __attribute__((packed)) {
    char magic[4];
    unsigned char type, flags;
    unsigned short extra;
    unsigned seq, len;
} Header;                               /* little-endian, like the Allegrex */

NetState net;
static int ready, session = -1;
static volatile int running;
static SceUID thread = -1, send_lock = -1, slot_lock = -1;
static unsigned send_seq;

/* Three buffers: one being filled, one complete and waiting, one being decoded. */
static Frame slots[3];
static int filling = 0, waiting = 1, reading = 2, fresh;

unsigned now_ms(void) { return (unsigned)(sceKernelGetSystemTimeWide() / 1000); }

int net_init(void) {
    int r;
    if (ready) return 0;
    if (send_lock < 0) {
        send_lock = sceKernelCreateSema("send", 0, 1, 1, NULL);
        slot_lock = sceKernelCreateSema("slot", 0, 1, 1, NULL);
        for (int i = 0; i < 3; i++)
            if (!(slots[i].data = memalign(64, FRAME_MAX))) return -1;
        sceUtilityLoadNetModule(PSP_NET_MODULE_COMMON);
        sceUtilityLoadNetModule(PSP_NET_MODULE_INET);
    }
    if ((r = sceNetInit(128 * 1024, 42, 4 * 1024, 42, 4 * 1024)) < 0) return r;
    if ((r = sceNetInetInit()) < 0) { sceNetTerm(); return r; }
    if ((r = sceNetApctlInit(0x8000, 48)) < 0) { sceNetInetTerm(); sceNetTerm(); return r; }
    ready = 1;
    return 0;
}

int net_wifi_state(void) {
    int state = 0;
    return ready && sceNetApctlGetState(&state) >= 0 ? state : 0;
}

int net_local_ip(char ip[16]) {
    SceNetApctlInfo info;
    if (net_wifi_state() != PSP_NET_APCTL_STATE_GOT_IP || sceNetApctlGetInfo(PSP_NET_APCTL_INFO_IP, &info) < 0)
        return 0;
    snprintf(ip, 16, "%s", info.ip);
    return 1;
}

static int new_socket(void) {
    int one = 1, s = sceNetInetSocket(AF_INET, SOCK_STREAM, 0);
    if (s >= 0) sceNetInetSetsockopt(s, SOL_SOCKET, SO_NONBLOCK, &one, sizeof one);
    return s;
}

static void address(struct sockaddr_in *a, const unsigned char *ip, int port) {
    memset(a, 0, sizeof *a);
    a->sin_len = sizeof *a;
    a->sin_family = AF_INET;
    a->sin_port = htons(port);
    if (ip) memcpy(&a->sin_addr, ip, 4);
}

int net_listen(const unsigned char *ip, int port) {
    struct sockaddr_in a;
    int one = 1, s = new_socket();
    if (s < 0) return s;
    sceNetInetSetsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    address(&a, ip, port);
    if (sceNetInetBind(s, (struct sockaddr *)&a, sizeof a) < 0 || sceNetInetListen(s, 1) < 0) {
        sceNetInetClose(s);
        return -1;
    }
    return s;
}

int net_accept(int listener) {
    struct sockaddr_in a;
    socklen_t n = sizeof a;
    int one = 1, s = sceNetInetAccept(listener, (struct sockaddr *)&a, &n);
    if (s >= 0) sceNetInetSetsockopt(s, SOL_SOCKET, SO_NONBLOCK, &one, sizeof one);
    return s < 0 ? -1 : s;
}

void net_broadcast_hello(const char *local_ip, int tcp_port) {
    unsigned char pkt[14] = {'P', 'S', 'P', 'S', '_', 'H', 'E', 'L', 'L', 'O', 2, 0,
                             (unsigned char)(tcp_port & 0xFF), (unsigned char)((tcp_port >> 8) & 0xFF)};
    int one = 1, s = sceNetInetSocket(AF_INET, SOCK_DGRAM, 0);
    if (s < 0) return;
    sceNetInetSetsockopt(s, SOL_SOCKET, SO_BROADCAST, &one, sizeof one);
    sceNetInetSetsockopt(s, SOL_SOCKET, SO_NONBLOCK, &one, sizeof one);
    unsigned char bcast[4] = {255, 255, 255, 255};
    struct sockaddr_in a;
    address(&a, bcast, tcp_port);
    sceNetInetSendto(s, pkt, sizeof pkt, 0, (struct sockaddr *)&a, sizeof a);
    unsigned ip0, ip1, ip2, ip3;
    if (local_ip && sscanf(local_ip, "%u.%u.%u.%u", &ip0, &ip1, &ip2, &ip3) == 4 && (ip0 | ip1 | ip2 | ip3) < 256) {
        unsigned char sub[4] = {(unsigned char)ip0, (unsigned char)ip1, (unsigned char)ip2, 255};
        address(&a, sub, tcp_port);
        sceNetInetSendto(s, pkt, sizeof pkt, 0, (struct sockaddr *)&a, sizeof a);
    }
    sceNetInetClose(s);
}

int net_connect_start(const unsigned char ip[4], int port) {
    struct sockaddr_in a;
    int s = new_socket();
    if (s < 0) return s;
    address(&a, ip, port);
    if (sceNetInetConnect(s, (struct sockaddr *)&a, sizeof a) < 0) {
        int e = sceNetInetGetErrno();
        if (e != EINPROGRESS && e != EAGAIN && e != EALREADY) { sceNetInetClose(s); return -1; }
    }
    return s;
}

int net_connect_poll(int s) {
    SceNetInetPollfd p = {s, SCE_NET_INET_POLLOUT, 0};
    int err = 0;
    socklen_t n = sizeof err;
    if (sceNetInetPoll(&p, 1, 0) <= 0) return 0;
    if (p.revents & (SCE_NET_INET_POLLERR | SCE_NET_INET_POLLHUP | SCE_NET_INET_POLLNVAL)) return -1;
    if (!(p.revents & SCE_NET_INET_POLLOUT)) return 0;
    if (sceNetInetGetsockopt(s, SOL_SOCKET, SO_ERROR, &err, &n) == 0 && err) return -1;
    return 1;
}

void net_close(int s) { if (s >= 0) sceNetInetClose(s); }

/* ------------------------------------------------------------------ session */

static int send_all(const void *data, int size) {
    const char *p = data;
    unsigned start = now_ms();
    while (size > 0 && net.connected) {
        int n = (int)sceNetInetSend(session, p, size, 0);
        if (n > 0) { p += n; size -= n; continue; }
        if (n == 0 || sceNetInetGetErrno() != EAGAIN || now_ms() - start > 4000) return -1;
        sceKernelDelayThread(1000);
    }
    return size ? -1 : 0;
}

static void send_msg(int type, int flags, int extra, const void *payload, int len) {
    char buf[sizeof(Header) + 32];
    Header h = {{'P', 'S', 'P', 'S'}, type, flags, extra, 0, len};
    if (!net.connected || len > 32) return;
    sceKernelWaitSema(send_lock, 1, NULL);
    h.seq = ++send_seq;
    memcpy(buf, &h, sizeof h);
    memcpy(buf + sizeof h, payload, len);
    if (send_all(buf, sizeof h + len) < 0) net.connected = 0;
    sceKernelSignalSema(send_lock, 1);
}

void net_send_input(unsigned buttons, int lx, int ly, unsigned ack, int have_ack) {
    unsigned char p[10];
    unsigned t = now_ms();
    memcpy(p, &buttons, 4);
    p[4] = lx;
    p[5] = ly;
    memcpy(p + 6, &t, 4);
    send_msg(MSG_INPUT, have_ack ? 1 : 0, ack & 0xFFFF, p, sizeof p);
}

void net_send_control(int command, int value) {
    unsigned char p[2] = {command, value};
    send_msg(MSG_CONTROL, 0, 0, p, 2);
}

void net_send_ping(void) {
    unsigned t = now_ms();
    send_msg(MSG_PING, 0, 0, &t, 4);
}

static int recv_all(void *out, int size) {
    char *p = out;
    unsigned last = now_ms();
    while (size > 0) {
        if (!running || !net.connected) return -1;
        int n = (int)sceNetInetRecv(session, p, size, 0);
        if (n > 0) { p += n; size -= n; net.bytes += n; last = now_ms(); continue; }
        if (n == 0) { strcpy(net.error, "The PC closed the connection"); return -1; }
        if (sceNetInetGetErrno() != EAGAIN) { strcpy(net.error, "Connection lost"); return -1; }
        if (now_ms() - last > 5000) { strcpy(net.error, "No data from the PC for 5 seconds"); return -1; }
        sceKernelDelayThread(500);
    }
    return 0;
}

static int receive(void) {
    static short pcm[4096];
    Header h;
    if (recv_all(&h, sizeof h) < 0) return -1;
    int is_video = (h.type == MSG_VIDEO || h.type == MSG_VIDEO_RECT);
    if (memcmp(h.magic, "PSPS", 4) || h.len > FRAME_MAX || (!is_video && h.len > sizeof pcm) ||
        (h.type == MSG_VIDEO_RECT && h.len <= 8)) {
        strcpy(net.error, "The PC sent invalid data");
        return -1;
    }
    if (is_video) {
        Frame *f = &slots[filling];
        if (recv_all(f->data, h.len) < 0) return -1;
        f->size = h.len;
        f->kind = h.type;
        f->seq = h.seq;
        sceKernelWaitSema(slot_lock, 1, NULL);
        /* Note: if a previous waiting frame was not decoded yet AND both are delta rects,
           we cannot silently drop an intermediate delta rect without missing pixels!
           Host only keeps <= 3 frames in flight and sends full keyframes on catchup;
           still, only overwrite a waiting slot if the incoming frame is a full keyframe
           or no unread delta rect is waiting. */
        if (fresh && slots[waiting].kind == MSG_VIDEO_RECT && h.type == MSG_VIDEO_RECT) {
            /* Wait briefly for decode thread to consume the queued delta rect (takes ~3-5 ms). */
            for (int spin = 0; spin < 25 && fresh && running; spin++) {
                sceKernelSignalSema(slot_lock, 1);
                sceKernelDelayThread(400);
                sceKernelWaitSema(slot_lock, 1, NULL);
            }
        }
        int old = waiting;
        waiting = filling;
        filling = old;
        fresh = 1;
        sceKernelSignalSema(slot_lock, 1);
        net.frames++;
        return 0;
    }
    if (recv_all(pcm, h.len) < 0) return -1;
    if (h.type == MSG_AUDIO) audio_push(pcm, h.len / 2);
    else if (h.type == MSG_PING && h.len == 4) send_msg(MSG_PONG, 0, 0, pcm, 4);
    else if (h.type == MSG_PONG && h.len == 4) {
        unsigned t;
        memcpy(&t, pcm, 4);
        net.rtt_ms = now_ms() - t;
    } else if (h.type == MSG_INFO && h.len >= 1 && h.len <= sizeof net.profile) {
        net.pc_audio = ((unsigned char *)pcm)[0];
        memcpy(net.profile, (char *)pcm + 1, h.len - 1);
        net.profile[h.len - 1] = 0;
    }
    return 0;
}

static int net_thread(SceSize args, void *argp) {
    (void)args; (void)argp;
    while (running && receive() == 0) {}
    net.connected = 0;
    return 0;
}

int net_session_start(int sock) {
    int one = 1, size = 64 * 1024;
    sceNetInetSetsockopt(sock, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    sceNetInetSetsockopt(sock, SOL_SOCKET, SO_RCVBUF, &size, sizeof size);
    memset(&net, 0, sizeof net);
    net.rtt_ms = -1;
    session = sock;
    fresh = 0;
    send_seq = 0;
    running = net.connected = 1;
    /* above the main and decode threads, so JPEG decoding never delays sound or acknowledgements */
    thread = sceKernelCreateThread("net", net_thread, 0x16, 0x4000, PSP_THREAD_ATTR_USER, NULL);
    if (thread < 0 || sceKernelStartThread(thread, 0, NULL) < 0) {
        net_session_stop(0);
        return -1;
    }
    return 0;
}

void net_session_stop(int say_bye) {
    if (say_bye) net_send_control(CTRL_BYE, 0);
    running = 0;
    net.connected = 0;
    if (thread >= 0) {
        sceKernelWaitThreadEnd(thread, NULL);
        sceKernelDeleteThread(thread);
        thread = -1;
    }
    net_close(session);
    session = -1;
}

int net_take_frame(Frame *out) {
    int have;
    sceKernelWaitSema(slot_lock, 1, NULL);
    have = fresh;
    if (have) {
        int old = reading;
        reading = waiting;
        waiting = old;
        fresh = 0;
        *out = slots[reading];
    }
    sceKernelSignalSema(slot_lock, 1);
    return have;
}
