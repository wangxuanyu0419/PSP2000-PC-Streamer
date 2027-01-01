#ifndef NET_H
#define NET_H
#define FRAME_MAX (128 * 1024)
#define MSG_VIDEO 1
#define MSG_AUDIO 2
#define MSG_INPUT 3
#define MSG_PING 4
#define MSG_PONG 5
#define MSG_CONTROL 6
#define MSG_INFO 7
#define MSG_VIDEO_RECT 8

#define CTRL_AUDIO 1
#define CTRL_BYE 2
#define CTRL_CAPS 3

#define CAP_VIDEO_RECT 1

typedef struct {
    unsigned char *data;
    int size;
    int kind;
    unsigned seq;
} Frame;

typedef struct {
    volatile int connected;
    volatile unsigned bytes, frames;    /* received in this session */
    volatile int rtt_ms;                /* -1 until the first answer */
    volatile int pc_audio;
    char profile[41];
    char error[64];
} NetState;
extern NetState net;

int net_init(void);                     /* 0 or an error code; safe to call again */
int net_wifi_state(void);               /* PSP_NET_APCTL_STATE_* */
int net_local_ip(char ip[16]);          /* 1 if the PSP has an address */
int net_listen(const unsigned char *ip, int port);   /* ip NULL = all interfaces */
int net_accept(int listener);           /* socket, or -1 while nobody has connected */
void net_broadcast_hello(const char *local_ip, int tcp_port); /* UDP auto-discovery beacon */
int net_connect_start(const unsigned char ip[4], int port);     /* socket (still connecting) or < 0 */
int net_connect_poll(int sock);         /* 1 connected, 0 not yet, < 0 failed */
void net_close(int sock);
int net_session_start(int sock);        /* starts the receive thread */
void net_session_stop(int say_bye);
int net_take_frame(Frame *out);         /* newest unread picture; valid until the next call */
void net_send_input(unsigned buttons, int lx, int ly, unsigned ack, int have_ack);
void net_send_control(int command, int value);
void net_send_ping(void);
unsigned now_ms(void);
#endif
