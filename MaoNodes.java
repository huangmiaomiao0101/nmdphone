import android.accessibilityservice.AccessibilityServiceInfo;
import android.app.UiAutomation;
import android.os.Bundle;
import android.os.HandlerThread;
import android.os.Looper;
import android.os.SystemClock;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityWindowInfo;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.util.ArrayList;
import java.util.List;

// 在 adb shell 的单次会话里复用 Android 控件连接，不监听网络端口。
public final class MaoNodes {
    private static UiAutomation ui;
    private static String pkg;
    private static int visited;
    private static volatile String notice="";
    private static volatile long noticeStart=Long.MAX_VALUE;
    private static String classify(String message) {
        for(String key:new String[]{"风险","频繁","过期","无效","失效","繁忙","网络异常","超时",
                "验证码错误","验证码不正确","错误","不正确","失败","异常","重试","未成功","不成功","成功"})
            if(message.contains(key)) return key;
        return "";
    }
    private static void checkNotice(AccessibilityEvent e) {
        if(e.getEventTime()<noticeStart || !notice.isEmpty() ||
           (e.getEventType()!=AccessibilityEvent.TYPE_NOTIFICATION_STATE_CHANGED &&
            e.getEventType()!=AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) ||
           !pkg.equals(str(e.getPackageName())) || !"android.widget.Toast".equals(str(e.getClassName()))) return;
        notice=classify(e.getText().toString());
    }
    private static void readToast(AccessibilityNodeInfo n,int depth) {
        if(depth>4 || !usable(n) || n.isEditable() || !notice.isEmpty()) return;
        notice=classify(str(n.getText())+" "+str(n.getContentDescription()));
        for(int i=0;i<Math.min(6,n.getChildCount()) && notice.isEmpty();i++) readToast(n.getChild(i),depth+1);
    }
    // Only inspect newly appeared Toast windows belonging to the target package.
    private static void toastWindows(List<Integer> old,boolean baseline) {
        for(AccessibilityWindowInfo w:ui.getWindows()){
            if(w.getType()!=AccessibilityWindowInfo.TYPE_SYSTEM || !"Toast".equals(str(w.getTitle()))) continue;
            if(baseline) old.add(w.getId());
            else if(!old.contains(w.getId())) readToast(w.getRoot(),0);
        }
    }

    private static String str(CharSequence v) { return v == null ? "" : v.toString(); }
    private static final java.util.regex.Pattern PRIVATE = java.util.regex.Pattern.compile(
        "(?:\\+?86[ -]?)?1[3-9](?:[ -]?[\\d*]){9}|\\d{17}[\\dXx]|[\\w.+-]{1,64}@[\\w.-]+\\.\\w+"+
        "|(?:验证码|动态码|短信码|取件码|小红书号|抖音号|微信号|收货地址|收货人|订单编号|订单号)\\s*[:：为]?\\s*[^，。\\n]+");
    private static int maxChars, remaining, skip;
    private static String cut;
    private static boolean layout;
    private static void putLabel(JSONObject o,String key,CharSequence value) throws Exception {
        String s=PRIVATE.matcher(str(value)).replaceAll("[已隐藏]");
        int end=Math.min(s.length(),Math.min(maxChars,remaining));
        if(end<s.length()) {
            if(end>0 && Character.isHighSurrogate(s.charAt(end-1))) end--;
            o.put(key+"Length",s.length());
        }
        remaining-=end;
        o.put(key,s.substring(0,end));
    }
    private static boolean usable(AccessibilityNodeInfo n) {
        return n != null && pkg.equals(str(n.getPackageName())) && n.isVisibleToUser() && !n.isPassword();
    }
    private static JSONObject describe(AccessibilityNodeInfo n) throws Exception {
        JSONObject o = new JSONObject();
        o.put("id",str(n.getViewIdResourceName()).replace(pkg+":id/",""));
        o.put("class",str(n.getClassName()).replace("android.widget.",""));
        if (!n.isEditable()) {
            putLabel(o,"text",n.getText());
            putLabel(o,"desc",n.getContentDescription());
        }
        if(layout) {
            android.graphics.Rect rect=new android.graphics.Rect();
            n.getBoundsInScreen(rect);
            o.put("bounds",new JSONArray().put(rect.left).put(rect.top).put(rect.right).put(rect.bottom));
        }
        if (n.isEditable()) o.put("editable",true).put("focused",n.isFocused());
        if (n.isClickable()) o.put("clickable",true);
        if (n.isScrollable()) {
            android.graphics.Rect rect=new android.graphics.Rect();
            n.getBoundsInScreen(rect);
            o.put("scrollable",true).put("width",rect.width()).put("height",rect.height());
        }
        if (n.isCheckable()) o.put("checked",n.isChecked());
        if (n.isSelected()) o.put("selected",true);
        if (!n.isEnabled()) o.put("enabled",false);
        return o;
    }
    private static void collect(AccessibilityNodeInfo n,JSONArray out,int depth,int limit,int parent) throws Exception {
        if(n==null || n.isPassword()) return;
        if(depth>80 || ++visited>4096) {cut="tree";return;}
        if (usable(n) && (n.isClickable() || n.isEditable() || n.isScrollable() ||
                n.getText()!=null || n.getContentDescription()!=null)) {
            if(skip>0) skip--;
            else {
                if(out.length()>=limit || remaining==0) {cut=remaining==0?"characters":"nodes";return;}
                JSONObject item=describe(n);
                if(layout && parent>=0) item.put("parent",parent);
                if(n.isClickable()) parent=out.length();
                out.put(item);
            }
        }
        for(int i=0;i<n.getChildCount() && cut.isEmpty();i++)
            collect(n.getChild(i),out,depth+1,limit,parent);
    }
    private static boolean matches(AccessibilityNodeInfo n,String id,String text) {
        if(!usable(n) || (!id.isEmpty() && !id.equals(n.getViewIdResourceName()))) return false;
        return text.isEmpty() || text.equals(str(n.getText())) || text.equals(str(n.getContentDescription()));
    }
    private static void scan(AccessibilityNodeInfo n,String id,String text,List<AccessibilityNodeInfo> out,int depth,boolean edit,boolean click) throws Exception {
        if(n==null || n.isPassword()) return;
        if(++visited>4096 || depth>80) throw new Exception("incomplete node scan");
        if((!edit || n.isEditable()) && (!click || n.isClickable()) && matches(n,id,text)) out.add(n);
        for(int i=0;i<n.getChildCount();i++) scan(n.getChild(i),id,text,out,depth+1,edit,click);
    }
    private static boolean scrollMatch(AccessibilityNodeInfo n,String type,boolean tall){
        if(!n.isScrollable() || !type.equals(str(n.getClassName()).replace("android.widget.","")))return false;
        if(!tall)return true;
        android.graphics.Rect rect=new android.graphics.Rect();
        n.getBoundsInScreen(rect);
        return rect.width()>0 && rect.height()>rect.width();
    }
    private static JSONObject run(JSONObject q) throws Exception {
        String op=q.getString("op");
        layout=q.optBoolean("layout",false);
        maxChars=Math.max(1,Math.min(65536,q.optInt("maxChars",160)));
        remaining=131072;
        String id=q.optString("id"), text=q.optString("text");
        if (!id.isEmpty() && !id.contains(":id/")) id=pkg+":id/"+id;
        boolean singleEditor=op.equals("fill") && q.optBoolean("singleEditor",false);
        String scrollClass=q.optString("scrollClass");
        boolean tall=q.optBoolean("tall",false);
        if(tall && scrollClass.isEmpty())throw new Exception("tall requires scrollClass");
        if(!scrollClass.isEmpty() && !op.equals("scroll") && !op.equals("find"))
            throw new Exception("scrollClass only supports find and scroll");
        if (id.isEmpty() && text.isEmpty() && !op.equals("list") && !singleEditor && scrollClass.isEmpty()) throw new Exception("selector required");
        long until=SystemClock.elapsedRealtime()+Math.max(0,Math.min(q.optInt("waitMs",1200),8000));
        List<AccessibilityNodeInfo> found=new ArrayList<>();
        while(true) {
            AccessibilityNodeInfo root=ui.getRootInActiveWindow();
            if (root!=null && !pkg.equals(str(root.getPackageName()))) throw new Exception("different foreground: "+root.getPackageName());
            if(root!=null) {
                if (op.equals("list")) {
                    JSONArray out=new JSONArray(); visited=0;
                    int limit=Math.max(1,Math.min(q.optInt("limit",120),4096));
                    cut=""; remaining=131072;
                    skip=Math.max(0,q.optInt("offset",0));
                    collect(root,out,0,limit,-1);
                    // A WebView can expose its shell before Chromium publishes children.
                    // Keep the same accessibility session alive and retry reads only.
                    if(limit>1 && out.length()==1 &&
                       "android.webkit.WebView".equals(out.getJSONObject(0).optString("class")) &&
                       SystemClock.elapsedRealtime()<until) {
                        SystemClock.sleep(120);
                        continue;
                    }
                    JSONObject page=new JSONObject().put("nodes",out).put("limited",!cut.isEmpty());
                    if(!cut.isEmpty()) page.put("limitReason",cut);
                    return page;
                }
                if(op.equals("fill") || !scrollClass.isEmpty() || q.optBoolean("scan",false)) {
                    visited=0;
                    scan(root,id,text,found,0,op.equals("fill"),q.optBoolean("clickable",false));
                    if(q.optBoolean("focused",false)) found.removeIf(n -> !n.isFocused());
                    if(!scrollClass.isEmpty()) found.removeIf(n -> !scrollMatch(n,scrollClass,tall));
                } else {
                    List<AccessibilityNodeInfo> candidates=id.isEmpty() ?
                        root.findAccessibilityNodeInfosByText(text) : root.findAccessibilityNodeInfosByViewId(id);
                    for(AccessibilityNodeInfo n:candidates) {
                        if(matches(n,id,text) && (!q.optBoolean("clickable",false) || n.isClickable()))
                            found.add(n);
                    }
                }
            }
            if(!found.isEmpty() || SystemClock.elapsedRealtime()>=until) break;
            SystemClock.sleep(80);
        }
        if (op.equals("list")) throw new Exception("active window has no accessibility root");
        JSONObject result=new JSONObject().put("count",found.size());
        if (op.equals("find")) {
            JSONArray arr=new JSONArray();
            for(AccessibilityNodeInfo n:found) {
                if(arr.length()>=Math.max(1,Math.min(4096,q.optInt("limit",30))) || remaining==0) {
                    result.put("limited",true).put("limitReason",remaining==0?"characters":"nodes");break;
                }
                arr.put(describe(n));
            }
            return result.put("nodes",arr);
        }
        if (found.size()!=1) throw new Exception("expected one match, got "+found.size());
        AccessibilityNodeInfo n=found.get(0);
        if (!n.refresh() || !matches(n,id,text) || !n.isEnabled()) throw new Exception("stale or disabled");
        if(!scrollClass.isEmpty() && !scrollMatch(n,scrollClass,tall))
            throw new Exception("scroll target changed");
        if(op.equals("fill") && q.optBoolean("focused",false) && !n.isFocused())
            throw new Exception("editor focus changed");
        int action;
        Bundle args=null;
        if (op.equals("click")) {
            for(int i=0;i<5 && !n.isClickable();i++) {
                n=n.getParent();
                if(!usable(n) || !n.isEnabled()) throw new Exception("no clickable parent");
            }
            if(!n.isClickable()) throw new Exception("not clickable");
            action=AccessibilityNodeInfo.ACTION_CLICK;
        } else if(op.equals("fill") && n.isEditable()) {
            args=new Bundle();
            args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE,q.getString("value"));
            action=AccessibilityNodeInfo.ACTION_SET_TEXT;
        } else if(op.equals("scroll") && n.isScrollable()) {
            action=q.optBoolean("back")?AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD:AccessibilityNodeInfo.ACTION_SCROLL_FORWARD;
        } else throw new Exception("unsupported operation on this node");
        AccessibilityNodeInfo active=ui.getRootInActiveWindow();
        if(!usable(n) || active==null || active.getWindowId()!=n.getWindowId() || !pkg.equals(str(active.getPackageName())))
            throw new Exception("window changed");
        if(!n.performAction(action,args)) throw new Exception("action not accepted");
        if(op.equals("fill") && q.optBoolean("verifyDigits",false)) {
            String expected=q.getString("value");
            if(!expected.matches("[0-9]+")) throw new Exception("digits required");
            SystemClock.sleep(180);
            if(!n.refresh() || !usable(n) || !expected.equals(str(n.getText()).replaceAll("[^0-9]","")))
                throw new Exception("editor did not retain the expected digits");
            result.put("verified",true);
        }
        return result.put("accepted",true);
    }
    public static void main(String[] args) throws Exception {
        pkg=args[0];
        if (!pkg.equals("com.max.xiaoheihe") && !pkg.equals("com.xingin.xhs") &&
            !pkg.equals("com.ss.android.ugc.aweme") && !pkg.equals("com.jingdong.app.mall") &&
            !pkg.equals("com.taobao.taobao") && !pkg.equals("com.xunmeng.pinduoduo")) throw new Exception("unknown package");
        // Android 16 的 AccessibilityInteractionClient 需要进程主 Looper。
        if (Looper.getMainLooper()==null) Looper.prepareMainLooper();
        HandlerThread ht=new HandlerThread("MaoNodes");
        ht.start();
        try {
            Object conn=Class.forName("android.app.UiAutomationConnection").getConstructor().newInstance();
            ui=UiAutomation.class.getConstructor(Looper.class,Class.forName("android.app.IUiAutomationConnection")).newInstance(ht.getLooper(),conn);
            UiAutomation.class.getMethod("connect",int.class).invoke(ui,UiAutomation.FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES);
            AccessibilityServiceInfo service=ui.getServiceInfo();
            service.notificationTimeout=0;
            service.flags|=AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS|AccessibilityServiceInfo.FLAG_INCLUDE_NOT_IMPORTANT_VIEWS;
            ui.setServiceInfo(service);
            ui.setOnAccessibilityEventListener(MaoNodes::checkNotice);
            BufferedReader in=new BufferedReader(new InputStreamReader(System.in,"UTF-8"));
            String line;
            while((line=in.readLine())!=null && !line.isEmpty()) {
                long start=SystemClock.elapsedRealtime();
                JSONObject result;
                try {
                    JSONObject q=new JSONObject(line);
                    int delay=Math.max(0,Math.min(3000,q.optInt("noticeMs")));
                    List<Integer> old=new ArrayList<>();
                    boolean poll=delay>0;
                    if(poll) try {
                        int flag=AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS;
                        if((service.flags&flag)==0){service.flags|=flag;ui.setServiceInfo(service);}
                        toastWindows(old,true);
                    } catch(RuntimeException ignored){poll=false;}
                    notice="";
                    noticeStart=delay>0?SystemClock.uptimeMillis():Long.MAX_VALUE;
                    result=run(q);
                    if(delay>0){
                        long end=SystemClock.uptimeMillis()+delay;
                        while(SystemClock.uptimeMillis()<end){
                            if(poll && notice.isEmpty()) try {toastWindows(old,false);}
                            catch(RuntimeException ignored){poll=false;}
                            long left=end-SystemClock.uptimeMillis();
                            if(left>0) SystemClock.sleep(poll && notice.isEmpty()?Math.min(left,180):left);
                        }
                        noticeStart=Long.MAX_VALUE;
                        if(!notice.isEmpty()) result.put("notice",notice);
                    }
                }
                catch(Exception ex) {result=new JSONObject().put("error",ex.getClass()==Exception.class?ex.toString():ex.getClass().getSimpleName());}
                System.out.println(result.put("ms",SystemClock.elapsedRealtime()-start).toString());
                System.out.flush();
                if(result.has("error")) break;
            }
        } finally {
            ht.quitSafely();
            if(ui!=null) UiAutomation.class.getMethod("disconnect").invoke(ui);
        }
    }
}
