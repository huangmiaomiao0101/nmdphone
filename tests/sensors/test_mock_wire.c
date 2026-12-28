// Exercise the actual transaction handler, parser, writer, worker and teardown.
// Linux uses real memfds, shared mappings, futexes, eventfd and BOOTTIME.
// MinGW supplies pthreads. Only its missing Linux system calls are stubbed.
#define _GNU_SOURCE 1
#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#ifdef __linux__
#include <sys/mman.h>
#include <unistd.h>
#endif

#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr, "%s:%d: %s: %s\n", __FILE__, __LINE__, __func__, #expr); \
    exit(EXIT_FAILURE); \
} } while (0)
#define MS INT64_C(1000000)
enum { EVENTS, ACKS, EXTRA, FILES, BYTES = 32768 };
static unsigned char *memory[FILES];
static int file_fd[FILES], lengths[FILES], owned, mapped, fail_map, fail_stat;
static long page_size;

#ifdef _WIN32
#define PROT_READ 1
#define PROT_WRITE 2
#define MAP_SHARED 1
#define MAP_FAILED ((void *)-1)
#define _SC_PAGESIZE 39
static _Alignas(8) unsigned char pages[FILES][BYTES];
static pthread_mutex_t wait_mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cond = PTHREAD_COND_INITIALIZER;
static bool notified;

static int64_t now_ns(void *ctx) {
    (void)ctx;
    struct timespec ts;
    CHECK(!clock_gettime(CLOCK_REALTIME, &ts));
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static void notify_worker(void) {
    pthread_mutex_lock(&wait_mutex);
    notified = true;
    pthread_cond_broadcast(&cond);
    pthread_mutex_unlock(&wait_mutex);
}

static void wait_until(int64_t deadline) {
    struct timespec ts = {deadline / 1000000000, (long)(deadline % 1000000000)};
    pthread_mutex_lock(&wait_mutex);
    while (!notified) {
        int rc = deadline == INT64_MAX ? pthread_cond_wait(&cond, &wait_mutex)
                                      : pthread_cond_timedwait(&cond, &wait_mutex, &ts);
        if (rc == ETIMEDOUT) break;
        CHECK(!rc);
    }
    notified = false;
    pthread_mutex_unlock(&wait_mutex);
}

static void futex_wait(_Atomic uint32_t *word, uint32_t expected, uint32_t bit) {
    CHECK(!(expected & bit));
    pthread_mutex_lock(&wait_mutex);
    while (atomic_load(word) == expected) pthread_cond_wait(&cond, &wait_mutex);
    pthread_mutex_unlock(&wait_mutex);
}

static void futex_wake(_Atomic uint32_t *word, uint32_t bit) {
    (void)word;
    CHECK(bit == 1 || bit == 2);
    pthread_mutex_lock(&wait_mutex);
    pthread_cond_broadcast(&cond);
    pthread_mutex_unlock(&wait_mutex);
}
#endif

static int receive_fd(int index) {
    if (index < 0 || index >= FILES) return -1;
    ++owned;
#ifdef __linux__
    return dup(file_fd[index]);
#else
    return file_fd[index];
#endif
}

static int close_fd(int fd) {
    CHECK(fd >= 0 && owned > 0);
    --owned;
#ifdef __linux__
    return close(fd);
#else
    return 0;
#endif
}

static int file_stat(int fd, struct stat *st) {
    if (fail_stat) return -1;
#ifdef __linux__
    return fstat(fd, st);
#else
    CHECK(fd >= 0 && fd < FILES);
    *st = (struct stat){.st_ino = fd + 1, .st_size = lengths[fd]};
    return 0;
#endif
}

static long get_page_size(int key) {
    CHECK(key == _SC_PAGESIZE);
    return page_size;
}

static void *map_file(void *addr, size_t length, int prot, int flags, int fd, size_t offset) {
    CHECK(!addr && prot == (PROT_READ | PROT_WRITE) && flags == MAP_SHARED);
    CHECK(length && length % page_size == 0 && offset % page_size == 0);
    if (fail_map && --fail_map == 0) return MAP_FAILED;
#ifdef __linux__
    void *base = mmap(addr, length, prot, flags, fd, offset);
    CHECK(base != MAP_FAILED);
#else
    CHECK(fd >= 0 && fd < FILES && offset + length <= BYTES);
    void *base = memory[fd] + offset;
#endif
    ++mapped;
    return base;
}

static int unmap_file(void *addr, size_t length) {
    CHECK(mapped > 0 && addr && length);
    --mapped;
#ifdef __linux__
    CHECK(!munmap(addr, length));
#endif
    return 0;
}

// Include the adapter to run the same static entry points with a virtual
// clock and inject system call failures without publishing test-only APIs.
#define sysconf(key) get_page_size(key)
#define fstat(fd, st) file_stat(fd, st)
#define close(fd) close_fd(fd)
#define mmap map_file
#define munmap unmap_file
#include "../../ReDroidSurface/sensors_mock.c"
#undef sysconf
#undef fstat
#undef close
#undef mmap
#undef munmap

struct AIBinder_Class { const char *name; };
struct AIBinder { const AIBinder_Class *type; int refs; };
struct AStatus { int32_t code; };
struct AParcel {
    int32_t pos, size;
    unsigned char bytes[3072];
    AIBinder *object;
    bool fail_seek, fail_write;
};

static AIBinder callback, suspend_service, token;
static int attempts, releases, transactions, parcels;
static atomic_int statuses;
static bool deny_acquire;
static int64_t simulated_now;
static bool realtime;

static int64_t clock_ns(void *unused) {
    return realtime ? now_ns(unused) : simulated_now;
}

int __android_log_print(int priority, const char *tag, const char *fmt, ...) {
    (void)priority; (void)tag; (void)fmt;
    return 0;
}

AIBinder_Class *AIBinder_Class_define(const char *name, void *(*create)(void *),
                                      void (*destroy)(void *), transact_fn transact) {
    static AIBinder_Class classes[3];
    static size_t n;
    CHECK(n < 3 && create && destroy && transact);
    classes[n].name = name;
    return &classes[n++];
}

bool AIBinder_associateClass(AIBinder *b, const AIBinder_Class *type) {
    return b->type == type;
}

void AIBinder_decStrong(AIBinder *b) {
    CHECK(b && b->refs > 0);
    --b->refs;
}

int32_t AParcel_getDataPosition(const AParcel *p) { return p->pos; }
int32_t AParcel_getDataSize(const AParcel *p) { return p->size; }

binder_status_t AParcel_setDataPosition(const AParcel *p, int32_t pos) {
    if (p->fail_seek || pos < 0 || pos > p->size) return -22;
    ((AParcel *)p)->pos = pos;
    return 0;
}

static int put(AParcel *p, const void *data, int32_t n) {
    if (p->fail_write || p->pos + n > (int32_t)sizeof(p->bytes)) return -12;
    memcpy(p->bytes + p->pos, data, n);
    p->pos += n;
    if (p->size < p->pos) p->size = p->pos;
    return 0;
}

static int get(const AParcel *p, void *data, int32_t n) {
    if (p->pos + n > p->size) return -22;
    memcpy(data, p->bytes + p->pos, n);
    ((AParcel *)p)->pos += n;
    return 0;
}

binder_status_t AParcel_readInt32(const AParcel *p, int32_t *v) { return get(p, v, 4); }
binder_status_t AParcel_readInt64(const AParcel *p, int64_t *v) { return get(p, v, 8); }
binder_status_t AParcel_readBool(const AParcel *p, bool *v) {
    int32_t value;
    if (get(p, &value, 4)) return -22;
    *v = value != 0;
    return 0;
}
binder_status_t AParcel_writeInt32(AParcel *p, int32_t v) { return put(p, &v, 4); }
binder_status_t AParcel_writeByte(AParcel *p, int8_t v) { return AParcel_writeInt32(p, v); }
binder_status_t AParcel_writeFloat(AParcel *p, float v) { return put(p, &v, 4); }
binder_status_t AParcel_writeString(AParcel *p, const char *s, int32_t len) {
    CHECK((int32_t)strlen(s) == len && len < 128);
    uint16_t buf[130] = {0};
    for (int i = 0; i < len; ++i) buf[i] = (unsigned char)s[i];
    if (AParcel_writeInt32(p, len)) return -12;
    return put(p, buf, (len + 2) / 2 * 4);
}

static void i32(AParcel *p, int32_t value) { CHECK(!AParcel_writeInt32(p, value)); }
static void i64(AParcel *p, int64_t value) { CHECK(!put(p, &value, 8)); }

static int32_t take(AParcel *p) {
    int32_t v;
    CHECK(!AParcel_readInt32(p, &v));
    return v;
}

static void expect_string(AParcel *p, const char *s) {
    int n = take(p);
    CHECK(n == (int)strlen(s) && n < 128);
    uint16_t buf[130];
    CHECK(!get(p, buf, (n + 2) / 2 * 4));
    for (int i = 0; i <= n; ++i) CHECK(buf[i] == (uint16_t)s[i]);
}

binder_status_t AParcel_readParcelFileDescriptor(const AParcel *p, int *fd) {
    int32_t words[8]; // present, hasComm, flat_binder_object
    if (get(p, words, sizeof(words)) || words[0] != 1 || words[1]) return -22;
    *fd = receive_fd(words[4]);
    return 0;
}

binder_status_t AParcel_readStrongBinder(const AParcel *p, AIBinder **b) {
    int32_t words[7]; // flat_binder_object + stability
    if (get(p, words, sizeof(words))) return -22;
    *b = p->object;
    if (*b) ++(*b)->refs;
    return 0;
}

static void binder_object(AParcel *p, AIBinder *b) {
    p->object = b;
    for (int i = 0; i < 7; ++i) i32(p, 0);
}

AStatus *AStatus_fromExceptionCode(int32_t code) {
    AStatus *s = malloc(sizeof(*s));
    CHECK(s);
    s->code = code;
    ++statuses;
    return s;
}
AStatus *AStatus_newOk(void) { return AStatus_fromExceptionCode(0); }
bool AStatus_isOk(const AStatus *s) { return !s->code; }
void AStatus_delete(AStatus *s) { CHECK(s && statuses > 0); --statuses; free(s); }

binder_status_t AParcel_writeStatusHeader(AParcel *p, const AStatus *s) {
    if (AParcel_writeInt32(p, s->code)) return -12;
    if (s->code) {
        CHECK(!AParcel_writeString(p, "", 0));
        i32(p, 0); // remote stack trace size
    }
    return 0;
}

binder_status_t AParcel_readStatusHeader(const AParcel *p, AStatus **s) {
    int32_t status;
    if (AParcel_readInt32(p, &status)) return -22;
    *s = AStatus_fromExceptionCode(status);
    return 0;
}

static AParcel *new_parcel(void) {
    AParcel *p = calloc(1, sizeof(*p));
    CHECK(p);
    ++parcels;
    return p;
}

void AParcel_delete(AParcel *p) { CHECK(p && parcels > 0); --parcels; free(p); }

AIBinder *AServiceManager_checkService(const char *name) {
    CHECK(!strcmp(name, "android.system.suspend.ISystemSuspend/default"));
    ++suspend_service.refs;
    return &suspend_service;
}

binder_status_t AIBinder_prepareTransaction(AIBinder *b, AParcel **in) {
    CHECK(b->refs == 1);
    *in = new_parcel();
    return 0;
}

binder_status_t AIBinder_transact(AIBinder *b, uint32_t code, AParcel **in,
                                  AParcel **out, uint32_t flags) {
    CHECK(code == 1 && b->refs == 1);
    (*in)->pos = 0;
    *out = new_parcel();
    if (b == &suspend_service) {
        ++attempts;
        CHECK(!flags && !token.refs && take(*in) == 0);
        expect_string(*in, "SensorsHAL_WAKEUP_nmd");
        i32(*out, deny_acquire ? -1 : 0);
        if (!deny_acquire) binder_object(*out, &token);
    } else {
        CHECK(b == &token && flags == 1);
        ++releases;
    }
    CHECK((*in)->pos == (*in)->size);
    AParcel_delete(*in);
    *in = NULL;
    (*out)->pos = 0;
    return 0;
}

static AParcel transact(uint32_t code, AParcel *in, int expected) {
    AParcel out = {0};
    in->pos = 0;
    CHECK(!onTransact(NULL, code, in, &out));
    ++transactions;
    CHECK(out.size == out.pos);
    out.pos = 0;
    CHECK(take(&out) == expected);
    if (expected) {
        expect_string(&out, "");
        CHECK(take(&out) == 0);
    }
    if (expected || (code != 5 && code < 0x00fffffeu)) CHECK(out.pos == out.size);
    CHECK(!owned);
    return out;
}

static void activate(int h, bool enabled, int result) {
    AParcel p = {0};
    i32(&p, h);
    i32(&p, enabled);
    transact(1, &p, result);
}

static void batch(int h, int64_t period, int64_t latency, int result) {
    AParcel p = {0};
    i32(&p, h);
    i64(&p, period);
    i64(&p, latency);
    transact(2, &p, result);
}

static void flush_sensor(int h, int result) {
    AParcel p = {0};
    i32(&p, h);
    transact(4, &p, result);
}

static void patch(AParcel *p, int offset, int32_t value) {
    CHECK(offset >= 0 && offset + 4 <= p->size);
    memcpy(p->bytes + offset, &value, 4);
}

// V3 descriptors. The data grant starts on a different page from the
// cursors, and the event grant may live in a second file.
enum { DATA = 8208, FLAG = 16, EVENT_BYTES = (int)sizeof(struct event_v3) };
static void descriptor(AParcel *p, int file, bool split, int slots) {
    int quantum = file == EVENTS ? EVENT_BYTES : 4;
    i32(p, 1);
    int start = p->pos;
    i32(p, 0);
    i32(p, 4);
    int offsets[] = {0, 8, DATA, FLAG}, sizes[] = {8, 8, slots * quantum, 4};
    for (int i = 0; i < 4; ++i) {
        i32(p, 1);
        i32(p, 20);
        i32(p, split && i == 2);
        i32(p, offsets[i]);
        i64(p, sizes[i]);
    }
    i32(p, 1);
    int handle = p->pos;
    i32(p, 0);
    i32(p, 1 + split);
    for (int i = 0; i <= split; ++i) {
        int32_t words[8] = {1, 0, 0, 0, i ? EXTRA : file, 0, 0, 0};
        CHECK(!put(p, words, sizeof(words)));
    }
    i32(p, 0);
    patch(p, handle, p->pos - handle);
    i32(p, quantum);
    i32(p, 1);
    patch(p, start, p->pos - start);
}

static AParcel request(bool split, int slots) {
    AParcel p = {0};
    descriptor(&p, EVENTS, split, slots);
    descriptor(&p, ACKS, false, 8);
    binder_object(&p, &callback);
    return p;
}

static _Atomic uint64_t *cursor(int file, int offset) {
    return (void *)(memory[file] + offset);
}
static _Atomic uint32_t *flag_word(int file) { return (void *)(memory[file] + FLAG); }

static void connect_fmq(bool split, int slots) {
    AParcel p = request(split, slots);
    transact(6, &p, 0);
    CHECK(callback.refs == 1 && mapped == 8 && sensors_get_stats(core).initialized);
    for (int i = 0; i < 2; ++i)
        CHECK(!atomic_load(cursor(i, 0)) && !atomic_load(cursor(i, 8)) && !atomic_load(flag_word(i)));
}

static void check_retired(void) {
    CHECK(!owned && !mapped && !callback.refs && !token.refs && !suspend_service.refs);
    CHECK(!statuses && !parcels && !sensors_get_stats(core).initialized);
}

static void invalid(AParcel p) {
    transact(6, &p, -3);
    check_retired();
}

static void metadata_and_status(void) {
    const char *names[] = {"BMI260 Accelerometer", "AK0991X Magnetometer", "BMI260 Gyroscope",
                           "TCS3701 Ambient Light", "TCS3701 Proximity", "Gravity Sensor"};
    const char *vendors[] = {"BOSCH", "AKM", "BOSCH", "AMS", "AMS", "Qualcomm"};
    AParcel in = {0}, out = transact(5, &in, 0);
    CHECK(take(&out) == 6);
    for (int i = 0; i < 6; ++i) {
        const struct sensors_profile *p = &sensors_profiles[i];
        CHECK(take(&out) == 1);
        int start = out.pos, length = take(&out);
        CHECK(take(&out) == i + 1);
        expect_string(&out, names[i]);
        expect_string(&out, vendors[i]);
        CHECK(take(&out) == 1 && take(&out) == p->type);
        expect_string(&out, sensors[i].type_str);
        float values[3];
        CHECK(!get(&out, values, sizeof(values)));
        CHECK(values[0] > 0 && values[1] > 0 && values[2] > 0);
        CHECK(take(&out) == p->min_delay_us && take(&out) == 0 && take(&out) == p->fifo_max);
        expect_string(&out, "");
        CHECK(take(&out) == p->max_delay_us && take(&out) == p->flags);
        CHECK(out.pos == start + length);
    }
    CHECK(out.pos == out.size);
    out = transact(0x00ffffffu, &in, 0);
    CHECK(take(&out) == 3 && out.size == out.pos);
    out = transact(0x00fffffeu, &in, 0);
    expect_string(&out, "b051523be857524c99057b69f253a7d0bd295400");
    CHECK(out.pos == out.size);
    int unsupported[] = {3, 7, 8, 9, 10};
    for (size_t i = 0; i < sizeof(unsupported) / sizeof(*unsupported); ++i)
        transact(unsupported[i], &in, -7);
    CHECK(onTransact(NULL, 11, &in, &out) == -74);
    out = (AParcel){.fail_write = true};
    CHECK(onTransact(NULL, 5, &in, &out) == -12);
    out = (AParcel){.fail_seek = true};
    CHECK(onTransact(NULL, 5, &in, &out) == -22);
    activate(1, true, -5);
    batch(1, 1000, 0, -5);
    flush_sensor(1, -5);
    connect_fmq(false, 2);
    activate(7, true, -3);
    batch(1, -1, 0, -3);
    flush_sensor(1, -3);
    transact(4, &in, -3);
    i32(&in, 1);
    transact(1, &in, -3);
    i64(&in, 10 * MS);
    transact(2, &in, -3);
    transact(4, &in, -3);
}

static void parcel_bounds_and_cleanup(void) {
    AParcel good = request(false, 2);
    for (int size = 0; size < good.size; size += 4) {
        AParcel bad = good;
        bad.size = size;
        invalid(bad);
    }
    // Offsets in a single-fd descriptor: count, nested grantor, handle,
    // PFD, NativeHandle.ints, quantum, flags. Apply to BOTH descriptors.
    const int corrupt[][2] = {
        {0, 0}, {4, INT32_MAX}, {4, -1}, {4, 12}, {8, 5}, {8, -1},
        {12, 0}, {16, 16}, {16, INT32_MAX}, {20, 1}, {24, -8}, {28, 0},
        {108, 0}, {112, 12}, {112, 60}, {116, 5}, {116, -1}, {116, 0},
        {120, 0}, {136, -1}, {152, INT32_MAX}, {152, -1}, {156, 8}, {160, 0}
    };
    CHECK(good.size == 2 * 164 + 28);
    for (int q = 0; q < 2; ++q)
        for (size_t i = 0; i < sizeof(corrupt) / sizeof(*corrupt); ++i) {
            AParcel bad = good;
            patch(&bad, 164 * q + corrupt[i][0], corrupt[i][1]);
            invalid(bad);
        }
    AParcel bad = good;
    bad.object = NULL;
    invalid(bad);
    bad.object = &token;
    invalid(bad);
    bad = good;
    i32(&bad, 0);
    invalid(bad);
    bad = good;
    bad.fail_seek = true;
    invalid(bad);
    bad = good;
    patch(&bad, 164 + 136, EVENTS);
    invalid(bad);
    bad = request(true, 2);
    patch(&bad, 136 + 32, EVENTS);
    invalid(bad);
    fail_stat = 1;
    invalid(good);
    fail_stat = 0;
    bad = good;
    patch(&bad, 24 + 2 * 24, BYTES - 8);
    invalid(bad);
    long saved = page_size;
    page_size = -1;
    transact(6, &good, -5);
    check_retired();
    page_size = saved;
    for (int i = 1; i <= 8; ++i) {
        fail_map = i;
        invalid(good);
        CHECK(!fail_map);
    }
    activate(1, true, -5);
}

static int32_t word(const unsigned char *p) {
    int32_t v;
    memcpy(&v, p, 4);
    return v;
}

static void check_event(int file, int slot, int64_t timestamp, int h, int tag) {
    const unsigned char *b = memory[file] + DATA + slot * EVENT_BYTES;
    int64_t ts;
    memcpy(&ts, b, 8);
    CHECK(ts == timestamp && word(b + 8) == h);
    CHECK(word(b + 12) == (tag == 3 ? 0 : sensors_profiles[h - 1].type));
    CHECK(word(b + 16) == tag && !word(b + 20));
    float x;
    memcpy(&x, b + 24, 4);
    if (!tag) {
        float y, z;
        memcpy(&y, b + 28, 4);
        memcpy(&z, b + 32, 4);
        CHECK(b[36] == 3);
        if (h == 1 || h == 6) CHECK(x > 0 && y > 1 && z > 9);
        if (h == 2) CHECK(x > 18 && y < -31 && z < -40);
        if (h == 3) CHECK(x < 0.016f && y > -0.016f && z < 0.016f);
    } else if (tag == 3) CHECK(word(b + 24) == 1);
    else CHECK(h == 4 ? x >= 262 && x <= 268 : x == 5);
    for (int i = tag ? 28 : 37; i < EVENT_BYTES; ++i) CHECK(!b[i]);
    CHECK(atomic_load(flag_word(EVENTS)) & 1);
}

static void consume_events(void) {
    CHECK(atomic_fetch_and(flag_word(EVENTS), ~1u) & 1);
    atomic_store(cursor(EVENTS, 0), atomic_load(cursor(EVENTS, 8)));
    signal_flag(flag_word(EVENTS), 2);
}

static void acknowledge(int32_t count) {
    uint64_t pos = atomic_load(cursor(ACKS, 8));
    memcpy(memory[ACKS] + DATA + pos % 32, &count, 4);
    atomic_store(cursor(ACKS, 8), pos + 4);
    signal_flag(flag_word(ACKS), 1);
}

static void codec_and_notifications(void) {
    long saved = page_size;
    page_size = 16384;
    for (int h = 1; h <= 6; ++h) {
        connect_fmq(true, 2);
        simulated_now += 100 * MS;
        batch(h, 20 * MS, 0, 0);
        activate(h, true, 0);
        sensors_poll(core);
        CHECK(atomic_load(cursor(EVENTS, 8)) == EVENT_BYTES);
        check_event(EXTRA, 0, simulated_now, h, h == 4 || h == 5 ? 4 : 0);
        flush_sensor(h, 0);
        sensors_poll(core);
        CHECK(atomic_load(cursor(EVENTS, 8)) == 2 * EVENT_BYTES);
        check_event(EXTRA, 1, simulated_now, h, 3);
        activate(h, false, 0);
        consume_events();
    }
    page_size = saved;
}

static void batching_pressure_and_resume(void) {
    connect_fmq(false, 1);
    int64_t start = simulated_now;
    batch(1, 10 * MS, 500 * MS, 0);
    activate(1, true, 0);
    CHECK(sensors_poll(core) == start + 10 * MS && !atomic_load(cursor(EVENTS, 8)));
    simulated_now += 5 * MS;
    flush_sensor(1, 0);
    CHECK(sensors_poll(core) == simulated_now + MS);
    check_event(EVENTS, 0, start, 1, 0);
    consume_events();
    CHECK(sensors_poll(core) == start + 10 * MS);
    check_event(EVENTS, 0, simulated_now, 1, 3);
    consume_events();
    batch(1, 10 * MS, 0, 0);
    simulated_now += INT64_C(28800000000000);
    for (int i = 0; i < 100; ++i) CHECK(sensors_poll(core) == simulated_now + 10 * MS);
    CHECK(atomic_load(cursor(EVENTS, 8)) == 3 * EVENT_BYTES);
    check_event(EVENTS, 0, simulated_now, 1, 0);
    struct sensors_state st;
    CHECK(!sensors_get_state(core, 1, &st) && st.resyncs == 1 && !st.dropped);
    activate(1, false, 0);
}

static void wake_ack_timeout_reinit(void) {
    connect_fmq(false, 4);
    int before = releases;
    activate(5, true, 0);
    deny_acquire = true;
    CHECK(sensors_poll(core) == simulated_now + MS);
    CHECK(!token.refs && !atomic_load(cursor(EVENTS, 8)));
    deny_acquire = false;
    int64_t deadline = simulated_now + 1000 * MS;
    CHECK(sensors_poll(core) == deadline && token.refs == 1);
    flush_sensor(5, 0);
    CHECK(sensors_poll(core) == deadline);
    CHECK(sensors_get_stats(core).outstanding == 2);
    acknowledge(-1);
    acknowledge(1);
    CHECK(sensors_poll(core) == deadline);
    struct sensors_stats stats = sensors_get_stats(core);
    CHECK(stats.invalid_acks == 1 && stats.outstanding == 1 && token.refs == 1);
    activate(5, false, 0);
    acknowledge(1);
    CHECK(sensors_poll(core) == SENSORS_IDLE);
    CHECK(!token.refs && releases == before + 1 && atomic_load(cursor(ACKS, 0)) == 12);
    activate(5, true, 0);
    CHECK(sensors_poll(core) == deadline);
    simulated_now = deadline - 1;
    CHECK(sensors_poll(core) == deadline && token.refs == 1);
    ++simulated_now;
    CHECK(sensors_poll(core) == SENSORS_IDLE && !token.refs);
    CHECK(sensors_get_stats(core).timeouts == 1 && releases == before + 2);
    flush_sensor(5, 0);
    sensors_poll(core);
    CHECK(token.refs == 1);
    connect_fmq(false, 1);
    CHECK(!token.refs && releases == before + 3 && sensors_poll(core) == SENSORS_IDLE);
    activate(5, true, 0);
    sensors_poll(core);
    CHECK(token.refs == 1);
    invalid((AParcel){0});
    CHECK(releases == before + 4);
}

static void pause_briefly(void) {
    struct timespec delay = {0, 1000000};
    nanosleep(&delay, NULL);
}

#define AWAIT(expr) do { int64_t limit = now_ns(NULL) + 2000 * MS; \
    while (!(expr)) { CHECK(now_ns(NULL) < limit); pause_briefly(); } \
} while (0)

static void worker_and_flag_lifetime(void) {
    realtime = true;
    pthread_t worker;
    CHECK(!pthread_create(&worker, NULL, event_thread, NULL));
    for (int i = 0; i < 20; ++i) {
        connect_fmq(false, 4);
        activate(4, true, 0);
        AWAIT(atomic_load(cursor(EVENTS, 8)) == EVENT_BYTES);
        AWAIT(atomic_load(flag_word(EVENTS)) & 1);
        consume_events();
        AWAIT(!(atomic_load(flag_word(EVENTS)) & 2));
        // Simulate a peer disappearing between fetch_or and futex wake.
        atomic_fetch_or(flag_word(ACKS), 1);
    }
    connect_fmq(false, 4);
    activate(5, true, 0);
    AWAIT(sensors_get_stats(core).outstanding == 1);
    int64_t limit = sensors_get_stats(core).wake_deadline_ns;
    acknowledge(1);
    AWAIT(!sensors_get_stats(core).outstanding);
    CHECK(!sensors_get_stats(core).timeouts && now_ns(NULL) < limit);
    CHECK(atomic_load(cursor(ACKS, 0)) == 4);
    AWAIT(!(atomic_load(flag_word(ACKS)) & 1));
    connect_fmq(false, 8);
    batch(3, 10 * MS, 0, 0);
    activate(3, true, 0);
    AWAIT(atomic_load(cursor(EVENTS, 8)) >= 2 * EVENT_BYTES);
    activate(3, false, 0);
    int64_t first, second;
    memcpy(&first, memory[EVENTS] + DATA, 8);
    memcpy(&second, memory[EVENTS] + DATA + EVENT_BYTES, 8);
    CHECK(first > 0 && second > first);
    atomic_store(&stopping, true);
    notify_worker();
    CHECK(!pthread_join(worker, NULL));
    invalid((AParcel){0});
}

int main(void) {
#ifdef __linux__
    timer_fd = timerfd_create(CLOCK_BOOTTIME, TFD_CLOEXEC | TFD_NONBLOCK);
    control_fd = eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
    CHECK(timer_fd >= 0 && control_fd >= 0);
    page_size = sysconf(_SC_PAGESIZE);
#else
    page_size = 4096;
#endif
    for (int i = 0; i < FILES; ++i) {
        lengths[i] = BYTES;
#ifdef __linux__
        file_fd[i] = memfd_create("sensors-test", MFD_CLOEXEC);
        CHECK(file_fd[i] >= 0 && !ftruncate(file_fd[i], lengths[i]));
        memory[i] = mmap(NULL, BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, file_fd[i], 0);
        CHECK(memory[i] != MAP_FAILED);
#else
        file_fd[i] = i;
        memory[i] = pages[i];
#endif
        memset(memory[i], 0xa5, BYTES);
    }
    CHECK(create_core(clock_ns));
    callback.type = callback_class;
    suspend_service.type = suspend_class;
    token.type = wake_class;
    CHECK(!strcmp(callback.type->name, "android.hardware.sensors.ISensorsCallback"));
    CHECK(!strcmp(token.type->name, "android.system.suspend.IWakeLock"));
    CHECK(!strcmp(suspend_service.type->name, "android.system.suspend.ISystemSuspend"));
    unsigned count = 0;
#define RUN(test) do { test(); ++count; puts("ok " #test); } while (0)
    RUN(metadata_and_status);
    RUN(parcel_bounds_and_cleanup);
    RUN(codec_and_notifications);
    RUN(batching_pressure_and_resume);
    RUN(wake_ack_timeout_reinit);
    RUN(worker_and_flag_lifetime);
#undef RUN
    CHECK(attempts == releases + 1 && transactions > 100);
    sensors_destroy(core);
#ifdef __linux__
    for (int i = 0; i < FILES; ++i) {
        CHECK(!munmap(memory[i], BYTES));
        CHECK(!close(file_fd[i]));
    }
    CHECK(!close(timer_fd) && !close(control_fd));
#endif
    printf("PASS %u\n", count);
    return 0;
}
