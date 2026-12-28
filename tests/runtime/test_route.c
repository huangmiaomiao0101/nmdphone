#include "test.h"
#include <string.h>

/* Keep the constructor and private functions, but never load a library, read
 * process maps, change a mapping or issue a real Android syscall. */
#define dlopen fake_dlopen
#define dlsym fake_dlsym
#define dlerror fake_dlerror
#define fopen fake_fopen
#define fgets fake_fgets
#define fclose fake_fclose
#define open fake_open
#define close fake_close
#define mmap fake_mmap
#define fcntl fake_fcntl
#define __errno fake_errno
#define sysconf fake_sysconf
#define mprotect fake_mprotect
#include "route.c"

static long page_size;
static int protects, fail_protect;
static uintptr_t protected_begin;
static size_t protected_length;

long fake_sysconf(int key) {
    assert(key == 0x0027); /* Bionic _SC_PAGESIZE */
    return page_size;
}

int fake_mprotect(void *addr, size_t len, int prot) {
    assert(prot == (PAGE_READ | PAGE_WRITE));
    ++protects;
    protected_begin = (uintptr_t)addr;
    protected_length = len;
    return fail_protect ? -1 : 0;
}

static int before, after;
static unsigned char storage[3 * 16384];

static void check_patch(size_t size, size_t offset, size_t length) {
    uintptr_t base = ((uintptr_t)storage + size - 1) / size * size;
    unsigned char *slot = (unsigned char *)(base + offset);
    void *value = &before;
    memset(storage, 0xa5, sizeof storage);
    memcpy(slot, &value, sizeof value);
    page_size = (long)size;
    protects = 0;
    patch_got((uintptr_t)slot, &before, &after);
    assert(protects == 1 && protected_begin == base && protected_length == length);
    memcpy(&value, slot, sizeof value);
    assert(value == &after && slot[-1] == 0xa5 && slot[sizeof value] == 0xa5);
}

static void got_4k(void) {
    check_patch(4096, 32, 4096);
    check_patch(4096, 4096 - sizeof(void *), 4096);
}

static void got_16k(void) {
    check_patch(16384, 12288 + 32, 16384);
    check_patch(16384, 16384 - sizeof(void *), 16384);
}

static void got_cross_page(void) {
    check_patch(4096, 4096 - 1, 8192);
    check_patch(16384, 16384 - 1, 32768);
    check_patch(16384, 4096 - 1, 16384);
}

static void got_invalid_span(void) {
    void *slot = &before;
    const long invalid[] = {-1, 0, 1, 6000};
    protects = 0;
    for (size_t i = 0; i < sizeof invalid / sizeof *invalid; ++i) {
        page_size = invalid[i];
        patch_got((uintptr_t)&slot, &before, &after);
        assert(!protects && slot == &before);
    }
    page_size = 16384;
    /* Neither address can be read. Validate before dereferencing the slot. */
    patch_got(0, &before, &after);
    patch_got(UINTPTR_MAX - 1, &before, &after);
    patch_got(UINTPTR_MAX - 64, &before, &after);
    assert(!protects);
}

static void got_rejected_write(void) {
    void *slot = &before;
    page_size = 4096;
    protects = 0;
    patch_got((uintptr_t)&slot, NULL, &after);
    assert(!protects && slot == &before);
    fail_protect = 1;
    patch_got((uintptr_t)&slot, &before, &after);
    assert(protects == 1 && slot == &before);
    fail_protect = 0;
}

static int seals, error_number;
int *fake_errno(void) { return &error_number; }
int fake_fcntl(int fd, int cmd, ...) {
    assert(fd == 9 && cmd == 1034);
    return seals;
}

static void *forward_mmap(void *addr, unsigned long len, int prot, int flags, int fd, long off) {
    assert(!addr && len && prot == 3 && flags == 2 && fd == 9 && !off);
    return &before;
}

static void sealed_probe(void) {
    orig_mmap = orig_mmap_r14 = forward_mmap;
    MmapFn hooks[] = {hook_mmap, hook_mmap_r14};
    for (int i = 0; i < 2; ++i) {
        for (page_size = 4096; page_size <= 16384; page_size *= 4) {
            seals = i ? 0x10 : 0x08;
            error_number = 0;
            assert(hooks[i](NULL, page_size, 3, 2, 9, 0) == (void *)-1 && error_number == 1);
            assert(hooks[i](NULL, 2 * page_size, 3, 2, 9, 0) == &before);
            seals = 0;
            assert(hooks[i](NULL, page_size, 3, 2, 9, 0) == &before);
        }
    }
}

static SysArg forwarded;
static SysArg forward_call(SysArg nr, SysArg a, SysArg b, SysArg c, SysArg d, SysArg e, SysArg f) {
    (void)a; (void)c; (void)d; (void)e; (void)f;
    forwarded = b;
    return nr == 63 ? 0 : 42;
}

static int forward_prctl(int opt, unsigned long a, unsigned long b, unsigned long c, unsigned long d) {
    (void)opt; (void)a; (void)b; (void)c; (void)d;
    return 42;
}

static const RawSyscallFn calls[] = {hook_raw_syscall, hook_libc_syscall, hook_raw_syscall_r14};

static void syscall_compat(void) {
    orig_raw_syscall = orig_libc_syscall = orig_raw_syscall_r14 = forward_call;
    orig_prctl = orig_libc_prctl = orig_prctl_r14 = forward_prctl;
    PrctlFn prctls[] = {hook_prctl, hook_libc_prctl, hook_prctl_r14};
    const char *paths[] = {"/.dockerenv", "/proc/self/maps", "/proc/123/maps", "/proc/cpuinfo",
                           "/sys/fs/selinux/enforce", "exported_default_prop"};
    for (int i = 0; i < 3; ++i) {
        assert(prctls[i](22, 2, 0, 0, 0) == 0 && prctls[i](22, 1, 0, 0, 0) == 42);
        assert(calls[i](317, 1, 0, 0, 0, 0, 0) == 0);
        assert(calls[i](157, 22, 2, 0, 0, 0, 0) == 0);
        assert(calls[i](317, 0, 0, 0, 0, 0, 0) == 42);
        assert(calls[i](157, 22, 1, 0, 0, 0, 0) == 42);
        for (size_t j = 0; j < sizeof paths / sizeof *paths; ++j) {
            assert(calls[i](257, -100, (SysArg)paths[j], 0, 0, 0, 0) == 42);
            assert(forwarded == (SysArg)paths[j]);
        }
        assert(calls[i](262, -100, (SysArg)paths[0], 0, 0, 0, 0) == 42);
        assert(calls[i](269, -100, (SysArg)paths[0], 0, 0, 0, 0) == 42);
        char uts[390] = {0};
        assert(calls[i](63, (SysArg)uts, 0, 0, 0, 0, 0) == 0);
        assert(!memcmp(uts, (char[390]){0}, sizeof uts));
    }
}

int __android_log_print(int level, const char *tag, const char *fmt, ...) {
    (void)level; (void)tag; (void)fmt;
    return 0;
}

static int line, remaps;
void *fake_fopen(const char *path, const char *mode) {
    assert(!strcmp(path, "/proc/self/maps") && !strcmp(mode, "r"));
    line = 0;
    return &line;
}
char *fake_fgets(char *buf, int size, void *file) {
    const char *maps[] = {"1000-2000 r-xp code", "4000-8000 r--p exported_default_prop"};
    assert(file == &line);
    if (line == 2) return NULL;
    assert(strlen(maps[line]) < (size_t)size);
    return strcpy(buf, maps[line++]);
}
int fake_fclose(void *file) { assert(file == &line); return 0; }
int fake_open(const char *path, int flags, ...) {
    assert(!strcmp(path, "/vendor/etc/.heybox_prop") && !flags);
    return 7;
}
int fake_close(int fd) { assert(fd == 7); return 0; }
void *fake_mmap(void *addr, unsigned long len, int prot, int flags, int fd, long off) {
    assert(addr == (void *)0x4000 && len == 0x4000 && prot == 1 && flags == 0x12 && fd == 7 && !off);
    ++remaps;
    return addr;
}

static _Bool init_ok(const void *cb, const char *cache, const char *isa) {
    (void)cb; (void)cache; (void)isa;
    return 1;
}
static void *get_instance(void) { return &before; }
static _Bool is_guest(void *ctx, uintptr_t addr) { return ctx == &before && addr == 0x1100; }
static _Bool compatible(U v) { return v == 6; }
static struct Bridge legacy = {.version = 6, .init = init_ok, .compatible = compatible};
char *fake_dlerror(void) { return "offline"; }
void *fake_dlopen(const char *path, int mode) {
    assert(mode == 2);
    return !strcmp(path, "/system/lib64/libmao_translation.so") ? &legacy : NULL;
}
void *fake_dlsym(void *handle, const char *name) {
    assert(handle == &legacy);
    if (!strcmp(name, "NativeBridgeItf")) return &legacy;
    if (strstr(name, "GetInstance")) return get_instance;
    if (strstr(name, "IsExecAddr")) return is_guest;
    return NULL;
}

static void xhs_adapter(void) {
    assert(choose(NULL, "/data/user/0/com.xingin.xhs/code_cache", NULL));
    assert(NativeBridgeItf.version == 8 && NativeBridgeItf.compatible == supports);
    assert(NativeBridgeItf.symbol7 == symbol7 && NativeBridgeItf.guest == guest);
    assert(NativeBridgeItf.ptr7 == ptr7 && supports(6) && supports(7) && supports(8) && !supports(9));
    assert(!ptr7((void *)0x1100, NULL, 0, 1) && !ptr7((void *)0x4000, NULL, 0, 1));
    assert(ptr7((void *)0x1200, NULL, 0, 1) == (void *)0x1200);
    assert(!ptr7((void *)0x1200, NULL, 0, 2));
}

static void heybox_only(void) {
    normal = init_ok;
    orig_raw_syscall = orig_libc_syscall = orig_raw_syscall_r14 = forward_call;
    assert(choose(NULL, "/data/other/code_cache", NULL) && !g_is_heybox && !remaps);
    assert(choose(NULL, "/data/user/0/com.max.xiaoheihe/code_cache", NULL));
    assert(g_is_heybox && remaps == 1);
    for (int i = 0; i < 3; ++i) {
        assert(calls[i](257, -100, (SysArg)"exported_default_prop", 0, 0, 0, 0) == 42);
        assert(!strcmp((const char *)forwarded, "/vendor/etc/.heybox_prop"));
    }
}

static int fdsan_level_calls, fdsan_last_level;
static SysArg clone_ret;
static int fake_fdsan_set_level(int level) {
    ++fdsan_level_calls;
    fdsan_last_level = level;
    return 2;
}
static SysArg forward_clone_syscall(SysArg nr, SysArg a, SysArg b, SysArg c, SysArg d, SysArg e, SysArg f) {
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f;
    assert(nr == 56);
    return clone_ret;
}

static void fdsan_fork_child(void) {
    orig_libc_syscall = forward_clone_syscall;
    orig_fdsan_set_level = fake_fdsan_set_level;
    fdsan_level_calls = 0;
    fdsan_last_level = -1;
    /* Parent return (>0): keep fdsan untouched. */
    clone_ret = 1234;
    assert(hook_libc_syscall(56, 0x11, 0, 0, 0, 0, 0) == 1234 && fdsan_level_calls == 0);
    /* Thread clone (CLONE_VM=0x100): keep fdsan untouched even if ret==0. */
    clone_ret = 0;
    assert(hook_libc_syscall(56, 0x100, 0, 0, 0, 0, 0) == 0 && fdsan_level_calls == 0);
    /* Fork child (no CLONE_VM, ret==0): disable fdsan abort in child only. */
    assert(hook_libc_syscall(56, 0x11, 0, 0, 0, 0, 0) == 0 && fdsan_level_calls == 1 && fdsan_last_level == 0);
}

int main(void) {
    RUN(got_4k);
    RUN(got_16k);
    RUN(got_cross_page);
    RUN(got_invalid_span);
    RUN(got_rejected_write);
    RUN(sealed_probe);
    RUN(syscall_compat);
    RUN(fdsan_fork_child);
    RUN(xhs_adapter);
    RUN(heybox_only);
    return 0;
}
