// Android 16 x86_64 Berberis. Translate direct ANativeWindow calls.
// Only for this local system ABI. No package names or app offsets.
using Word=unsigned long;
extern "C" void* dlopen(const char*,int);
extern "C" void* dlsym(void*,const char*);
extern "C" char* dlerror();
extern "C" int __android_log_print(int,const char*,const char*,...);
namespace berberis {
struct ThreadState;
using Adapter=void (*)(const void*,ThreadState*);
void MakeTrampolineCallable(Word,bool,Adapter,const void*,const char*);
}
extern "C" int query(const void*,int,int*) asm("_ZN7android7Surface10hook_queryEPK13ANativeWindowiPi");
extern "C" int windowOp(void*,int,...) asm("_ZN7android7Surface12hook_performEP13ANativeWindowiz");
#include <stdarg.h>
#include <stdlib.h>
#include <initializer_list>
using Perform=int(*)(void*,int,va_list);
using Listener=int(*)(void*,Perform,void*,int,va_list);
extern "C" int ANativeWindow_setPerformInterceptor(void*,Listener,void*);
extern "C" int I420ToABGR(const unsigned char*,int,const unsigned char*,int,const unsigned char*,int,unsigned char*,int,int,int);
struct Buffer {int w,h,stride,format;unsigned char* bits; unsigned reserved[6];};
struct Frame {void* win;Buffer out;unsigned char* pixels;int stride;};
// Android 16 system/window.h operations: 9 set format, 11 lock, 12 post.
// Each locked window owns one conversion buffer until the matching post.
// This is the software renderer path only. Never hand YV12 to ANGLE here.
static Frame slots[16];
static int call(Perform next,void*w,int op,...){
 va_list args;va_start(args,op);int rc=next(w,op,args);va_end(args);return rc;
}
static constexpr int YV12=0x32315659;
static int perform(void*w,Perform next,void*,int op,va_list args){
 if(op==11){
  int fmt=0;query(w,2,&fmt);
  static int seen;
  if(__atomic_fetch_add(&seen,1,__ATOMIC_RELAXED)<3)__android_log_print(4,"SurfaceCompat","lock format %d",fmt);
  if(fmt!=YV12)return next(w,op,args);
  va_list copy;va_copy(copy,args);auto buf=va_arg(copy,Buffer*);va_end(copy);
  if(!buf)return -22;
  Frame* f=nullptr;
  for(auto& s:slots){void* empty=nullptr;if(__atomic_compare_exchange_n(&s.win,&empty,w,false,__ATOMIC_ACQ_REL,__ATOMIC_RELAXED)){f=&s;break;}}
  if(!f)return -12;
  int rc=call(next,w,9,1);
  if(!rc){rc=next(w,op,args);if(rc)call(next,w,9,YV12);}
  if(rc){__atomic_store_n(&f->win,nullptr,__ATOMIC_RELEASE);return rc;}
  f->out=*buf;
  if(buf->format==1 && buf->stride>=buf->w && buf->stride<=16384 && buf->bits && buf->w>0 && buf->h>0 && buf->w<=8192 && buf->h<=8192 && !(buf->w%2||buf->h%2)){
   f->stride=(buf->w+15)&~15;
   int chroma=(f->stride/2+15)&~15;
   f->pixels=(unsigned char*)calloc(f->stride+chroma,buf->h);
   if(f->pixels){buf->bits=f->pixels;buf->format=YV12;buf->stride=f->stride;return 0;}
  }
  call(next,w,12);call(next,w,9,YV12);__atomic_store_n(&f->win,nullptr,__ATOMIC_RELEASE);return -12;
 }
 if(op==12){
  for(auto& s:slots)if(__atomic_load_n(&s.win,__ATOMIC_ACQUIRE)==w && s.pixels){
   auto& b=s.out;int cs=(s.stride/2+15)&~15;
   auto v=s.pixels+b.h*s.stride;
   auto u=v+cs*(b.h/2);
   int rc=I420ToABGR(s.pixels,s.stride,u,cs,v,cs,b.bits,b.stride*4,b.w,b.h);
   free(s.pixels);s.pixels=nullptr;
   int post=next(w,op,args);call(next,w,9,YV12);
   static int seen;
   if(__atomic_fetch_add(&seen,1,__ATOMIC_RELAXED)<3 || rc || post)__android_log_print(4,"SurfaceCompat","convert %dx%d %d post %d",b.w,b.h,rc,post);
   __atomic_store_n(&s.win,nullptr,__ATOMIC_RELEASE);
   return rc?rc:post;
  }
 }
 return next(w,op,args);
}
extern "C" void* hostEnv(Word) asm("_ZN8berberis12ToHostJNIEnvENS_9GuestTypeIP7_JNIEnvvEE");
static void draw(const void* fn,berberis::ThreadState* s){
 Word* x=reinterpret_cast<Word*>(s);
 auto env=hostEnv(x[0]);
 x[0]=reinterpret_cast<int(*)(void*)>(const_cast<void*>(fn))(env);
 __android_log_print(4,"SurfaceCompat","draw registration returned %d",int(x[0]));
}
static void windowQuery(const void*,berberis::ThreadState* s){
  // Same register convention as the API 36 nativewindow proxy.
  Word* x=reinterpret_cast<Word*>(s);
  int result=query(reinterpret_cast<const void*>(x[0]),int(x[1]),reinterpret_cast<int*>(x[2]));

  x[0]=static_cast<unsigned>(result);
}
// AArch64 passes these integer and pointer arguments in x0..x4. Translate
// individual system/window.h signatures, never forward a foreign va_list.
static void windowPerform(const void*,berberis::ThreadState* state){
  auto x=reinterpret_cast<Word*>(state);
  auto w=reinterpret_cast<void*>(x[0]);
  int op=int(x[1]),rc=-22;
  switch(op){
    case 0: case 1: case 2: case 4: case 6: case 9: case 10: case 13: case 14:
    case 17: case 19: case 21: case 22: case 25: case 35:
      rc=windowOp(w,op,int(x[2]));break;
    case 5: rc=windowOp(w,op,int(x[2]),int(x[3]),int(x[4]));break;
    case 8: case 15: rc=windowOp(w,op,int(x[2]),int(x[3]));break;
    case 7: case 37: rc=windowOp(w,op,static_cast<long>(x[2]));break;
    case 3: case 23: case 24: case 31: case 36:
      rc=windowOp(w,op,reinterpret_cast<void*>(x[2]));break;
    case 11:
      if(int fmt=0;query(w,2,&fmt)==0 && fmt==YV12)
        ANativeWindow_setPerformInterceptor(w,perform,nullptr);
      rc=windowOp(w,op,reinterpret_cast<Buffer*>(x[2]),reinterpret_cast<void*>(x[3]));break;
    case 12: rc=windowOp(w,op);break;
    case 20: rc=windowOp(w,op,reinterpret_cast<void*>(x[2]),x[3]);break;
    case 30: rc=windowOp(w,op,x[2]);break;
  }
  x[0]=static_cast<unsigned>(rc);
  static unsigned seen;
  if(__atomic_fetch_add(&seen,1,__ATOMIC_RELAXED)<8 || rc==-22)
    __android_log_print(4,"WindowOp","operation %d returned %d",op,rc);
}
extern "C" int ANativeWindow_lock(void*,Buffer*,void*);
#include <string.h>
// Match the API 36 Berberis ProxyLibraryBuilder table. Keep other entries intact.
struct Entry {const char* name;berberis::Adapter adapter;void* target;};
struct Builder {const char* name;Word count;const Entry* entries;};
static int lockWindow(void*w,Buffer*b,void*dirty){
 int format=0;
 if(query(w,2,&format)==0 && format==YV12)ANativeWindow_setPerformInterceptor(w,perform,nullptr);
 return ANativeWindow_lock(w,b,dirty);
}
extern "C" void addWindowSupport(Builder* builder){
 if(!builder->count || builder->count>4096)return;
 auto entries=(Entry*)calloc(builder->count,sizeof(Entry));
 if(!entries)return;
 memcpy(entries,builder->entries,builder->count*sizeof(Entry));
 for(Word i=0;i<builder->count;i++)if(!strcmp(entries[i].name,"ANativeWindow_lock")){
   entries[i].target=reinterpret_cast<void*>(lockWindow);
   __android_log_print(4,"SurfaceCompat","registered lock on %s",builder->name);
 }
 builder->entries=entries;
}
extern "C" Word InitProxyLibrary(void* builder){
  void* original=dlopen("/system/lib64/libmaowindow_original.so",2);
  auto init=original?reinterpret_cast<Word(*)(void*)>(dlsym(original,"InitProxyLibrary")):nullptr;
  if(!init){__android_log_print(6,"SurfaceCompat","original unavailable %s",dlerror());__builtin_trap();}
  Word result=init(builder);
  addWindowSupport((Builder*)builder);
  berberis::MakeTrampolineCallable(reinterpret_cast<Word>(query),true,windowQuery,
    reinterpret_cast<const void*>(query),"ANativeWindow.query");
  berberis::MakeTrampolineCallable(reinterpret_cast<Word>(windowOp),true,windowPerform,
      reinterpret_cast<const void*>(windowOp),"Surface::hook_perform");
  __android_log_print(4,"SurfaceCompat","query and perform registered");
  auto lib=dlopen("libwebviewchromium_plat_support.so",2);
  if(lib)for(auto name:{"_ZN7android19RegisterDrawFunctorEP7_JNIEnv","_ZN7android21RegisterDrawGLFunctorEP7_JNIEnv"}){
    auto fn=dlsym(lib,name);
    if(fn)berberis::MakeTrampolineCallable(reinterpret_cast<Word>(fn),true,draw,fn,name);
  }
  return result;
}
