// Android x86_64 NativeBridge. Link with bridge/pages.c.
#include "bridge/route_pages_adapter.h"
#include <inttypes.h>
#include <string.h>
#ifdef __BIONIC__
#include <unistd.h>
#else
// Ubuntu GCC builds against Bionic libc.so. Use Bionic's sysconf selector.
#define _SC_PAGESIZE 0x0027
extern long sysconf(int);
#endif

typedef unsigned U;
extern void *dlopen(const char*,int),*dlsym(void*,const char*);
extern char *dlerror(void);
extern int __android_log_print(int,const char*,const char*,...);
extern void *fopen(const char*,const char*);
extern char *fgets(char*,int,void*);
extern int fclose(void*),sscanf(const char*,const char*,...);
extern int fcntl(int,int,...),mprotect(void*,size_t,int);
extern int open(const char*,int,...),close(int);
extern void *mmap(void*,unsigned long,int,int,int,long);
extern int *__errno(void);
#define LOG(...) __android_log_print(4,"MaoBridgeTest",__VA_ARGS__)

typedef void* (*MmapFn)(void*,unsigned long,int,int,int,long);
typedef int (*PrctlFn)(int,unsigned long,unsigned long,unsigned long,unsigned long);
typedef int (*FdsanSetLevelFn)(int);
typedef intptr_t SysArg;
typedef SysArg (*RawSyscallFn)(SysArg,SysArg,SysArg,SysArg,SysArg,SysArg,SysArg);
static MmapFn orig_mmap;
static PrctlFn orig_prctl;
static RawSyscallFn orig_raw_syscall;
static RawSyscallFn orig_libc_syscall;
static PrctlFn orig_libc_prctl;
static FdsanSetLevelFn orig_fdsan_set_level;
static int g_is_heybox;

static SysArg heybox_openat_path(SysArg path){
 if(g_is_heybox && path && strstr((const char*)path,"exported_default_prop"))
  return (SysArg)"/vendor/etc/.heybox_prop";
 return path;
}

static void* mmap_for_guest(MmapFn original,void* addr,unsigned long len,int prot,int flags,int fd,long off){
 // UC U4 WebView (Taobao) probes read-only memfds with MAP_PRIVATE|PROT_READ|PROT_WRITE
 // when /dev/ashmem is absent. Linux F_SEAL_FUTURE_WRITE only blocks MAP_SHARED, not MAP_PRIVATE.
 // Reject the 1-page probe with EPERM on write-sealed memfds so u4ashmem detects read-only accurately.
 if(!addr && prot==3 && flags==2 && fd>=0 && off==0){
  long page_size=sysconf(_SC_PAGESIZE);
  if(page_size>1 && !(page_size & (page_size-1)) && len==(unsigned long)page_size){
   int seals=fcntl(fd,1034);
   if(seals>0 && (seals & 0x18)){
    *__errno()=1;
    return (void*)-1;
   }
  }
 }
 return original(addr,len,prot,flags,fd,off);
}

static void* hook_mmap(void* addr,unsigned long len,int prot,int flags,int fd,long off){
 return mmap_for_guest(orig_mmap,addr,len,prot,flags,fd,off);
}

static int hook_prctl(int opt,unsigned long a2,unsigned long a3,unsigned long a4,unsigned long a5){
 // ARM64 Chromium renderers (JD libd6webviewchromium) install ARM64 seccomp-bpf filters
 // via PR_SET_SECCOMP/SECCOMP_MODE_FILTER that trigger SIGSYS (31) under x86_64 kernels.
 if(opt==22 && a2==2)return 0;
 return orig_prctl(opt,a2,a3,a4,a5);
}

static SysArg hook_raw_syscall(SysArg nr,SysArg a1,SysArg a2,SysArg a3,SysArg a4,SysArg a5,SysArg a6){
 // Block seccomp-bpf filter installation (x86_64 seccomp=317, prctl=157) which triggers SIGSYS 31 under ARM64 filters.
 if(nr==317 && a1==1)return 0;
 if(nr==157 && a1==22 && a2==2)return 0;
 if(nr==257)a2=heybox_openat_path(a2);
 return orig_raw_syscall(nr,a1,a2,a3,a4,a5,a6);
}

static SysArg hook_libc_syscall(SysArg nr,SysArg a1,SysArg a2,SysArg a3,SysArg a4,SysArg a5,SysArg a6){
 if(nr==317 && a1==1)return 0;
 if(nr==157 && a1==22 && a2==2)return 0;
 if(nr==257)a2=heybox_openat_path(a2);
 SysArg r=orig_libc_syscall(nr,a1,a2,a3,a4,a5,a6);
 // After ARM64 guest fork() (x86_64 __NR_clone=56 without CLONE_VM=0x100),
 // Berberis ResetAllExecRegions -> TinyLoader/linker64 may reuse fds carrying
 // stale pre-fork Bionic fdsan tags. Disable fdsan abort in the child only.
 if(nr==56 && !(a1 & 0x100) && r==0 && orig_fdsan_set_level)
  orig_fdsan_set_level(0);
 return r;
}

static int hook_libc_prctl(int opt,unsigned long a2,unsigned long a3,unsigned long a4,unsigned long a5){
 if(opt==22 && a2==2)return 0;
 return orig_libc_prctl(opt,a2,a3,a4,a5);
}

static void patch_got(uintptr_t slot,void* expected,void* replacement){
 struct route_page_range span;
 void* current;
 if(!slot || route_page_span(slot,sizeof current,sysconf(_SC_PAGESIZE),&span)!=PAGES_OK)return;
 // A slot spanning two pages need not be naturally aligned.
 __builtin_memcpy(&current,(const void*)slot,sizeof current);
 if(current!=expected)return;
 if(mprotect((void*)span.begin,span.length,PAGE_READ|PAGE_WRITE)==0)
  __builtin_memcpy((void*)slot,&replacement,sizeof replacement);
}

// XHS only: legacy bridges already wrap regular RegisterNatives callbacks.
// Do not pass through untranslatable addresses or CriticalNative methods.
struct Bridge {
 U version;
 void *init,*load;
 void*(*symbol)(void*,const char*,const char*,U);
 void *supported,*env;
 _Bool(*compatible)(U);
 void* rest[11];
 void*(*symbol7)(void*,const char*,const char*,U,int);
 const void*(*ptr7)(const void*,const char*,U,int);
 _Bool(*guest)(const void*);
};
_Static_assert(sizeof(struct Bridge)==168, "Expected x86_64 NativeBridge V8");
_Static_assert(__builtin_offsetof(struct Bridge,symbol7)==144, "Expected V6 prefix");
struct Bridge NativeBridgeItf;
static const struct Bridge *old;
static void*(*instance)(void);
static _Bool(*execAddr)(void*,uintptr_t);
static _Bool guest(const void *p){return p && execAddr(instance(),(uintptr_t)p);}
static void* symbol7(void*h,const char*n,const char*s,U l,int t){
 if(t!=1){LOG("unsupported symbol type %d",t);return 0;}
 return old->symbol(h,n,s,l);
}
static const void *ptr7(const void*p,const char*s,U l,int t){
 (void)s;(void)l;
 if(!p||t!=1||guest(p)){LOG("unsupported ptr type %d guest %d",t,guest(p));return 0;}
 void*f=fopen("/proc/self/maps","r");
 char b[512],m[5];uintptr_t a,z,x=(uintptr_t)p;
 if(!f)return 0;
 int ok=0;
 while(fgets(b,sizeof b,f)){
  if(sscanf(b,"%" SCNxPTR "-%" SCNxPTR " %4s",&a,&z,m)==3&&a<=x&&x<z){ok=m[2]=='x';break;}
 }
 fclose(f);
 static int seen;
 if(!__atomic_exchange_n(&seen,1,__ATOMIC_RELAXED)||!ok)LOG("regular host entry executable %d",ok);
 return ok?p:0;
}
static _Bool supports(U v){return (v==7||v==8)||old->compatible(v);}

static MmapFn orig_mmap_r14;
static PrctlFn orig_prctl_r14;
static RawSyscallFn orig_raw_syscall_r14;

static void* hook_mmap_r14(void* addr,unsigned long len,int prot,int flags,int fd,long off){
 return mmap_for_guest(orig_mmap_r14,addr,len,prot,flags,fd,off);
}

static int hook_prctl_r14(int opt,unsigned long a2,unsigned long a3,unsigned long a4,unsigned long a5){
 if(opt==22 && a2==2)return 0;
 return orig_prctl_r14(opt,a2,a3,a4,a5);
}

static SysArg hook_raw_syscall_r14(SysArg nr,SysArg a1,SysArg a2,SysArg a3,SysArg a4,SysArg a5,SysArg a6){
 if(nr==317 && a1==1)return 0;
 if(nr==157 && a1==22 && a2==2)return 0;
 if(nr==257)a2=heybox_openat_path(a2);
 return orig_raw_syscall_r14(nr,a1,a2,a3,a4,a5,a6);
}

typedef _Bool (*Init)(const void*,const char*,const char*);
static Init normal;

static _Bool choose(const void*cb,const char*cache,const char*isa){
 if(cache && strstr(cache,"com.max.xiaoheihe")){
  g_is_heybox=1;
  // Remap Zygote-inherited exported_default_prop to qemu=1 snapshot exclusively for Heybox
  int pfd=open("/vendor/etc/.heybox_prop",0);
  if(pfd>=0){
   void*mf=fopen("/proc/self/maps","r");
   if(mf){
    char lb[512];uintptr_t sa,ea;
    while(fgets(lb,sizeof lb,mf)){
     if(strstr(lb,"exported_default_prop") && sscanf(lb,"%" SCNxPTR "-%" SCNxPTR,&sa,&ea)==2){
      mmap((void*)sa,ea-sa,1,0x12,pfd,0); // PROT_READ, MAP_PRIVATE|MAP_FIXED
     }
    }
    fclose(mf);
   }
   close(pfd);
  }
 }
 int use_r14 = cache && (
   !strcmp(cache,"/data/user/0/com.xingin.xhs/code_cache") ||
   !strcmp(cache,"/data/data/com.xingin.xhs/code_cache")
 );
 if(!use_r14){
   LOG("default runtime");
   return normal(cb,cache,isa);
 }
 void*h=dlopen("/system/lib64/libmao_translation.so",2);
 if(!h){LOG("load %s",dlerror());return 0;}
 old=dlsym(h,"NativeBridgeItf");
 instance=dlsym(h,"_ZN15ndk_translation14GuestMapShadow11GetInstanceEv");
 execAddr=dlsym(h,"_ZNK15ndk_translation14GuestMapShadow10IsExecAddrEm");
 if(!old||old->version!=6||!instance||!execAddr){LOG("ABI mismatch");return 0;}
 orig_mmap_r14=dlsym(h,"_ZN15ndk_translation12MmapForGuestEPvmiiil");
 orig_prctl_r14=dlsym(h,"_ZN15ndk_translation13PrctlForGuestEimmmm");
 orig_raw_syscall_r14=dlsym(h,"ndk_translation_RawSyscallImpl");
 if(orig_mmap_r14){
  uintptr_t b14=(uintptr_t)orig_mmap_r14 - 0x210ab0UL;
  patch_got(b14 + 0x250df0UL,(void*)orig_mmap_r14,(void*)hook_mmap_r14);
  if(orig_prctl_r14)patch_got(b14 + 0x250dc8UL,(void*)orig_prctl_r14,(void*)hook_prctl_r14);
  if(orig_raw_syscall_r14)patch_got(b14 + 0x250fb8UL,(void*)orig_raw_syscall_r14,(void*)hook_raw_syscall_r14);
 }
 __builtin_memcpy(&NativeBridgeItf,old,144);
 NativeBridgeItf.symbol7=symbol7;
 NativeBridgeItf.ptr7=ptr7;
 NativeBridgeItf.guest=guest;
 NativeBridgeItf.compatible=supports;
 NativeBridgeItf.version=8;
 LOG("r14 regular JNI adapter ready");
 return ((Init)old->init)(cb,cache,isa);
}
__attribute__((constructor)) static void setup(void){
 void*h=dlopen("/system/lib64/libmao16main.so",2);
 if(!h){LOG("default load %s",dlerror());return;}
 const struct Bridge*core=dlsym(h,"NativeBridgeItf");
 if(!core||core->version!=8||core==&NativeBridgeItf){LOG("default ABI mismatch");return;}
 orig_mmap=dlsym(h,"_ZN8berberis12MmapForGuestEPvmiiil");
 orig_prctl=dlsym(h,"_ZN8berberis13PrctlForGuestEimmmm");
 orig_raw_syscall=dlsym(h,"berberis_RawSyscallImpl");
 if(orig_mmap && orig_prctl){
  uintptr_t base=(uintptr_t)orig_mmap - 0x4e6e40UL;
  patch_got(base + 0x58a568UL,(void*)orig_mmap,(void*)hook_mmap);
  patch_got(base + 0x58c428UL,(void*)orig_prctl,(void*)hook_prctl);
  if(orig_raw_syscall)
   patch_got(base + 0x58c490UL,(void*)orig_raw_syscall,(void*)hook_raw_syscall);
  void* libc=dlopen("libc.so",2);
  if(libc){
   orig_libc_syscall=dlsym(libc,"syscall");
   orig_libc_prctl=dlsym(libc,"prctl");
   orig_fdsan_set_level=dlsym(libc,"android_fdsan_set_error_level");
   if(orig_libc_syscall)
    patch_got(base + 0x58a5b0UL,(void*)orig_libc_syscall,(void*)hook_libc_syscall);
   if(orig_libc_prctl)
    patch_got(base + 0x58c4b0UL,(void*)orig_libc_prctl,(void*)hook_libc_prctl);
  }
 }
 NativeBridgeItf=*core;
 normal=core->init;
 NativeBridgeItf.init=choose;
}
