#ifndef CONFIG_H
#define CONFIG_H
enum { MODE_PSP_LISTEN = 0, MODE_PC_LISTEN = 1 };
typedef struct {
    int mode;               /* psp_listen: the PC connects to the PSP; pc_listen: the PSP connects to the PC */
    unsigned char ip[4];
    int port, audio, auto_connect;
    int test_autostart;     /* automated PPSSPP test: no menu, no Wi-Fi dialog, scripted pad input */
    int test_exit_s;        /* leave the program after this many seconds of streaming, 0 = never */
} Config;
extern Config cfg;
void config_load(int argc, char **argv);
void config_save(void);
#endif
