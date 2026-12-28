#include "sensors_core.h"

#include <stdlib.h>

const struct sensors_profile sensors_profiles[SENSORS_COUNT] = {
    /* type, flags, minDelayUs, maxDelayUs, fifoMaxEventCount */
    {1, 0,  2500, 500000, 3000},
    {2, 0, 10000, 500000,  600},
    {4, 0,  2500, 500000, 3000},
    {5, SENSOR_ON_CHANGE, 0, 0, 0},
    {8, SENSOR_ON_CHANGE | SENSOR_WAKE_UP, 0, 0, 0},
    {9, 0,  5000, 500000,  300}
};

/* A counter at each FIFO boundary preserves arbitrarily repeated flushes
 * without taking data slots or moving a marker past later measurements. */
struct slot {
    int64_t timestamp;
    struct sensors_value value;
    uint64_t flush_after;
};

struct channel {
    struct sensors_profile profile;
    struct sensors_state state;
    struct slot *fifo;
    size_t head, capacity;
    uint64_t flush_before;
    int64_t report_at, last_sample;
    bool draining;
};

struct sensors_core {
    struct sensors_ops ops;
    struct sensors_io io;
    struct sensors_stats stats;
    struct channel channels[SENSORS_COUNT];
    size_t first, ack_limit;
};

static int64_t earlier(int64_t a, int64_t b) { return a < b ? a : b; }

static int64_t after(int64_t t, int64_t dt) {
    return t > INT64_MAX - dt ? INT64_MAX : t + dt;
}

static int mode(const struct channel *s) { return s->profile.flags & SENSOR_MODE_MASK; }

static void discard(struct channel *s) {
    s->head = s->state.queued = 0;
    s->state.active = s->state.pending = s->draining = false;
    s->state.next_sample_ns = s->report_at = SENSORS_IDLE;
    s->last_sample = -1;
    s->flush_before = 0;
}

static void release_wake(struct sensors_core *c) {
    if (c->stats.wake_held) c->ops.release(c->ops.ctx, SENSORS_WAKE_NAME);
    c->stats.wake_held = false;
    c->stats.outstanding = 0;
    c->stats.wake_deadline_ns = SENSORS_IDLE;
}

static void reset(struct sensors_core *c) {
    release_wake(c);
    if (c->stats.initialized) {
        c->io.close_direct(c->io.ctx);
        c->io.close(c->io.ctx);
    }
    c->io = (struct sensors_io){0};
    c->stats = (struct sensors_stats){.wake_deadline_ns = SENSORS_IDLE};
    c->first = c->ack_limit = 0;
    for (size_t i = 0; i < SENSORS_COUNT; ++i) {
        struct channel *s = &c->channels[i];
        s->state = (struct sensors_state){0};
        if (mode(s) == 0) s->state.period_ns = s->profile.min_delay_us * INT64_C(1000);
        discard(s);
    }
}

struct sensors_core *sensors_create(const struct sensors_ops *ops,
                                    const struct sensors_profile profiles[SENSORS_COUNT]) {
    if (!ops || !profiles || !ops->lock || !ops->unlock || !ops->now_ns ||
        !ops->sample || !ops->acquire || !ops->release ||
        !ops->event_size || ops->event_size > INT32_MAX) return NULL;
    struct sensors_core *c = calloc(1, sizeof(*c));
    if (!c) return NULL;
    c->ops = *ops;
    for (size_t i = 0; i < SENSORS_COUNT; ++i) {
        struct channel *s = &c->channels[i];
        s->profile = profiles[i];
        const struct sensors_profile *p = &s->profile;
        if (p->fifo_max < 0 || (mode(s) == 0 &&
            (p->min_delay_us <= 0 || p->max_delay_us < p->min_delay_us))) goto fail;
        /* Zero FIFO means no batching. Keep only the uncommitted FMQ write. */
        s->capacity = p->fifo_max ? (size_t)p->fifo_max : 1;
        s->fifo = calloc(s->capacity, sizeof(*s->fifo));
        if (!s->fifo) goto fail;
    }
    reset(c);
    return c;
fail:
    sensors_destroy(c);
    return NULL;
}

void sensors_destroy(struct sensors_core *c) {
    if (!c) return;
    c->ops.lock(c->ops.ctx);
    reset(c);
    c->ops.unlock(c->ops.ctx);
    for (size_t i = 0; i < SENSORS_COUNT; ++i) free(c->channels[i].fifo);
    free(c);
}

int sensors_initialize(struct sensors_core *c, const struct sensors_io *io,
                       const struct sensors_fmq_desc *events,
                       const struct sensors_fmq_desc *acks, size_t page_size) {
    if (!c) return SENSORS_ILLEGAL_ARGUMENT;
    c->ops.lock(c->ops.ctx);
    reset(c);
    int result = SENSORS_ILLEGAL_ARGUMENT;
    struct sensors_fmq_plan e, a;
    if (io && io->open && io->close && io->close_direct && io->try_write && io->try_ack &&
        sensors_fmq_validate(events, c->ops.event_size, page_size, &e) &&
        sensors_fmq_validate(acks, sizeof(int32_t), page_size, &a) &&
        sensors_fmq_disjoint(&e, &a)) {
        if (io->open(io->ctx, &e, &a)) {
            c->io = *io;
            c->ack_limit = a.region[FMQ_DATA].extent / a.quantum;
            c->stats.initialized = true;
            result = SENSORS_OK;
        } else {
            io->close(io->ctx);
        }
    }
    c->ops.unlock(c->ops.ctx);
    return result;
}

static int enter(struct sensors_core *c, int32_t h, struct channel **s) {
    if (!c || h < 1 || h > SENSORS_COUNT) return SENSORS_ILLEGAL_ARGUMENT;
    c->ops.lock(c->ops.ctx);
    if (!c->stats.initialized) {
        c->ops.unlock(c->ops.ctx);
        return SENSORS_ILLEGAL_STATE;
    }
    *s = &c->channels[h - 1];
    return SENSORS_OK;
}

static int leave(struct sensors_core *c, int result) {
    c->ops.unlock(c->ops.ctx);
    return result;
}

int sensors_batch(struct sensors_core *c, int32_t h, int64_t period, int64_t latency) {
    struct channel *s;
    int err = enter(c, h, &s);
    if (err) return err;
    if (period < 0 || latency < 0) return leave(c, SENSORS_ILLEGAL_ARGUMENT);
    if (mode(s) == 0) {
        int64_t min = s->profile.min_delay_us * INT64_C(1000);
        int64_t max = s->profile.max_delay_us * INT64_C(1000);
        period = period < min ? min : earlier(period, max);
    }
    if (s->state.period_ns != period && s->last_sample >= 0)
        s->state.next_sample_ns = after(s->last_sample, period);
    s->state.period_ns = period;
    s->state.latency_ns = latency;
    if (s->state.queued) {
        /* Never extend the deadline already promised to the oldest sample. */
        s->report_at = earlier(s->report_at, after(s->fifo[s->head].timestamp, latency));
    }
    return leave(c, SENSORS_OK);
}

int sensors_activate(struct sensors_core *c, int32_t h, bool enabled) {
    struct channel *s;
    int err = enter(c, h, &s);
    if (err) return err;
    if (!enabled) {
        discard(s);
    } else if (!s->state.active) {
        s->state.active = true;
        s->state.pending = mode(s) == SENSOR_ON_CHANGE;
        s->state.next_sample_ns = c->ops.now_ns(c->ops.ctx);
    }
    return leave(c, SENSORS_OK);
}

int sensors_changed(struct sensors_core *c, int32_t h) {
    struct channel *s;
    int err = enter(c, h, &s);
    if (err) return err;
    if (!s->state.active || mode(s) != SENSOR_ON_CHANGE)
        return leave(c, SENSORS_ILLEGAL_ARGUMENT);
    s->state.pending = true;
    return leave(c, SENSORS_OK);
}

int sensors_flush(struct sensors_core *c, int32_t h) {
    struct channel *s;
    int err = enter(c, h, &s);
    if (err) return err;
    if (!s->state.active || mode(s) == SENSOR_ONE_SHOT)
        return leave(c, SENSORS_ILLEGAL_ARGUMENT);
    size_t n = s->state.queued;
    uint64_t *markers = n ? &s->fifo[(s->head + n - 1) % s->capacity].flush_after
                          : &s->flush_before;
    if (*markers == UINT64_MAX) return leave(c, SENSORS_ILLEGAL_STATE);
    ++*markers;
    s->draining = true;
    return leave(c, SENSORS_OK);
}

static void consume_acks(struct sensors_core *c, int64_t now) {
    int32_t count;
    /* Bound one pass even if the producer constantly refills the ring. */
    for (size_t i = 0; i < c->ack_limit && c->io.try_ack(c->io.ctx, &count); ++i) {
        if (count <= 0) {
            ++c->stats.invalid_acks;
            continue;
        }
        if ((uint64_t)count > c->stats.outstanding) ++c->stats.invalid_acks;
        if ((uint64_t)count >= c->stats.outstanding) release_wake(c);
        else c->stats.outstanding -= (uint64_t)count;
    }
    if (c->stats.wake_held && now >= c->stats.wake_deadline_ns) {
        ++c->stats.timeouts;
        release_wake(c);
    }
}

static bool publish(struct sensors_core *c, const struct sensors_event *e, bool wake) {
    if (!wake) return c->io.try_write(c->io.ctx, e);
    if (c->stats.outstanding == UINT64_MAX) return false;
    if (!c->stats.wake_held) {
        if (!c->ops.acquire(c->ops.ctx, SENSORS_WAKE_NAME)) return false;
        c->stats.wake_held = true;
    }
    ++c->stats.outstanding;  /* Must precede the FMQ release-store. */
    if (!c->io.try_write(c->io.ctx, e)) {
        if (--c->stats.outstanding == 0) release_wake(c);
        return false;
    }
    c->stats.wake_deadline_ns = after(c->ops.now_ns(c->ops.ctx), SENSORS_WAKE_TIMEOUT_NS);
    return true;
}

static bool drain(struct sensors_core *c, struct channel *s, int32_t h, int64_t now) {
    if (!s->draining && now < s->report_at) return true;
    s->draining = true;
    while (s->flush_before || s->state.queued) {
        struct slot *head = &s->fifo[s->head];
        struct sensors_event e = {.handle = h};
        if (s->flush_before) {
            /* A later sample may already be waiting behind this marker. */
            e.timestamp_ns = s->state.queued ? head->timestamp : now;
            e.type = SENSOR_META_DATA;
            e.tag = SENSOR_META;
            e.what = META_DATA_FLUSH_COMPLETE;
        } else {
            e.timestamp_ns = head->timestamp;
            e.type = s->profile.type;
            e.tag = mode(s) == SENSOR_ON_CHANGE ? SENSOR_SCALAR : SENSOR_VEC3;
            e.value = head->value;
        }
        if (!publish(c, &e, (s->profile.flags & SENSOR_WAKE_UP) != 0)) {
            ++s->state.backpressure;
            return false;
        }
        if (s->flush_before) {
            --s->flush_before;
        } else {
            s->flush_before = head->flush_after;
            s->head = (s->head + 1) % s->capacity;
            --s->state.queued;
        }
    }
    s->draining = false;
    s->report_at = SENSORS_IDLE;
    return true;
}

static bool sampling(const struct channel *s) {
    return mode(s) == 0 || s->state.pending;
}

static void sample_once(struct sensors_core *c, struct channel *s, int32_t h, int64_t now) {
    struct sensors_state *st = &s->state;
    int64_t late = now - st->next_sample_ns;
    if (mode(s) == SENSOR_ON_CHANGE) {
        st->pending = false;
        st->next_sample_ns = after(now, st->period_ns);
    } else if (late >= INT64_C(1000000000)) {
        /* Host resume: sample only the current instant and establish a new phase. */
        ++st->resyncs;
        st->next_sample_ns = after(now, st->period_ns);
    } else {
        /* Preserve the absolute phase across ordinary late wakes, skipping missed ticks. */
        st->next_sample_ns = after(now, st->period_ns - late % st->period_ns);
    }
    s->last_sample = now;
    if (st->queued == s->capacity) {
        ++st->dropped;
        return;
    }
    size_t tail = (s->head + st->queued) % s->capacity;
    s->fifo[tail] = (struct slot){.timestamp = now, .value = c->ops.sample(c->ops.ctx, h)};
    if (!st->queued) s->report_at = after(now, st->latency_ns);
    if (++st->queued == s->capacity) s->draining = true;
}

int64_t sensors_poll(struct sensors_core *c) {
    if (!c) return SENSORS_IDLE;
    c->ops.lock(c->ops.ctx);
    if (!c->stats.initialized) {
        c->ops.unlock(c->ops.ctx);
        return SENSORS_IDLE;
    }
    int64_t now = c->ops.now_ns(c->ops.ctx);
    consume_acks(c, now);
    int64_t next = SENSORS_IDLE;
    for (size_t j = 0; j < SENSORS_COUNT; ++j) {
        size_t i = (c->first + j) % SENSORS_COUNT;
        struct channel *s = &c->channels[i];
        if (!s->state.active) continue;
        int32_t h = (int32_t)i + 1;
        bool ready = drain(c, s, h, now);
        /* With no batching FIFO, retain a change notification until the
         * previous scalar is committed. Only continuous sampling can overrun. */
        bool can_sample = ready || mode(s) == 0;
        if (can_sample && sampling(s) && s->state.next_sample_ns != SENSORS_IDLE &&
            now >= s->state.next_sample_ns) {
            sample_once(c, s, h, now);
            if (ready) ready = drain(c, s, h, now);
        }
        if (can_sample && sampling(s)) next = earlier(next, s->state.next_sample_ns);
        /* A full FMQ can also wake us earlier via EVENTS_READ. */
        next = earlier(next, ready ? s->report_at : after(now, INT64_C(1000000)));
    }
    c->first = (c->first + 1) % SENSORS_COUNT;
    next = earlier(next, c->stats.wake_deadline_ns);
    c->ops.unlock(c->ops.ctx);
    return next;
}

int sensors_get_state(struct sensors_core *c, int32_t h, struct sensors_state *out) {
    if (!out) return SENSORS_ILLEGAL_ARGUMENT;
    struct channel *s;
    int err = enter(c, h, &s);
    if (err) return err;
    *out = s->state;
    return leave(c, SENSORS_OK);
}

struct sensors_stats sensors_get_stats(struct sensors_core *c) {
    c->ops.lock(c->ops.ctx);
    struct sensors_stats stats = c->stats;
    c->ops.unlock(c->ops.ctx);
    return stats;
}
