#pragma once

// หน้าเว็บตั้งค่าบนตัวบอร์ด (เปิดจากมือถือที่ http://192.168.4.1:8081)
static const char kSoftApSetupHtml[] PROGMEM = R"HTML(<!DOCTYPE html>
<html lang="th"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ตั้งค่า Wi-Fi บอร์ดลูก PTC SmartVoice</title>
<style>
body{font-family:sans-serif;background:#0f172a;color:#f8fafc;margin:0;padding:16px;display:flex;justify-content:center}
.card{width:100%;max-width:420px;background:#1e293b;border-radius:12px;padding:20px;box-shadow:0 8px 24px rgba(0,0,0,.35)}
h1{font-size:18px;margin:0 0 6px;color:#38bdf8}
p.sub{font-size:13px;color:#94a3b8;margin:0 0 16px}
label{display:block;font-size:13px;margin:12px 0 4px;color:#cbd5e1}
input{width:100%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid #334155;background:#0f172a;color:#fff;font-size:15px}
button{width:100%;margin-top:18px;padding:12px;border:0;border-radius:8px;background:#0ea5e9;color:#fff;font-size:15px;font-weight:700;cursor:pointer}
button:disabled{opacity:.6}
#msg{margin-top:12px;font-size:13px;min-height:20px}
</style></head><body><div class="card">
<h1>ตั้งค่า Wi-Fi บอร์ดลูก PTC SmartVoice</h1>
<p class="sub" id="info">กำลังโหลดข้อมูลบอร์ด...</p>
<form id="f">
<label>ชื่อ Wi-Fi (SSID)</label>
<input id="ssid" required placeholder="กรอกชื่อ Wi-Fi โรงเรียน">
<label>รหัสผ่าน Wi-Fi (Password)</label>
<input id="pass" type="password" placeholder="กรอกรหัสผ่าน Wi-Fi">
<label>ที่อยู่เครื่องแม่ (คัดลอกจากหน้าเว็บ)</label>
<input id="host" required placeholder="เช่น 192.168.1.142 หรือ https://xxx.ts.net">
<label>รหัสจับคู่ (เฉพาะตอนเพิ่มบอร์ดใหม่)</label>
<input id="code" maxlength="12" autocapitalize="characters" autocomplete="off" placeholder="8 ตัวจากหน้าเว็บ">
<button type="submit" id="btn">บันทึกและรีสตาร์ทบอร์ด</button>
</form>
<div id="msg"></div>
</div><script>
fetch('/api/info').then(r=>r.json()).then(d=>{
  document.getElementById('info').textContent='บอร์ด: '+(d.node_id||'-')+' ('+(d.name||'-')+')';
  if(d.master_host&&d.paired)document.getElementById('host').value=(d.master_port===443?'https://':'')+d.master_host+((d.master_port===443||d.master_port===8000)?'':':'+d.master_port);
}).catch(()=>{document.getElementById('info').textContent='โหมดฉุกเฉิน SoftAP';});
document.getElementById('f').addEventListener('submit',async e=>{
  e.preventDefault();
  const btn=document.getElementById('btn'),msg=document.getElementById('msg');
  btn.disabled=true;msg.style.color='#facc15';msg.textContent='กำลังบันทึกค่า...';
  const raw=document.getElementById('host').value.trim();
  const host=raw.replace(/^[a-z]+:\/\//i,'').split('/')[0].split(':')[0];
  const portText=(raw.replace(/^[a-z]+:\/\//i,'').split('/')[0].split(':')[1])||'';
  const secure=/^(https|wss):/i.test(raw)||/\.ts\.net$/i.test(host);
  const payload={wifi_ssid:document.getElementById('ssid').value.trim(),wifi_pass:document.getElementById('pass').value,master_host:host,master_port:Number(portText)||(secure?443:8000)};
  const code=document.getElementById('code').value.replace(/[^a-z0-9]/gi,'').toUpperCase();
  if(code)payload.pair_code=code;
  try{
    const r=await fetch('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    const j=await r.json();
    if(r.ok&&j.ok){msg.style.color='#4ade80';msg.textContent='บันทึกสำเร็จ! บอร์ดกำลังรีสตาร์ทเพื่อเชื่อมต่อ Wi-Fi ใหม่';}
    else{msg.style.color='#f87171';msg.textContent='ผิดพลาด: '+(j.error||r.status);btn.disabled=false;}
  }catch(err){msg.style.color='#f87171';msg.textContent='ส่งข้อมูลไม่สำเร็จ: '+err;btn.disabled=false;}
});
</script></body></html>)HTML";
