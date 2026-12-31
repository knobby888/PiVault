"use strict";
const $ = id => document.getElementById(id);
const state = {devices:[], storage:{}, token:""};
let compactionSaving=false;
const active = new Set(["Queued","Connecting","Imaging","Verifying","Finishing","Checking","Copying to NAS","Verifying NAS","Compacting","Verifying compact backup","Power command","Waiting for reboot"]);
let view = "overview";
let alertTimer;
let dialogOpener;
const cancelPending=new Set();
let backupAllPending=false;
function bulkEligible(d){return d.include_in_backup_all!==false&&!active.has(d.job?.stage);}
function showDeviceDialog(){
 const dialog=$("device-dialog");
 dialogOpener=document.activeElement;
 if(typeof dialog.showModal==="function"){
  dialog.showModal();
 }else{
  $("device-modal-backdrop").hidden=false;
  dialog.classList.add("dialog-fallback");
  dialog.setAttribute("open","");
  document.body.classList.add("device-modal-open");
 }
 dialog.scrollTop=0;
 dialog.querySelector('[name="name"]').focus();
}
function closeDeviceDialog(){
 const dialog=$("device-dialog");
 if(dialog.classList.contains("dialog-fallback")){
  dialog.removeAttribute("open");
  dialog.classList.remove("dialog-fallback");
  $("device-modal-backdrop").hidden=true;
  document.body.classList.remove("device-modal-open");
  if(dialogOpener && dialogOpener.isConnected)dialogOpener.focus();
 }else if(typeof dialog.close==="function" && dialog.hasAttribute("open")){
  dialog.close();
 }
}
document.addEventListener("keydown",e=>{
 const dialog=$("device-dialog");
 if(!dialog.classList.contains("dialog-fallback"))return;
 if(e.key==="Escape"){e.preventDefault();closeDeviceDialog();}
 if(e.key==="Tab"){
  const items=[...dialog.querySelectorAll('button:not(:disabled),input:not([type="hidden"]):not(:disabled),select:not(:disabled)')].filter(item=>item.getClientRects().length);
  if(!items.length)return;
  const first=items[0],last=items[items.length-1];
  if(e.shiftKey && (document.activeElement===first || !dialog.contains(document.activeElement))){e.preventDefault();last.focus();}
  else if(!e.shiftKey && (document.activeElement===last || !dialog.contains(document.activeElement))){e.preventDefault();first.focus();}
 }
});

function element(tag,cls,text){const el=document.createElement(tag);if(cls)el.className=cls;if(text!==undefined)el.textContent=text;return el;}
function button(text,cls,fn,disabled=false){const b=element("button",cls,text);b.type="button";b.disabled=disabled;b.addEventListener("click",fn);return b;}
function size(b){if(!Number.isFinite(b))return "—";if(b===0)return "0 B";let i=Math.min(Math.floor(Math.log(b)/Math.log(1024)),4);return (b/1024**i).toFixed(i>1?1:0)+" "+["B","KiB","MiB","GiB","TiB"][i];}
function date(s){if(!s)return "Never";const d=new Date(s);return isNaN(d)?"Unknown":d.toLocaleString(undefined,{dateStyle:"medium",timeStyle:"short"});}
function notice(message,good=false){clearTimeout(alertTimer);$("alert").textContent=message;$("alert").className=good?"success":"";$("alert").hidden=false;alertTimer=setTimeout(()=>{$("alert").hidden=true;},7000);}
async function api(path,body){const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-Pi-Vault-Token":state.token},body:JSON.stringify(body)});const data=await r.json();if(!r.ok)throw new Error(data.error||"Request failed");return data;}
async function action(d,kind){try{await api("/api/action",{id:d.id,action:kind});await refresh();}catch(e){notice(e.message);}}
async function powerAction(d,kind){
 const reboot=kind==="reboot";
 const label=reboot?"Reboot":"Shut down";
 if(!confirm(label+" "+d.name+" ("+d.host+")? "+(reboot?"Services will be temporarily unavailable.":"Services will stop. You will need to restore power manually to restart the Pi.")))return;
 try{
   await api("/api/power",{id:d.id,action:kind,confirm:kind.toUpperCase()+" "+d.id});
   await refresh();
 }catch(e){notice(e.message);await refresh();}
}
async function revealBackup(d){
 try{
   const result=await api("/api/native/reveal",{id:d.id});
   notice("Shown in Finder: "+result.file,true);
 }catch(e){notice(e.message);await refresh();}
}
async function cancelBackup(d){
 if(cancelPending.has(d.id))return;
 cancelPending.add(d.id);render();
 try{
   await api("/api/action",{id:d.id,action:"cancel"});
   const job=state.devices.find(x=>x.id===d.id)?.job;
   if(job&&active.has(job.stage)&&job.stage!=="Finishing")job.cancel_requested=true;
   notice("Cancellation requested. Waiting for the backup to stop safely.",true);
   await refresh();
 }catch(e){notice(e.message);}
 finally{cancelPending.delete(d.id);render();}
}
const weekdays=["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"];
function updateScheduleForm(){
 const form=$("device-form"), enabled=form.elements.enabled.checked, freq=form.elements.frequency.value;
 $("schedule-fields").classList.toggle("schedule-disabled",!enabled);
 $("schedule-weekday").hidden=freq!=="weekly";
 $("schedule-monthday").hidden=freq!=="monthly";
 for(const k of ["frequency","time","weekday","month_day"]) {
  const el=form.elements[k];
  // Keep values in FormData (including when a schedule is turned off).
  if(k==="month_day"){el.required=enabled && freq==="monthly";el.disabled=freq!=="monthly";}
  if(k==="weekday")el.disabled=freq!=="weekly";
  if(k==="time")el.required=enabled;
 }
}
function updateDestinationForm(){
 const f=$("device-form"),both=f.elements.destination.value==="both",nas=f.elements.destination.value!=="local";
 $("nas-fields").hidden=!nas;
 f.elements.nas_url.required=nas;
 $("nas-retention").hidden=!both;f.elements.nas_keep.disabled=!both;f.elements.nas_keep.required=both;
}
function updatePlatformForm(changed){
 const f=$("device-form"), le=f.elements.platform.value==="libreelec";
 if(le)f.elements.user.value="root";
 else if(changed&&f.elements.user.value==="root")f.elements.user.value="";
 f.elements.user.readOnly=le;
 $("platform-help").textContent=le?"Use Devices → Connect LibreELEC first. Backs up Kodi settings, not the disk.":"Use Devices → Connect a Raspberry Pi first.";
}
function openForm(d){
 const form=$("device-form");form.reset();
 for(const k of ["id","name","host","user","port","time","keep","frequency","weekday","month_day","platform"]){if(d && d[k]!==undefined)form.elements[k].value=d[k];}
 form.elements.platform.value=d?.platform||"raspberry-pi";
 form.elements.platform.disabled=!!d;
 updatePlatformForm(false);
 form.elements.include_in_backup_all.checked=d?.include_in_backup_all!==false;
 form.elements.destination.value=d?.destination||"local";
 form.elements.nas_url.value=d?.nas_url||"";
 form.elements.nas_keep.value=d?.nas_keep??d?.keep??7;
 updateDestinationForm();
 form.elements.enabled.checked=!!d?.enabled;updateScheduleForm();
 $("dialog-heading").textContent=d?"Edit device":"Add device";$("form-error").hidden=true;showDeviceDialog();
}
function scheduleLabel(d){
 if(!d.enabled)return "Manual only";
 if(d.frequency==="weekly")return "Weekly · "+weekdays[d.weekday]+" · "+d.time;
 if(d.frequency==="monthly")return "Monthly · Day "+d.month_day+" · "+d.time;
 return "Daily · "+d.time;
}
function nextBackupLabel(d){
 if(!d.enabled)return "Not scheduled";
 const s=d.schedule||{};
 if(s.retry_at)return "Retry "+date(s.retry_at);
 if(s.overdue)return "Due · catches up automatically";
 return s.next_due?date(s.next_due):"Waiting for schedule";
}
function detail(parent,title,value){const wrap=element("div");wrap.append(element("small","",title),element("strong","",value));parent.append(wrap);}
function renderDevice(d){
 const j=d.job,busy=active.has(j?.stage),latest=d.backups[0],card=element("article","device");
 const cancelling=busy&&(j.cancel_requested||cancelPending.has(d.id)),finishing=j?.stage==="Finishing";
 const powerJob=["reboot","shutdown"].includes(j?.kind);
 const powerBlocked=restoreActive()||state.devices.some(pi=>active.has(pi.job?.stage));
 card.dataset.deviceId=d.id;
 card.dataset.controlsKey=JSON.stringify([busy,!!cancelling,finishing,restoreActive(),!!latest,powerJob,powerBlocked,d.platform,busy?null:[d.name,d.host,d.user,d.port,d.keep,d.time,d.frequency,d.weekday,d.month_day,d.enabled,d.include_in_backup_all,d.destination,d.nas_url,d.nas_keep]]);
 const top=element("div","device-top");
 const pi=element("div","pi-icon","▣");pi.setAttribute("aria-hidden","true");
 const title=element("div","device-title");title.append(element("h3","",d.name),element("small","",d.user+"@"+d.host+":"+d.port));
 let status=cancelling?"Cancelling…":busy?j.stage:j?.stage==="Cancelled"?"Cancelled":j?.stage==="Failed"?"Failed":powerJob&&j.stage==="Complete"?(j.kind==="reboot"?"Rebooted":"Shutdown accepted"):d.last_result?.stage==="Failed"?"Last backup failed":d.last_result?.stage==="Cancelled"?"Last backup cancelled":latest?"Backed up":d.info?"Connected":"Not tested";
 let style=busy?"running":status.includes("ailed")?"failed":status==="Shutdown accepted"?"":latest||d.info?"good":"";
 top.append(pi,title,element("span","status "+style,status));card.append(top);
 const details=element("div","details");detail(details,"Last verified backup",latest?date(backupDate(latest)):"Never");
 detail(details,"Device type",d.platform==="libreelec"?"LibreELEC / Kodi":"Raspberry Pi OS / Debian");
 detail(details,"Schedule",scheduleLabel(d));
 detail(details,"Back up all",d.include_in_backup_all===false?"Excluded":"Included");
 const dest=d.destination_status||{};
 const nas=d.nas_status||{};
 detail(details,"Backup destination",d.destination==="both"?"Mac + NAS":d.destination==="nas"?(d.nas_url||"NAS")+" · "+(dest.online?"Connected":"Disconnected"):"Mac storage"+(dest.online===false?" · Unavailable":""));
 if(d.destination!=="local")detail(details,"NAS free space",nas.online?size(nas.free):"Unavailable");
 if(d.pending_copies)detail(details,"NAS copies pending",String(d.pending_copies)+" · automatic retry");
 if(d.enabled)detail(details,"Next backup",nextBackupLabel(d));
 if(d.platform==="libreelec")detail(details,"Backup source",d.info?"Kodi / LibreELEC settings":"Not checked");
 else detail(details,"Detected disk",d.info?d.info.disk+" · "+size(d.info.bytes):"Not checked");
 detail(details,"Stored backups",d.backups.filter(b=>b.location==="local").length+" Mac · "+d.backups.filter(b=>b.location!=="local").length+" NAS");
 card.append(details);
 const job=element("div","job-info");
 if(cancelling){job.append(element("p","","Stopping safely and removing incomplete backup data. Existing verified images will remain."));}
 else if(busy&&j.total>0){const percent=Math.min(100,Math.floor(j.done/j.total*100));
 const line=element("div","progress-top");line.append(element("b","",j.stage+" "+percent+"%"),element("span","",size(j.done)+" / "+size(j.total)));
 const bar=element("div","progressbar"),fill=element("div");fill.style.width=percent+"%";bar.append(fill);job.append(line,bar);
 const eta=j.speed>0?Math.max(0,Math.ceil((j.total-j.done)/j.speed/60)):null;
 job.append(element("p","",j.speed>0?size(j.speed)+"/s"+(eta!==null?" · ~"+eta+" min remaining":""):"Preparing…"));
 }else if(busy&&d.platform==="libreelec"&&j.stage==="Imaging")job.append(element("p","","Backing up settings · "+size(j.done||0)+" received"+(j.speed>0?" · "+size(j.speed)+"/s":"")));
 else job.append(element("p","",j?.message||d.last_result?.message||"Run Test connection to confirm SSH access."));
 card.append(job);
 const controls=element("div","actions");controls.append(button("Back up now","primary",()=>action(d,"backup"),busy||restoreActive()),button("Test connection","secondary",()=>action(d,"test"),busy||restoreActive()),button("Show Backup in Finder","secondary",()=>revealBackup(d),!latest));
 if(d.platform!=="libreelec")controls.append(button("Reboot","secondary",()=>powerAction(d,"reboot"),powerBlocked),button("Shut down","danger",()=>powerAction(d,"shutdown"),powerBlocked));
 if(busy&&!powerJob)controls.append(button(cancelling?"Cancelling…":finishing?"Finishing…":"Cancel","danger",()=>cancelBackup(d),cancelling||finishing));
 else if(!busy) {controls.append(element("div","spacer"),button("Edit","secondary",()=>openForm(d)),button("Remove","secondary",()=>{if(confirm("Remove "+d.name+" from Pi Vault? Its backups will remain in their existing Mac or NAS locations."))action(d,"remove");}));}
 card.append(controls);return card;
}
function render(){
 const ds=state.devices,storage=state.storage;
 const compaction=$("automatic-compaction");
 if(!compactionSaving){
   compaction.checked=state.backup_preferences?.automatic_compaction===true;
   compaction.disabled=!state.token||!state.backup_preferences;
 }
 $("stat-pis").textContent=ds.length;$("stat-active").textContent=ds.filter(d=>active.has(d.job?.stage)).length+" active or queued jobs";
 const images=ds.reduce((n,d)=>n+d.backups.length,0);$("stat-images").textContent=images;$("stat-storage").textContent=size(storage.backup_bytes);$("stat-free").textContent=size(storage.free);
 $("disk-bar").style.width=storage.total?((storage.total-storage.free)/storage.total*100)+"%":"0%";$("disk-caption").textContent="of "+size(storage.total)+" Mac volume";
 $("storage-path").textContent=storage.path||"—";$("backup-all").disabled=backupAllPending||restoreActive()||!ds.some(bulkEligible);
 const storageRows=$("storage-locations");storageRows.replaceChildren();
 for(const loc of (storage.locations||[]).filter(l=>l.location!=="local")){
   const card=element("div","panel storage-location");
   card.append(element("strong","",loc.location),element("p","",loc.online?size(loc.free)+" free of "+size(loc.total)+" · "+size(loc.used)+" used":"Disconnected · reconnect in Finder"));
   if(loc.online&&loc.total){const bar=element("div","storagebar"),fill=element("div");fill.style.width=Math.max(0,Math.min(100,(loc.total-loc.free)/loc.total*100))+"%";bar.append(fill);card.append(bar);}
   storageRows.append(card);
 }
 const root=$("devices");
 if(!ds.length){
   if(!root.querySelector(".empty")){const empty=element("div","empty");empty.append(element("div","empty-icon","▣"),element("h3","","Connect your first device"),element("p","","Run the included Connect script on your Mac, then add your Pi to start a verified backup."),button("+ Add device","primary",()=>openForm()),button("View setup instructions","secondary",()=>navigate("setup")));root.replaceChildren(empty);}
 }else{
   // Keep the actual action buttons attached across progress refreshes. Replacing
   // them every two seconds can swallow a click between mouse-down and mouse-up.
   const current=new Map([...root.children].map(card=>[card.dataset.deviceId,card]));
   for(const [id,card] of current)if(!ds.some(d=>d.id===id)){card.remove();current.delete(id);}
   for(const d of ds){
     const next=renderDevice(d),prior=current.get(d.id);
     if(!prior){root.append(next);continue;}
     for(let i=0;i<3;i++)prior.replaceChild(next.children[0],prior.children[i]);
     if(prior.dataset.controlsKey!==next.dataset.controlsKey){
       prior.replaceChild(next.children[0],prior.children[3]);
       prior.dataset.controlsKey=next.dataset.controlsKey;
     }
   }
 }
 const tbody=$("history-rows");tbody.replaceChildren();
 for(const {d,b} of backupChoices()){
   const tr=element("tr");tr.append(backupIdentityCell(d,b));
   for(const value of [date(backupDate(b)),size(b.compressed_bytes),size(b.raw_bytes)])tr.append(element("td","",value));
   const verified=element("td");verified.append(element("span","status good","Verified"));tr.append(verified);
   const td=element("td");td.append(button("Copy path","secondary",async()=>{try{await navigator.clipboard.writeText(b.path||d.folder+"/"+b.file);notice("Backup path copied.",true);}catch{notice(b.path||d.folder+"/"+b.file);}}));tr.append(td);tbody.append(tr);
 }
 $("history-empty").hidden=images>0;
 renderRestore();
 const activity=$("activity");activity.replaceChildren();
 if(!state.events?.length)activity.append(element("div","empty-inline","No activity yet."));
 for(const e of state.events||[]){const line=element("div","activity-line");const detail=element("div");detail.append(element("strong","",e.device+" · "+e.stage),element("p","",e.message));line.append(detail,element("small","",date(e.at)));activity.append(line);}
}
let refreshing=false;
async function refresh(){if(refreshing)return;refreshing=true;try{const r=await fetch("/api/state",{cache:"no-store"});if(!r.ok)throw new Error("Dashboard offline");Object.assign(state,await r.json());$("connection").textContent="Local server online";document.querySelector(".dot").classList.remove("offline");render();}catch(e){$("connection").textContent="Server unavailable";document.querySelector(".dot").classList.add("offline");}finally{refreshing=false;}}
function navigate(next){view=next;for(const id of ["overview","history","restore","setup"])$(id).hidden=id!==next;document.querySelectorAll(".nav").forEach(b=>b.classList.toggle("active",b.dataset.view===next));const content={overview:["Overview","Manage Raspberry Pi and LibreELEC backups, all from your Mac."],history:["Backup history","Browse verified disk images and settings archives."],restore:["Restore a Raspberry Pi","Write a verified backup to a spare SD card."],setup:["Setup & recovery","Connect your devices and prepare for a safe restore."]};$("page-title").textContent=content[next][0];$("page-desc").textContent=content[next][1];if(next==="restore")renderRestore();}
document.querySelectorAll(".nav").forEach(b=>b.addEventListener("click",()=>navigate(b.dataset.view)));
$("automatic-compaction").addEventListener("change",async e=>{
 const input=e.currentTarget,enabled=input.checked;
 compactionSaving=true;input.disabled=true;
 $("compaction-saved").textContent="Saving…";
 try {
   const result=await api("/api/backup-preferences",{automatic_compaction:enabled});
   state.backup_preferences=result.backup_preferences;
   $("compaction-saved").textContent=enabled?"Saved — new backups will attempt compaction.":"Saved — new backups will skip compaction.";
 }catch(err){
   $("compaction-saved").textContent="Could not save setting: "+err.message;
 }finally{
   compactionSaving=false;
   input.checked=state.backup_preferences?.automatic_compaction===true;
   input.disabled=!state.backup_preferences;
   await refresh();
 }
});
$("device-form").elements.platform.addEventListener("change",()=>updatePlatformForm(true));
$("device-form").elements.enabled.addEventListener("change",updateScheduleForm);
$("device-form").elements.destination.addEventListener("change",updateDestinationForm);
$("nas-connect").addEventListener("click",async()=>{
 const f=$("device-form"),button=$("nas-connect");
 button.disabled=true;
 try{
   await api("/api/nas/connect",{url:f.elements.nas_url.value});
   notice("Finder opened the NAS connection. Sign in if prompted.",true);
 }catch(e){$("form-error").textContent=e.message;$("form-error").hidden=false;}
 finally{button.disabled=false;}
});
$("device-form").elements.frequency.addEventListener("change",updateScheduleForm);
$("add-top").addEventListener("click",()=>openForm());
$("close-dialog").addEventListener("click",()=>closeDeviceDialog());
$("cancel-dialog").addEventListener("click",()=>closeDeviceDialog());
$("device-form").addEventListener("submit",async e=>{e.preventDefault();const f=e.currentTarget,raw=Object.fromEntries(new FormData(f));raw.platform=f.elements.platform.value;raw.enabled=f.elements.enabled.checked;raw.include_in_backup_all=f.elements.include_in_backup_all.checked;if(raw.frequency!=="monthly")raw.month_day="1";if(raw.frequency!=="weekly")raw.weekday="0";if(!raw.time)raw.time="02:00";const btn=f.querySelector("[type=submit]");btn.disabled=true;try{await api("/api/device",raw);closeDeviceDialog();navigate("overview");await refresh();}catch(err){$("form-error").textContent=err.message;$("form-error").hidden=false;}finally{btn.disabled=false;}});
$("backup-all").addEventListener("click",async()=>{
 if(backupAllPending||restoreActive()||!state.devices.some(bulkEligible))return;
 backupAllPending=true;render();
 try{
   const result=await api("/api/backup-all",{});
   notice(result.queued?result.queued+" device"+(result.queued===1?"":"s")+" queued.":"No eligible devices.",true);
   await refresh();
 }catch(e){notice(e.message);}
 finally{backupAllPending=false;render();}
});
let restoreDisks=[],restoreScanning=false,restorePreparing=false,selectedBackupId="",restoreListKey="";
const restoreFinal=new Set(["Complete","Failed","Cancelled","Expired"]);
function restoreActive(){return !!state.restore?.stage&&!restoreFinal.has(state.restore.stage);}
function backupName(d,b){return typeof b.device_name==="string"&&b.device_name.trim()?b.device_name:d.name;}
function backupDate(b){return b.created&&!isNaN(Date.parse(b.created))?b.created:b.started_at;}
function backupIdentityCell(d,b){
 const td=element("td","backup-identity"),name=backupName(d,b);
 td.append(element("strong","",name));
 td.append(element("small","backup-current",name!==d.name?"Now: "+d.name+" · "+d.host:d.host));
 td.append(element("small","backup-filename",b.file));
 td.append(element("small","backup-current",b.location==="local"||!b.location?"Mac storage":b.location));
 if(b.platform==="libreelec")td.append(element("small","backup-current","LibreELEC settings · restore in Kodi"));
 else if(b.compacted===true)td.append(element("small","backup-current","Compact image"));
 else if(b.compaction_note)td.append(element("small","backup-current","Full-size image retained"));
 return td;
}
function backupChoices(){
 return state.devices.flatMap(d=>d.backups.map(b=>({id:d.id+"|"+(b.location||"local")+"|"+b.file,d,b})))
   .sort((a,b)=>String(b.b.started_at||backupDate(b.b)||"").localeCompare(String(a.b.started_at||backupDate(a.b)||""))||b.id.localeCompare(a.id));
}
function restoreChoices(){return backupChoices().filter(x=>x.d.platform!=="libreelec"&&x.b.platform!=="libreelec"&&x.b.file.endsWith(".img.gz"));}
function renderBackupChoices(choices,locked){
 const filter=$("restore-device");
 fillChoices(filter,state.devices.filter(d=>d.platform!=="libreelec").map(d=>({value:d.id,label:d.name+" · "+d.host})),"All Raspberry Pis");
 filter.disabled=locked;
 const loc=$("restore-location"),search=$("restore-search"),q=search.value.trim().toLowerCase();
 loc.disabled=search.disabled=locked;
 const visible=choices.filter(x=>(!filter.value||x.d.id===filter.value)&&
   (!loc.value||(loc.value==="local"?x.b.location==="local":x.b.location!=="local"))&&
   (!q||[x.d.name,backupName(x.d,x.b),x.d.host,x.b.file,backupDate(x.b),date(backupDate(x.b)),x.b.location].join(" ").toLowerCase().includes(q)));
 $("restore-count").textContent=visible.length+" shown of "+choices.length+" verified copies · "+choices.filter(x=>x.b.location==="local").length+" Mac · "+choices.filter(x=>x.b.location!=="local").length+" NAS";
 const catalogue=$("restore-catalogue");
 const reports=state.devices.filter(d=>d.platform!=="libreelec"&&(!filter.value||d.id===filter.value)).flatMap(d=>(d.catalogue||[]).map(r=>({d,r})));
 const byLocation=new Map();
 for(const {d,r} of reports){
   const item=byLocation.get(r.location)||{verified:0,unlisted:0,unavailable:[]};
   item.verified+=r.verified;item.unlisted+=Math.max(0,r.image_files-r.verified);
   if(r.status!=="available")item.unavailable.push(d.name);
   byLocation.set(r.location,item);
 }
 catalogue.replaceChildren();
 if(state.storage.unregistered_mac_folders)catalogue.append(element("p","catalogue-line",state.storage.unregistered_mac_folders+" Mac backup folder(s) belong to previously removed or unregistered Pis. These are not eligible for guided restore; do not delete them."));
 for(const [where,item] of byLocation){
   const line=element("p","catalogue-line",(where==="local"?"Mac storage · "+(state.storage.path||""):where)+" — "+item.verified+" verified"+(item.unlisted?" · "+item.unlisted+" unlisted (missing or invalid verification metadata)":"")+(item.unavailable.length?" · Unavailable for "+item.unavailable.join(", "):""));
   catalogue.append(line);
 }

 if(selectedBackupId&&!visible.some(x=>x.id===selectedBackupId)){
   selectedBackupId="";$("restore-confirm").value="";$("restore-fit").checked=false;
 }
 const key=JSON.stringify([locked,selectedBackupId,visible.map(({id,d,b})=>[id,d.name,d.host,backupName(d,b),backupDate(b),b.compressed_bytes,b.raw_bytes])]);
 if(key===restoreListKey)return;
 restoreListKey=key;
 const rows=$("restore-backup-rows");rows.replaceChildren();
 $("restore-backup-empty").hidden=visible.length>0;
 for(const {id,d,b} of visible){
   const selected=id===selectedBackupId,tr=element("tr",selected?"backup-selected":"");
   const choose=element("td"),pick=button(selected?"Selected":"Select",selected?"primary":"secondary",()=>{
     if(selectedBackupId!==id){selectedBackupId=id;$("restore-confirm").value="";$("restore-fit").checked=false;}
     renderRestore();
     const current=[...rows.querySelectorAll("button")].find(btn=>btn.dataset.backup===id);
     if(current)current.focus();
   },locked);
   pick.dataset.backup=id;pick.setAttribute("aria-pressed",String(selected));
   pick.setAttribute("aria-label","Select "+backupName(d,b)+" backup "+date(backupDate(b))+" "+b.file);
   choose.append(pick);tr.append(choose,backupIdentityCell(d,b));
   for(const value of [date(backupDate(b)),size(b.compressed_bytes),size(b.raw_bytes)])tr.append(element("td","",value));
   const verified=element("td");verified.append(element("span","status good","Verified"));tr.append(verified);
   rows.append(tr);
 }
}
function fillChoices(el,list,label){
 const prior=el.value;
 const options=[new Option(label,""),...list.map(x=>new Option(x.label,x.value))];
 if(el.options.length===options.length&&options.every((o,i)=>o.value===el.options[i].value&&o.text===el.options[i].text))return;
 el.replaceChildren(...options);if(options.some(o=>o.value===prior))el.value=prior;
}
function renderRestore(){
 const choices=restoreChoices(),diskEl=$("restore-disk"),confirmEl=$("restore-confirm");
 const busy=restoreActive(),other=state.devices.some(d=>active.has(d.job?.stage));
 renderBackupChoices(choices,busy||restorePreparing);
 fillChoices(diskEl,restoreDisks.map(d=>({value:d.id+"|"+d.registry,label:d.name+" · "+d.id+" · "+size(d.size)})),"Select a detected card…");
 const image=choices.find(x=>x.id===selectedBackupId),disk=restoreDisks.find(d=>d.id+"|"+d.registry===diskEl.value);
 $("restore-source-name").textContent=image?backupName(image.d,image.b)+" · "+date(backupDate(image.b)):"No backup selected";
 $("restore-source-details").textContent=image?"Compressed: "+size(image.b.compressed_bytes)+" · Required card capacity: "+image.b.raw_bytes.toLocaleString()+" bytes ("+size(image.b.raw_bytes)+")":"Select a verified backup to check the required card capacity.";
 $("restore-source-file").hidden=!image;
 $("restore-source-file").textContent=image?image.b.file+" · "+(image.b.location==="local"?"Mac storage":image.b.location):"";
 const fits=!!image&&!!disk&&image.b.raw_bytes<=disk.size&&image.b.raw_bytes%disk.block===0;
 const canFit=!!image&&image.d.platform!=="libreelec"&&image.b.platform!=="libreelec"&&!!disk&&image.b.raw_bytes>disk.size&&disk.block===512&&image.b.raw_bytes%512===0&&disk.size%512===0;
 $("restore-fit-area").hidden=!canFit;
 if(!canFit)$("restore-fit").checked=false;
 $("restore-fit").disabled=busy||restorePreparing;
 const willFit=canFit&&$("restore-fit").checked;
 $("restore-disk-details").textContent=disk?disk.size.toLocaleString()+" bytes · "+(image?(fits?"Capacity compatible":canFit?"Short by "+(image.b.raw_bytes-disk.size).toLocaleString()+" bytes ("+size(image.b.raw_bytes-disk.size)+"). Fit-to-card can attempt a safe resize.":(image.b.raw_bytes>disk.size?"Destination too small":"Incompatible block size")):"Select a backup to check capacity"):"Only verified writable removable disks are eligible.";
 $("restore-confirm-hint").textContent=disk?"Type ERASE "+disk.id+" (all existing card contents will be lost).":"Select a destination first.";
 $("restore-prepare").disabled=busy||other||restorePreparing||!(fits||willFit)||confirmEl.value!=="ERASE "+disk?.id;
 diskEl.disabled=confirmEl.disabled=$("restore-auth-mode").disabled=busy||restorePreparing;
 $("restore-scan").disabled=busy||restoreScanning||restorePreparing;
 const previous=state.restore||{};
 const sameSelection=image&&disk&&previous.source_file===image.b.file&&previous.source_location===(image.b.location||"local")&&previous.target===disk.id&&previous.target_registry===disk.registry;
 const r=restoreActive()||sameSelection?previous:{};
 const stage=r.stage||"No restore in progress";
 $("restore-status").textContent=stage+(r.message?" — "+r.message:"");
 $("restore-job-source").hidden=!r.source_file;
 $("restore-job-source").textContent=r.source_file?(r.source_name||"Backup")+" · "+date(r.source_created)+" · "+r.source_file:"";
 const show=!!r.total&&!["Authorizing","Awaiting authorization"].includes(r.stage);
 $("restore-progress-wrap").hidden=!show;
 const percent=r.total?Math.min(100,Math.floor((r.done||0)/r.total*100)):0;
 $("restore-percent").textContent=percent+"%";$("restore-bar").style.width=percent+"%";
 $("restore-bytes").textContent=size(r.done||0)+" / "+size(r.total||0);
 $("restore-rate").textContent=r.speed>0?size(r.speed)+"/s · ~"+Math.ceil((r.total-r.done)/r.speed/60)+" min remaining in this stage":"";
 $("restore-authorization").hidden=!["Authorizing","Awaiting authorization"].includes(r.stage);
 const terminal=r.authorization==="terminal";
 $("restore-auth-title").textContent=terminal?"Approve in Terminal":"Approve on your Mac";
 $("restore-auth-message").textContent=terminal?"Enter your Mac administrator password in Terminal. Keep that window open (you may minimize it).":"Enter your Mac login password in the Pi Vault password window. Keep the background Terminal session running until the restore finishes.";
 $("restore-cancel").hidden=r.stage!=="Awaiting authorization";
}
for(const id of ["restore-device","restore-location","restore-search"]){
 $(id).addEventListener(id==="restore-search"?"input":"change",()=>{$("restore-confirm").value="";renderRestore();});
}
$("restore-disk").addEventListener("change",()=>{$("restore-confirm").value="";$("restore-fit").checked=false;renderRestore();});
$("restore-fit").addEventListener("change",()=>{$("restore-confirm").value="";renderRestore();});
$("restore-confirm").addEventListener("input",renderRestore);
$("restore-scan").addEventListener("click",async()=>{
 restoreScanning=true;restoreDisks=[];$("restore-confirm").value="";$("restore-fit").checked=false;renderRestore();
 try{const result=await api("/api/restore/disks",{});restoreDisks=result.disks;if(!restoreDisks.length)notice("No eligible removable disks. Check that your card is inserted and unlocked.");}
 catch(e){notice(e.message);}finally{restoreScanning=false;renderRestore();}
});
$("restore-prepare").addEventListener("click",async()=>{
 const image=restoreChoices().find(x=>x.id===selectedBackupId);
 const disk=restoreDisks.find(d=>d.id+"|"+d.registry===$("restore-disk").value);
 if(!image||!disk)return;
 restorePreparing=true;renderRestore();
 try{state.restore=await api("/api/restore/prepare",{device:image.d.id,file:image.b.file,location:image.b.location||"local",disk:disk.id,registry:disk.registry,shrink:$("restore-fit").checked,authorization:$("restore-auth-mode").value,confirm:$("restore-confirm").value});$("restore-confirm").value="";}
 catch(e){notice(e.message);}finally{restorePreparing=false;renderRestore();}
});
$("restore-cancel").addEventListener("click",async()=>{try{await api("/api/restore/cancel",{});await refresh();}catch(e){notice(e.message);}});
refresh();setInterval(refresh,2000);
