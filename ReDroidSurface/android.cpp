extern "C" void* dlopen(const char*,int);
extern "C" void* dlsym(void*,const char*);
extern "C" unsigned long InitProxyLibrary(void* builder){
 auto orig=dlopen("/system/lib64/libmaoandroid_original.so",2);
 auto init=(unsigned long(*)(void*))dlsym(orig,"InitProxyLibrary");
 if(!orig||!init)__builtin_trap();
 auto result=init(builder);
 auto window=dlopen("/system/lib64/libndk_translation_proxy_libnativewindow.so",2);
 if(window){
  auto add=(void(*)(void*))dlsym(window,"addWindowSupport");
  if(add)add(builder);
 }
 return result;
}
