#include "sensors_fmq.h"

#include <string.h>

/* Compare usable bytes, since disjoint grants can share a mapped page. */
static bool overlaps(const struct sensors_mapping *a, const struct sensors_mapping *b) {
    size_t x = a->offset + a->delta, y = b->offset + b->delta;
    return a->fd == b->fd && x < y + b->extent && y < x + a->extent;
}

bool sensors_fmq_disjoint(const struct sensors_fmq_plan *events,
                          const struct sensors_fmq_plan *acks) {
    if (!events || !acks) return false;
    for (int i = 0; i < FMQ_GRANTORS; ++i)
        for (int j = 0; j < FMQ_GRANTORS; ++j)
            if (overlaps(&events->region[i], &acks->region[j])) return false;
    return true;
}

bool sensors_fmq_validate(const struct sensors_fmq_desc *d, size_t expected,
                          size_t page, struct sensors_fmq_plan *out) {
    if (!out) return false;
    *out = (struct sensors_fmq_plan){0};
    if (!d || d->flags != FMQ_SYNC || d->grantor_count != FMQ_GRANTORS ||
        d->fd_count < 1 || d->fd_count > FMQ_GRANTORS ||
        d->quantum <= 0 || (size_t)d->quantum != expected ||
        page < 8 || (page & (page - 1)) != 0 || page > INT32_MAX) return false;

    for (int i = 0; i < d->fd_count; ++i) {
        if (d->files[i].fd < 0 || !d->files[i].bytes) return false;
        for (int j = 0; j < i; ++j)
            if (d->files[j].fd == d->files[i].fd) return false;
    }

    struct sensors_fmq_plan plan = {.quantum = expected};
    const size_t fixed[] = {sizeof(uint64_t), sizeof(uint64_t), 0, sizeof(uint32_t)};
    for (int i = 0; i < FMQ_GRANTORS; ++i) {
        int idx = d->grantors[i].fd_index;
        int32_t off = d->grantors[i].offset;
        int64_t len = d->grantors[i].extent;
        /* Match libfmq's signed map length limit before narrowing to size_t. */
        if (idx < 0 || idx >= d->fd_count || off < 0 || off % 8 ||
            len <= 0 || len > INT32_MAX - (int64_t)page) return false;
        size_t start = (size_t)off, bytes = (size_t)len;
        if (i == FMQ_DATA ? bytes % expected != 0 : bytes != fixed[i]) return false;
        if (bytes > SIZE_MAX - start || start + bytes > d->files[idx].bytes) return false;
        size_t delta = start % page;
        if (bytes + delta > SIZE_MAX - (page - 1)) return false;
        size_t length = (bytes + delta + page - 1) & ~(page - 1);
        if (length > SIZE_MAX - (start - delta)) return false;
        plan.region[i] = (struct sensors_mapping){
            d->files[idx].fd, start - delta, length, delta, bytes
        };
        for (int j = 0; j < i; ++j)
            if (overlaps(&plan.region[j], &plan.region[i])) return false;
    }
    *out = plan;
    return true;
}

bool sensors_ring_bind(struct sensors_ring *q, const struct sensors_fmq_plan *plan,
                       void *const bases[FMQ_GRANTORS]) {
    if (!q || !plan || !plan->quantum || !bases) return false;
    unsigned char *p[FMQ_GRANTORS];
    for (int i = 0; i < FMQ_GRANTORS; ++i) {
        const struct sensors_mapping *m = &plan->region[i];
        if (!bases[i] || (uintptr_t)bases[i] == UINTPTR_MAX ||
            m->delta > m->length || m->extent > m->length - m->delta) return false;
        p[i] = (unsigned char *)bases[i] + m->delta;
        if ((uintptr_t)p[i] % 8) return false;
    }
    *q = (struct sensors_ring){
        .read = (void *)p[FMQ_READ], .write = (void *)p[FMQ_WRITE],
        .data = p[FMQ_DATA], .flag = (void *)p[FMQ_FLAG],
        .bytes = plan->region[FMQ_DATA].extent, .quantum = plan->quantum
    };
    atomic_init(q->read, 0);
    atomic_init(q->write, 0);
    atomic_init(q->flag, 0);
    return true;
}

static bool transfer(struct sensors_ring *q, void *dst, const void *src, size_t n) {
    if (!q || !n || n != q->quantum || n > q->bytes || q->bytes % n) return false;
    uint64_t r = atomic_load_explicit(q->read, memory_order_acquire);
    uint64_t w = atomic_load_explicit(q->write, memory_order_acquire);
    if (r % n || w % n || w < r || w - r > q->bytes) return false;
    if (src) {
        if (w - r == q->bytes || w > UINT64_MAX - n) return false;
        memcpy(q->data + w % q->bytes, src, n);
        atomic_store_explicit(q->write, w + n, memory_order_release);
    } else {
        if (w == r) return false;
        memcpy(dst, q->data + r % q->bytes, n);
        atomic_store_explicit(q->read, r + n, memory_order_release);
    }
    return true;
}

bool sensors_ring_write(struct sensors_ring *q, const void *item, size_t size) {
    return item && transfer(q, NULL, item, size);
}

bool sensors_ring_read(struct sensors_ring *q, void *item, size_t size) {
    return item && transfer(q, item, NULL, size);
}
