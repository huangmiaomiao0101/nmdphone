#ifndef REDROID_SENSORS_CORE_H
#define REDROID_SENSORS_CORE_H

#include "sensors_fmq.h"

enum { SENSORS_COUNT = 6, SENSORS_OK = 0, SENSORS_ILLEGAL_ARGUMENT = -3,
       SENSORS_ILLEGAL_STATE = -5 };
enum { SENSOR_WAKE_UP = 1, SENSOR_ON_CHANGE = 2, SENSOR_ONE_SHOT = 4,
       SENSOR_MODE_MASK = 14 };
enum { SENSOR_META_DATA = 0, META_DATA_FLUSH_COMPLETE = 1,
       SENSOR_VEC3 = 0, SENSOR_META = 3, SENSOR_SCALAR = 4 };

#define SENSORS_WAKE_TIMEOUT_NS INT64_C(1000000000)
#define SENSORS_WAKE_NAME "SensorsHAL_WAKEUP_nmd"
#define SENSORS_IDLE INT64_MAX

/* Indexed by handle - 1. Units match SensorInfo. */
struct sensors_profile {
    int32_t type, flags, min_delay_us, max_delay_us, fifo_max;
};
extern const struct sensors_profile sensors_profiles[SENSORS_COUNT];

/* Logical values only. The adapter encodes the target Event ABI. */
struct sensors_value { float x, y, z; int8_t status; };
struct sensors_event {
    int64_t timestamp_ns;
    int32_t handle, type, tag;
    union { struct sensors_value value; int32_t what; };
};

/* All callbacks except lock/unlock run under the same adapter mutex.
 * Do not re-enter the core. now_ns returns nonnegative CLOCK_BOOTTIME ns. */
struct sensors_ops {
    void *ctx;
    void (*lock)(void *ctx);
    void (*unlock)(void *ctx);
    int64_t (*now_ns)(void *ctx);
    struct sensors_value (*sample)(void *ctx, int32_t handle);
    bool (*acquire)(void *ctx, const char *name);
    void (*release)(void *ctx, const char *name);
    size_t event_size;  /* trusted adapter codec size, independent of descriptor */
};

/* open maps and resets both queues. close must unwind even a partial open.
 * try_write must notify READ_AND_PROCESS on commit. false means no commit.
 * try_ack returns one signed Wake Lock FMQ entry or false if empty. */
struct sensors_io {
    void *ctx;
    bool (*open)(void *ctx, const struct sensors_fmq_plan *events,
                 const struct sensors_fmq_plan *acks);
    void (*close_direct)(void *ctx);
    void (*close)(void *ctx);
    bool (*try_write)(void *ctx, const struct sensors_event *event);
    bool (*try_ack)(void *ctx, int32_t *count);
};

struct sensors_state {
    bool active, pending;
    int64_t period_ns, latency_ns, next_sample_ns;
    size_t queued;
    uint64_t dropped, backpressure, resyncs;
};
struct sensors_stats {
    bool initialized, wake_held;
    uint64_t outstanding, timeouts, invalid_acks;
    int64_t wake_deadline_ns;
};

struct sensors_core;
struct sensors_core *sensors_create(const struct sensors_ops *ops,
                                    const struct sensors_profile profiles[SENSORS_COUNT]);
/* Stop all callers before destroy. Reinitialization is serialized with polling. */
void sensors_destroy(struct sensors_core *core);
int sensors_initialize(struct sensors_core *core, const struct sensors_io *io,
                       const struct sensors_fmq_desc *events,
                       const struct sensors_fmq_desc *acks, size_t page_size);
int sensors_batch(struct sensors_core *core, int32_t handle,
                  int64_t sampling_period_ns, int64_t max_report_latency_ns);
int sensors_activate(struct sensors_core *core, int32_t handle, bool enabled);
int sensors_changed(struct sensors_core *core, int32_t handle);
int sensors_flush(struct sensors_core *core, int32_t handle);

/* Wake the polling worker after configuration, flush, change or FMQ signals.
 * One nonblocking pass returns the next absolute BOOTTIME deadline or IDLE. */
int64_t sensors_poll(struct sensors_core *core);
int sensors_get_state(struct sensors_core *core, int32_t handle, struct sensors_state *out);
struct sensors_stats sensors_get_stats(struct sensors_core *core);

#endif
