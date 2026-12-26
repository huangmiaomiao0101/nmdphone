// Forward directly to an ABI-matched original. No per-app overrides.
extern "C" void* dlopen(const char*,int);
extern "C" void* dlsym(void*,const char*);
extern "C" unsigned long InitProxyLibrary(void* builder) {
    auto lib=dlopen("/system/lib64/libmaoegl_original.so",2);
    auto init=lib?reinterpret_cast<unsigned long(*)(void*)>(dlsym(lib,"InitProxyLibrary")):nullptr;
    if(!init)__builtin_trap();
    return init(builder);
}
