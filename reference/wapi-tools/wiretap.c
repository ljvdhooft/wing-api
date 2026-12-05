#include <stdio.h>
#include <sys/types.h>
#include <sys/socket.h>
ssize_t __real_send(int, const void *, size_t, int);
ssize_t __real_recv(int, void *, size_t, int);
static void dump(const char *dir, const unsigned char *b, long n) {
    if (n <= 0) return;
    fprintf(stderr, "%s %ld:", dir, n);
    for (long i = 0; i < n && i < 256; i++) fprintf(stderr, " %02x", b[i]);
    fprintf(stderr, n > 256 ? " ...\n" : "\n");
}
ssize_t __wrap_send(int fd, const void *b, size_t n, int f) { ssize_t r = __real_send(fd, b, n, f); dump(">>", b, r); return r; }
ssize_t __wrap_recv(int fd, void *b, size_t n, int f) { ssize_t r = __real_recv(fd, b, n, f); dump("<<", b, r); return r; }
