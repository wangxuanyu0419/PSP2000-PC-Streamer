TARGET = pspstream
OBJS = main.o net.o audio.o gfx.o config.o font_data.o
CFLAGS = -O3 -G0 -Wall -Wextra -std=gnu11
LIBS = -lpspjpeg -lturbojpeg -lpspgu -lpspaudio -lpspnet_inet -lpspnet_apctl -lpspnet -lpspwlan -lpsppower -lpsputility

# MEMSIZE=1: full 64 MB on the PSP-2000+.
PSP_LARGE_MEMORY = 1
BUILD_PRX = 1

EXTRA_TARGETS = EBOOT.PBP
PSP_EBOOT_TITLE = PSP2000 PC Streamer
PSP_EBOOT_ICON = ICON0.PNG
PSP_EBOOT_PIC1 = PIC1.PNG

PSPSDK = $(shell psp-config --pspsdk-path)
include $(PSPSDK)/lib/build.mak
