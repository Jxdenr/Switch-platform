/* Estimate codec CPU only. One 10 ms encode and decode per full-duplex call. */
#include <stdint.h>
#include <stdio.h>
#include <time.h>
#include <bcg729/encoder.h>
#include <bcg729/decoder.h>

int main(void) {
    bcg729EncoderChannelContextStruct *enc = initBcg729EncoderChannel(0);
    bcg729DecoderChannelContextStruct *dec = initBcg729DecoderChannel();
    if (!enc || !dec) return 1;
    int16_t in[80], out[80];
    uint8_t bits[10], size;
    uint32_t state = 189;
    const int frames = 10000;
    clock_t start = clock();
    for (int i = 0; i < frames; i++) {
        for (int n = 0; n < 80; n++) {
            state = state * 1664525u + 1013904223u;
            in[n] = (int16_t)((int)(state >> 18) - 8192);
        }
        bcg729Encoder(enc, in, bits, &size);
        if (size != 10) return 2;
        bcg729Decoder(dec, bits, size, 0, 0, 0, out);
    }
    double seconds = (double)(clock() - start) / CLOCKS_PER_SEC;
    closeBcg729EncoderChannel(enc);
    closeBcg729DecoderChannel(dec);
    if (seconds <= 0) return 3;
    printf("G729 codec CPU: %.3f seconds per 100 audio seconds, %.1f calls/core (codec only)\n",
           seconds, frames * 0.01 / seconds);
    return 0;
}
