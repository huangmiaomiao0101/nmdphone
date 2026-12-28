#ifndef REDROID_HEALTH_H
#define REDROID_HEALTH_H

#include <stdbool.h>
#include <stdint.h>

/* Binder exception codes are negative. Positive codes are IHealth errors. */
enum health_result {
    HEALTH_OK = 0, HEALTH_EX_ILLEGAL_ARGUMENT = -3,
    HEALTH_EX_UNSUPPORTED_OPERATION = -7,
    HEALTH_STATUS_UNKNOWN = 2, HEALTH_STATUS_CALLBACK_DIED = 4
};

enum battery_status {
    BATTERY_UNKNOWN = 1, BATTERY_CHARGING = 2, BATTERY_DISCHARGING = 3,
    BATTERY_NOT_CHARGING = 4, BATTERY_FULL = 5
};

enum battery_health {
    BATTERY_HEALTH_UNKNOWN = 1, BATTERY_GOOD = 2, BATTERY_OVERHEAT = 3,
    BATTERY_DEAD = 4, BATTERY_OVER_VOLTAGE = 5, BATTERY_UNSPECIFIED_FAILURE = 6,
    BATTERY_COLD = 7, BATTERY_FAIR = 8, BATTERY_NOT_AVAILABLE = 11,
    BATTERY_INCONSISTENT = 12
};

enum health_field {
    H_CAPACITY = 1u << 0, H_CHARGE_COUNTER = 1u << 1, H_CURRENT_NOW = 1u << 2,
    H_VOLTAGE = 1u << 3, H_TEMPERATURE = 1u << 4, H_STATUS = 1u << 5,
    H_HEALTH = 1u << 6, H_CHARGER_ONLINE = 1u << 7,
    H_ALL = (1u << 8) - 1
};

/* Only present fields may be consumed. The observation time is mandatory. */
struct health_sample {
    int64_t timestamp_ns;
    uint32_t present;
    int32_t capacity, charge_counter_uah, current_now_ua, voltage_mv, temperature_deci_c;
    enum battery_status status;
    enum battery_health health;
    bool charger_online; /* any of AC, USB, wireless, dock */
};

enum health_result health_read(const struct health_sample *s, enum health_field field,
                               int32_t *value);
enum health_result health_validate(const struct health_sample *s);
/* previous is NULL for the first tick. Reject stale samples and reversed
 * capacity/counter trends in an uninterrupted charging/discharging interval. */
enum health_result health_check_period(const struct health_sample *previous,
                                       const struct health_sample *next);

/* M0 capability rows, subject battery, clock_domain MONOTONIC. A non-null
 * reason implies a JSON null value; the numeric union is then unused. */
enum { HEALTH_M0_COUNT = 8 };
struct health_metric {
    const char *key, *unit, *status, *reason;
    int64_t ts_ns;
    bool is_bool;
    union { int32_t number; bool flag; } value;
};
enum health_result health_m0(const struct health_sample *s, const bool *updates_stopped,
                             struct health_metric out[HEALTH_M0_COUNT]);

/* Zero-initialize one state per source. Calls are serialized. A callback may
 * unregister itself or a peer. Returning false reports a dead client. */
typedef bool (*health_callback)(void *ctx, const struct health_sample *sample);
struct health_listener {
    health_callback fn;
    void *ctx;
};
enum { HEALTH_MAX_LISTENERS = 8 };
struct health_state {
    struct health_sample latest;
    bool ready, notifying;
    struct health_listener listeners[HEALTH_MAX_LISTENERS];
};

enum health_result health_register(struct health_state *state, health_callback fn, void *ctx);
enum health_result health_unregister(struct health_state *state, health_callback fn, void *ctx);
enum health_result health_publish(struct health_state *state, const struct health_sample *next);
enum health_result health_update(struct health_state *state);

#endif
