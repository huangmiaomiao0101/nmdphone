#ifndef REDROID_SENSORS_FMQ_H
#define REDROID_SENSORS_FMQ_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdatomic.h>

enum { FMQ_READ, FMQ_WRITE, FMQ_DATA, FMQ_FLAG, FMQ_GRANTORS };
enum { FMQ_SYNC = 1, FMQ_READ_AND_PROCESS = 1, FMQ_EVENTS_READ = 2,
       FMQ_DATA_WRITTEN = 1 };

/* Decoded AIDL fields. Retain signs until validation. bytes comes from the fd,
 * never from the parcel. The adapter retains ownership of the input fds. */
struct sensors_fmq_desc {
    int32_t flags, quantum, grantor_count, fd_count;
    struct { int fd; uint64_t bytes; } files[FMQ_GRANTORS];
    struct { int32_t fd_index, offset; int64_t extent; } grantors[FMQ_GRANTORS];
};

struct sensors_mapping {
    int fd;
    size_t offset, length;  /* mmap offset and page-rounded length */
    size_t delta, extent;   /* usable bytes at base + delta */
};

struct sensors_fmq_plan {
    struct sensors_mapping region[FMQ_GRANTORS];
    size_t quantum;
};

/* Both Sensors FMQs require an EventFlag. expected is the trusted codec size. */
bool sensors_fmq_validate(const struct sensors_fmq_desc *desc, size_t expected,
                          size_t page_size, struct sensors_fmq_plan *out);
bool sensors_fmq_disjoint(const struct sensors_fmq_plan *events,
                          const struct sensors_fmq_plan *acks);

/* Single producer / single consumer. Cursors are byte counters, not indices.
 * Bind only after mapping every region and before either side starts using it. */
struct sensors_ring {
    _Atomic uint64_t *read, *write;
    _Atomic uint32_t *flag;
    unsigned char *data;
    size_t bytes, quantum;
};

bool sensors_ring_bind(struct sensors_ring *q, const struct sensors_fmq_plan *plan,
                       void *const bases[FMQ_GRANTORS]);
bool sensors_ring_write(struct sensors_ring *q, const void *item, size_t size);
bool sensors_ring_read(struct sensors_ring *q, void *item, size_t size);

#endif
