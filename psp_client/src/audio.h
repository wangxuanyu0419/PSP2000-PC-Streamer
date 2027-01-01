#ifndef AUDIO_H
#define AUDIO_H
void audio_init(void);
void audio_push(const short *samples, int count);       /* 16 kHz mono, called by the network thread only */
void audio_enable(int on);                              /* off = silence; also empties the buffer */
unsigned audio_played(void);                            /* 16 kHz samples played so far */
#endif
