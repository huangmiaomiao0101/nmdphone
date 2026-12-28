#include "pages.h"
#include "test.h"

static const size_t sizes[] = {4096, 16384, 65536};

static void alignment(void) {
    for (size_t i = 0; i < sizeof sizes / sizeof sizes[0]; ++i) {
        uintptr_t p = sizes[i], lo, hi;
        assert(page_span(p, p, p, &lo, &hi) == PAGES_OK && lo == p && hi == 2*p);
        assert(page_span(p+1, p-1, p, &lo, &hi) == PAGES_OK && lo == p && hi == 2*p);
        assert(page_span(2*p-1, 2, p, &lo, &hi) == PAGES_OK && lo == p && hi == 3*p);
        assert(page_span(0, 1, p, &lo, &hi) == PAGES_OK && lo == 0 && hi == p);
        uintptr_t last = UINTPTR_MAX & ~(p-1);
        assert(page_span(last-1, 1, p, &lo, &hi) == PAGES_OK && hi == last);
        assert(page_span(last, 1, p, &lo, &hi) == PAGES_OVERFLOW);
        assert(page_span(UINTPTR_MAX-2, 3, p, &lo, &hi) == PAGES_OVERFLOW);
        assert(page_span(1, SIZE_MAX, p, &lo, &hi) == PAGES_OVERFLOW);
    }
}

static void invalid_span(void) {
    uintptr_t lo = 7, hi = 8;
    assert(page_span(1, 2, 0, &lo, &hi) == PAGES_INVALID);
    assert(page_span(1, 2, 1, &lo, &hi) == PAGES_INVALID);
    assert(page_span(1, 2, 12345, &lo, &hi) == PAGES_INVALID);
    assert(page_span(1, 0, 4096, &lo, &hi) == PAGES_INVALID);
    assert(page_span(1, 2, 4096, NULL, &hi) == PAGES_INVALID);
    assert(page_span(1, 2, 4096, &lo, NULL) == PAGES_INVALID);
    assert(page_span(1, 2, 4096, &lo, &lo) == PAGES_INVALID);
    assert(lo == 7 && hi == 8);
}

struct mock {
    long page_size;
    struct page_region maps[3], log[6];
    uintptr_t address;
    size_t length;
    int queries, calls, writes, fail_query, fail_protect, fail_write;
};

static struct mock fixture(size_t p) {
    return (struct mock){
        .page_size = (long)p, .address = 2*p+1, .length = 4*p,
        .maps = {{p, 4*p, PAGE_READ}, {4*p, 5*p, PAGE_READ | PAGE_WRITE},
                 {5*p, 9*p, PAGE_READ}}
    };
}

static long page_size(void *ctx) {
    return ((struct mock *)ctx)->page_size;
}

static int query(void *ctx, uintptr_t address, struct page_region *out) {
    struct mock *m = ctx;
    assert(!m->calls && !m->writes && m->queries < 3);
    *out = m->maps[m->queries++];
    (void)address;
    return m->fail_query == m->queries;
}

static int protect(void *ctx, uintptr_t begin, size_t length, unsigned prot) {
    struct mock *m = ctx;
    assert(m->calls < 6);
    m->log[m->calls++] = (struct page_region){begin, begin + length, prot};
    return m->fail_protect == m->calls;
}

static int write_data(void *ctx, uintptr_t address, size_t length) {
    struct mock *m = ctx;
    assert(address == m->address && length == m->length);
    assert(m->writes++ == 0);
    for (int i = 0; i < m->calls; ++i)
        assert(m->log[i].prot == (PAGE_READ | PAGE_WRITE));
    return m->fail_write;
}

static enum page_result transact(struct mock *m, size_t capacity) {
    struct page_region scratch[3];
    const struct page_ops ops = {m, page_size, query, protect, write_data};
    return pages_with_write(&ops, m->address, m->length, scratch, capacity);
}

static void mixed_regions(void) {
    for (size_t i = 0; i < sizeof sizes / sizeof sizes[0]; ++i) {
        size_t p = sizes[i];
        struct mock m = fixture(p);
        assert(transact(&m, 3) == PAGES_OK);
        assert(m.queries == 3 && m.writes == 1 && m.calls == 4);
        const struct page_region expected[] = {
            {2*p, 4*p, PAGE_READ | PAGE_WRITE}, {5*p, 7*p, PAGE_READ | PAGE_WRITE},
            {5*p, 7*p, PAGE_READ}, {2*p, 4*p, PAGE_READ}
        };
        for (int j = 0; j < m.calls; ++j) {
            assert(m.log[j].begin == expected[j].begin && m.log[j].end == expected[j].end);
            assert(m.log[j].prot == expected[j].prot);
        }
        m = fixture(p);
        m.maps[0].prot |= PAGE_WRITE;
        m.maps[2].prot |= PAGE_WRITE;
        assert(transact(&m, 3) == PAGES_OK && m.writes == 1 && !m.calls);
    }
}

static void preflight(void) {
    const size_t p = 16384;
    struct mock m = fixture(p);
    assert(pages_with_write(NULL, 1, 1, NULL, 0) == PAGES_INVALID);
    struct page_ops ops = {.ctx = &m};
    struct page_region entry;
    assert(pages_with_write(&ops, 1, 1, &entry, 1) == PAGES_INVALID);
    ops.page_size = page_size;
    assert(pages_with_write(&ops, 1, 1, &entry, 1) == PAGES_INVALID);
    ops.query = query;
    assert(pages_with_write(&ops, 1, 1, &entry, 1) == PAGES_INVALID);
    ops.protect = protect;
    assert(pages_with_write(&ops, 1, 1, &entry, 1) == PAGES_INVALID);
    ops.write = write_data;
    assert(pages_with_write(&ops, 1, 1, NULL, 1) == PAGES_INVALID);
    m.page_size = -1;
    assert(transact(&m, 3) == PAGES_INVALID && !m.queries);
    m.page_size = 789;
    assert(transact(&m, 3) == PAGES_INVALID && !m.queries);
    m = fixture(p);
    m.address = UINTPTR_MAX;
    assert(transact(&m, 3) == PAGES_OVERFLOW && !m.queries);
    m = fixture(p);
    assert(transact(&m, 2) == PAGES_NO_SPACE && !m.calls && !m.writes);
    m = fixture(p);
    m.fail_query = 3;
    assert(transact(&m, 3) == PAGES_UNMAPPED && !m.calls && !m.writes);
    m = fixture(p);
    m.maps[0].begin++;
    assert(transact(&m, 3) == PAGES_UNMAPPED && !m.calls && !m.writes);
    const struct page_region bad[] = {
        {6*p, 7*p, 1}, {4*p, 7*p, 1}, {5*p, 5*p, 1}, {5*p, 7*p+1, 1}
    };
    for (size_t i = 0; i < sizeof bad / sizeof bad[0]; ++i) {
        m = fixture(p);
        m.maps[2] = bad[i];
        assert(transact(&m, 3) == PAGES_UNMAPPED && !m.calls && !m.writes);
    }
    const unsigned unsafe[] = {0, PAGE_WRITE, PAGE_READ | PAGE_EXEC, 7, 9};
    for (size_t i = 0; i < sizeof unsafe / sizeof unsafe[0]; ++i) {
        m = fixture(p);
        m.maps[2].prot = unsafe[i];
        assert(transact(&m, 3) == PAGES_UNSAFE && !m.calls && !m.writes);
    }
}

static void protect_failure(void) {
    struct mock m = fixture(4096);
    m.fail_protect = 1;
    assert(transact(&m, 3) == PAGES_PROTECT_FAILED && !m.writes && m.calls == 1);
    m = fixture(4096);
    m.fail_protect = 2;
    assert(transact(&m, 3) == PAGES_PROTECT_FAILED && !m.writes && m.calls == 3);
    assert(m.log[2].begin == m.log[0].begin && m.log[2].prot == PAGE_READ);
}

static void write_and_restore_failure(void) {
    struct mock m = fixture(65536);
    m.fail_write = 1;
    assert(transact(&m, 3) == PAGES_WRITE_FAILED && m.writes == 1 && m.calls == 4);
    assert(m.log[2].prot == PAGE_READ && m.log[3].prot == PAGE_READ);
    for (int fail = 3; fail <= 4; ++fail) {
        m = fixture(65536);
        m.fail_protect = fail;
        m.fail_write = (fail == 3);
        assert(transact(&m, 3) == PAGES_RESTORE_FAILED && m.calls == 4);
        assert(m.log[3].prot == PAGE_READ && m.log[3].begin == m.log[0].begin);
    }
}

int main(void) {
    RUN(alignment);
    RUN(invalid_span);
    RUN(mixed_regions);
    RUN(preflight);
    RUN(protect_failure);
    RUN(write_and_restore_failure);
    return 0;
}
