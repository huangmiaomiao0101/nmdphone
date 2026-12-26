import java.net.*;
import javax.net.ssl.*;
public class MaoNetCheck {
 public static void main(String[] args) throws Exception {
  for(String host:args){
   long start=System.nanoTime();
   try {
    InetAddress[] ips=InetAddress.getAllByName(host);
    long dns=(System.nanoTime()-start)/1000000;
    try(Socket raw=new Socket()){
     raw.connect(new InetSocketAddress(ips[0],443),5000);
     SSLSocket socket=(SSLSocket)((SSLSocketFactory)SSLSocketFactory.getDefault()).createSocket(raw,host,443,true);
     socket.setSoTimeout(6000);
     long tcp=(System.nanoTime()-start)/1000000;
     SSLParameters p=socket.getSSLParameters();
     p.setEndpointIdentificationAlgorithm("HTTPS");
     p.setServerNames(java.util.Collections.singletonList(new SNIHostName(host)));
     socket.setSSLParameters(p);
     socket.startHandshake();
     System.out.println(host+" "+ips[0].getHostAddress()+" "+socket.getSession().getProtocol()+" dns="+dns+" tcp="+(tcp-dns)+" tls="+((System.nanoTime()-start)/1000000-tcp));
     Thread.sleep(1600);
     socket.close();
    }
   }catch(Throwable e){ System.out.println(host+" "+e.getClass().getSimpleName()+" "+e.getMessage());}
  }
  System.exit(0);
 }
}
