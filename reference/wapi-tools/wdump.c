/* Offline: dump wapi's token table (name, hash, type). No network. */
#include <stdio.h>
#include "wapi.h"
#include "wext.h"
int main(void) {
    const char *t[] = {"NODE","I32","F32","S32","V32"};
    for (int i = 1; ; i++) {
        char *n = wGetName((wtoken)i);
        if (!n || !*n) { fprintf(stderr, "stop at %d\n", i); break; }
        wtype ty = wGetType((wtoken)i);
        printf("%d\t%s\t%08x\t%s\n", i, n, wGetHash((wtoken)i), (ty >= 0 && ty <= 4) ? t[ty] : "UNKN");
    }
    return 0;
}
