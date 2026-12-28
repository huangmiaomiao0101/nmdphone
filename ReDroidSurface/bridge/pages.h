#ifndef REDROID_BRIDGE_PAGES_H
#define REDROID_BRIDGE_PAGES_H

#include <stddef.h>
#include <stdint.h>

enum { PAGE_READ = 1, PAGE_WRITE = 2, PAGE_EXEC = 4 };
enum page_result {
    PAGES_OK, PAGES_INVALID, PAGES_OVERFLOW, PAGES_UNMAPPED, PAGES_UNSAFE,
    PAGES_NO_SPACE, PAGES_PROTECT_FAILED, PAGES_WRITE_FAILED, PAGES_RESTORE_FAILED
};

struct page_region {
    uintptr_t begin, end; /* half-open, page-aligned */
    unsigned prot;
};

/* Callers serialize mapping changes for the entire transaction. query returns
 * the containing VMA from an unmodified maps snapshot. All int callbacks
 * return zero on success. write must return normally even on failure. */
struct page_ops {
    void *ctx;
    long (*page_size)(void *ctx);
    int (*query)(void *ctx, uintptr_t address, struct page_region *out);
    int (*protect)(void *ctx, uintptr_t begin, size_t length, unsigned prot);
    int (*write)(void *ctx, uintptr_t address, size_t length);
};

enum page_result page_span(uintptr_t address, size_t length, size_t page_size,
                           uintptr_t *begin, uintptr_t *end);

/* One scratch entry per touched VMA, supplied by the caller. Only readable,
 * non-executable data is eligible. Restoration failure takes precedence. */
enum page_result pages_with_write(const struct page_ops *ops, uintptr_t address,
                                  size_t length, struct page_region *scratch,
                                  size_t capacity);
#endif
