package local.corebook;

import android.app.*;
import android.app.job.*;
import android.content.*;
import android.security.keystore.*;
import android.util.Base64;
import java.net.*;
import java.io.*;
import java.security.KeyStore;
import javax.crypto.*;
import javax.crypto.spec.GCMParameterSpec;
import org.json.*;

public class Watch extends JobService {
    static final int ID=306;
    static final String ALIAS="monitor-v3";
    static SharedPreferences prefs(Context c){return c.getSharedPreferences("watch",0);}
    static String last(Context c){
        long t=prefs(c).getLong("time",0);
        return t==0?"Awaiting first scheduled check":"Last check "+new java.util.Date(t);
    }
    static void clear(Context c){
        c.getSystemService(JobScheduler.class).cancel(ID);
        prefs(c).edit().clear().apply();
        c.getSystemService(NotificationManager.class).cancel(ID);
        try{KeyStore ks=KeyStore.getInstance("AndroidKeyStore");ks.load(null);ks.deleteEntry(ALIAS);}catch(Exception ignored){}
    }
    static void save(Context c,String endpoint,String code)throws Exception{
        clear(c);
        KeyGenerator g=KeyGenerator.getInstance("AES","AndroidKeyStore");
        g.init(new KeyGenParameterSpec.Builder(ALIAS,KeyProperties.PURPOSE_ENCRYPT|KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes("GCM").setEncryptionPaddings("NoPadding").build());
        Cipher cipher=Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE,g.generateKey());
        byte[] encrypted=cipher.doFinal((endpoint+"\n"+code).getBytes("UTF-8"));
        if(!prefs(c).edit().putString("iv",Base64.encodeToString(cipher.getIV(),2))
            .putString("pair",Base64.encodeToString(encrypted,2)).commit())throw new IOException();
        JobInfo j=new JobInfo.Builder(ID,new ComponentName(c,Watch.class))
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPeriodic(900000L).setPersisted(true).build();
        try{if(c.getSystemService(JobScheduler.class).schedule(j)!=JobScheduler.RESULT_SUCCESS)throw new IOException();}
        catch(Exception e){clear(c);throw e;}
    }
    static String[] load(Context c)throws Exception{
        SharedPreferences p=prefs(c);
        if(!p.contains("pair"))return null;
        KeyStore ks=KeyStore.getInstance("AndroidKeyStore");ks.load(null);
        Cipher cipher=Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE,ks.getKey(ALIAS,null),new GCMParameterSpec(128,Base64.decode(p.getString("iv",""),2)));
        return new String(cipher.doFinal(Base64.decode(p.getString("pair",""),2)),"UTF-8").split("\n",2);
    }
    static String check(String[] pair)throws Exception{
        HttpURLConnection conn=(HttpURLConnection)new URL(pair[0]).openConnection();
        try{
            conn.setInstanceFollowRedirects(false);conn.setConnectTimeout(8000);conn.setReadTimeout(8000);
            conn.setUseCaches(false);conn.setRequestProperty("User-Agent","CoreBookWatch/3 Android periodic");
            conn.setRequestProperty("Authorization","Bearer "+pair[1]);
            if(conn.getResponseCode()==401)return "Pair again with the PC";
            if(conn.getResponseCode()!=200)throw new IOException();
            try(BufferedReader r=new BufferedReader(new InputStreamReader(conn.getInputStream()))){
                JSONArray a=new JSONArray(r.readLine());JSONObject x=a.getJSONObject(a.length()-1);
                if(Math.abs(System.currentTimeMillis()/1000-x.getLong("ts"))>60)return "PC readings are stale";
                JSONObject t=x.optJSONObject("temperature");
                if(t!=null && "CPU".equals(t.optString("source")) && t.optInt("celsius")>=90)return "CPU package at least 90 C";
                if(x.getDouble("free")<1)return "Less than 1 GiB memory available";
                if(x.getDouble("disk")<10)return "Less than 10 GiB disk space available";
                return "";
            }
        }finally{conn.disconnect();}
    }
    private int generation;
    public boolean onStopJob(JobParameters p){generation++;return true;}
    public boolean onStartJob(JobParameters p){
        int n=++generation;
        String old=prefs(this).getString("pair",null);
        if(old==null)return false;
        new Thread(()->{
            String s;
            try{s=check(load(this));}catch(Exception e){s="Check PC power, Tailscale and pairing";}
            final String result=s;
            getMainExecutorCompat().post(()->{
                if(n!=generation)return;
                try{
                    SharedPreferences data=prefs(this);
                    if(!old.equals(data.getString("pair",null)))return;
                    NotificationManager nm=getSystemService(NotificationManager.class);
                    if(result.isEmpty())nm.cancel(ID);
                    else if(!result.equals(data.getString("last","")) && nm.areNotificationsEnabled())
                        nm.notify(ID,new Notification.Builder(this,"pc").setSmallIcon(android.R.drawable.stat_notify_error)
                            .setContentTitle("CoreBook Watch").setContentText(result).setAutoCancel(true)
                            .setVisibility(Notification.VISIBILITY_PRIVATE).build());
                    data.edit().putString("last",result).putLong("time",System.currentTimeMillis()).apply();
                }finally{jobFinished(p,false);}
            });
        }).start();
        return true;
    }
    private android.os.Handler getMainExecutorCompat(){return new android.os.Handler(getMainLooper());}
}
