package local.corebook;

import android.app.*;
import android.os.*;
import android.widget.*;
import android.text.InputType;
import java.net.*;
import java.util.concurrent.*;
import org.json.*;

public class Monitor extends Activity {
    private final Handler ui=new Handler(Looper.getMainLooper());
    private final ExecutorService io=Executors.newSingleThreadExecutor();
    private TextView status;
    private String address, token;
    private int generation;
    private boolean visible;
    private int failures;
    private String previous="";
    private void alert(String text){
        if(text.equals(previous))return;
        NotificationManager nm=getSystemService(NotificationManager.class);
        if(text.isEmpty()){nm.cancel(7);previous="";return;}
        if(!nm.areNotificationsEnabled())return;
        nm.notify(7,new Notification.Builder(this,"pc")
            .setSmallIcon(android.R.drawable.stat_notify_error)
            .setContentTitle("PC monitor").setContentText(text)
            .setVisibility(Notification.VISIBILITY_PRIVATE).setAutoCancel(true).build());
        previous=text;
    }

    public void onCreate(Bundle b){
        super.onCreate(b);
        LinearLayout box=new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(44,72,44,32);
        TextView title=new TextView(this);
        title.setText("CoreBook Watch");
        title.setTextSize(24);
        box.addView(title);
        EditText host=new EditText(this), key=new EditText(this);
        host.setHint("PC name e.g. pc.example.ts.net");
        host.setSingleLine(true);
        host.setText(getPreferences(0).getString("host",""));
        key.setHint("Private session code");
        key.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_PASSWORD);
        key.setSaveEnabled(false);
        key.setImportantForAutofill(4);
        box.addView(host); box.addView(key);
        Button button=new Button(this);
        button.setText("Connect over Tailscale");
        box.addView(button);
        getSystemService(NotificationManager.class).createNotificationChannel(
            new NotificationChannel("pc","PC warnings",NotificationManager.IMPORTANCE_DEFAULT));
        Button enable=new Button(this);
        enable.setText("Allow notifications");
        enable.setOnClickListener(v->{
            if(Build.VERSION.SDK_INT>=33)requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"},41);
            else Toast.makeText(this,"Check notification settings for CoreBook",Toast.LENGTH_SHORT).show();
        });
        box.addView(enable);
        Button save=new Button(this),clear=new Button(this);
        save.setText("Remember connection + periodic checks");
        clear.setText("Forget connection and stop checks");
        box.addView(save);box.addView(clear);
        TextView info=new TextView(this);
        info.setText("Connect first. Optional checks run about every 15 minutes or later. Android may delay them. Keep Tailscale connected.");
        box.addView(info);
        save.setOnClickListener(v->{
            if(token==null || !status.getText().toString().startsWith("LIVE")){info.setText("Wait for a live reading first.");return;}
            if(!getSystemService(NotificationManager.class).areNotificationsEnabled()){info.setText("Allow notifications first.");return;}
            try{Watch.save(this,address,token);info.setText("Periodic checks enabled. Pairing saved on this device.");}
            catch(Exception e){info.setText("Unable to enable checks. Try again.");}
        });
        clear.setOnClickListener(v->{
            generation++; token=null; address=null; key.setText("");host.setText("");
            getPreferences(0).edit().clear().apply();Watch.clear(this);alert("");
            status.setText("");info.setText("Connection forgotten. Checks stopped.");
        });
        status=new TextView(this); status.setTextSize(18);
        box.addView(status);
        ScrollView scroll=new ScrollView(this); scroll.addView(box); setContentView(scroll);
        try{
            String[] pair=Watch.load(this);
            if(pair!=null){address=pair[0];token=pair[1];info.setText("Saved connection · "+Watch.last(this));}
        }catch(Exception e){info.setText("Pair again to restore checks.");}
        button.setOnClickListener(v->{
            String h=host.getText().toString().trim().toLowerCase(java.util.Locale.ROOT);
            String k=key.getText().toString().trim();
            if(!h.matches("[a-z0-9-]+\\.[a-z0-9-]+\\.ts\\.net")||!k.matches("[0-9a-f]{16}")){
                status.setText("Enter the PC DNS name only and its 16-character code.");return;
            }
            Watch.clear(this);info.setText("After connecting, tap Remember to enable periodic checks.");
            getPreferences(0).edit().putString("host",h).apply();
            address="https://"+h+":8443/metrics?latest=1"; token=k; key.setText("");
            generation++; status.setText("Connecting..."); poll(generation);
        });
    }
    protected void onResume(){super.onResume();visible=true;if(token!=null)poll(++generation);}
    protected void onPause(){visible=false;generation++;ui.removeCallbacksAndMessages(null);super.onPause();}
    private void poll(int id){
        if(!visible||generation!=id)return;
        String endpoint=address, secret=token;
        io.execute(()->{
            HttpURLConnection conn=null;
            String message; String warning="";
            boolean retry=true;
            try{
                conn=(HttpURLConnection)new URL(endpoint).openConnection();
                conn.setRequestProperty("User-Agent","CoreBookWatch/3 Android");conn.setConnectTimeout(5000);conn.setReadTimeout(5000);
                conn.setInstanceFollowRedirects(false);conn.setUseCaches(false);
                conn.setRequestProperty("Authorization","Bearer "+secret);
                if(conn.getResponseCode()==401){message="Enter the current PC session code.";retry=false;}
                else if(conn.getResponseCode()!=200)throw new java.io.IOException();
                else try(java.io.BufferedReader in=new java.io.BufferedReader(new java.io.InputStreamReader(conn.getInputStream()))){
                    JSONArray list=new JSONArray(in.readLine());
                    JSONObject x=list.getJSONObject(list.length()-1);
                    long ts=x.getLong("ts");
                    JSONObject temp=x.optJSONObject("temperature");
                    String sensor=temp==null?"Unavailable":temp.getString("source")+"  "+temp.getInt("celsius")+" C";
                    if(Math.abs(System.currentTimeMillis()/1000-ts)>20)warning="Readings are stale";
                    else if(temp!=null && "CPU".equals(temp.optString("source")) && temp.getInt("celsius")>=90)warning="CPU temperature at least 90 C";
                    else if(x.getDouble("free")<1)warning="Less than 1 GiB RAM available";
                    else if(x.getDouble("disk")<10)warning="Less than 10 GiB disk space available";
                    message=(Math.abs(System.currentTimeMillis()/1000-ts)>20?"STALE":"LIVE")+"   "+new java.util.Date(ts*1000)
                      +"\n\n"+x.getString("plan")+"\n"+x.getString("ac")+"   "+x.getString("charge")
                      +"\n\nCPU   "+x.getInt("cpu")+"%\nRAM   "+x.getInt("ram")+"%\nAvailable   "+x.getDouble("free")+" GiB\nDisk free   "+x.getDouble("disk")+" GiB\nTemperature   "+sensor;
                }
            }catch(Exception e){message="Offline. Check Tailscale and the PC monitor. Retrying...";}
            finally{if(conn!=null)conn.disconnect();}
            final String notice=warning; final String result=message; final boolean again=retry;
            ui.post(()->{if(generation!=id||!visible)return;status.setText(result);
                failures=result.startsWith("Offline")?failures+1:0;
                if(failures==0)alert(notice);
                if(failures==3)alert("PC monitor unreachable");
                if(again)ui.postDelayed(()->poll(id),5000);else token=null;});
        });
    }
    protected void onDestroy(){io.shutdownNow();super.onDestroy();}
}
