/* Android 16 AIDL KeyMint V4 + SharedSecret V1 + SecureClock V1 reference HAL.
 *
 * Bridges AOSP's /system/lib64/libkeymint.so into a standalone Binder process so
 * keystore2 communicates with a remote AIDL IKeyMintDevice/default (version 4,
 * SecurityLevel::TRUSTED_ENVIRONMENT) instead of falling back to an in-process
 * km_compat wrapper over legacy HIDL keymaster@4.1.
 *
 * Additionally provides three process-local Bionic PLT adaptations with zero
 * modification to system libraries or keystore2:
 *   1. Legacy km_compat "pKMblob\0" prefix stripping on read so existing
 *      persistent.sqlite keys migrate seamlessly without database edits.
 *   2. Provisioned ECDSA + RSA attestation keys/chains loaded from
 *      /data/vendor/keymint/ (with fallback to AOSP libsoft_attestation_cert.so).
 *   3. Provisioned Verified Boot parameters (deviceLocked=true, Verified,
 *      non-zero 32-byte verifiedBootKey & verifiedBootHash) from
 *      /data/vendor/keymint/{vb_key.bin,vb_hash.bin}.
 *
 * Build on Linux against container /system/lib64 (x86_64 Bionic, no sysroot):
 *   gcc -O2 -std=gnu11 -Wall -Wextra -Werror -D__ANDROID__ -fPIE -pie -nostdlib \
 *       -rdynamic -Wl,--dynamic-linker,/system/bin/linker64 \
 *       -Wl,-z,defs,-z,now,-z,relro,-z,max-page-size=16384,--allow-shlib-undefined \
 *       keymint_service.c libc.so libdl.so liblog.so libbinder_ndk.so \
 *       -o android.hardware.security.keymint-service.soft
 */
#include <stddef.h>
#include <stdint.h>

typedef struct AIBinder AIBinder;
typedef int32_t binder_status_t;

/* Matches libc++ std::shared_ptr<T> layout on LP64. */
struct cxx_sp {
    void *ptr;
    void *ctrl;
};

/* Matches keymaster_blob_t / keymaster_key_blob_t layout on LP64. */
struct km_blob {
    const uint8_t *data;
    size_t len;
};

/* Matches keymaster_cert_chain_t / CertificateChain layout on LP64. */
struct km_cert_chain {
    struct km_blob *entries;
    size_t entry_count;
};

/* Matches keymaster::AttestationContext::VerifiedBootParams layout on LP64. */
struct km_vb_params {
    struct km_blob verified_boot_key;
    struct km_blob verified_boot_hash;
    int32_t verified_boot_state;
    uint8_t device_locked;
    uint8_t pad[3];
};

enum {
    RTLD_NOW_VAL = 2,
    SEEK_SET_VAL = 0,
    SEEK_END_VAL = 2,
    ANDROID_LOG_INFO_VAL = 4,
    ANDROID_LOG_WARN_VAL = 5,
    ANDROID_LOG_ERROR_VAL = 6,
    SECURITY_LEVEL_TRUSTED_ENVIRONMENT = 1,
    KM_ALG_RSA = 1,
    KM_ALG_EC = 3,
    KM_VERIFIED_BOOT_VERIFIED = 0,
    KM_ERROR_OK_VAL = 0,
    KM_ERROR_UNSUPPORTED_ALGORITHM_VAL = -4,
    KM_ERROR_INVALID_KEY_BLOB_VAL = -33,
    KM_ERROR_MEMORY_ALLOCATION_FAILED_VAL = -41,
    KM_COMPAT_PREFIX_LEN = 8,
    MAX_CHAIN_CERTS = 8,
    MAX_DER_FILE_BYTES = 16384,
    VB_DIGEST_LEN = 32,
    /* sizeof(AndroidSharedSecret) and sizeof(AndroidSecureClock) in AOSP 16 libkeymint.so. */
    AUX_SERVICE_OBJ_SIZE = 0x58,
    BINDER_POOL_THREADS = 4,
};

#define LOG_TAG "SoftKeyMintV4"
#define PROVISION_DIR "/data/vendor/keymint"
#define LIB_KEYMINT "/system/lib64/libkeymint.so"
#define LIB_KM_PORTABLE "/system/lib64/libkeymaster_portable.so"
#define LIB_KM_PURESOFT "/system/lib64/libpuresoftkeymasterdevice.so"
#define LIB_SOFT_CERT "/system/lib64/libsoft_attestation_cert.so"
#define LIB_KM_NDK "/system/lib64/android.hardware.security.keymint-V4-ndk.so"
#define LIB_SS_NDK "/system/lib64/android.hardware.security.sharedsecret-V1-ndk.so"
#define LIB_SC_NDK "/system/lib64/android.hardware.security.secureclock-V1-ndk.so"

#define SYM_DESER_BLOB \
    "_ZN9keymaster31DeserializeIntegrityAssuredBlobERKNS_14TKeymasterBlobI20keymaster_key_blob_tEERKNS_16AuthorizationSetEPS2_PS5_S9_"
#define SYM_GET_ATTEST_KEY \
    "_ZN9keymaster17getAttestationKeyE21keymaster_algorithm_tP17keymaster_error_t"
#define SYM_GET_ATTEST_CHAIN \
    "_ZN9keymaster19getAttestationChainE21keymaster_algorithm_tP17keymaster_error_t"
#define SYM_GET_VB_PARAMS \
    "_ZNK9keymaster24PureSoftKeymasterContext21GetVerifiedBootParamsEP17keymaster_error_t"
#define SYM_CREATE_KM \
    "_ZN4aidl7android8hardware8security7keymint19CreateKeyMintDeviceENS3_13SecurityLevelE"
#define SYM_KM_CREATE_BINDER \
    "_ZN4aidl7android8hardware8security7keymint15BnKeyMintDevice12createBinderEv"
#define SYM_SS_CTOR \
    "_ZN4aidl7android8hardware8security12sharedsecret19AndroidSharedSecretC1ERKNSt3__110shared_ptrINS2_7keymint20AndroidKeyMintDeviceEEE"
#define SYM_SS_CREATE_BINDER \
    "_ZN4aidl7android8hardware8security12sharedsecret14BnSharedSecret12createBinderEv"
#define SYM_SC_CTOR \
    "_ZN4aidl7android8hardware8security11secureclock18AndroidSecureClockC1ERKNSt3__110shared_ptrINS2_7keymint20AndroidKeyMintDeviceEEE"
#define SYM_SC_CREATE_BINDER \
    "_ZN4aidl7android8hardware8security11secureclock13BnSecureClock12createBinderEv"

#define SVC_KEYMINT "android.hardware.security.keymint.IKeyMintDevice/default"
#define SVC_SHAREDSECRET "android.hardware.security.sharedsecret.ISharedSecret/default"
#define SVC_SECURECLOCK "android.hardware.security.secureclock.ISecureClock/default"

/* On x86_64 SysV / Itanium C++ ABI, non-trivially-copyable return values
 * (std::shared_ptr, ndk::SpAIBinder, keymaster::CertificateChain) use hidden
 * sret passed in %rdi (arg 1). */
typedef struct cxx_sp *(*create_km_fn)(struct cxx_sp *out, int32_t security_level);
typedef AIBinder **(*create_binder_fn)(AIBinder **out, void *self);
typedef void (*aux_ctor_fn)(void *self, const struct cxx_sp *km_sp);
typedef int32_t (*deser_blob_fn)(const struct km_blob *, const void *, void *, void *, void *);
typedef const struct km_blob *(*get_attest_key_fn)(int32_t alg, int32_t *error);
typedef struct km_cert_chain *(*get_attest_chain_fn)(struct km_cert_chain *out, int32_t alg, int32_t *error);
typedef struct km_vb_params *(*get_vb_params_fn)(const void *self, int32_t *error);

extern void *malloc(size_t size);
extern void *calloc(size_t nmemb, size_t size);
extern void free(void *ptr);
extern void *memcpy(void *dst, const void *src, size_t n);
extern int memcmp(const void *s1, const void *s2, size_t n);
extern void *fopen(const char *path, const char *mode);
extern int fseek(void *stream, long offset, int whence);
extern long ftell(void *stream);
extern size_t fread(void *ptr, size_t size, size_t nmemb, void *stream);
extern int fclose(void *stream);
extern int snprintf(char *str, size_t size, const char *format, ...);
extern void *dlopen(const char *filename, int flags);
extern void *dlsym(void *handle, const char *symbol);
extern const char *dlerror(void);
extern binder_status_t AServiceManager_addService(AIBinder *binder, const char *instance);
extern void AIBinder_decStrong(AIBinder *binder);
extern void ABinderProcess_setThreadPoolMaxThreadCount(uint32_t num_threads);
extern void ABinderProcess_startThreadPool(void);
extern void ABinderProcess_joinThreadPool(void);
extern int __android_log_print(int prio, const char *tag, const char *fmt, ...);

static struct cxx_sp g_km_sp;
static deser_blob_fn g_real_deser_blob;
static get_attest_key_fn g_real_attest_key;
static get_attest_chain_fn g_real_attest_chain;
static get_vb_params_fn g_real_vb_params;
static struct km_vb_params *g_puresoft_vb_slot;

struct attest_bundle {
    struct km_blob key;
    struct km_blob certs[MAX_CHAIN_CERTS];
    size_t cert_count;
    int ready;
};

static struct attest_bundle g_ec_bundle;
static struct attest_bundle g_rsa_bundle;
static uint8_t g_vb_key[VB_DIGEST_LEN];
static uint8_t g_vb_hash[VB_DIGEST_LEN];
static int g_vb_ready;

static int read_small_file(const char *path, uint8_t **out_buf, size_t *out_len) {
    void *f = fopen(path, "rb");
    if (!f)
        return -1;
    if (fseek(f, 0, SEEK_END_VAL) != 0) {
        fclose(f);
        return -1;
    }
    long sz = ftell(f);
    if (sz <= 0 || sz > MAX_DER_FILE_BYTES) {
        fclose(f);
        return -1;
    }
    if (fseek(f, 0, SEEK_SET_VAL) != 0) {
        fclose(f);
        return -1;
    }
    uint8_t *buf = (uint8_t *)malloc((size_t)sz);
    if (!buf) {
        fclose(f);
        return -1;
    }
    if (fread(buf, 1, (size_t)sz, f) != (size_t)sz) {
        free(buf);
        fclose(f);
        return -1;
    }
    fclose(f);
    *out_buf = buf;
    *out_len = (size_t)sz;
    return 0;
}

static void load_attest_bundle(const char *prefix, struct attest_bundle *b) {
    char path[128];
    uint8_t *buf = NULL;
    size_t len = 0;

    snprintf(path, sizeof(path), PROVISION_DIR "/%s_key.der", prefix);
    if (read_small_file(path, &buf, &len) != 0)
        return;
    b->key.data = buf;
    b->key.len = len;

    size_t count = 0;
    for (size_t i = 0; i < MAX_CHAIN_CERTS; ++i) {
        snprintf(path, sizeof(path), PROVISION_DIR "/%s_cert_%zu.der", prefix, i);
        buf = NULL;
        len = 0;
        if (read_small_file(path, &buf, &len) != 0)
            break;
        b->certs[count].data = buf;
        b->certs[count].len = len;
        count++;
    }
    if (count >= 2) {
        b->cert_count = count;
        b->ready = 1;
        __android_log_print(ANDROID_LOG_INFO_VAL, LOG_TAG,
                            "Loaded provisioned %s attestation bundle (%zu certs)", prefix, count);
    }
}

static void load_vb_material(void) {
    uint8_t *k = NULL, *h = NULL;
    size_t klen = 0, hlen = 0;
    if (read_small_file(PROVISION_DIR "/vb_key.bin", &k, &klen) == 0 &&
        read_small_file(PROVISION_DIR "/vb_hash.bin", &h, &hlen) == 0 &&
        klen == VB_DIGEST_LEN && hlen == VB_DIGEST_LEN) {
        memcpy(g_vb_key, k, VB_DIGEST_LEN);
        memcpy(g_vb_hash, h, VB_DIGEST_LEN);
        g_vb_ready = 1;
        __android_log_print(ANDROID_LOG_INFO_VAL, LOG_TAG,
                            "Loaded provisioned Verified Boot root-of-trust (locked=true, Verified)");
    }
    if (k)
        free(k);
    if (h)
        free(h);
}

static void apply_vb_slot(struct km_vb_params *slot) {
    if (!slot || !g_vb_ready)
        return;
    slot->verified_boot_key.data = g_vb_key;
    slot->verified_boot_key.len = VB_DIGEST_LEN;
    slot->verified_boot_hash.data = g_vb_hash;
    slot->verified_boot_hash.len = VB_DIGEST_LEN;
    slot->verified_boot_state = KM_VERIFIED_BOOT_VERIFIED;
    slot->device_locked = 1;
}

/* 1. Strip legacy km_compat "pKMblob\0" prefix on read. */
__attribute__((visibility("default")))
int32_t _ZN9keymaster31DeserializeIntegrityAssuredBlobERKNS_14TKeymasterBlobI20keymaster_key_blob_tEERKNS_16AuthorizationSetEPS2_PS5_S9_(
    const struct km_blob *blob, const void *hidden, void *key_material, void *hw, void *sw) {
    if (!g_real_deser_blob)
        return KM_ERROR_INVALID_KEY_BLOB_VAL;
    if (blob && blob->data && blob->len > KM_COMPAT_PREFIX_LEN &&
        memcmp(blob->data, "pKMblob\0", KM_COMPAT_PREFIX_LEN) == 0) {
        struct km_blob stripped = {
            blob->data + KM_COMPAT_PREFIX_LEN,
            blob->len - KM_COMPAT_PREFIX_LEN,
        };
        return g_real_deser_blob(&stripped, hidden, key_material, hw, sw);
    }
    return g_real_deser_blob(blob, hidden, key_material, hw, sw);
}

/* 2. Supply provisioned attestation signing key (SEC1 EC / PKCS#1 RSA DER). */
__attribute__((visibility("default")))
const struct km_blob *_ZN9keymaster17getAttestationKeyE21keymaster_algorithm_tP17keymaster_error_t(
    int32_t alg, int32_t *error) {
    const struct attest_bundle *b =
        (alg == KM_ALG_EC && g_ec_bundle.ready) ? &g_ec_bundle :
        (alg == KM_ALG_RSA && g_rsa_bundle.ready) ? &g_rsa_bundle : NULL;
    if (b) {
        if (error)
            *error = KM_ERROR_OK_VAL;
        return &b->key;
    }
    if (g_real_attest_key)
        return g_real_attest_key(alg, error);
    if (error)
        *error = KM_ERROR_UNSUPPORTED_ALGORITHM_VAL;
    return NULL;
}

/* 3. Supply provisioned X.509 attestation certificate chain. */
__attribute__((visibility("default")))
struct km_cert_chain *_ZN9keymaster19getAttestationChainE21keymaster_algorithm_tP17keymaster_error_t(
    struct km_cert_chain *out, int32_t alg, int32_t *error) {
    const struct attest_bundle *b =
        (alg == KM_ALG_EC && g_ec_bundle.ready) ? &g_ec_bundle :
        (alg == KM_ALG_RSA && g_rsa_bundle.ready) ? &g_rsa_bundle : NULL;
    if (!b) {
        if (g_real_attest_chain)
            return g_real_attest_chain(out, alg, error);
        out->entries = NULL;
        out->entry_count = 0;
        if (error)
            *error = KM_ERROR_UNSUPPORTED_ALGORITHM_VAL;
        return out;
    }

    struct km_blob *entries = (struct km_blob *)calloc(b->cert_count, sizeof(struct km_blob));
    if (!entries) {
        out->entries = NULL;
        out->entry_count = 0;
        if (error)
            *error = KM_ERROR_MEMORY_ALLOCATION_FAILED_VAL;
        return out;
    }
    for (size_t i = 0; i < b->cert_count; ++i) {
        uint8_t *copy = (uint8_t *)malloc(b->certs[i].len);
        if (!copy) {
            for (size_t j = 0; j < i; ++j)
                free((void *)entries[j].data);
            free(entries);
            out->entries = NULL;
            out->entry_count = 0;
            if (error)
                *error = KM_ERROR_MEMORY_ALLOCATION_FAILED_VAL;
            return out;
        }
        memcpy(copy, b->certs[i].data, b->certs[i].len);
        entries[i].data = copy;
        entries[i].len = b->certs[i].len;
    }
    out->entries = entries;
    out->entry_count = b->cert_count;
    if (error)
        *error = KM_ERROR_OK_VAL;
    return out;
}

/* 4. Supply provisioned Verified Boot root-of-trust parameters.
 * Note: PureSoftKeymasterContext's virtual thunk calls this symbol via PLT and
 * returns the library's static VerifiedBootParams slot directly, so populating
 * g_puresoft_vb_slot keeps both direct and thunk callers consistent. */
__attribute__((visibility("default")))
const struct km_vb_params *_ZNK9keymaster24PureSoftKeymasterContext21GetVerifiedBootParamsEP17keymaster_error_t(
    const void *self, int32_t *error) {
    if (g_vb_ready && g_puresoft_vb_slot) {
        apply_vb_slot(g_puresoft_vb_slot);
        if (error)
            *error = KM_ERROR_OK_VAL;
        return g_puresoft_vb_slot;
    }
    if (g_real_vb_params)
        return g_real_vb_params(self, error);
    if (error)
        *error = KM_ERROR_INVALID_KEY_BLOB_VAL;
    return NULL;
}

static void *load_sym(void *lib, const char *name) {
    void *sym = dlsym(lib, name);
    if (!sym) {
        const char *err = dlerror();
        __android_log_print(ANDROID_LOG_ERROR_VAL, LOG_TAG,
                            "dlsym(%s) failed: %s", name, err ? err : "unknown");
    }
    return sym;
}

static int register_service(create_binder_fn make_binder, void *obj, const char *instance) {
    AIBinder *binder = NULL;
    make_binder(&binder, obj);
    if (!binder) {
        __android_log_print(ANDROID_LOG_ERROR_VAL, LOG_TAG,
                            "createBinder returned NULL for %s", instance);
        return -1;
    }
    binder_status_t rc = AServiceManager_addService(binder, instance);
    AIBinder_decStrong(binder);
    if (rc != 0) {
        __android_log_print(ANDROID_LOG_ERROR_VAL, LOG_TAG,
                            "AServiceManager_addService(%s) failed: %d", instance, rc);
        return rc;
    }
    __android_log_print(ANDROID_LOG_INFO_VAL, LOG_TAG, "Registered %s", instance);
    return 0;
}

int keymint_service_run(void) {
#if !defined(__x86_64__)
    __android_log_print(ANDROID_LOG_ERROR_VAL, LOG_TAG,
                        "Unsupported architecture: x86_64 SysV sret ABI required");
    return -1;
#else
    load_attest_bundle("ec", &g_ec_bundle);
    load_attest_bundle("rsa", &g_rsa_bundle);
    load_vb_material();

    void *lib_portable = dlopen(LIB_KM_PORTABLE, RTLD_NOW_VAL);
    void *lib_soft_cert = dlopen(LIB_SOFT_CERT, RTLD_NOW_VAL);
    void *lib_puresoft = dlopen(LIB_KM_PURESOFT, RTLD_NOW_VAL);
    void *lib_km = dlopen(LIB_KEYMINT, RTLD_NOW_VAL);
    void *lib_km_ndk = dlopen(LIB_KM_NDK, RTLD_NOW_VAL);
    void *lib_ss_ndk = dlopen(LIB_SS_NDK, RTLD_NOW_VAL);
    void *lib_sc_ndk = dlopen(LIB_SC_NDK, RTLD_NOW_VAL);
    if (!lib_portable || !lib_soft_cert || !lib_puresoft || !lib_km ||
        !lib_km_ndk || !lib_ss_ndk || !lib_sc_ndk) {
        const char *err = dlerror();
        __android_log_print(ANDROID_LOG_ERROR_VAL, LOG_TAG,
                            "dlopen KeyMint libraries failed: %s", err ? err : "unknown");
        return -1;
    }

    g_real_deser_blob = (deser_blob_fn)load_sym(lib_portable, SYM_DESER_BLOB);
    g_real_attest_key = (get_attest_key_fn)load_sym(lib_soft_cert, SYM_GET_ATTEST_KEY);
    g_real_attest_chain = (get_attest_chain_fn)load_sym(lib_soft_cert, SYM_GET_ATTEST_CHAIN);
    g_real_vb_params = (get_vb_params_fn)load_sym(lib_puresoft, SYM_GET_VB_PARAMS);
    create_km_fn create_km = (create_km_fn)load_sym(lib_km, SYM_CREATE_KM);
    create_binder_fn km_binder = (create_binder_fn)load_sym(lib_km_ndk, SYM_KM_CREATE_BINDER);
    aux_ctor_fn ss_ctor = (aux_ctor_fn)load_sym(lib_km, SYM_SS_CTOR);
    create_binder_fn ss_binder = (create_binder_fn)load_sym(lib_ss_ndk, SYM_SS_CREATE_BINDER);
    aux_ctor_fn sc_ctor = (aux_ctor_fn)load_sym(lib_km, SYM_SC_CTOR);
    create_binder_fn sc_binder = (create_binder_fn)load_sym(lib_sc_ndk, SYM_SC_CREATE_BINDER);
    if (!g_real_deser_blob || !g_real_attest_key || !g_real_attest_chain ||
        !g_real_vb_params || !create_km || !km_binder || !ss_ctor ||
        !ss_binder || !sc_ctor || !sc_binder)
        return -1;

    if (g_vb_ready) {
        int32_t vb_err = 0;
        g_puresoft_vb_slot = g_real_vb_params(NULL, &vb_err);
        apply_vb_slot(g_puresoft_vb_slot);
    }

    ABinderProcess_setThreadPoolMaxThreadCount(BINDER_POOL_THREADS);
    ABinderProcess_startThreadPool();

    create_km(&g_km_sp, SECURITY_LEVEL_TRUSTED_ENVIRONMENT);
    if (!g_km_sp.ptr) {
        __android_log_print(ANDROID_LOG_ERROR_VAL, LOG_TAG, "CreateKeyMintDevice(TEE) returned NULL");
        return -1;
    }

    void *ss_obj = calloc(1, AUX_SERVICE_OBJ_SIZE);
    void *sc_obj = calloc(1, AUX_SERVICE_OBJ_SIZE);
    if (!ss_obj || !sc_obj) {
        __android_log_print(ANDROID_LOG_ERROR_VAL, LOG_TAG, "Out of memory allocating aux services");
        return -1;
    }
    ss_ctor(ss_obj, &g_km_sp);
    sc_ctor(sc_obj, &g_km_sp);

    if (register_service(km_binder, g_km_sp.ptr, SVC_KEYMINT) != 0)
        return -1;
    if (register_service(ss_binder, ss_obj, SVC_SHAREDSECRET) != 0)
        return -1;
    if (register_service(sc_binder, sc_obj, SVC_SECURECLOCK) != 0)
        return -1;

    ABinderProcess_joinThreadPool();
    return 0;
#endif
}

#ifdef __ANDROID__
static int service_main(int argc, char **argv, char **envp) {
    (void)argc;
    (void)argv;
    (void)envp;
    int rc = keymint_service_run();
    __android_log_print(ANDROID_LOG_ERROR_VAL, LOG_TAG, "Service exited unexpectedly: %d", rc);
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
#else
#error keymint_service.c requires x86_64 Android target
#endif
#endif
