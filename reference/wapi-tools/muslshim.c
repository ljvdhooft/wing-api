/* Map glibc _FORTIFY_SOURCE / C99 scanf symbols used by the prebuilt libwapi.a onto musl. */
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include <stdlib.h>
#include <sys/select.h>
int __printf_chk(int f, const char *fmt, ...) { va_list a; va_start(a, fmt); int r = vprintf(fmt, a); va_end(a); return r; }
int __fprintf_chk(FILE *s, int f, const char *fmt, ...) { va_list a; va_start(a, fmt); int r = vfprintf(s, fmt, a); va_end(a); return r; }
int __sprintf_chk(char *d, int f, size_t n, const char *fmt, ...) { va_list a; va_start(a, fmt); int r = vsprintf(d, fmt, a); va_end(a); return r; }
int __snprintf_chk(char *d, size_t m, int f, size_t n, const char *fmt, ...) { va_list a; va_start(a, fmt); int r = vsnprintf(d, m, fmt, a); va_end(a); return r; }
int __isoc99_sscanf(const char *s, const char *fmt, ...) { va_list a; va_start(a, fmt); int r = vsscanf(s, fmt, a); va_end(a); return r; }
void *__memcpy_chk(void *d, const void *s, size_t n, size_t m) { return memcpy(d, s, n); }
char *__strcpy_chk(char *d, const char *s, size_t m) { return strcpy(d, s); }
char *__strncpy_chk(char *d, const char *s, size_t n, size_t m) { return strncpy(d, s, n); }
char *__strcat_chk(char *d, const char *s, size_t m) { return strcat(d, s); }
long __fdelt_chk(long d) { return d / (8 * sizeof(long)); }
