#include "sensors_core.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MS INT64_C(1000000)
#define SEC (1000 * MS)
#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr, "%s:%d: %s: %s\n", __FILE__, __LINE__, __func__, #expr); \
    exit(EXIT_FAILURE); \
} } while (0)

struct fixture {
    struct sensors_core *core;
    int64_t now;
    bool locked, held, fail_acquire;
    int locks, unlocks, acquires, releases, samples[SENSORS_COUNT + 1];
};

struct mapping {
    void *base;
    size_t length;
    struct sensors_ring ring;
};

struct link {
    struct fixture *owner;
    struct mapping events, acks;
    bool fail_open;
    int opens, closes, direct_channels, direct_closes, commits;
};

static struct sensors_fmq_desc descriptor(int fd, int quantum, int slots) {
    int length = quantum * slots;
    int flag = (16 + length + 7) & ~7;
    return (struct sensors_fmq_desc){
        .flags = FMQ_SYNC, .quantum = quantum, .grantor_count = 4, .fd_count = 1,
        .files = {{fd, (uint64_t)flag + 4}},
        .grantors = {{0, 0, 8}, {0, 8, 8}, {0, 16, length}, {0, flag, 4}}
    };
}

static void map_ring(struct mapping *m, const struct sensors_fmq_plan *plan) {
    CHECK(!m->base && !m->length);
    for (int i = 0; i < FMQ_GRANTORS; ++i) {
        size_t end = plan->region[i].offset + plan->region[i].length;
        if (end > m->length) m->length = end;
    }
    m->base = malloc(m->length);
    CHECK(m->base);
    memset(m->base, 0xa5, m->length);
    void *bases[FMQ_GRANTORS];
    for (int i = 0; i < FMQ_GRANTORS; ++i)
        bases[i] = (unsigned char *)m->base + plan->region[i].offset;
    CHECK(sensors_ring_bind(&m->ring, plan, bases));
    CHECK(!atomic_load(m->ring.read) && !atomic_load(m->ring.write));
    CHECK(!atomic_load(m->ring.flag));
}

static void unmap_ring(struct mapping *m) {
    free(m->base);
    *m = (struct mapping){0};
}

static void lock_core(void *ctx) {
    struct fixture *f = ctx;
    CHECK(!f->locked);
    f->locked = true;
    ++f->locks;
}

static void unlock_core(void *ctx) {
    struct fixture *f = ctx;
    CHECK(f->locked);
    f->locked = false;
    ++f->unlocks;
}

static int64_t boot_time(void *ctx) {
    struct fixture *f = ctx;
    CHECK(f->locked);
    return f->now;
}

static struct sensors_value sample(void *ctx, int32_t h) {
    struct fixture *f = ctx;
    CHECK(f->locked && h >= 1 && h <= 6);
    return (struct sensors_value){(float)++f->samples[h], 2, 3, 3};
}

static bool acquire(void *ctx, const char *name) {
    struct fixture *f = ctx;
    CHECK(f->locked && !f->held && !strncmp(name, "SensorsHAL_WAKEUP", 17));
    ++f->acquires;
    f->held = !f->fail_acquire;
    return f->held;
}

static void release(void *ctx, const char *name) {
    struct fixture *f = ctx;
    CHECK(f->held && !strcmp(name, SENSORS_WAKE_NAME));
    f->held = false;
    ++f->releases;
}

static bool open_queues(void *ctx, const struct sensors_fmq_plan *events,
                        const struct sensors_fmq_plan *acks) {
    struct link *l = ctx;
    CHECK(l->owner->locked);
    ++l->opens;
    map_ring(&l->events, events);
    if (l->fail_open) return false;
    map_ring(&l->acks, acks);
    return true;
}

static void close_direct(void *ctx) {
    struct link *l = ctx;
    CHECK(l->owner->locked && l->events.base && !l->owner->held);
    l->direct_channels = 0;
    ++l->direct_closes;
}

static void close_queues(void *ctx) {
    struct link *l = ctx;
    CHECK(l->owner->locked && l->events.base && !l->direct_channels);
    unmap_ring(&l->events);
    unmap_ring(&l->acks);
    ++l->closes;
}

static bool write_event(void *ctx, const struct sensors_event *event) {
    struct link *l = ctx;
    struct sensors_ring *q = &l->events.ring;
    CHECK(l->owner->locked && l->events.base);
    if (event->handle == 5) CHECK(l->owner->held);
    if (!sensors_ring_write(q, event, sizeof(*event))) return false;
    atomic_fetch_or(q->flag, FMQ_READ_AND_PROCESS);
    ++l->commits;
    return true;
}

static bool read_ack(void *ctx, int32_t *count) {
    struct link *l = ctx;
    CHECK(l->owner->locked && l->acks.base);
    return sensors_ring_read(&l->acks.ring, count, sizeof(*count));
}

static struct sensors_io transport(struct link *l) {
    return (struct sensors_io){
        .ctx = l, .open = open_queues, .close_direct = close_direct, .close = close_queues,
        .try_write = write_event, .try_ack = read_ack
    };
}

static int connect_queues(struct fixture *f, struct link *l, int slots, size_t page) {
    struct sensors_fmq_desc e = descriptor(10, sizeof(struct sensors_event), slots);
    struct sensors_fmq_desc a = descriptor(11, sizeof(int32_t), 8);
    struct sensors_io io = transport(l);
    l->owner = f;
    return sensors_initialize(f->core, &io, &e, &a, page);
}

static void create(struct fixture *f, const struct sensors_profile *profiles) {
    *f = (struct fixture){0};
    const struct sensors_ops ops = {
        .ctx = f, .lock = lock_core, .unlock = unlock_core, .now_ns = boot_time,
        .sample = sample, .acquire = acquire, .release = release,
        .event_size = sizeof(struct sensors_event)
    };
    f->core = sensors_create(&ops, profiles);
    CHECK(f->core);
}

static void setup(struct fixture *f, struct link *l, int slots) {
    create(f, sensors_profiles);
    *l = (struct link){0};
    CHECK(connect_queues(f, l, slots, 4096) == 0);
}

static void finish(struct fixture *f, struct link *l) {
    sensors_destroy(f->core);
    CHECK(!f->locked && !f->held && f->locks == f->unlocks && f->locks);
    CHECK(l->opens == l->closes && !l->events.base && !l->acks.base);
}

static void ack(struct link *l, int32_t count) {
    CHECK(sensors_ring_write(&l->acks.ring, &count, sizeof(count)));
    atomic_fetch_or(l->acks.ring.flag, FMQ_DATA_WRITTEN);
}

static struct sensors_state state(struct fixture *f, int h) {
    struct sensors_state st;
    CHECK(sensors_get_state(f->core, h, &st) == 0);
    return st;
}

static void start(struct fixture *f, int h, int64_t period, int64_t latency) {
    CHECK(sensors_batch(f->core, h, period, latency) == 0);
    CHECK(sensors_activate(f->core, h, true) == 0);
}

static void empty(struct link *l) {
    struct sensors_event e;
    CHECK(!sensors_ring_read(&l->events.ring, &e, sizeof(e)));
}

static struct sensors_event pop(struct link *l, int h) {
    struct sensors_event e;
    struct sensors_ring *q = &l->events.ring;
    CHECK(atomic_load(q->flag) & FMQ_READ_AND_PROCESS);
    CHECK(sensors_ring_read(q, &e, sizeof(e)));
    atomic_fetch_or(q->flag, FMQ_EVENTS_READ);
    CHECK(e.handle == h);
    return e;
}

static void data(struct link *l, int h, int64_t timestamp, int number) {
    struct sensors_event e = pop(l, h);
    CHECK(e.type == sensors_profiles[h - 1].type);
    CHECK(e.tag == ((h == 4 || h == 5) ? SENSOR_SCALAR : SENSOR_VEC3));
    CHECK(e.timestamp_ns == timestamp && e.value.x == (float)number);
    CHECK(e.value.status == 3);
}

static void complete(struct link *l, int h) {
    struct sensors_event e = pop(l, h);
    CHECK(e.type == 0 && e.tag == 3 && e.what == 1);
}

static void profiles_and_batch_limits(void) {
    struct fixture f;
    struct link l;
    setup(&f, &l, 2);
    const int types[] = {1, 2, 4, 5, 8, 9};
    const int flags[] = {0, 0, 0, 2, 3, 0};
    const int min_us[] = {2500, 10000, 2500, 0, 0, 5000};
    const int capacity[] = {3000, 600, 3000, 0, 0, 300};
    for (int i = 0; i < 6; ++i) {
        int h = i + 1;
        const struct sensors_profile *p = &sensors_profiles[i];
        CHECK(p->type == types[i] && p->flags == flags[i] && p->fifo_max == capacity[i]);
        CHECK(p->min_delay_us == min_us[i] && p->max_delay_us == (flags[i] ? 0 : 500000));
        CHECK(sensors_batch(f.core, h, 0, 0) == 0);
        CHECK(state(&f, h).period_ns == min_us[i] * 1000);
        CHECK(sensors_batch(f.core, h, INT64_MAX, INT64_MAX) == 0);
        CHECK(state(&f, h).period_ns == (flags[i] ? INT64_MAX : 500 * MS));
        CHECK(sensors_batch(f.core, h, 13 * MS, 17 * MS) == 0);
        CHECK(sensors_batch(f.core, h, -1, 0) == -3);
        CHECK(sensors_batch(f.core, h, 1, -1) == -3);
        CHECK(state(&f, h).period_ns == 13 * MS && state(&f, h).latency_ns == 17 * MS);
    }
    int bad[] = {INT32_MIN, -1, 0, 7, INT32_MAX};
    for (size_t i = 0; i < sizeof(bad) / sizeof(*bad); ++i) {
        CHECK(sensors_batch(f.core, bad[i], 10 * MS, 0) == -3);
        CHECK(sensors_activate(f.core, bad[i], true) == -3);
        CHECK(sensors_flush(f.core, bad[i]) == -3);
    }
    CHECK(sensors_flush(f.core, 1) == -3);
    CHECK(sensors_changed(f.core, 1) == -3);
    CHECK(sensors_poll(f.core) == SENSORS_IDLE);
    empty(&l);
    finish(&f, &l);
}

static void one_shot_rejects_flush(void) {
    struct sensors_profile test_profiles[6];
    memcpy(test_profiles, sensors_profiles, sizeof(test_profiles));
    test_profiles[4].flags = SENSOR_ONE_SHOT | SENSOR_WAKE_UP;
    struct fixture f;
    struct link l = {0};
    create(&f, test_profiles);
    CHECK(connect_queues(&f, &l, 1, 16384) == 0);
    start(&f, 5, 0, 0);
    CHECK(sensors_flush(f.core, 5) == -3);
    CHECK(sensors_poll(f.core) == SENSORS_IDLE);
    CHECK(!f.acquires);
    empty(&l);
    finish(&f, &l);
}

static void rate_change_preserves_fifo(void) {
    struct fixture f;
    struct link l;
    setup(&f, &l, 8);
    start(&f, 1, 20 * MS, SEC);
    CHECK(sensors_poll(f.core) == 20 * MS);
    f.now = 20 * MS;
    CHECK(sensors_poll(f.core) == 40 * MS);
    CHECK(state(&f, 1).queued == 2);
    CHECK(sensors_batch(f.core, 1, 5 * MS, 28 * MS) == 0);
    CHECK(sensors_poll(f.core) == 25 * MS);
    f.now = 25 * MS;
    CHECK(sensors_poll(f.core) == 28 * MS);
    CHECK(state(&f, 1).queued == 3);
    CHECK(sensors_batch(f.core, 1, 5 * MS, SEC) == 0);
    empty(&l);
    f.now = 28 * MS;
    CHECK(sensors_poll(f.core) == 30 * MS);
    data(&l, 1, 0, 1);
    data(&l, 1, 20 * MS, 2);
    data(&l, 1, 25 * MS, 3);
    f.now = 30 * MS;
    sensors_poll(f.core);
    CHECK(sensors_batch(f.core, 1, 50 * MS, 0) == 0);
    CHECK(sensors_poll(f.core) == 80 * MS);
    data(&l, 1, 30 * MS, 4);
    CHECK(!state(&f, 1).dropped);
    empty(&l);
    finish(&f, &l);
}

static void ordered_flush_under_pressure(void) {
    struct fixture f;
    struct link l;
    setup(&f, &l, 1);
    start(&f, 3, 10 * MS, SEC);
    sensors_poll(f.core);
    f.now = 10 * MS;
    sensors_poll(f.core);
    CHECK(sensors_flush(f.core, 3) == 0);
    CHECK(sensors_flush(f.core, 3) == 0);
    empty(&l);  /* A Binder flush only inserts a boundary. */
    CHECK(sensors_poll(f.core) == 11 * MS);
    f.now = 20 * MS;
    sensors_poll(f.core);
    CHECK(state(&f, 3).queued == 2 && state(&f, 3).backpressure == 2);
    CHECK(sensors_flush(f.core, 3) == 0);
    data(&l, 3, 0, 1);
    sensors_poll(f.core);
    data(&l, 3, 10 * MS, 2);
    sensors_poll(f.core);
    complete(&l, 3);
    sensors_poll(f.core);
    complete(&l, 3);
    sensors_poll(f.core);
    data(&l, 3, 20 * MS, 3);
    sensors_poll(f.core);
    complete(&l, 3);
    CHECK(!state(&f, 3).dropped && !state(&f, 3).queued);
    CHECK(sensors_flush(f.core, 3) == 0);
    CHECK(sensors_flush(f.core, 3) == 0);
    sensors_poll(f.core);
    complete(&l, 3);
    sensors_poll(f.core);
    complete(&l, 3);
    sensors_poll(f.core);
    empty(&l);
    finish(&f, &l);
}

static void on_change_and_disable(void) {
    struct fixture f;
    struct link l;
    setup(&f, &l, 1);
    start(&f, 4, 30 * MS, SEC);
    CHECK(sensors_poll(f.core) == SENSORS_IDLE);
    data(&l, 4, 0, 1);
    CHECK(sensors_activate(f.core, 4, true) == 0);
    CHECK(sensors_poll(f.core) == SENSORS_IDLE);
    empty(&l);
    CHECK(sensors_changed(f.core, 4) == 0);
    CHECK(sensors_poll(f.core) == 30 * MS);
    CHECK(sensors_flush(f.core, 4) == 0);
    sensors_poll(f.core);
    complete(&l, 4);
    f.now = 30 * MS;
    sensors_poll(f.core);
    data(&l, 4, f.now, 2);
    CHECK(!f.acquires);
    CHECK(sensors_activate(f.core, 4, false) == 0);
    CHECK(sensors_flush(f.core, 4) == -3);
    start(&f, 1, 10 * MS, SEC);
    sensors_poll(f.core);
    CHECK(sensors_flush(f.core, 1) == 0);
    CHECK(sensors_activate(f.core, 1, false) == 0);
    CHECK(!state(&f, 1).queued && sensors_poll(f.core) == SENSORS_IDLE);
    CHECK(sensors_activate(f.core, 1, true) == 0);
    sensors_poll(f.core);
    CHECK(sensors_flush(f.core, 1) == 0);
    sensors_poll(f.core);
    data(&l, 1, f.now, 2);
    sensors_poll(f.core);
    complete(&l, 1);
    sensors_poll(f.core);
    empty(&l);
    finish(&f, &l);
}

static void zero_fifo_change_while_blocked(void) {
    struct fixture f;
    struct link l;
    setup(&f, &l, 1);
    start(&f, 4, 0, SEC);
    sensors_poll(f.core);
    f.now = MS;
    CHECK(sensors_changed(f.core, 4) == 0);
    CHECK(sensors_poll(f.core) == 2 * MS);
    CHECK(sensors_flush(f.core, 4) == 0);
    f.now = 2 * MS;
    CHECK(sensors_changed(f.core, 4) == 0);
    CHECK(sensors_poll(f.core) == 3 * MS);
    CHECK(state(&f, 4).pending && state(&f, 4).queued == 1);
    data(&l, 4, 0, 1);
    sensors_poll(f.core);
    data(&l, 4, MS, 2);
    sensors_poll(f.core);
    complete(&l, 4);
    CHECK(sensors_poll(f.core) == SENSORS_IDLE);
    data(&l, 4, 2 * MS, 3);
    CHECK(!state(&f, 4).dropped && !state(&f, 4).pending);
    finish(&f, &l);
}

static void exact_fifo_limits_and_drops(void) {
    for (int h = 1; h <= 6; ++h) {
        int cap = sensors_profiles[h - 1].fifo_max;
        if (!cap) continue;
        struct fixture f;
        struct link l;
        setup(&f, &l, 1);
        start(&f, h, 10 * MS, INT64_MAX);
        /* Occupy the sole FMQ slot so the FIFO cannot drain. */
        CHECK(sensors_flush(f.core, h) == 0);
        for (int i = 0; i < cap; ++i) {
            f.now = i * 10 * MS;
            sensors_poll(f.core);
        }
        struct sensors_state st = state(&f, h);
        CHECK(st.queued == (size_t)cap && st.backpressure == 1 && st.dropped == 0);
        CHECK(sensors_flush(f.core, h) == 0);
        f.now += 10 * MS;
        sensors_poll(f.core);
        CHECK(state(&f, h).dropped == 1 && state(&f, h).queued == (size_t)cap);
        complete(&l, h);
        for (int i = 0; i < cap; ++i) {
            sensors_poll(f.core);
            data(&l, h, i * 10 * MS, i + 1);
        }
        sensors_poll(f.core);
        complete(&l, h);
        CHECK(state(&f, h).queued == 0 && state(&f, h).dropped == 1);
        empty(&l);
        finish(&f, &l);
    }
}

static void deadlines_and_resume(void) {
    struct fixture f;
    struct link l;
    setup(&f, &l, 8);
    start(&f, 1, 10 * MS, 0);
    start(&f, 2, 25 * MS, 0);
    CHECK(sensors_poll(f.core) == 10 * MS);
    data(&l, 1, 0, 1);
    data(&l, 2, 0, 1);
    f.now = 13 * MS;
    CHECK(sensors_poll(f.core) == 20 * MS);
    data(&l, 1, f.now, 2);
    f.now = 24 * MS;
    CHECK(sensors_poll(f.core) == 25 * MS);
    data(&l, 1, f.now, 3);
    f.now = 25 * MS;
    CHECK(sensors_poll(f.core) == 30 * MS);
    data(&l, 2, f.now, 2);
    f.now = 8 * 3600 * SEC + 7 * MS;
    CHECK(sensors_poll(f.core) == f.now + 10 * MS);
    CHECK(state(&f, 1).resyncs == 1 && state(&f, 2).resyncs == 1);
    CHECK(state(&f, 2).next_sample_ns == f.now + 25 * MS);
    for (int i = 0; i < 100; ++i) CHECK(sensors_poll(f.core) == f.now + 10 * MS);
    CHECK(f.samples[1] == 4 && f.samples[2] == 3 && l.commits == 7);
    CHECK(!state(&f, 1).dropped && !state(&f, 2).dropped);
    f.now = INT64_MAX - 1;
    CHECK(sensors_poll(f.core) == SENSORS_IDLE);
    CHECK(f.samples[1] == 5 && f.samples[2] == 4);
    finish(&f, &l);
}

static void wake_ack_accounting(void) {
    struct fixture f;
    struct link l;
    setup(&f, &l, 8);
    start(&f, 5, 0, 0);
    CHECK(sensors_poll(f.core) == SEC);
    data(&l, 5, 0, 1);
    CHECK(f.held && f.acquires == 1 && sensors_get_stats(f.core).outstanding == 1);
    f.now = 50 * MS;
    CHECK(sensors_changed(f.core, 5) == 0);
    sensors_poll(f.core);
    data(&l, 5, f.now, 2);
    CHECK(sensors_flush(f.core, 5) == 0);
    sensors_poll(f.core);
    complete(&l, 5);
    CHECK(sensors_get_stats(f.core).outstanding == 3 && f.acquires == 1);
    ack(&l, -1);
    ack(&l, 0);
    ack(&l, 1);
    CHECK(sensors_poll(f.core) == f.now + SEC);
    struct sensors_stats stats = sensors_get_stats(f.core);
    CHECK(stats.invalid_acks == 2 && stats.outstanding == 2 && stats.wake_held);
    ack(&l, 2);
    CHECK(sensors_poll(f.core) == SENSORS_IDLE);
    CHECK(!f.held && f.releases == 1 && !sensors_get_stats(f.core).outstanding);
    ack(&l, INT32_MAX);
    CHECK(sensors_changed(f.core, 5) == 0);
    sensors_poll(f.core);
    CHECK(sensors_get_stats(f.core).outstanding == 1 && f.held);
    ack(&l, 100);
    sensors_poll(f.core);
    CHECK(!f.held && f.releases == 2 && sensors_get_stats(f.core).invalid_acks == 4);
    finish(&f, &l);
}

static void wake_timeout_and_rollback(void) {
    struct fixture f;
    struct link l;
    setup(&f, &l, 1);
    start(&f, 4, 0, 0);
    sensors_poll(f.core);
    start(&f, 5, 0, 0);
    f.fail_acquire = true;
    CHECK(sensors_poll(f.core) == MS);
    CHECK(!f.held && !f.releases && !sensors_get_stats(f.core).outstanding);
    f.fail_acquire = false;
    sensors_poll(f.core);
    CHECK(!f.held && f.releases == 1 && !sensors_get_stats(f.core).outstanding);
    data(&l, 4, 0, 1);
    CHECK(sensors_poll(f.core) == SEC);
    CHECK(f.held && f.acquires == 3);
    f.now = 800 * MS;
    CHECK(sensors_changed(f.core, 5) == 0);
    sensors_poll(f.core); /* blocked write cannot extend the old lease */
    struct sensors_stats stats = sensors_get_stats(f.core);
    CHECK(stats.wake_deadline_ns == SEC && stats.outstanding == 1 && f.held);
    data(&l, 5, 0, 1);
    CHECK(sensors_poll(f.core) == f.now + SEC);
    data(&l, 5, f.now, 2);
    CHECK(sensors_activate(f.core, 5, false) == 0);
    f.now = 1800 * MS - 1;
    ack(&l, 1);
    CHECK(sensors_poll(f.core) == f.now + 1);
    CHECK(f.held && sensors_get_stats(f.core).outstanding == 1);
    ++f.now;
    CHECK(sensors_poll(f.core) == SENSORS_IDLE);
    stats = sensors_get_stats(f.core);
    CHECK(!f.held && !stats.outstanding && stats.timeouts == 1 && f.releases == 2);
    sensors_poll(f.core);
    CHECK(f.releases == 2);
    finish(&f, &l);
}

static void reinitialize_and_unwind(void) {
    struct fixture f;
    struct link old, fresh = {0}, broken = {.fail_open = true};
    setup(&f, &old, 2);
    old.direct_channels = 2;
    start(&f, 5, 0, 0);
    start(&f, 1, 20 * MS, SEC);
    sensors_poll(f.core);
    CHECK(sensors_flush(f.core, 1) == 0);
    CHECK(sensors_changed(f.core, 5) == 0);
    ack(&old, 1);
    CHECK(state(&f, 1).queued && state(&f, 5).pending && f.held);
    CHECK(connect_queues(&f, &fresh, 1, 16384) == 0);
    CHECK(old.closes == 1 && old.direct_closes == 1 && !old.direct_channels);
    CHECK(!old.events.base && !old.acks.base && !old.events.length && !old.acks.ring.data);
    CHECK(fresh.events.length == 16384 && fresh.acks.length == 16384);
    CHECK(!f.held && f.releases == 1 && !sensors_get_stats(f.core).outstanding);
    CHECK(!state(&f, 1).active && !state(&f, 1).queued && !state(&f, 1).latency_ns);
    CHECK(!state(&f, 5).pending && !state(&f, 5).active);
    CHECK(sensors_poll(f.core) == SENSORS_IDLE);
    empty(&fresh);
    start(&f, 5, 0, 0);
    sensors_poll(f.core);
    sensors_poll(f.core);
    CHECK(f.held && sensors_get_stats(f.core).outstanding == 1);
    CHECK(old.commits == 1 && fresh.commits == 1);
    CHECK(connect_queues(&f, &broken, 1, 4096) == -3);
    CHECK(broken.opens == 1 && broken.closes == 1 && !broken.events.base);
    CHECK(fresh.closes == 1 && fresh.direct_closes == 1 && !f.held);
    CHECK(!sensors_get_stats(f.core).initialized);
    CHECK(sensors_activate(f.core, 1, true) == SENSORS_ILLEGAL_STATE);
    CHECK(sensors_poll(f.core) == SENSORS_IDLE);
    CHECK(connect_queues(&f, &fresh, 2, 4096) == 0);
    struct sensors_io io = transport(&fresh);
    struct sensors_fmq_desc e = descriptor(20, sizeof(struct sensors_event), 2);
    struct sensors_fmq_desc a = descriptor(21, 8, 2);
    CHECK(sensors_initialize(f.core, &io, &e, &a, 4096) == -3);
    CHECK(fresh.opens == 2 && fresh.closes == 2);
    a = descriptor(21, 4, 2);
    a.files[0].fd = e.files[0].fd;
    CHECK(sensors_initialize(f.core, &io, &e, &a, 4096) == -3);
    a.files[0].fd = 21;
    e.quantum = 4;
    CHECK(sensors_initialize(f.core, &io, &e, &a, 4096) == -3);
    CHECK(!sensors_get_stats(f.core).initialized && fresh.opens == 2);
    CHECK(connect_queues(&f, &fresh, 1, 4096) == 0);
    start(&f, 5, 0, 0);
    sensors_poll(f.core);
    CHECK(f.held);
    finish(&f, &fresh);
    CHECK(f.releases == 3);
}

static void page_sizes_and_grantors(void) {
    struct sensors_fmq_plan plan;
    struct sensors_fmq_desc d = descriptor(3, 104, 50);
    d.grantors[FMQ_DATA].offset += 8192;
    d.grantors[FMQ_FLAG].offset += 8192;
    d.files[0].bytes += 8192;
    CHECK(sensors_fmq_validate(&d, 104, 4096, &plan));
    struct sensors_mapping m = plan.region[FMQ_DATA];
    CHECK(m.offset == 8192 && m.length == 8192 && m.delta == 16 && m.extent == 5200);
    CHECK(sensors_fmq_validate(&d, 104, 16384, &plan));
    m = plan.region[FMQ_DATA];
    CHECK(!m.offset && m.length == 16384 && m.delta == 8208);
    d.fd_count = 2;
    d.files[1].fd = 7;
    d.files[1].bytes = 5200;
    d.grantors[FMQ_DATA].fd_index = 1;
    d.grantors[FMQ_DATA].offset = 0;
    CHECK(sensors_fmq_validate(&d, 104, 16384, &plan));
    CHECK(plan.region[FMQ_DATA].fd == 7 && !plan.region[FMQ_DATA].delta);

    const struct sensors_fmq_desc good = descriptor(3, 104, 50);
    CHECK(!sensors_fmq_validate(NULL, 104, 4096, &plan));
    CHECK(!sensors_fmq_validate(&good, 104, 4096, NULL));
    CHECK(!sensors_fmq_validate(&good, 104, 0, &plan));
    CHECK(!sensors_fmq_validate(&good, 104, 6000, &plan));
    CHECK(!sensors_fmq_validate(&good, 104, SIZE_MAX, &plan));
    CHECK(!sensors_fmq_validate(&good, 0, 4096, &plan));
#define REJECT(field, v) do { \
    d = good; d.field = (v); \
    CHECK(!sensors_fmq_validate(&d, 104, 16384, &plan)); \
    CHECK(!plan.quantum && !plan.region[FMQ_DATA].length); \
} while (0)
    REJECT(flags, 0);
    REJECT(flags, 2);
    REJECT(grantor_count, -1);
    REJECT(grantor_count, 3);
    REJECT(grantor_count, 5);
    REJECT(fd_count, 0);
    REJECT(fd_count, INT32_MAX);
    REJECT(files[0].fd, -1);
    REJECT(files[0].bytes, good.files[0].bytes - 1);
    REJECT(grantors[2].fd_index, -1);
    REJECT(grantors[3].fd_index, 1);
    REJECT(grantors[0].extent, 4);
    REJECT(grantors[1].extent, 16);
    REJECT(grantors[3].extent, 8);
    REJECT(grantors[2].extent, 0);
    REJECT(grantors[2].extent, -104);
    REJECT(grantors[2].extent, 103);
    REJECT(grantors[2].extent, 5199);
    REJECT(grantors[2].extent, INT64_MAX);
    REJECT(grantors[1].offset, 0);
    REJECT(grantors[3].offset, 24);
    REJECT(grantors[0].offset, -8);
    REJECT(grantors[2].offset, 17);
    REJECT(grantors[2].offset, INT32_MAX - 7);
    REJECT(quantum, 0);
    REJECT(quantum, 8);
    REJECT(quantum, -104);
#undef REJECT
    d = good;
    d.files[0].bytes = UINT64_MAX;
    d.grantors[2].extent = INT64_MAX / 104 * 104;
    CHECK(!sensors_fmq_validate(&d, 104, 4096, &plan));
}

static void ring_wrap_and_bad_cursors(void) {
    struct sensors_fmq_desc d = descriptor(4, 4, 3);
    struct sensors_fmq_plan plan;
    CHECK(sensors_fmq_validate(&d, 4, 16384, &plan));
    struct mapping m = {0};
    map_ring(&m, &plan);
    struct sensors_ring *q = &m.ring;
    int32_t out = 0;
    CHECK(!sensors_ring_read(q, &out, sizeof(out)));
    CHECK(!sensors_ring_write(q, &out, 8));
    for (int32_t n = 1; n <= 3; ++n) CHECK(sensors_ring_write(q, &n, 4));
    CHECK(!sensors_ring_write(q, &out, 4));
    CHECK(sensors_ring_read(q, &out, 4) && out == 1);
    int32_t val = 4;
    CHECK(sensors_ring_write(q, &val, 4));
    for (int i = 2; i <= 4; ++i) CHECK(sensors_ring_read(q, &out, 4) && out == i);
    atomic_store(q->write, 17);
    CHECK(!sensors_ring_write(q, &out, 4) && !sensors_ring_read(q, &out, 4));
    atomic_store(q->write, 12);
    CHECK(!sensors_ring_write(q, &out, 4) && !sensors_ring_read(q, &out, 4));
    atomic_store(q->write, 32);
    CHECK(!sensors_ring_write(q, &out, 4) && !sensors_ring_read(q, &out, 4));
    atomic_store(q->write, UINT64_MAX - 3);
    atomic_store(q->read, UINT64_MAX - 3);
    CHECK(!sensors_ring_write(q, &out, 4));
    unmap_ring(&m);
}

int main(void) {
    unsigned count = 0;
#define RUN(test) do { test(); ++count; puts("ok " #test); } while (0)
    RUN(profiles_and_batch_limits);
    RUN(one_shot_rejects_flush);
    RUN(rate_change_preserves_fifo);
    RUN(ordered_flush_under_pressure);
    RUN(on_change_and_disable);
    RUN(zero_fifo_change_while_blocked);
    RUN(exact_fifo_limits_and_drops);
    RUN(deadlines_and_resume);
    RUN(wake_ack_accounting);
    RUN(wake_timeout_and_rollback);
    RUN(reinitialize_and_unwind);
    RUN(page_sizes_and_grantors);
    RUN(ring_wrap_and_bad_cursors);
#undef RUN
    if (!count) return EXIT_FAILURE;
    printf("PASS %u\n", count);
    return EXIT_SUCCESS;
}
