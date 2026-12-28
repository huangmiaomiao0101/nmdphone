#include "health.h"
#include <stddef.h>

enum health_result health_read(const struct health_sample *s, enum health_field field,
                               int32_t *value) {
    if (!s || !value)
        return HEALTH_EX_ILLEGAL_ARGUMENT;
    if (!(s->present & field))
        return HEALTH_EX_UNSUPPORTED_OPERATION;
    switch (field) {
    case H_CAPACITY:       *value = s->capacity; break;
    case H_CHARGE_COUNTER: *value = s->charge_counter_uah; break;
    case H_CURRENT_NOW:    *value = s->current_now_ua; break;
    case H_VOLTAGE:        *value = s->voltage_mv; break;
    case H_TEMPERATURE:    *value = s->temperature_deci_c; break;
    case H_STATUS:         *value = s->status; break;
    case H_HEALTH:         *value = s->health; break;
    case H_CHARGER_ONLINE: *value = s->charger_online; break;
    default: return HEALTH_EX_UNSUPPORTED_OPERATION;
    }
    return HEALTH_OK;
}

static bool valid_current(enum battery_status status, int32_t ua) {
    switch (status) {
    case BATTERY_UNKNOWN:      return ua == 0;
    case BATTERY_CHARGING:     return ua > 0;
    case BATTERY_DISCHARGING:  return ua < 0;
    case BATTERY_NOT_CHARGING: return ua <= 0;
    case BATTERY_FULL:         return true; /* load may fluctuate at full charge */
    default:                   return false;
    }
}

enum health_result health_validate(const struct health_sample *s) {
    if (!s || s->timestamp_ns < 0 || (s->present & ~H_ALL))
        return HEALTH_EX_ILLEGAL_ARGUMENT;
    const uint32_t p = s->present;
    if (!p)
        return HEALTH_EX_UNSUPPORTED_OPERATION;
    if (((p & H_CAPACITY) && (s->capacity < 0 || s->capacity > 100)) ||
        ((p & H_CHARGE_COUNTER) && s->charge_counter_uah < 0) ||
        ((p & H_CURRENT_NOW) && s->current_now_ua == INT32_MIN) ||
        ((p & H_VOLTAGE) && s->voltage_mv <= 0) ||
        ((p & H_TEMPERATURE) && s->temperature_deci_c < -2731))
        return HEALTH_EX_ILLEGAL_ARGUMENT;
    if ((p & H_HEALTH) &&
        !(s->health >= BATTERY_HEALTH_UNKNOWN && s->health <= BATTERY_FAIR) &&
        s->health != BATTERY_NOT_AVAILABLE && s->health != BATTERY_INCONSISTENT)
        return HEALTH_EX_ILLEGAL_ARGUMENT;
    if (p & H_STATUS) {
        if ((p & H_CURRENT_NOW) ? !valid_current(s->status, s->current_now_ua)
                                : (s->status < BATTERY_UNKNOWN || s->status > BATTERY_FULL))
            return HEALTH_EX_ILLEGAL_ARGUMENT;
        if ((p & H_CHARGER_ONLINE) && s->status != BATTERY_UNKNOWN &&
            s->charger_online != (s->status != BATTERY_DISCHARGING))
            return HEALTH_EX_ILLEGAL_ARGUMENT;
    }
    return HEALTH_OK;
}

enum health_result health_check_period(const struct health_sample *previous,
                                       const struct health_sample *next) {
    enum health_result result = health_validate(next);
    if (result != HEALTH_OK || !previous)
        return result;
    if (health_validate(previous) != HEALTH_OK || next->timestamp_ns <= previous->timestamp_ns)
        return HEALTH_EX_ILLEGAL_ARGUMENT;
    const uint32_t shared = previous->present & next->present;
    if (!(shared & H_STATUS) || previous->status != next->status ||
        (next->status != BATTERY_CHARGING && next->status != BATTERY_DISCHARGING))
        return HEALTH_OK;
    const struct health_sample *low = next->status == BATTERY_CHARGING ? previous : next;
    const struct health_sample *high = low == next ? previous : next;
    if (((shared & H_CAPACITY) && low->capacity > high->capacity) ||
        ((shared & H_CHARGE_COUNTER) && low->charge_counter_uah > high->charge_counter_uah))
        return HEALTH_EX_ILLEGAL_ARGUMENT;
    return HEALTH_OK;
}

enum health_result health_register(struct health_state *state, health_callback fn, void *ctx) {
    if (!state || !fn)
        return HEALTH_EX_ILLEGAL_ARGUMENT;
    if (state->notifying)
        return HEALTH_STATUS_UNKNOWN;
    struct health_listener *slot = NULL;
    for (size_t i = 0; i < HEALTH_MAX_LISTENERS; i++) {
        struct health_listener *item = &state->listeners[i];
        if (item->fn == fn && item->ctx == ctx)
            return HEALTH_OK;
        if (!item->fn && !slot)
            slot = item;
    }
    if (!slot)
        return HEALTH_STATUS_UNKNOWN;
    *slot = (struct health_listener){fn, ctx};
    return HEALTH_OK;
}

enum health_result health_unregister(struct health_state *state, health_callback fn, void *ctx) {
    if (state && fn) {
        for (size_t i = 0; i < HEALTH_MAX_LISTENERS; i++) {
            struct health_listener *item = &state->listeners[i];
            if (item->fn == fn && item->ctx == ctx) {
                *item = (struct health_listener){0};
                return HEALTH_OK;
            }
        }
    }
    return HEALTH_EX_ILLEGAL_ARGUMENT;
}

enum health_result health_update(struct health_state *state) {
    if (!state)
        return HEALTH_EX_ILLEGAL_ARGUMENT;
    if (!state->ready || state->notifying)
        return HEALTH_STATUS_UNKNOWN;
    state->notifying = true;
    enum health_result result = HEALTH_OK;
    for (size_t i = 0; i < HEALTH_MAX_LISTENERS; i++) {
        struct health_listener *item = &state->listeners[i];
        if (item->fn && !item->fn(item->ctx, &state->latest)) {
            *item = (struct health_listener){0};
            result = HEALTH_STATUS_CALLBACK_DIED;
        }
    }
    state->notifying = false;
    return result;
}

enum health_result health_publish(struct health_state *state, const struct health_sample *next) {
    if (!state)
        return HEALTH_EX_ILLEGAL_ARGUMENT;
    if (state->notifying)
        return HEALTH_STATUS_UNKNOWN;
    enum health_result result = health_check_period(state->ready ? &state->latest : NULL, next);
    if (result != HEALTH_OK)
        return result;
    state->latest = *next;
    state->ready = true;
    return health_update(state);
}

enum health_result health_m0(const struct health_sample *s, const bool *updates_stopped,
                             struct health_metric out[HEALTH_M0_COUNT]) {
    static const struct {
        enum health_field field;
        const char *key, *unit;
    } fields[] = {
        {H_CAPACITY, "battery.level_pct", "%"},
        {H_HEALTH, "battery.health", NULL},
        {H_STATUS, "battery.status", NULL},
        {H_CHARGE_COUNTER, "battery.charge_counter_uah", "uAh"},
        {H_CURRENT_NOW, "battery.current_ua", "uA"},
        {H_VOLTAGE, "battery.voltage_mv", "mV"},
        {H_TEMPERATURE, "battery.temp_decic", "deciC"}
    };
    _Static_assert(sizeof(fields) / sizeof(fields[0]) + 1 == HEALTH_M0_COUNT, "M0 keys");
    if (!out)
        return HEALTH_EX_ILLEGAL_ARGUMENT;
    enum health_result result = health_validate(s);
    if (result != HEALTH_OK)
        return result;
    for (size_t i = 0; i < HEALTH_M0_COUNT - 1; ++i) {
        out[i] = (struct health_metric){.key = fields[i].key, .unit = fields[i].unit,
                                      .ts_ns = s->timestamp_ns, .status = "PASS"};
        if (health_read(s, fields[i].field, &out[i].value.number) != HEALTH_OK) {
            out[i].status = "UNSUPPORTED";
            out[i].reason = "EX_UNSUPPORTED_OPERATION";
        }
    }
    out[HEALTH_M0_COUNT - 1] = (struct health_metric){
        .key = "battery.updates_stopped", .is_bool = true, .ts_ns = s->timestamp_ns,
        .status = updates_stopped ? "PASS" : "UNKNOWN",
        .reason = updates_stopped ? NULL : "missing BatteryService evidence",
        .value.flag = updates_stopped && *updates_stopped
    };
    return HEALTH_OK;
}
