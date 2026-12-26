// Forward Android's native bridge status across the API 36 ABI.
// No change to the system answer. No app identifiers or package offsets.
using Word=unsigned long;
extern "C" void* dlopen(const char*,int);
extern "C" void* dlsym(void*,const char*);
extern "C" int __android_log_print(int,const char*,const char*,...);
namespace berberis {
struct ThreadState;
using Adapter=void (*)(const void*,ThreadState*);
void MakeTrampolineCallable(Word,bool,Adapter,const void*,const char*);
}
static void getError(const void* fn,berberis::ThreadState* state) {
    const bool result=reinterpret_cast<bool(*)()>(const_cast<void*>(fn))();
    reinterpret_cast<Word*>(state)[0]=result;
    __android_log_print(4,"BridgeCompat","NativeBridgeError forwarded");
}
extern "C" void InitProxyLibrary(void* builder){
    void* original=dlopen("/system/lib64/libshopandroid_original.so",2);
    auto init=original?reinterpret_cast<void(*)(void*)>(dlsym(original,"InitProxyLibrary")):nullptr;
    if(!init)__builtin_trap();
    init(builder);
    auto bridge=dlopen("libnativebridge.so",2);
    auto fn=bridge?dlsym(bridge,"NativeBridgeError"):nullptr;
    if(fn)berberis::MakeTrampolineCallable(reinterpret_cast<Word>(fn),true,getError,fn,"NativeBridgeError");
    __android_log_print(4,"BridgeCompat",fn?"status adapter ready":"status API missing");
}
