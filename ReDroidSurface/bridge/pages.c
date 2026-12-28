#include "pages.h"

enum page_result page_span(uintptr_t address, size_t length, size_t page_size,
                           uintptr_t *begin, uintptr_t *end) {
    if (!begin || !end || begin == end || !length || page_size < 2 ||
        page_size > UINTPTR_MAX || (page_size & (page_size - 1)))
        return PAGES_INVALID;
    const uintptr_t mask = (uintptr_t)page_size - 1;
    if (length > UINTPTR_MAX - address)
        return PAGES_OVERFLOW;
    const uintptr_t limit = address + length;
    if (limit > UINTPTR_MAX - mask)
        return PAGES_OVERFLOW;
    const uintptr_t first = address & ~mask;
    const uintptr_t after = (limit + mask) & ~mask;
    if (after - first > SIZE_MAX)
        return PAGES_OVERFLOW;
    *begin = first;
    *end = after;
    return PAGES_OK;
}

enum page_result pages_with_write(const struct page_ops *ops, uintptr_t address,
                                  size_t length, struct page_region *scratch,
                                  size_t capacity) {
    if (!ops || !ops->page_size || !ops->query || !ops->protect || !ops->write ||
        !scratch)
        return PAGES_INVALID;
    const long size = ops->page_size(ops->ctx);
    if (size <= 0 || (uintmax_t)size > SIZE_MAX)
        return PAGES_INVALID;
    uintptr_t cursor, end;
    enum page_result result = page_span(address, length, (size_t)size, &cursor, &end);
    if (result != PAGES_OK)
        return result;

    /* Preflight the whole span before granting any write permission. */
    size_t count = 0;
    while (cursor < end) {
        if (count == capacity)
            return PAGES_NO_SPACE;
        struct page_region region = {0};
        if (ops->query(ops->ctx, cursor, &region) || region.begin > cursor ||
            region.end <= cursor || (count && region.begin != cursor) ||
            region.begin % size || region.end % size)
            return PAGES_UNMAPPED;
        if (region.prot != PAGE_READ && region.prot != (PAGE_READ | PAGE_WRITE))
            return PAGES_UNSAFE;
        region.begin = cursor;
        if (region.end > end)
            region.end = end;
        scratch[count++] = region;
        cursor = region.end;
    }

    size_t done = 0;
    for (; done < count; ++done) {
        const struct page_region r = scratch[done];
        if (!(r.prot & PAGE_WRITE) &&
            ops->protect(ops->ctx, r.begin, r.end - r.begin, r.prot | PAGE_WRITE)) {
            result = PAGES_PROTECT_FAILED;
            break;
        }
    }
    if (result == PAGES_OK && ops->write(ops->ctx, address, length))
        result = PAGES_WRITE_FAILED;
    /* Do not abandon the other regions after a failed restore. */
    while (done) {
        const struct page_region r = scratch[--done];
        if (!(r.prot & PAGE_WRITE) &&
            ops->protect(ops->ctx, r.begin, r.end - r.begin, r.prot))
            result = PAGES_RESTORE_FAILED;
    }
    return result;
}
