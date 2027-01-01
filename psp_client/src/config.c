#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "config.h"

Config cfg = {MODE_PSP_LISTEN, {192, 168, 0, 20}, 12580, 1, 0, 0, 0};
static char path[256] = "stream.cfg";

static int range(const char *v, int lo, int hi, int fallback) {
    char *end;
    long n = strtol(v, &end, 10);
    return end == v || n < lo || n > hi ? fallback : (int)n;
}

static void parse(const char *file) {
    FILE *f = fopen(file, "r");
    char line[128], key[32], value[64];
    if (!f) return;
    while (fgets(line, sizeof line, f)) {
        if (line[0] == '#' || sscanf(line, " %31[^= ] = %63[^\r\n #]", key, value) != 2) continue;
        if (!strcmp(key, "mode")) cfg.mode = strcmp(value, "pc_listen") ? MODE_PSP_LISTEN : MODE_PC_LISTEN;
        else if (!strcmp(key, "pc_ip")) {
            unsigned a, b, c, d;
            if (sscanf(value, "%u.%u.%u.%u", &a, &b, &c, &d) == 4 && (a | b | c | d) < 256) {
                cfg.ip[0] = a; cfg.ip[1] = b; cfg.ip[2] = c; cfg.ip[3] = d;
            }
        }
        else if (!strcmp(key, "port")) cfg.port = range(value, 1, 65535, cfg.port);
        else if (!strcmp(key, "audio")) cfg.audio = range(value, 0, 1, cfg.audio);
        else if (!strcmp(key, "auto_connect")) cfg.auto_connect = range(value, 0, 1, cfg.auto_connect);
        else if (!strcmp(key, "test_autostart")) cfg.test_autostart = range(value, 0, 1, 0);
        else if (!strcmp(key, "test_exit_s")) cfg.test_exit_s = range(value, 0, 3600, 0);
    }
    fclose(f);
}

void config_load(int argc, char **argv) {
    const char *slash = argc > 0 && argv[0] ? strrchr(argv[0], '/') : NULL;
    if (slash && slash - argv[0] < 230)
        snprintf(path, sizeof path, "%.*s/stream.cfg", (int)(slash - argv[0]), argv[0]);
    parse(path);
    parse("ms0:/stream_test.cfg");      /* only written by the PPSSPP test, on its own memory stick */
    for (int i = 1; i < argc; i++)
        if (argv[i] && !strcmp(argv[i], "--test-loopback")) {
            cfg.test_autostart = 1;
            cfg.mode = MODE_PC_LISTEN;
            memcpy(cfg.ip, "\x7f\0\0\x01", 4);
        }
}

void config_save(void) {
    if (cfg.test_autostart) return;
    FILE *f = fopen(path, "w");
    if (!f) return;
    fprintf(f, "# PSP2000 PC Streamer\n"
               "# mode: psp_listen = the PC connects to this PSP (no firewall rule on the PC)\n"
               "#       pc_listen  = this PSP connects to the PC at pc_ip\n"
               "mode=%s\npc_ip=%u.%u.%u.%u\nport=%d\naudio=%d\nauto_connect=%d\n",
            cfg.mode == MODE_PC_LISTEN ? "pc_listen" : "psp_listen", cfg.ip[0], cfg.ip[1], cfg.ip[2], cfg.ip[3],
            cfg.port, cfg.audio, cfg.auto_connect);
    fclose(f);
}
