#ifndef REDROID_ROUTE_PAGES_ADAPTER_H
#define REDROID_ROUTE_PAGES_ADAPTER_H

#include "pages.h"

struct route_page_range {
    uintptr_t begin;
    size_t length;
};

/* Accept the caller's sysconf(_SC_PAGESIZE) result. Only compute the range,
 * leaving both the mapping and the output unchanged on failure. */
static inline enum page_result route_page_span(uintptr_t address, size_t length,
                                               long page_size, struct route_page_range *out) {
    if (!out || page_size <= 0 || (uintmax_t)page_size > SIZE_MAX)
        return PAGES_INVALID;
    uintptr_t begin, end;
    enum page_result result = page_span(address, length, (size_t)page_size, &begin, &end);
    if (result == PAGES_OK)
        *out = (struct route_page_range){begin, end - begin};
    return result;
}

#endif
