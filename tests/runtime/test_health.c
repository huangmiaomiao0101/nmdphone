#include "health.h"
#include "test.h"
#include <string.h>

static const struct health_sample base = {
    .timestamp_ns = 1000, .present = H_ALL, .capacity = 50, .charge_counter_uah = 1500000,
    .current_now_ua = -120000, .voltage_mv = 3900, .temperature_deci_c = 265,
    .status = BATTERY_DISCHARGING, .health = BATTERY_GOOD, .charger_online = false
};

static void ranges(void) {
    struct health_sample s = base;
    assert(health_validate(&s) == HEALTH_OK);
    s.capacity = 0;
    s.charge_counter_uah = 0;
    s.temperature_deci_c = -125;
    assert(health_validate(&s) == HEALTH_OK);
    s.capacity = 100;
    assert(health_validate(&s) == HEALTH_OK);
#define BAD(member, x) do { s = base; s.member = (x); \
    assert(health_validate(&s) == HEALTH_EX_ILLEGAL_ARGUMENT); } while (0)
    BAD(capacity, -1);
    BAD(capacity, 101);
    BAD(charge_counter_uah, -1);
    BAD(current_now_ua, INT32_MIN);
    BAD(voltage_mv, 0);
    BAD(temperature_deci_c, -2732);
    BAD(timestamp_ns, -1);
    BAD(status, 0);
    BAD(status, 6);
    BAD(present, H_ALL + 1);
#undef BAD
    for (int i = 0; i <= 13; ++i) {
        s = base;
        s.health = (enum battery_health)i;
        bool valid = (i >= 1 && i <= 8) || i == 11 || i == 12;
        assert((health_validate(&s) == HEALTH_OK) == valid);
    }
    assert(BATTERY_HEALTH_UNKNOWN == 1 && BATTERY_GOOD == 2 && BATTERY_FAIR == 8 &&
           BATTERY_NOT_AVAILABLE == 11 && BATTERY_INCONSISTENT == 12);
}

static void current_and_charger(void) {
    const struct {
        enum battery_status status;
        bool online;
        int current;
        bool valid;
    } cases[] = {
        {BATTERY_CHARGING, true, 1, true}, {BATTERY_CHARGING, true, 0, false},
        {BATTERY_CHARGING, true, -1, false}, {BATTERY_CHARGING, false, 1, false},
        {BATTERY_DISCHARGING, false, -1, true}, {BATTERY_DISCHARGING, false, 0, false},
        {BATTERY_DISCHARGING, false, 1, false}, {BATTERY_DISCHARGING, true, -1, false},
        {BATTERY_NOT_CHARGING, true, -1, true}, {BATTERY_NOT_CHARGING, true, 0, true},
        {BATTERY_NOT_CHARGING, true, 1, false}, {BATTERY_NOT_CHARGING, false, 0, false},
        {BATTERY_FULL, true, -1, true}, {BATTERY_FULL, true, 1, true},
        {BATTERY_FULL, false, 0, false}, {BATTERY_UNKNOWN, false, 0, true},
        {BATTERY_UNKNOWN, true, 0, true}, {BATTERY_UNKNOWN, false, 1, false}
    };
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; ++i) {
        struct health_sample s = base;
        s.status = cases[i].status;
        s.charger_online = cases[i].online;
        s.current_now_ua = cases[i].current;
        assert((health_validate(&s) == HEALTH_OK) == cases[i].valid);
    }
}

static void unsupported(void) {
    struct health_sample s = base;
    const int32_t expected[] = {50, 1500000, -120000, 3900, 265, 3, 2, 0};
    for (size_t i = 0; i < sizeof expected / sizeof expected[0]; ++i) {
        enum health_field f = (enum health_field)(1u << i);
        int32_t out = 999;
        s.present = H_ALL & ~f;
        assert(health_validate(&s) == HEALTH_OK);
        assert(health_read(&s, f, &out) == HEALTH_EX_UNSUPPORTED_OPERATION && out == 999);
        assert(health_read(&base, f, &out) == HEALTH_OK && out == expected[i]);
    }
    s.present = 0;
    int32_t value = 10;
    assert(health_validate(&s) == HEALTH_EX_UNSUPPORTED_OPERATION);
    s.present = H_STATUS;
    s.status = (enum battery_status)0;
    assert(health_validate(&s) == HEALTH_EX_ILLEGAL_ARGUMENT);
    s.status = (enum battery_status)6;
    assert(health_validate(&s) == HEALTH_EX_ILLEGAL_ARGUMENT);
    assert(health_read(&base, (enum health_field)256, &value) == -7 && value == 10);
    assert(health_read(&base, H_HEALTH | H_STATUS, &value) == -7 && value == 10);
    assert(health_read(NULL, H_HEALTH, &value) == HEALTH_EX_ILLEGAL_ARGUMENT);
    assert(health_read(&base, H_HEALTH, NULL) == HEALTH_EX_ILLEGAL_ARGUMENT);
}

static void periods(void) {
    struct health_sample s = base;
    assert(health_check_period(NULL, &s) == HEALTH_OK);
    assert(health_check_period(&base, &s) == HEALTH_EX_ILLEGAL_ARGUMENT);
    s.timestamp_ns--;
    assert(health_check_period(&base, &s) == HEALTH_EX_ILLEGAL_ARGUMENT);
    s.timestamp_ns += 2;
    assert(health_check_period(&base, &s) == HEALTH_OK);
    s.capacity++;
    assert(health_check_period(&base, &s) == HEALTH_EX_ILLEGAL_ARGUMENT);
    s.capacity--;
    s.charge_counter_uah++;
    assert(health_check_period(&base, &s) == HEALTH_EX_ILLEGAL_ARGUMENT);
    s.present &= ~H_CHARGE_COUNTER;
    assert(health_check_period(&base, &s) == HEALTH_OK);
    s.status = BATTERY_CHARGING;
    s.charger_online = true;
    s.current_now_ua = 80000;
    assert(health_check_period(&base, &s) == HEALTH_OK);
    struct health_sample later = s;
    later.timestamp_ns = INT64_MAX;
    later.capacity--;
    assert(health_check_period(&s, &later) == HEALTH_EX_ILLEGAL_ARGUMENT);
    later.present &= ~H_CAPACITY;
    assert(health_check_period(&s, &later) == HEALTH_OK);
    later.present &= ~H_STATUS;
    assert(health_check_period(&s, &later) == HEALTH_OK);
    s.status = later.status = BATTERY_FULL;
    later.present |= H_STATUS;
    assert(health_check_period(&s, &later) == HEALTH_OK);
    s.timestamp_ns = -1;
    assert(health_check_period(&s, &later) == HEALTH_EX_ILLEGAL_ARGUMENT);
}

struct client {
    struct health_state *state;
    int calls;
    bool dead, cancel;
    int64_t timestamp;
};

static bool notify(void *ctx, const struct health_sample *s) {
    struct client *c = ctx;
    c->calls++;
    c->timestamp = s->timestamp_ns;
    assert(health_update(c->state) == HEALTH_STATUS_UNKNOWN);
    assert(health_publish(c->state, s) == HEALTH_STATUS_UNKNOWN);
    assert(health_register(c->state, notify, ctx) == HEALTH_STATUS_UNKNOWN);
    if (c->cancel)
        assert(health_unregister(c->state, notify, ctx) == HEALTH_OK);
    return !c->dead;
}

static void callbacks(void) {
    struct health_state state = {0};
    struct client a = {.state = &state}, b = {.state = &state};
    struct health_sample s = base;
    assert(health_update(&state) == HEALTH_STATUS_UNKNOWN);
    assert(health_register(&state, notify, &a) == HEALTH_OK);
    assert(health_register(&state, notify, &a) == HEALTH_OK);
    assert(health_register(&state, notify, &b) == HEALTH_OK);
    assert(health_publish(&state, &s) == HEALTH_OK);
    assert(a.calls == 1 && b.calls == 1 && a.timestamp == b.timestamp);
    s.capacity = 111;
    s.timestamp_ns++;
    assert(health_publish(&state, &s) == HEALTH_EX_ILLEGAL_ARGUMENT);
    assert(state.latest.capacity == 50 && state.latest.timestamp_ns == base.timestamp_ns);
    assert(a.calls == 1 && b.calls == 1);
    assert(health_unregister(&state, notify, &a) == HEALTH_OK);
    assert(health_unregister(&state, notify, &a) == HEALTH_EX_ILLEGAL_ARGUMENT);
    assert(health_update(&state) == HEALTH_OK && b.calls == 2 && a.calls == 1);
    assert(b.timestamp == base.timestamp_ns);
    s.capacity = 49;
    assert(health_publish(&state, &s) == HEALTH_OK && b.timestamp == s.timestamp_ns);
}

static void callback_lifetime(void) {
    struct health_state state = {0};
    struct client clients[HEALTH_MAX_LISTENERS + 1] = {0};
    for (size_t i = 0; i < HEALTH_MAX_LISTENERS; ++i) {
        clients[i].state = &state;
        assert(health_register(&state, notify, &clients[i]) == HEALTH_OK);
    }
    assert(health_register(&state, notify, &clients[HEALTH_MAX_LISTENERS]) == HEALTH_STATUS_UNKNOWN);
    clients[0].dead = true;
    clients[1].cancel = true;
    assert(health_publish(&state, &base) == HEALTH_STATUS_CALLBACK_DIED);
    assert(health_update(&state) == HEALTH_OK);
    assert(clients[0].calls == 1 && clients[1].calls == 1 && clients[2].calls == 2);
    assert(health_register(&state, notify, &clients[0]) == HEALTH_OK);
    assert(health_register(&state, NULL, NULL) == HEALTH_EX_ILLEGAL_ARGUMENT);
    assert(health_register(NULL, notify, NULL) == HEALTH_EX_ILLEGAL_ARGUMENT);
    assert(health_unregister(&state, NULL, NULL) == HEALTH_EX_ILLEGAL_ARGUMENT);
    assert(health_unregister(NULL, notify, NULL) == HEALTH_EX_ILLEGAL_ARGUMENT);
    assert(health_publish(NULL, &base) == HEALTH_EX_ILLEGAL_ARGUMENT);
    assert(health_update(NULL) == HEALTH_EX_ILLEGAL_ARGUMENT);
}

static void m0_battery(void) {
    static const char *keys[] = {"battery.level_pct", "battery.health", "battery.status",
        "battery.charge_counter_uah", "battery.current_ua", "battery.voltage_mv",
        "battery.temp_decic", "battery.updates_stopped"};
    static const char *units[] = {"%", NULL, NULL, "uAh", "uA", "mV", "deciC", NULL};
    const int32_t values[] = {50, 2, 3, 1500000, -120000, 3900, 265};
    struct health_metric rows[HEALTH_M0_COUNT];
    bool frozen = true;
    assert(HEALTH_M0_COUNT == 8);
    assert(health_m0(&base, &frozen, rows) == HEALTH_OK);
    for (size_t i = 0; i < HEALTH_M0_COUNT; ++i) {
        assert(!strcmp(rows[i].key, keys[i]));
        assert(units[i] ? !strcmp(rows[i].unit, units[i]) : rows[i].unit == NULL);
        assert(rows[i].ts_ns == base.timestamp_ns && !rows[i].reason);
        assert(!strcmp(rows[i].status, "PASS"));
        if (i == 7)
            assert(rows[i].is_bool && rows[i].value.flag);
        else
            assert(!rows[i].is_bool && rows[i].value.number == values[i]);
    }
    struct health_sample s = base;
    s.present &= ~H_CURRENT_NOW;
    s.health = BATTERY_HEALTH_UNKNOWN;
    assert(health_m0(&s, NULL, rows) == HEALTH_OK);
    assert(rows[1].value.number == 1 && !rows[1].reason);
    assert(!strcmp(rows[4].status, "UNSUPPORTED"));
    assert(!strcmp(rows[4].reason, "EX_UNSUPPORTED_OPERATION"));
    assert(!strcmp(rows[7].status, "UNKNOWN") && rows[7].reason);
    frozen = false;
    assert(health_m0(&s, &frozen, rows) == HEALTH_OK && !rows[7].value.flag && !rows[7].reason);
    assert(health_m0(NULL, NULL, rows) == HEALTH_EX_ILLEGAL_ARGUMENT);
    assert(health_m0(&base, NULL, NULL) == HEALTH_EX_ILLEGAL_ARGUMENT);
}

int main(void) {
    RUN(ranges);
    RUN(current_and_charger);
    RUN(unsupported);
    RUN(periods);
    RUN(callbacks);
    RUN(callback_lifetime);
    RUN(m0_battery);
    return 0;
}
