/* Android 16 android.hardware.health V4, built together with health/health.c.
 * -D__ANDROID__ -fPIE -pie -nostdlib -Wl,--dynamic-linker,/system/bin/linker64
 * -Wl,-z,defs,-z,now,-z,relro,-z,max-page-size=16384 libc.so liblog.so libbinder_ndk.so
 * The host tests supply the same Binder ABI and a deterministic monotonic clock.
 */
#include "health/health.h"
#include <stddef.h>

typedef struct AIBinder AIBinder;
typedef struct AIBinder_Class AIBinder_Class;
typedef struct AParcel AParcel;
typedef struct AStatus AStatus;
typedef int32_t binder_status_t;
typedef binder_status_t (*transaction_fn)(AIBinder *, uint32_t, const AParcel *, AParcel *);

extern AIBinder_Class *AIBinder_Class_define(const char *, void *(*)(void *),
                                              void (*)(void *), transaction_fn);
extern AIBinder *AIBinder_new(const AIBinder_Class *, void *);
extern void AIBinder_markVintfStability(AIBinder *);
extern binder_status_t AServiceManager_addService(AIBinder *, const char *);
extern bool AIBinder_associateClass(AIBinder *, const AIBinder_Class *);
extern void AIBinder_decStrong(AIBinder *);
extern binder_status_t AIBinder_prepareTransaction(AIBinder *, AParcel **);
extern binder_status_t AIBinder_transact(AIBinder *, uint32_t, AParcel **, AParcel **, uint32_t);
extern void AParcel_delete(AParcel *);
extern int32_t AParcel_getDataPosition(const AParcel *);
extern int32_t AParcel_getDataSize(const AParcel *);
extern binder_status_t AParcel_setDataPosition(const AParcel *, int32_t);
extern binder_status_t AParcel_readStrongBinder(const AParcel *, AIBinder **);
extern binder_status_t AParcel_readInt32(const AParcel *, int32_t *);
extern binder_status_t AParcel_writeInt32(AParcel *, int32_t);
extern binder_status_t AParcel_writeInt64(AParcel *, int64_t);
extern binder_status_t AParcel_writeString(AParcel *, const char *, int32_t);
extern binder_status_t AParcel_writeStatusHeader(AParcel *, const AStatus *);
extern AStatus *AStatus_fromExceptionCode(int32_t);
extern AStatus *AStatus_fromServiceSpecificError(int32_t);
extern void AStatus_delete(AStatus *);

#define HEALTH_DESCRIPTOR "android.hardware.health.IHealth"
static const char hash[] = "c8d014c7bb950af538396f3e5a409c69b7b9335c";
enum {
    VERSION = 4, INTERFACE_TRANSACTION = 0x5f4e5446, /* _NTF */
    GET_HASH = 0x00fffffe, GET_VERSION = 0x00ffffff,
    REGISTER_CALLBACK = 1, UNREGISTER_CALLBACK = 2, UPDATE = 3,
    GET_COUNTER = 4, GET_CURRENT = 5, GET_AVERAGE = 6, GET_CAPACITY = 7,
    GET_ENERGY = 8, GET_STATUS = 9, GET_STORAGE = 10, GET_DISK = 11,
    GET_INFO = 12, SET_POLICY = 13, GET_POLICY = 14, GET_HEALTH_DATA = 15, GET_HINGE = 16,
    HEALTH_INFO_CHANGED = 1, FLAG_ONEWAY = 1,
    STATUS_NO_MEMORY = -12, STATUS_BAD_VALUE = -22, STATUS_DEAD_OBJECT = -32,
    STATUS_UNKNOWN_TRANSACTION = -74
};

enum { FULL_UAH = 4500000, NS_PER_SEC = 1000000000, POLICY_DEFAULT = 1 };
/* One default instance. Binder polling and the periodic tick share a single
 * thread, as required by health_state. Each listener owns one strong ref. */
static struct health_state battery;
static const AIBinder_Class *callback_class;
static int64_t (*now_ns)(void);
static bool delivery_failed;

#define TRY(call) do { binder_status_t rc_ = (call); if (rc_) return rc_; } while (0)

/* The common success header is EX_NONE. Errors require the full AIDL header,
 * including the message, stack trace size and optional service-specific code. */
static binder_status_t write_result(AParcel *out, enum health_result result) {
    if (result == HEALTH_OK)
        return AParcel_writeInt32(out, 0);
    AStatus *status = result < 0 ? AStatus_fromExceptionCode(result)
                                 : AStatus_fromServiceSpecificError(result);
    if (!status)
        return STATUS_NO_MEMORY;
    binder_status_t rc = AParcel_writeStatusHeader(out, status);
    AStatus_delete(status);
    return rc;
}

/* The presence word is outside the byte count. This also applies to the
 * nested BatteryHealthData and the argument of the oneway callback. */
static binder_status_t begin_object(AParcel *p, int32_t *start) {
    TRY(AParcel_writeInt32(p, 1));
    *start = AParcel_getDataPosition(p);
    return AParcel_writeInt32(p, 0);
}

static binder_status_t end_object(AParcel *p, int32_t start) {
    int32_t end = AParcel_getDataPosition(p);
    TRY(AParcel_setDataPosition(p, start));
    TRY(AParcel_writeInt32(p, end - start));
    return AParcel_setDataPosition(p, end);
}

static binder_status_t write_health_data(AParcel *p) {
    int32_t start;
    TRY(begin_object(p, &start));
    TRY(AParcel_writeInt64(p, -1));  /* manufacturing date unavailable */
    TRY(AParcel_writeInt64(p, -1));  /* first use unavailable */
    TRY(AParcel_writeInt64(p, 100)); /* full capacity equals design capacity */
    TRY(AParcel_writeInt32(p, -1));  /* null serial number */
    TRY(AParcel_writeInt32(p, 0));   /* BatteryPartStatus.UNSUPPORTED */
    return end_object(p, start);
}

static binder_status_t write_info(AParcel *p, const struct health_sample *s) {
    int32_t start;
    TRY(begin_object(p, &start));
    /* Frozen HealthInfo.aidl order. AIDL booleans and all these enums are
     * encoded as 32-bit words. The virtual supply has one AC input. */
    TRY(AParcel_writeInt32(p, s->charger_online));
    TRY(AParcel_writeInt32(p, 0)); /* USB */
    TRY(AParcel_writeInt32(p, 0)); /* wireless */
    TRY(AParcel_writeInt32(p, 0)); /* dock */
    TRY(AParcel_writeInt32(p, s->charger_online ? 2000000 : 0));
    TRY(AParcel_writeInt32(p, s->charger_online ? 5000000 : 0));
    TRY(AParcel_writeInt32(p, s->status));
    TRY(AParcel_writeInt32(p, s->health));
    TRY(AParcel_writeInt32(p, 1)); /* battery present */
    TRY(AParcel_writeInt32(p, s->capacity));
    TRY(AParcel_writeInt32(p, s->voltage_mv));
    TRY(AParcel_writeInt32(p, s->temperature_deci_c));
    TRY(AParcel_writeInt32(p, s->current_now_ua));
    TRY(AParcel_writeInt32(p, 0)); /* cycle count */
    TRY(AParcel_writeInt32(p, FULL_UAH));
    TRY(AParcel_writeInt32(p, s->charge_counter_uah));
    TRY(AParcel_writeString(p, "Li-ion", 6));
    TRY(AParcel_writeInt32(p, s->current_now_ua)); /* constant current per interval */
    TRY(AParcel_writeInt32(p, 0)); /* diskStats[] */
    TRY(AParcel_writeInt32(p, 0)); /* storageInfos[] */
    TRY(AParcel_writeInt32(p, s->capacity >= 80 ? 4 : 3)); /* HIGH / NORMAL */
    TRY(AParcel_writeInt64(p, -1)); /* time to full unsupported */
    TRY(AParcel_writeInt32(p, FULL_UAH));
    TRY(AParcel_writeInt32(p, 1)); /* BatteryChargingState.NORMAL */
    TRY(AParcel_writeInt32(p, POLICY_DEFAULT));
    TRY(write_health_data(p));
    TRY(AParcel_writeInt32(p, 0)); /* V4 hingeInfos[] */
    return end_object(p, start);
}

static binder_status_t send_info(AIBinder *cb, const struct health_sample *sample) {
    AParcel *request = NULL, *reply = NULL;
    /* prepareTransaction supplies the callback interface token. transact
     * consumes request even on failure and may return an empty reply. */
    TRY(AIBinder_prepareTransaction(cb, &request));
    binder_status_t rc = write_info(request, sample);
    if (rc)
        AParcel_delete(request);
    else
        rc = AIBinder_transact(cb, HEALTH_INFO_CHANGED, &request, &reply, FLAG_ONEWAY);
    if (reply)
        AParcel_delete(reply);
    return rc;
}

static bool notify(void *ctx, const struct health_sample *sample) {
    binder_status_t rc = send_info(ctx, sample);
    if (rc == STATUS_DEAD_OBJECT) {
        AIBinder_decStrong(ctx);
        return false; /* health_update removes this listener */
    }
    if (rc)
        delivery_failed = true; /* keep live clients on transient errors */
    return true;
}

/* Virtual 4.5 Ah cell. Integrate whole monotonic seconds (125/250 uAh per
 * second), independent of poll frequency. At either limit, latch the opposite
 * direction for the next interval, even after a long scheduling pause. */
static struct health_sample sample_at(int64_t t) {
    struct health_sample s = battery.latest;
    if (!battery.ready) {
        s.present = H_ALL;
        s.charge_counter_uah = FULL_UAH * 80 / 100;
        s.health = BATTERY_GOOD;
    } else {
        int64_t seconds = t / NS_PER_SEC - s.timestamp_ns / NS_PER_SEC;
        int64_t charge = s.charge_counter_uah + seconds * (s.current_now_ua / 3600);
        const int32_t low = FULL_UAH * 60 / 100, high = FULL_UAH * 90 / 100;
        if (charge <= low) {
            charge = low;
            s.charger_online = true;
        } else if (charge >= high) {
            charge = high;
            s.charger_online = false;
        }
        s.charge_counter_uah = (int32_t)charge;
    }
    s.timestamp_ns = t;
    s.capacity = (s.charge_counter_uah * 100 + FULL_UAH / 2) / FULL_UAH;
    s.current_now_ua = s.charger_online ? 900000 : -450000;
    s.status = s.charger_online ? BATTERY_CHARGING : BATTERY_DISCHARGING;
    s.voltage_mv = 3400 + 8 * s.capacity;
    s.temperature_deci_c = s.charger_online ? 310 : 280;
    return s;
}

static enum health_result refresh(int64_t t) {
    if (t < 0 || (battery.ready && t < battery.latest.timestamp_ns))
        return HEALTH_STATUS_UNKNOWN;
    delivery_failed = false;
    enum health_result r;
    if (battery.ready && t == battery.latest.timestamp_ns) {
        r = health_update(&battery);
    } else {
        struct health_sample next = sample_at(t);
        r = health_publish(&battery, &next);
    }
    return r == HEALTH_OK && delivery_failed ? HEALTH_STATUS_UNKNOWN : r;
}

/* Check the deadline before each poll so continuous Binder traffic cannot
 * starve listeners. A zero timeout asks the loop to recompute after delivery. */
int health_mock_poll_timeout(enum health_result *tick) {
    const int64_t now = now_ns();
    *tick = HEALTH_OK;
    if (now < battery.latest.timestamp_ns)
        return STATUS_BAD_VALUE;
    int64_t remaining = 60LL * NS_PER_SEC - (now - battery.latest.timestamp_ns);
    if (remaining > 0)
        return (int)((remaining + 999999) / 1000000);
    *tick = refresh(now);
    return battery.latest.timestamp_ns == now ? 0 : STATUS_BAD_VALUE;
}

/* AParcel_readStrongBinder hands us one reference. Transfer it to the
 * listener only after a successful registration and initial notification. */
static enum health_result change_callback(AIBinder *cb, bool add) {
    if (!cb)
        return HEALTH_EX_ILLEGAL_ARGUMENT;
    enum health_result result;
    if (!add) {
        result = health_unregister(&battery, notify, cb);
        if (result == HEALTH_OK)
            AIBinder_decStrong(cb); /* listener's reference */
    } else if (!AIBinder_associateClass(cb, callback_class)) {
        result = HEALTH_EX_ILLEGAL_ARGUMENT;
    } else {
        for (size_t i = 0; i < HEALTH_MAX_LISTENERS; ++i) {
            if (battery.listeners[i].ctx == cb) {
                AIBinder_decStrong(cb);
                return HEALTH_OK;
            }
        }
        result = health_register(&battery, notify, cb);
        if (result == HEALTH_OK) {
            if (!send_info(cb, &battery.latest))
                return HEALTH_OK;
            health_unregister(&battery, notify, cb);
            result = HEALTH_STATUS_UNKNOWN;
        }
    }
    AIBinder_decStrong(cb);
    return result;
}

static binder_status_t read_property(uint32_t code, AParcel *out) {
    const struct health_sample *s = &battery.latest;
    enum health_field field;
    switch (code) {
    case GET_COUNTER:
    case GET_ENERGY:   field = H_CHARGE_COUNTER; break;
    case GET_CURRENT:
    case GET_AVERAGE:  field = H_CURRENT_NOW; break;
    case GET_CAPACITY: field = H_CAPACITY; break;
    case GET_STATUS:   field = H_STATUS; break;
    default: return STATUS_UNKNOWN_TRANSACTION;
    }
    int32_t value, mv = 0;
    enum health_result result = health_read(s, field, &value);
    if (result == HEALTH_OK && code == GET_ENERGY)
        result = health_read(s, H_VOLTAGE, &mv);
    TRY(write_result(out, result));
    if (result != HEALTH_OK)
        return 0;
    if (code == GET_ENERGY)
        return AParcel_writeInt64(out, (int64_t)value * mv); /* uAh * mV = nWh */
    return AParcel_writeInt32(out, value);
}

static binder_status_t on_transact(AIBinder *binder, uint32_t code,
                                    const AParcel *in, AParcel *out) {
    (void)binder;
    /* BBinder normally handles _NTF and verifies/consumes user call tokens. */
    if (code == INTERFACE_TRANSACTION)
        return AParcel_writeString(out, HEALTH_DESCRIPTOR, sizeof(HEALTH_DESCRIPTOR) - 1);
    if (code == GET_VERSION || code == GET_HASH) {
        TRY(write_result(out, HEALTH_OK));
        return code == GET_VERSION ? AParcel_writeInt32(out, VERSION)
                                   : AParcel_writeString(out, hash, sizeof(hash) - 1);
    }
    if (code < REGISTER_CALLBACK || code > GET_HINGE)
        return STATUS_UNKNOWN_TRANSACTION;

    AIBinder *cb = NULL;
    if (code == REGISTER_CALLBACK || code == UNREGISTER_CALLBACK) {
        TRY(AParcel_readStrongBinder(in, &cb));
    } else if (code == SET_POLICY) {
        int32_t policy;
        TRY(AParcel_readInt32(in, &policy));
    }
    if (AParcel_getDataPosition(in) != AParcel_getDataSize(in)) {
        if (cb)
            AIBinder_decStrong(cb);
        return STATUS_BAD_VALUE;
    }

    switch (code) {
    case REGISTER_CALLBACK:
    case UNREGISTER_CALLBACK:
        return write_result(out, change_callback(cb, code == REGISTER_CALLBACK));
    case UPDATE:
        return write_result(out, refresh(now_ns()));
    case GET_INFO:
        if (battery.latest.present != H_ALL)
            return write_result(out, HEALTH_EX_UNSUPPORTED_OPERATION);
        TRY(write_result(out, HEALTH_OK));
        return write_info(out, &battery.latest);
    case GET_HEALTH_DATA:
        TRY(write_result(out, HEALTH_OK));
        return write_health_data(out);
    case GET_POLICY:
        TRY(write_result(out, HEALTH_OK));
        return AParcel_writeInt32(out, POLICY_DEFAULT);
    case GET_STORAGE:
    case GET_DISK:
    case SET_POLICY:
    case GET_HINGE:
        return write_result(out, HEALTH_EX_UNSUPPORTED_OPERATION);
    default:
        return read_property(code, out);
    }
}

static void *on_create(void *args) { return args; }
static void on_destroy(void *data) { (void)data; }

/* Only remote proxies are associated with this class. */
static binder_status_t proxy_only(AIBinder *binder, uint32_t code,
                                   const AParcel *in, AParcel *out) {
    (void)binder; (void)code; (void)in; (void)out;
    return STATUS_UNKNOWN_TRANSACTION;
}

binder_status_t health_mock_start(int64_t (*clock_ns)(void)) {
    now_ns = clock_ns;
    if (!now_ns || refresh(now_ns()) != HEALTH_OK)
        return STATUS_BAD_VALUE;
    callback_class = AIBinder_Class_define("android.hardware.health.IHealthInfoCallback",
                                           on_create, on_destroy, proxy_only);
    const AIBinder_Class *service = AIBinder_Class_define(HEALTH_DESCRIPTOR, on_create,
                                                          on_destroy, on_transact);
    if (!callback_class || !service)
        return STATUS_NO_MEMORY;
    AIBinder *binder = AIBinder_new(service, &battery);
    if (!binder)
        return STATUS_NO_MEMORY;
    AIBinder_markVintfStability(binder);
    binder_status_t rc = AServiceManager_addService(binder, HEALTH_DESCRIPTOR "/default");
    AIBinder_decStrong(binder);
    return rc;
}

#ifdef __ANDROID__
/* LP64 Bionic ABI. Keep the no-sysroot build independent of host libc
 * headers (notably errno and nfds_t differ between glibc and Bionic). */
struct timespec { long tv_sec, tv_nsec; };
struct pollfd { int fd; short events, revents; };
enum { CLOCK_MONOTONIC = 1, EINTR = 4, POLLIN = 1, POLLERR = 8, POLLHUP = 16, POLLNVAL = 32 };
extern int clock_gettime(int, struct timespec *);
extern int poll(struct pollfd *, unsigned, int);
extern int *__errno(void);

extern binder_status_t ABinderProcess_setupPolling(int *);
extern binder_status_t ABinderProcess_handlePolledCommands(void);
extern int __android_log_print(int, const char *, const char *, ...);

static int64_t monotonic_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts))
        return -1;
    return (int64_t)ts.tv_sec * NS_PER_SEC + ts.tv_nsec;
}

static int run_service(void) {
    struct pollfd fd = {.fd = -1, .events = POLLIN};
    TRY(ABinderProcess_setupPolling(&fd.fd));
    TRY(health_mock_start(monotonic_ns));
    __android_log_print(4, "MaoHealthMock", "Registered " HEALTH_DESCRIPTOR "/default");
    for (;;) {
        enum health_result result;
        int timeout_ms = health_mock_poll_timeout(&result);
        if (result != HEALTH_OK)
            __android_log_print(5, "MaoHealthMock", "Refresh status %d", result);
        if (timeout_ms < 0)
            return timeout_ms;
        if (!timeout_ms)
            continue;
        if (poll(&fd, 1, timeout_ms) < 0) {
            if (*__errno() == EINTR)
                continue;
            return -*__errno();
        }
        if (fd.revents & (POLLERR | POLLHUP | POLLNVAL))
            return STATUS_BAD_VALUE;
        if (fd.revents & POLLIN)
            TRY(ABinderProcess_handlePolledCommands());
    }
}

static int service_main(int argc, char **argv, char **envp) {
    (void)argc; (void)argv; (void)envp;
    int rc = run_service();
    __android_log_print(6, "MaoHealthMock", "Service stopped, status %d", rc);
    return 1;
}

struct structors {
    void *preinit, *init, *fini;
    size_t preinit_count, init_count, fini_count;
};
extern void __libc_init(void *, void (*)(void), int (*)(int, char **, char **),
                        const struct structors *) __attribute__((noreturn));

void _start_c(void *raw_args) {
    static const struct structors empty = {0};
    __libc_init(raw_args, NULL, service_main, &empty);
}

#if defined(__x86_64__)
__asm__(".text\n.globl _start\n_start:\n"
        "mov %rsp, %rdi\nand $-16, %rsp\ncall _start_c\n");
#elif defined(__aarch64__)
__asm__(".text\n.globl _start\n_start:\n"
        "mov x0, sp\nbl _start_c\n");
#else
#error This service requires a 64-bit Android target
#endif
#endif
