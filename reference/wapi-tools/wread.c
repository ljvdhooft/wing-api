/* Read-only connectivity test for wapi: no set calls. */
#include <stdio.h>
#include <string.h>
#include "wapi.h"
#include "wext.h"
int main(int argc, char **argv) {
    char ip[24] = "10.0.0.129";
    if (argc > 1) strncpy(ip, argv[1], sizeof ip - 1);
    printf("wapi ver %d.%d\n", wVer() >> 8, wVer() & 0xFF);
    int r = wOpen(ip);
    printf("wOpen(%s) -> %d\n", ip, r);
    if (r != WSUCCESS) return 1;
    for (int ch = 0; ch < 8; ch++) {
        wtoken base = CH_1_NAME + ch * (CH_2_NAME - CH_1_NAME);
        char name[64] = ""; float fdr = 0; int mute = -1;
        int a = wGetTokenString(base, name);
        int b = wGetTokenFloat(base + (CH_1_FDR - CH_1_NAME), &fdr);
        int c = wGetTokenInt(base + (CH_1_MUTE - CH_1_NAME), &mute);
        printf("CH%-2d %-10s name=%-16s (%d)  fdr=%7.2f dB (%d)  mute=%d (%d)  hash(fdr)=0x%08x\n",
               ch + 1, wGetName(base), name, a, fdr, b, mute, c, wGetHash(base + (CH_1_FDR - CH_1_NAME)));
    }
    wClose();
    return 0;
}
