// Android 16 x86_64 ISensors/default. Link only Bionic, liblog and libbinder_ndk.
#define _GNU_SOURCE 1
#include "sensors/sensors_core.h"
#include <errno.h>
#include <limits.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>

#ifdef __linux__
#include <linux/futex.h>
#include <poll.h>
#include <sys/eventfd.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/timerfd.h>
#include <unistd.h>
#endif

#if !defined(SENSORS_MOCK_HOST_TEST) && !defined(__BIONIC__)
// Ubuntu GCC supplies the Linux x86_64 headers, but the runtime is Bionic.
// In particular glibc's sysconf selector and errno accessor do not match.
#undef _SC_PAGESIZE
#define _SC_PAGESIZE 0x0027
#undef errno
extern int *__errno(void);
#define errno (*__errno())
_Static_assert(sizeof(pthread_mutex_t) == 40 && offsetof(struct stat, st_size) == 48 &&
               sizeof(struct stat) == 144, "expected x86_64 Bionic ABI");
#endif

typedef struct AIBinder AIBinder;
typedef struct AIBinder_Class AIBinder_Class;
typedef struct AParcel AParcel;
typedef struct AStatus AStatus;
typedef int32_t binder_status_t;
typedef binder_status_t (*transact_fn)(AIBinder *, uint32_t, const AParcel *, AParcel *);
enum { EX_UNSUPPORTED_OPERATION = -7, STATUS_UNKNOWN_TRANSACTION = -74, FLAG_ONEWAY = 1 };

extern AIBinder_Class *AIBinder_Class_define(const char *, void *(*)(void *),
                                            void (*)(void *), transact_fn);
extern AIBinder *AIBinder_new(const AIBinder_Class *, void *);
extern bool AIBinder_associateClass(AIBinder *, const AIBinder_Class *);
extern void AIBinder_markVintfStability(AIBinder *);
extern void AIBinder_decStrong(AIBinder *);
extern binder_status_t AIBinder_prepareTransaction(AIBinder *, AParcel **);
extern binder_status_t AIBinder_transact(AIBinder *, uint32_t, AParcel **, AParcel **, uint32_t);
extern binder_status_t AServiceManager_addService(AIBinder *, const char *);
extern AIBinder *AServiceManager_checkService(const char *);
extern bool ABinderProcess_setThreadPoolMaxThreadCount(uint32_t);
extern void ABinderProcess_startThreadPool(void);
extern void ABinderProcess_joinThreadPool(void);
extern int __android_log_print(int, const char *, const char *, ...);

extern AStatus *AStatus_newOk(void);
extern AStatus *AStatus_fromExceptionCode(int32_t);
extern bool AStatus_isOk(const AStatus *);
extern void AStatus_delete(AStatus *);
extern binder_status_t AParcel_writeStatusHeader(AParcel *, const AStatus *);
extern binder_status_t AParcel_readStatusHeader(const AParcel *, AStatus **);
extern int32_t AParcel_getDataPosition(const AParcel *);
extern int32_t AParcel_getDataSize(const AParcel *);
extern binder_status_t AParcel_setDataPosition(const AParcel *, int32_t);
extern binder_status_t AParcel_readInt32(const AParcel *, int32_t *);
extern binder_status_t AParcel_readInt64(const AParcel *, int64_t *);
extern binder_status_t AParcel_readBool(const AParcel *, bool *);
extern binder_status_t AParcel_readParcelFileDescriptor(const AParcel *, int *);
extern binder_status_t AParcel_readStrongBinder(const AParcel *, AIBinder **);
extern binder_status_t AParcel_writeByte(AParcel *, int8_t);
extern binder_status_t AParcel_writeInt32(AParcel *, int32_t);
extern binder_status_t AParcel_writeFloat(AParcel *, float);
extern binder_status_t AParcel_writeString(AParcel *, const char *, int32_t);
extern void AParcel_delete(AParcel *);

#define LOG_ERROR(...) __android_log_print(6, "MaoSensorsMock", __VA_ARGS__)
#define SUSPEND_SERVICE "android.system.suspend.ISystemSuspend"
static AIBinder_Class *suspend_class, *wake_class, *callback_class;
static AIBinder *wake_lock;
static struct sensors_core *core;
static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static atomic_bool stopping;

static void lock_core(void *ctx) { (void)ctx; pthread_mutex_lock(&mutex); }
static void unlock_core(void *ctx) { (void)ctx; pthread_mutex_unlock(&mutex); }

#ifdef __linux__
static int timer_fd = -1, control_fd = -1;

static int64_t now_ns(void *ctx) {
    (void)ctx;
    struct timespec ts;
    if (clock_gettime(CLOCK_BOOTTIME, &ts)) abort();
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

// Writes coalesce. A change between sensors_poll and poll remains readable.
static void notify_worker(void) {
    while (eventfd_write(control_fd, 1) < 0) {
        if (errno == EAGAIN) return;
        if (errno != EINTR) abort();
    }
}

static void wait_until(int64_t deadline) {
    struct itimerspec timer = {0};
    if (deadline != SENSORS_IDLE) {
        timer.it_value.tv_sec = deadline / 1000000000;
        timer.it_value.tv_nsec = deadline % 1000000000;
    }
    if (timerfd_settime(timer_fd, TFD_TIMER_ABSTIME, &timer, NULL)) abort();
    struct pollfd fds[] = {{control_fd, POLLIN, 0}, {timer_fd, POLLIN, 0}};
    while (poll(fds, 2, -1) < 0)
        if (errno != EINTR) abort();
    for (int i = 0; i < 2; ++i) {
        if (fds[i].revents & (POLLERR | POLLHUP | POLLNVAL)) abort();
        if (fds[i].revents & POLLIN) {
            uint64_t count;
            while (read(fds[i].fd, &count, sizeof(count)) < 0) {
                if (errno == EAGAIN) break;
                if (errno != EINTR) abort();
            }
        }
    }
}

static void futex_wait(_Atomic uint32_t *word, uint32_t expected, uint32_t bit) {
    if (syscall(SYS_futex, word, FUTEX_WAIT_BITSET, expected, NULL, NULL, bit) < 0 &&
        errno != EAGAIN && errno != EINTR) abort();
}

static void futex_wake(_Atomic uint32_t *word, uint32_t bit) {
    if (syscall(SYS_futex, word, FUTEX_WAKE_BITSET, INT_MAX, NULL, NULL, bit) < 0)
        LOG_ERROR("EventFlag wake failed: %d", errno);
}
#endif

static void *event_thread(void *unused) {
    (void)unused;
    while (!atomic_load(&stopping)) {
        int64_t deadline = sensors_poll(core);
        if (deadline > now_ns(NULL)) wait_until(deadline);
    }
    return NULL;
}

// SystemSuspend AIDL uses a byte-backed PARTIAL enum and returns a strong
// IWakeLock. Its oneway release acts on that exact object, even after reinit.
static bool acquire_wake(void *ctx, const char *name) {
    (void)ctx;
    AIBinder *service = AServiceManager_checkService(SUSPEND_SERVICE "/default");
    AIBinder *wake_binder = NULL;
    AParcel *in = NULL, *out = NULL;
    AStatus *status = NULL;
    bool ok = service && AIBinder_associateClass(service, suspend_class) &&
              !AIBinder_prepareTransaction(service, &in) &&
              !AParcel_writeByte(in, 0) && !AParcel_writeString(in, name, (int32_t)strlen(name)) &&
              !AIBinder_transact(service, 1, &in, &out, 0) &&
              !AParcel_readStatusHeader(out, &status) && status && AStatus_isOk(status) &&
              !AParcel_readStrongBinder(out, &wake_binder) && wake_binder &&
              AIBinder_associateClass(wake_binder, wake_class);
    if (status) AStatus_delete(status);
    if (in) AParcel_delete(in);
    if (out) AParcel_delete(out);
    if (service) AIBinder_decStrong(service);
    if (ok) wake_lock = wake_binder;
    else if (wake_binder) AIBinder_decStrong(wake_binder);
    return ok;
}

static void release_wake(void *ctx, const char *name) {
    (void)ctx;
    AParcel *in = NULL, *out = NULL;
    if (AIBinder_prepareTransaction(wake_lock, &in) ||
        AIBinder_transact(wake_lock, 1, &in, &out, FLAG_ONEWAY))
        LOG_ERROR("release %s failed", name);
    if (in) AParcel_delete(in);
    if (out) AParcel_delete(out);
    AIBinder_decStrong(wake_lock);
    wake_lock = NULL;
}

static float rand_sym(float amp) {
    static uint64_t rng = UINT64_C(0x9e3779b97f4a7c15);
    uint64_t x = rng;
    x ^= x >> 12;
    x ^= x << 25;
    x ^= x >> 27;
    rng = x;
    uint32_t v = (uint32_t)((x * UINT64_C(0x2545F4914F6CDD1D)) >> 40);
    return (((float)v / 8388608.0f) - 1.0f) * amp;
}

static struct sensors_value sample(void *ctx, int32_t h) {
    (void)ctx;
    switch (h) {
    case 1: return (struct sensors_value){0.14f + rand_sym(0.06f), 2.08f + rand_sym(0.08f),
                                          9.58f + rand_sym(0.05f), 3};
    case 2: return (struct sensors_value){18.4f + rand_sym(0.35f), -32.1f + rand_sym(0.35f),
                                          -41.6f + rand_sym(0.35f), 3};
    case 3: return (struct sensors_value){rand_sym(0.015f), rand_sym(0.015f), rand_sym(0.012f), 3};
    case 4: return (struct sensors_value){.x = 265.0f + rand_sym(3.0f)};
    case 5: return (struct sensors_value){.x = 5.0f};
    case 6: return (struct sensors_value){0.14f + rand_sym(0.01f), 2.08f + rand_sym(0.01f),
                                          9.58f + rand_sym(0.01f), 3};
    default: abort();
    }
}

// AIDL V3 fixed-size Event, x86_64 little endian. The payload union is
// 8-aligned (tag at +16, 7-byte pad, 72-byte union at +24, total 96 bytes).
// Its unused bytes and the Vec3 tail must never expose padding.
struct event_v3 {
    int64_t timestamp;
    int32_t handle, type;
    int8_t tag;
    uint8_t reserved[7];
    union {
        struct { float x, y, z; int8_t status; } vec3;
        int32_t what;
        float scalar;
        uint64_t storage[9];
    } data;
};
_Static_assert(sizeof(struct event_v3) == 96 && offsetof(struct event_v3, tag) == 16 &&
               offsetof(struct event_v3, data) == 24 &&
               offsetof(struct event_v3, data.vec3.status) == 36, "Event V3 layout");

struct queue {
    struct sensors_ring ring;
    void *bases[FMQ_GRANTORS];
    size_t lengths[FMQ_GRANTORS];
    pthread_t thread;
    uint32_t bit;
    atomic_bool stop;
    bool started;
};

struct connection {
    struct queue events, acks;
    AIBinder *callback;
    bool installed;
};

static void signal_flag(_Atomic uint32_t *word, uint32_t bit) {
    if (!(atomic_fetch_or(word, bit) & bit)) futex_wake(word, bit);
}

// These threads never enter the core. close can therefore wake and join
// both of them under the core lock before unmapping any EventFlag.
static void *watch_flag(void *arg) {
    struct queue *q = arg;
    while (!atomic_load(&q->stop)) {
        uint32_t old = atomic_fetch_and(q->ring.flag, ~q->bit);
        if (atomic_load(&q->stop)) break;
        if (old & q->bit) notify_worker();
        else futex_wait(q->ring.flag, old, q->bit);
    }
    return NULL;
}

static bool map_queue(struct queue *q, const struct sensors_fmq_plan *plan, uint32_t bit) {
    for (size_t i = 0; i < FMQ_GRANTORS; ++i) {
        const struct sensors_mapping *m = &plan->region[i];
        void *base = mmap(NULL, m->length, PROT_READ | PROT_WRITE, MAP_SHARED, m->fd, m->offset);
        if (base == MAP_FAILED) return false;
        q->bases[i] = base;
        q->lengths[i] = m->length;
    }
    if (!sensors_ring_bind(&q->ring, plan, q->bases)) return false;
    q->bit = bit;
    atomic_init(&q->stop, false);
    q->started = pthread_create(&q->thread, NULL, watch_flag, q) == 0;
    return q->started;
}

static void unmap_queue(struct queue *q) {
    if (q->started) {
        atomic_store(&q->stop, true);
        // The peer can die between setting the bit and issuing FUTEX_WAKE.
        // Never coalesce the final wake before joining the old waiter.
        atomic_fetch_or(q->ring.flag, q->bit);
        futex_wake(q->ring.flag, q->bit);
        if (pthread_join(q->thread, NULL)) abort();
        atomic_fetch_and(q->ring.flag, ~q->bit);
    }
    for (size_t i = 0; i < FMQ_GRANTORS; ++i)
        if (q->lengths[i]) munmap(q->bases[i], q->lengths[i]);
}

static bool open_queues(void *ctx, const struct sensors_fmq_plan *events,
                        const struct sensors_fmq_plan *acks) {
    struct connection *c = ctx;
    c->installed = map_queue(&c->events, events, FMQ_EVENTS_READ) &&
                   map_queue(&c->acks, acks, FMQ_DATA_WRITTEN);
    return c->installed;
}

static void close_direct(void *ctx) { (void)ctx; /* No direct channels advertised. */ }

static void free_connection(struct connection *c) {
    if (c->callback) AIBinder_decStrong(c->callback);
    free(c);
}

static void close_queues(void *ctx) {
    struct connection *c = ctx;
    unmap_queue(&c->events);
    unmap_queue(&c->acks);
    // Until open succeeds, the transaction still owns the callback and c.
    if (c->installed) free_connection(c);
}

static bool try_write(void *ctx, const struct sensors_event *e) {
    struct sensors_ring *q = &((struct connection *)ctx)->events.ring;
    struct event_v3 wire;
    memset(&wire, 0, sizeof(wire));
    wire.timestamp = e->timestamp_ns;
    wire.handle = e->handle;
    wire.type = e->type;
    wire.tag = (int8_t)e->tag;
    switch (e->tag) {
    case SENSOR_VEC3:
        wire.data.vec3.x = e->value.x;
        wire.data.vec3.y = e->value.y;
        wire.data.vec3.z = e->value.z;
        wire.data.vec3.status = e->value.status;
        break;
    case SENSOR_SCALAR: wire.data.scalar = e->value.x; break;
    case SENSOR_META: wire.data.what = e->what; break;
    default: return false;
    }
    if (!sensors_ring_write(q, &wire, sizeof(wire))) return false;
    signal_flag(q->flag, FMQ_READ_AND_PROCESS);
    return true;
}

static bool try_ack(void *ctx, int32_t *count) {
    struct connection *c = ctx;
    return sensors_ring_read(&c->acks.ring, count, sizeof(*count));
}

// AIDL parcelables have a presence word followed by a size including the
// size word itself. Keep the original parcel limit even when seeking past
// unknown trailing fields of a newer parcelable.
static bool fits(const AParcel *p, int32_t end, int32_t bytes) {
    int32_t pos = AParcel_getDataPosition(p);
    return pos >= 0 && pos <= end && bytes <= end - pos;
}

static bool begin_object(const AParcel *p, int32_t parent, int32_t *end) {
    int32_t present, size;
    if (!fits(p, parent, 8) || AParcel_readInt32(p, &present) || present != 1) return false;
    int32_t start = AParcel_getDataPosition(p);
    if (start < 0 || start > parent || AParcel_readInt32(p, &size) ||
        size < 4 || size % 4 || size > parent - start) return false;
    *end = start + size;
    return true;
}

static bool end_object(const AParcel *p, int32_t end) {
    return fits(p, end, 0) && !AParcel_setDataPosition(p, end);
}

struct inputs {
    struct { int fd; uint64_t dev, ino; } owned[2 * FMQ_GRANTORS];
    size_t count;
};

static bool read_file(const AParcel *p, int32_t end, struct inputs *inputs,
                      struct sensors_fmq_desc *d, int i) {
    int fd = -1;
    if (!fits(p, end, 4) || AParcel_readParcelFileDescriptor(p, &fd) || fd < 0) return false;
    // The NDK already transfers an owned duplicate, including on a later
    // validation failure. Reject aliases across both NativeHandles.
    size_t n = inputs->count++;
    inputs->owned[n].fd = fd;
    struct stat st;
    if (!fits(p, end, 0) || fstat(fd, &st) || st.st_size <= 0) return false;
    for (size_t j = 0; j < n; ++j)
        if (inputs->owned[j].dev == st.st_dev && inputs->owned[j].ino == st.st_ino)
            return false;
    inputs->owned[n].dev = st.st_dev;
    inputs->owned[n].ino = st.st_ino;
    d->files[i].bytes = (uint64_t)st.st_size;
    d->files[i].fd = fd;
    return true;
}

static bool read_descriptor(const AParcel *p, int32_t limit, struct inputs *inputs,
                            struct sensors_fmq_desc *d) {
    int32_t end, child, ints;
    if (!begin_object(p, limit, &end) || !fits(p, end, 4) ||
        AParcel_readInt32(p, &d->grantor_count) || d->grantor_count != FMQ_GRANTORS)
        return false;
    for (int i = 0; i < FMQ_GRANTORS; ++i) {
        if (!begin_object(p, end, &child) || !fits(p, child, 16) ||
            AParcel_readInt32(p, &d->grantors[i].fd_index) ||
            AParcel_readInt32(p, &d->grantors[i].offset) ||
            AParcel_readInt64(p, &d->grantors[i].extent) || !end_object(p, child))
            return false;
    }
    if (!begin_object(p, end, &child) || !fits(p, child, 4) ||
        AParcel_readInt32(p, &d->fd_count) || d->fd_count < 1 || d->fd_count > FMQ_GRANTORS)
        return false;
    for (int i = 0; i < d->fd_count; ++i)
        if (!read_file(p, child, inputs, d, i)) return false;
    // NativeHandle.ints is unused by libfmq. Bound it before skipping it.
    return fits(p, child, 4) && !AParcel_readInt32(p, &ints) &&
           ints >= 0 && ints <= INT32_MAX / 4 && fits(p, child, ints * 4) &&
           end_object(p, child) && fits(p, end, 8) &&
           !AParcel_readInt32(p, &d->quantum) && !AParcel_readInt32(p, &d->flags) &&
           end_object(p, end);
}

static int initialize(const AParcel *p) {
    struct inputs inputs = {0};
    struct sensors_fmq_desc events = {0}, acks = {0};
    struct connection *c = calloc(1, sizeof(*c));
    const struct sensors_io io = {
        .ctx = c, .open = open_queues, .close_direct = close_direct, .close = close_queues,
        .try_write = try_write, .try_ack = try_ack
    };
    int32_t limit = AParcel_getDataSize(p);
    long page = sysconf(_SC_PAGESIZE);
    bool available = c && page > 0;
    bool valid = available && read_descriptor(p, limit, &inputs, &events) &&
                 read_descriptor(p, limit, &inputs, &acks) && fits(p, limit, 4) &&
                 !AParcel_readStrongBinder(p, &c->callback) && c->callback &&
                 AParcel_getDataPosition(p) == limit &&
                 AIBinder_associateClass(c->callback, callback_class);
    // Even malformed reinitializations must retire the previous connection.
    int result = valid ? sensors_initialize(core, &io, &events, &acks, (size_t)page)
                       : sensors_initialize(core, NULL, NULL, NULL, 0);
    if (result) {
        LOG_ERROR("initialize failed: result=%d valid=%d avail=%d eq=%d/%d aq=%d/%d",
                  result, valid, available, events.quantum, events.flags, acks.quantum, acks.flags);
    } else {
        __android_log_print(4, "MaoSensorsMock", "initialize OK eq=%d aq=%d",
                            events.quantum, acks.quantum);
    }
    for (size_t i = 0; i < inputs.count; ++i) close(inputs.owned[i].fd);
    if (result && c) free_connection(c);
    return available ? result : SENSORS_ILLEGAL_STATE;
}

struct SensorDef {
    const char *name, *vendor, *type_str;
    float max_range, resolution, power;
};
static const struct SensorDef sensors[] = {
    {"BMI260 Accelerometer", "BOSCH", "android.sensor.accelerometer", 78.4532f, 0.0023956f, 0.17f},
    {"AK0991X Magnetometer", "AKM", "android.sensor.magnetic_field", 4912.0f, 0.15f, 0.5f},
    {"BMI260 Gyroscope", "BOSCH", "android.sensor.gyroscope", 34.906586f, 0.00106526f, 0.65f},
    {"TCS3701 Ambient Light", "AMS", "android.sensor.light", 65535.0f, 1.0f, 0.1f},
    {"TCS3701 Proximity", "AMS", "android.sensor.proximity", 5.0f, 1.0f, 0.2f},
    {"Gravity Sensor", "Qualcomm", "android.sensor.gravity", 19.6133f, 0.001f, 0.25f},
};
_Static_assert(sizeof(sensors) / sizeof(*sensors) == SENSORS_COUNT, "SensorInfo count");

static binder_status_t reply_status(AParcel *out, int exception) {
    AStatus *s = exception ? AStatus_fromExceptionCode(exception) : AStatus_newOk();
    if (!s) return -ENOMEM;
    binder_status_t result = AParcel_writeStatusHeader(out, s);
    AStatus_delete(s);
    return result;
}

#define WRITE(call) do { binder_status_t rc = (call); if (rc) return rc; } while (0)
static binder_status_t write_list(AParcel *out) {
    WRITE(reply_status(out, SENSORS_OK));
    WRITE(AParcel_writeInt32(out, SENSORS_COUNT));
    for (int32_t h = 1; h <= SENSORS_COUNT; ++h) {
        const struct SensorDef *s = &sensors[h - 1];
        const struct sensors_profile *p = &sensors_profiles[h - 1];
        WRITE(AParcel_writeInt32(out, 1));
        int32_t start = AParcel_getDataPosition(out);
        if (start < 0) return -EINVAL;
        WRITE(AParcel_writeInt32(out, 0));
        WRITE(AParcel_writeInt32(out, h));
        WRITE(AParcel_writeString(out, s->name, (int32_t)strlen(s->name)));
        WRITE(AParcel_writeString(out, s->vendor, (int32_t)strlen(s->vendor)));
        WRITE(AParcel_writeInt32(out, 1));
        WRITE(AParcel_writeInt32(out, p->type));
        WRITE(AParcel_writeString(out, s->type_str, (int32_t)strlen(s->type_str)));
        WRITE(AParcel_writeFloat(out, s->max_range));
        WRITE(AParcel_writeFloat(out, s->resolution));
        WRITE(AParcel_writeFloat(out, s->power));
        WRITE(AParcel_writeInt32(out, p->min_delay_us));
        WRITE(AParcel_writeInt32(out, 0));
        WRITE(AParcel_writeInt32(out, p->fifo_max));
        WRITE(AParcel_writeString(out, "", 0));
        WRITE(AParcel_writeInt32(out, p->max_delay_us));
        WRITE(AParcel_writeInt32(out, p->flags));
        int32_t end = AParcel_getDataPosition(out);
        if (end < start) return -EINVAL;
        WRITE(AParcel_setDataPosition(out, start));
        WRITE(AParcel_writeInt32(out, end - start));
        WRITE(AParcel_setDataPosition(out, end));
    }
    return 0;
}

static binder_status_t onTransact(AIBinder *binder, uint32_t code, const AParcel *in, AParcel *out) {
    (void)binder;
    int32_t h;
    int64_t period, latency;
    bool enabled;
    int result = SENSORS_ILLEGAL_ARGUMENT;
    switch (code) {
    case 1:
        if (!AParcel_readInt32(in, &h) && !AParcel_readBool(in, &enabled) &&
            AParcel_getDataPosition(in) == AParcel_getDataSize(in))
            result = sensors_activate(core, h, enabled);
        break;
    case 2:
        if (!AParcel_readInt32(in, &h) && !AParcel_readInt64(in, &period) &&
            !AParcel_readInt64(in, &latency) && AParcel_getDataPosition(in) == AParcel_getDataSize(in))
            result = sensors_batch(core, h, period, latency);
        break;
    case 4:
        if (!AParcel_readInt32(in, &h) && AParcel_getDataPosition(in) == AParcel_getDataSize(in))
            result = sensors_flush(core, h);
        break;
    case 5: return write_list(out);
    case 6: result = initialize(in); break;
    case 3: case 7: case 8: case 9: case 10:
        return reply_status(out, EX_UNSUPPORTED_OPERATION);
    case 0x00ffffffu:
        WRITE(reply_status(out, SENSORS_OK));
        return AParcel_writeInt32(out, 3);
    case 0x00fffffeu:
        WRITE(reply_status(out, SENSORS_OK));
        return AParcel_writeString(out, "b051523be857524c99057b69f253a7d0bd295400", 40);
    default: return STATUS_UNKNOWN_TRANSACTION;
    }
    if (result == SENSORS_OK || code == 6) notify_worker();
    return reply_status(out, result);
}
#undef WRITE

static void *onCreate(void *args) { return args; }
static void onDestroy(void *data) { (void)data; }

static binder_status_t remote_only(AIBinder *binder, uint32_t code, const AParcel *in, AParcel *out) {
    (void)binder; (void)code; (void)in; (void)out;
    return STATUS_UNKNOWN_TRANSACTION;
}

static bool create_core(int64_t (*clock_ns)(void *)) {
    suspend_class = AIBinder_Class_define(SUSPEND_SERVICE, onCreate, onDestroy, remote_only);
    wake_class = AIBinder_Class_define("android.system.suspend.IWakeLock",
                                       onCreate, onDestroy, remote_only);
    callback_class = AIBinder_Class_define("android.hardware.sensors.ISensorsCallback",
                                           onCreate, onDestroy, remote_only);
    if (!suspend_class || !wake_class || !callback_class) return false;
    const struct sensors_ops ops = {
        .lock = lock_core, .unlock = unlock_core, .now_ns = clock_ns, .sample = sample,
        .acquire = acquire_wake, .release = release_wake, .event_size = sizeof(struct event_v3)
    };
    core = sensors_create(&ops, sensors_profiles);
    return core != NULL;
}

#ifndef SENSORS_MOCK_HOST_TEST
static int service_main(int argc, char **argv, char **envp) {
    (void)argc; (void)argv; (void)envp;
    if (!ABinderProcess_setThreadPoolMaxThreadCount(2) || !create_core(now_ns)) return 1;
    AIBinder_Class *clazz = AIBinder_Class_define("android.hardware.sensors.ISensors",
                                                 onCreate, onDestroy, onTransact);
    AIBinder *binder = clazz ? AIBinder_new(clazz, core) : NULL;
    if (!binder) goto fail;
    AIBinder_markVintfStability(binder);
    timer_fd = timerfd_create(CLOCK_BOOTTIME, TFD_CLOEXEC | TFD_NONBLOCK);
    control_fd = eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
    pthread_t worker;
    if (timer_fd < 0 || control_fd < 0 || pthread_create(&worker, NULL, event_thread, NULL))
        goto fail;
    ABinderProcess_startThreadPool();
    int result = AServiceManager_addService(binder, "android.hardware.sensors.ISensors/default");
    __android_log_print(4, "MaoSensorsMock", "Registered ISensors/default status=%d", result);
    if (!result) {
        ABinderProcess_joinThreadPool();
        return 1;
    }
    atomic_store(&stopping, true);
    notify_worker();
    if (pthread_join(worker, NULL)) abort();
fail:
    if (binder) AIBinder_decStrong(binder);
    sensors_destroy(core);
    if (timer_fd >= 0) close(timer_fd);
    if (control_fd >= 0) close(control_fd);
    return 1;
}

struct structors { void *preinit, *init, *fini; };
extern void __libc_init(void *, void (*)(void), int (*)(int, char **, char **),
                        const struct structors *) __attribute__((noreturn));

void _start_c(void *raw_args) {
    static const struct structors s = {0};
    __libc_init(raw_args, NULL, service_main, &s);
}

__asm__(
    ".globl _start\n"
    "_start:\n"
    "  mov %rsp, %rdi\n"
    "  and $-16, %rsp\n"
    "  call _start_c\n"
);
#endif
