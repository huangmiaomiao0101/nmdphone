#include "test.h"
#include "bridge/route_pages_adapter.h"
#include <string.h>

/* Include the implementation to type-check every stub against the private
 * Binder ABI. Exercise calls through the registered class, using raw V4 IDs. */
#include "health_mock.c"

struct AIBinder_Class {
    const char *descriptor;
    transaction_fn transact;
};

struct AParcel {
    unsigned char bytes[320];
    int32_t pos, size;
    AIBinder *object;
};

struct AIBinder {
    const AIBinder_Class *type;
    int refs, sent, error;
    bool stable, wrong_type;
    AParcel last;
};

struct AStatus { int32_t exception, service; };

static AIBinder service;
static AParcel request, response;
static int live_parcels, live_status;
static int64_t clock_value;

static int64_t fake_clock(void) { return clock_value; }

AIBinder_Class *AIBinder_Class_define(const char *name, void *(*create)(void *),
                                      void (*destroy)(void *), transaction_fn fn) {
    static AIBinder_Class types[2];
    static size_t count;
    assert(count < 2 && create && destroy && fn);
    types[count] = (AIBinder_Class){name, fn};
    return &types[count++];
}

AIBinder *AIBinder_new(const AIBinder_Class *type, void *ctx) {
    (void)ctx;
    assert(type && !strcmp(type->descriptor, "android.hardware.health.IHealth"));
    service = (AIBinder){.type = type, .refs = 1};
    return &service;
}

void AIBinder_markVintfStability(AIBinder *b) { b->stable = true; }

binder_status_t AServiceManager_addService(AIBinder *b, const char *name) {
    assert(b == &service && b->stable);
    assert(!strcmp(name, "android.hardware.health.IHealth/default"));
    b->refs++;
    return 0;
}

bool AIBinder_associateClass(AIBinder *b, const AIBinder_Class *type) {
    assert(!strcmp(type->descriptor, "android.hardware.health.IHealthInfoCallback"));
    if (b->wrong_type)
        return false;
    b->type = type;
    return true;
}

void AIBinder_decStrong(AIBinder *b) {
    assert(b->refs > 0);
    --b->refs;
}

int32_t AParcel_getDataPosition(const AParcel *p) { return p->pos; }
int32_t AParcel_getDataSize(const AParcel *p) { return p->size; }

binder_status_t AParcel_setDataPosition(const AParcel *p, int32_t pos) {
    assert(pos >= 0 && pos <= p->size);
    ((AParcel *)p)->pos = pos;
    return 0;
}

static int32_t write_limit = sizeof(request.bytes);

static binder_status_t put(AParcel *p, const void *data, int32_t length) {
    if (length > write_limit - p->pos)
        return -12;
    memcpy(p->bytes + p->pos, data, length);
    p->pos += length;
    if (p->pos > p->size)
        p->size = p->pos;
    return 0;
}

binder_status_t AParcel_writeInt32(AParcel *p, int32_t v) { return put(p, &v, 4); }
binder_status_t AParcel_writeInt64(AParcel *p, int64_t v) { return put(p, &v, 8); }

binder_status_t AParcel_writeString(AParcel *p, const char *s, int32_t n) {
    /* These three protocol strings are ASCII. Encode as String16 + NUL + padding. */
    uint16_t utf16[64] = {0};
    assert(n >= 0 && n < 64 && (size_t)n == strlen(s));
    for (int32_t i = 0; i < n; ++i)
        utf16[i] = (unsigned char)s[i];
    if (AParcel_writeInt32(p, n))
        return -12;
    return put(p, utf16, (2 * (n + 1) + 3) & ~3);
}

binder_status_t AParcel_readInt32(const AParcel *p, int32_t *value) {
    if (p->pos + 4 > p->size)
        return -61;
    memcpy(value, p->bytes + p->pos, 4);
    return AParcel_setDataPosition(p, p->pos + 4);
}

binder_status_t AParcel_readStrongBinder(const AParcel *p, AIBinder **b) {
    /* Opaque Binder object slot. No separate parcelable presence flag. */
    if (p->size - p->pos < 28)
        return -61;
    *b = p->object;
    if (*b)
        ++(*b)->refs;
    return AParcel_setDataPosition(p, p->pos + 28);
}

AStatus *AStatus_fromExceptionCode(int32_t e) {
    static AStatus status;
    assert(!live_status && e < 0);
    live_status++;
    status = (AStatus){e, 0};
    return &status;
}

AStatus *AStatus_fromServiceSpecificError(int32_t code) {
    AStatus *status = AStatus_fromExceptionCode(-8);
    status->service = code;
    return status;
}

void AStatus_delete(AStatus *s) {
    assert(s && live_status == 1);
    live_status--;
}

binder_status_t AParcel_writeStatusHeader(AParcel *p, const AStatus *s) {
    if (AParcel_writeInt32(p, s->exception) || AParcel_writeString(p, "", 0) ||
        AParcel_writeInt32(p, 0))
        return -12;
    return s->exception == -8 ? AParcel_writeInt32(p, s->service) : 0;
}

binder_status_t AIBinder_prepareTransaction(AIBinder *b, AParcel **in) {
    assert(b->type && b->refs && !live_parcels);
    ++live_parcels;
    request = (AParcel){.object = b};
    *in = &request; /* payload after the NDK-supplied interface token */
    return 0;
}

void AParcel_delete(AParcel *p) {
    assert((p == &request || p == &response) && live_parcels == 1);
    --live_parcels;
}

binder_status_t AIBinder_transact(AIBinder *b, uint32_t code, AParcel **in,
                                  AParcel **out, uint32_t flags) {
    assert(code == 1 && flags == 1 && *in == &request && request.object == b);
    assert(request.pos == request.size);
    b->last = request;
    ++b->sent;
    AParcel_delete(*in);
    *in = NULL;
    if (b->error)
        return b->error;
    ++live_parcels;
    *out = &response;
    return 0;
}

static int32_t word(const AParcel *p, int offset) {
    int32_t value;
    assert(offset >= 0 && offset + 4 <= p->size);
    memcpy(&value, p->bytes + offset, 4);
    return value;
}

static int64_t wide(const AParcel *p, int offset) {
    int64_t value;
    assert(offset >= 0 && offset + 8 <= p->size);
    memcpy(&value, p->bytes + offset, 8);
    return value;
}

static void string16(const AParcel *p, int offset, const char *s) {
    int n = (int)strlen(s);
    assert(word(p, offset) == n && offset + 4 + 2 * (n + 1) <= p->size);
    for (int i = 0; i <= n; ++i) {
        assert(p->bytes[offset + 4 + 2 * i] == (unsigned char)s[i]);
        assert(!p->bytes[offset + 5 + 2 * i]);
    }
}

static int32_t dispatch(uint32_t code, AParcel in, AParcel *out) {
    int32_t rc = service.type->transact(&service, code, &in, out);
    assert(!live_parcels && !live_status);
    if (!rc)
        assert(out->pos == out->size);
    return rc;
}

static AParcel call(uint32_t code, AIBinder *cb) {
    AParcel out = {0}, in = {.object = cb};
    if (code == 1 || code == 2)
        in.size = 28;
    if (code == 13)
        in.size = 4;
    assert(dispatch(code, in, &out) == 0);
    return out;
}

static void expect_void(uint32_t code, AIBinder *cb, int expected) {
    AParcel p = call(code, cb);
    if (!expected) {
        assert(p.size == 4 && word(&p, 0) == 0);
    } else {
        assert(word(&p, 0) == (expected > 0 ? -8 : expected));
        assert(p.size == (expected > 0 ? 20 : 16));
        assert(word(&p, 12) == 0);
        if (expected > 0)
            assert(word(&p, 16) == expected);
    }
}

static int32_t scalar(uint32_t code) {
    AParcel p = call(code, NULL);
    assert(p.size == 8 && word(&p, 0) == 0);
    return word(&p, 4);
}

static void identity_v4(void) {
    assert(health_mock_start(fake_clock) == 0 && service.refs == 1);
    AParcel descriptor = call(0x5f4e5446, NULL);
    string16(&descriptor, 0, "android.hardware.health.IHealth");
    assert(scalar(0x00ffffff) == 4);
    AParcel h = call(0x00fffffe, NULL);
    assert(h.size == 92 && word(&h, 0) == 0);
    string16(&h, 4, "c8d014c7bb950af538396f3e5a409c69b7b9335c");
}

static void properties(void) {
    assert(scalar(4) == 3600000 && scalar(5) == -450000 && scalar(6) == -450000);
    assert(scalar(7) == 80 && scalar(9) == 3 && scalar(14) == 1);
    AParcel energy = call(8, NULL);
    assert(energy.size == 12 && word(&energy, 0) == 0);
    assert(wide(&energy, 4) == INT64_C(14544) * INT64_C(1000000));
    expect_void(10, NULL, -7);
    expect_void(11, NULL, -7);
    expect_void(13, NULL, -7);
    expect_void(16, NULL, -7);
    battery.latest.present &= ~H_VOLTAGE;
    expect_void(8, NULL, -7);
    expect_void(12, NULL, -7);
    assert(scalar(4) == 3600000);
    battery.latest.present |= H_VOLTAGE;
}

static void health_info_v4(void) {
    AParcel p = call(12, NULL);
    /* Independent byte offsets from the frozen schema, including EX_NONE,
     * typed object markers, padded String16 and unaligned 64-bit fields. */
    assert(p.size == 176 && word(&p, 0) == 0 && word(&p, 4) == 1 && word(&p, 8) == 168);
    const int32_t fields[] = {0, 0, 0, 0, 0, 0, 3, 2, 1, 80, 4040, 280,
                              -450000, 0, 4500000, 3600000};
    for (int i = 0; i < 16; ++i)
        assert(word(&p, 12 + 4 * i) == fields[i]);
    string16(&p, 76, "Li-ion");
    assert(word(&p, 96) == -450000 && !word(&p, 100) && !word(&p, 104));
    assert(word(&p, 108) == 4 && wide(&p, 112) == -1 && word(&p, 120) == 4500000);
    assert(word(&p, 124) == 1 && word(&p, 128) == 1);
    assert(word(&p, 132) == 1 && word(&p, 136) == 36);
    assert(wide(&p, 140) == -1 && wide(&p, 148) == -1 && wide(&p, 156) == 100);
    assert(word(&p, 164) == -1 && !word(&p, 168) && !word(&p, 172));
    AParcel data = call(15, NULL);
    assert(data.size == 44 && !word(&data, 0));
    assert(!memcmp(data.bytes + 4, p.bytes + 132, 40));
}

static void same_payload(const AIBinder *cb) {
    AParcel p = call(12, NULL);
    assert(cb->last.size == p.size - 4 && !memcmp(cb->last.bytes, p.bytes + 4, p.size - 4));
}

static void callback_lifecycle(void) {
    AIBinder a = {0}, b = {0};
    expect_void(1, &a, 0);
    same_payload(&a);
    expect_void(1, &a, 0);
    expect_void(1, &b, 0);
    assert(a.sent == 1 && b.sent == 1 && a.refs == 1 && b.refs == 1);
    expect_void(3, NULL, 0); /* same observation time still delivers */
    assert(a.sent == 2 && b.sent == 2);
    a.error = -32;
    clock_value += INT64_C(60000000000);
    expect_void(3, NULL, 4);
    assert(!a.refs && a.sent == 3 && b.sent == 3 && scalar(4) == 3592500);
    same_payload(&b);
    expect_void(2, &a, -3);
    expect_void(2, &b, 0);
    expect_void(3, NULL, 0);
    assert(!a.refs && !b.refs && a.sent == 3 && b.sent == 3);
}

static void callback_errors(void) {
    AIBinder cb = {.wrong_type = true};
    expect_void(1, NULL, -3);
    expect_void(1, &cb, -3);
    cb.wrong_type = false;
    write_limit = 64;
    expect_void(1, &cb, 2);
    assert(!cb.refs && !cb.sent);
    write_limit = sizeof(request.bytes);
    expect_void(1, &cb, 0);
    cb.error = -12;
    expect_void(3, NULL, 2);
    assert(cb.refs == 1);
    cb.error = 0;
    expect_void(3, NULL, 0);
    assert(cb.sent == 3);
    expect_void(2, &cb, 0);
    assert(!cb.refs);
}

static void periodic_delivery(void) {
    AIBinder clients[HEALTH_MAX_LISTENERS + 1] = {0};
    for (int i = 0; i < HEALTH_MAX_LISTENERS; ++i)
        expect_void(1, &clients[i], 0);
    AIBinder *extra = &clients[HEALTH_MAX_LISTENERS];
    expect_void(1, extra, 2);
    assert(!extra->refs && !extra->sent);
    clients[0].error = -32;
    enum health_result tick;
    assert(health_mock_poll_timeout(&tick) == 60000 && tick == HEALTH_OK);
    clock_value += INT64_C(59999999999);
    assert(health_mock_poll_timeout(&tick) == 1 && tick == HEALTH_OK);
    assert(clients[0].sent == 1 && clients[1].sent == 1);
    ++clock_value;
    assert(health_mock_poll_timeout(&tick) == 0 && tick == HEALTH_STATUS_CALLBACK_DIED);
    assert(!clients[0].refs && clients[0].sent == 2);
    assert(health_mock_poll_timeout(&tick) == 60000 && tick == HEALTH_OK);
    expect_void(1, extra, 0); /* the dead client's slot is reusable */
    for (int i = 1; i <= HEALTH_MAX_LISTENERS; ++i) {
        assert(clients[i].sent == (i == HEALTH_MAX_LISTENERS ? 1 : 2));
        same_payload(&clients[i]);
        expect_void(2, &clients[i], 0);
        assert(!clients[i].refs);
    }
}

static void malformed_parcels(void) {
    AIBinder cb = {0};
    AParcel out = {0};
    assert(dispatch(17, (AParcel){0}, &out) == -74);
    assert(dispatch(1, (AParcel){0}, &out) == -61);
    assert(dispatch(13, (AParcel){0}, &out) == -61);
    assert(dispatch(1, (AParcel){.size = 32, .object = &cb}, &out) == -22);
    assert(dispatch(3, (AParcel){.size = 4}, &out) == -22);
    assert(!out.size && !cb.refs && !cb.sent);
    write_limit = 160;
    assert(dispatch(12, (AParcel){0}, &out) == -12);
    write_limit = sizeof(request.bytes);
}

static void charge_cycle(void) {
    AIBinder cb = {0};
    expect_void(1, &cb, 0);
    clock_value = INT64_C(7200) * 1000000000;
    expect_void(3, NULL, 0);
    same_payload(&cb);
    AParcel p = call(12, NULL);
    assert(word(&p, 12) == 1 && word(&p, 28) == 2000000 && word(&p, 32) == 5000000);
    assert(scalar(9) == 2 && scalar(5) == 900000 && scalar(6) == 900000);
    assert(scalar(7) == 60 && scalar(4) == 2700000 && word(&p, 108) == 3);
    clock_value += INT64_C(1000000000);
    expect_void(3, NULL, 0);
    assert(scalar(4) == 2700250);
    clock_value--;
    expect_void(3, NULL, 2);
    assert(scalar(4) == 2700250 && cb.sent == 3);
    clock_value = INT64_MAX;
    expect_void(3, NULL, 0);
    assert(scalar(7) == 90 && scalar(9) == 3 && scalar(4) == 4050000);
    same_payload(&cb);
    expect_void(2, &cb, 0);
}

static void route_page_ranges(void) {
    struct route_page_range range = {0};
    const long sizes[] = {4096, 16384, 65536};
    for (int i = 0; i < 3; ++i) {
        uintptr_t p = sizes[i];
        assert(route_page_span(p, p, sizes[i], &range) == PAGES_OK);
        assert(range.begin == p && range.length == p);
        assert(route_page_span(2*p - 1, 2, sizes[i], &range) == PAGES_OK);
        assert(range.begin == p && range.length == 2*p);
    }
    assert(route_page_span(1, 1, -1, &range) == PAGES_INVALID);
    assert(route_page_span(1, 1, 6000, &range) == PAGES_INVALID);
    assert(route_page_span(1, 0, 4096, &range) == PAGES_INVALID);
    assert(route_page_span(1, 1, 4096, NULL) == PAGES_INVALID);
    assert(route_page_span(UINTPTR_MAX, 1, 16384, &range) == PAGES_OVERFLOW);
    assert(range.begin == 65536 && range.length == 131072);
}

int main(void) {
    RUN(identity_v4);
    RUN(properties);
    RUN(health_info_v4);
    RUN(callback_lifecycle);
    RUN(callback_errors);
    RUN(periodic_delivery);
    RUN(malformed_parcels);
    RUN(charge_cycle);
    RUN(route_page_ranges);
    return 0;
}
