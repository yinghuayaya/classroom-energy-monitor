"use strict";

const $ = id => document.getElementById(id);
const staticPreview = location.protocol === "file:";
const installed = [
  {id:"1001",name:"讲台电脑",zone:"讲台区"},
  {id:"2001",name:"投影仪",zone:"投影区"},
  {id:"2002",name:"教室照明",zone:"照明区"}
];
let known = new Map(), selected = "2001", explicitlySelected = false;
let readings = [], reachable = false, refreshing = false, editingInterval = false;
let historyVersion = 0, pollCount = 0, eventSignature = "";
const pending = new Set(), notices = new Map();
const fmt = new Intl.NumberFormat("zh-CN",{maximumFractionDigits:1});
const number = value => value != null && value !== "" && Number.isFinite(Number(value)) ? Number(value) : null;
const powerText = value => number(value) === null ? "—" : fmt.format(Number(value));
const dateOf = raw => {
  if (!raw) return null;
  const d = new Date(String(raw).replace(" ","T"));
  return Number.isNaN(d.getTime()) ? null : d;
};
const timeText = (raw,full=false) => {
  const d = dateOf(raw);
  if (!d) return raw ? String(raw) : "—";
  return d.toLocaleTimeString("zh-CN",{hour12:false,...(full ? {month:"2-digit",day:"2-digit"} : {})});
};
function allDevices() {
  const result = new Map(installed.map(item=>[item.id,item]));
  for (const [id,item] of known) result.set(id,{...result.get(id),...item});
  return [...result.values()];
}
function recentReport(item) {
  const received=dateOf(item.last_seen)?.getTime();
  const age=Date.now()-received;
  return !item.controllable && number(item.power)!==null && age>=0 && age<=10000;
}
function active(item) { return !!(item && (item.online || recentReport(item))); }
function connection(item) {
  if (staticPreview) return "预览";
  if (!reachable) return "待同步";
  if (!known.has(item.id)) return "未接入";
  if (item.online) return "在线";
  if (recentReport(item)) return "最近上报";
  return item.controllable ? "离线" : "等待上报";
}
function putStatus(el, text, kind) {
  el.textContent = text;
  el.dataset.kind = kind || "";
}
async function api(url, options={}) {
  const controller = new AbortController();
  const timer = setTimeout(()=>controller.abort(), options.method === "POST" ? 18000 : 5000);
  try {
    const response = await fetch(url,{cache:"no-store",...options,signal:controller.signal});
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.message || payload.error || "服务请求失败");
    return payload;
  } catch (error) {
    if (error.name === "AbortError") throw new Error("等待服务响应超时");
    throw error;
  } finally { clearTimeout(timer); }
}

function renderRoster(devices) {
  const list = $("devices");
  const current = new Map([...list.children].map(el=>[el.dataset.device,el]));
  for (const item of devices) {
    let row = current.get(item.id);
    if (!row) {
      row = document.createElement("button");
      row.type = "button"; row.className = "device-row"; row.dataset.device = item.id;
      for (const cls of ["swatch","row-name","row-zone","row-power","row-status"]) {
        const cell = document.createElement("span"); cell.className = cls; row.append(cell);
      }
      list.append(row);
    }
    row.children[1].textContent = item.name || item.id;
    row.children[2].textContent = item.zone || "";
    row.children[3].textContent = number(item.power) === null ? "—" : powerText(item.power)+" W";
    row.children[4].textContent = connection(item);
    row.dataset.online = String(reachable && active(item));
    row.setAttribute("aria-pressed",String(selected===item.id));
    current.delete(item.id);
  }
  for (const row of current.values()) row.remove();
}
function renderDevices() {
  const devices = allDevices();
  const item = devices.find(d=>d.id===selected);
  if (!item) return;
  const online = [...known.values()].filter(active);
  const powers = online.map(d=>number(d.power)).filter(v=>v!==null);
  $("online-count").textContent = reachable ? online.length : "—";
  $("power-total").textContent = reachable && powers.length ? powerText(powers.reduce((a,b)=>a+b,0)) : "—";
  renderRoster(devices);
  for (const pin of document.querySelectorAll(".pin")) {
    const dev = known.get(pin.dataset.device);
    pin.dataset.online = String(reachable && active(dev));
    pin.setAttribute("aria-pressed",String(selected===pin.dataset.device));
  }
  $("device-name").textContent = item.name || item.id;
  $("device-meta").textContent = [item.zone,"ID "+item.id,item.sn].filter(Boolean).join(" · ");
  $("device-online").className = "badge" + (reachable && active(item) ? " live" : "");
  $("device-online").textContent = connection(item);
  $("device-power").textContent = powerText(item.power);
  $("switch-state").textContent = ({on:"开启",off:"关闭"})[item.state] || "—";
  $("collect-state").textContent = staticPreview ? "—" : !reachable ? "待同步" : !item.online && recentReport(item) ? "短连接上报" : !item.online ? "—" : item.paused ? "已暂停" : number(item.power)===null ? "等待上报" : "采集中";
  $("last-seen").textContent = timeText(item.last_seen,true);
  const busy = pending.has(item.id);
  const enabled = reachable && item.online && item.controllable && !busy;
  $("interval").disabled = $("apply").disabled = $("toggle").disabled = !enabled;
  if (!editingInterval && document.activeElement!==$("interval") && item.interval!=null) $("interval").value=item.interval;
  $("toggle").textContent = item.paused ? "恢复采集" : "暂停采集";
  const msg = notices.get(item.id);
  let hint = "等待传感器连接";
  if (staticPreview) hint = "运行项目中的“启动教室监测.cmd”即可查看实时数据。";
  else if (!reachable) hint = "服务连接中断，正在重试。";
  else if (known.has(item.id) && !item.controllable) hint = "该传感器仅上报数据。最近 10 秒收到采样时显示活跃。";
  else if (known.has(item.id) && !item.online) hint = "设备离线，可查看历史采样。";
  else if (enabled) hint = "命令将发送到当前设备。";
  putStatus($("feedback"),busy ? "命令已提交，正在等待设备回执…" : msg?.text || hint, msg?.kind);
}
function select(id) {
  explicitlySelected=true;
  if (id===selected) return;
  selected=id; editingInterval=false; $("interval").value=5;
  readings=[]; drawChart(); renderDevices();
  loadHistory();
}
document.querySelector(".workspace").addEventListener("click",e=>{
  const button=e.target.closest("button[data-device]");
  if (button) select(button.dataset.device);
});
$("interval").addEventListener("input",()=>{editingInterval=true});
async function command(action) {
  const id=selected, item=known.get(id);
  if (pending.has(id)||!reachable||!item?.online||!item.controllable) return;
  const data={action};
  if (action==="set_interval") {
    const input=$("interval");
    if (!input.value || !input.reportValidity()) {input.focus();return}
    data.interval=Number(input.value);
  }
  notices.delete(id);pending.add(id);renderDevices();
  try {
    const result=await api("/api/devices/"+encodeURIComponent(id)+"/command",{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)
    });
    if (!result.ok) throw new Error(result.message || "设备未确认命令");
    if (id===selected) editingInterval=false;
    notices.set(id,{kind:"success",text:"设备已确认 · "+({pause:"已暂停采集",resume:"已恢复采集",set_interval:"上报间隔 "+data.interval+" 秒"})[action]});
  } catch(error) {
    notices.set(id,{kind:"error",text:"命令未确认 · "+error.message});
  } finally {
    pending.delete(id);renderDevices();refresh();
  }
}
$("apply").addEventListener("click",()=>command("set_interval"));
$("toggle").addEventListener("click",()=>command(known.get(selected)?.paused ? "resume" : "pause"));

function canvasContext(canvas) {
  const rect=canvas.getBoundingClientRect(), scale=window.devicePixelRatio||1;
  const w=rect.width,h=rect.height;
  if (!w||!h) return null;
  if (canvas.width!==Math.round(w*scale)||canvas.height!==Math.round(h*scale)) {
    canvas.width=Math.round(w*scale);canvas.height=Math.round(h*scale);
  }
  const c=canvas.getContext("2d");c.setTransform(scale,0,0,scale,0,0);c.clearRect(0,0,w,h);
  return {c,w,h};
}
function drawRoom() {
  const frame = canvasContext($("floor-plan"));
  if (!frame) return;
  const {c, w, h} = frame;
  c.scale(w / 800, h / 340);
  c.lineJoin = "round";
  c.lineCap = "round";

  function shape(fill, outline, width = 1) {
    if (fill) { c.fillStyle = fill; c.fill(); }
    if (outline) { c.strokeStyle = outline; c.lineWidth = width; c.stroke(); }
  }
  function box(x, y, width, height, radius, fill, outline, weight) {
    c.beginPath();
    c.roundRect(x, y, width, height, radius);
    shape(fill, outline, weight);
  }
  function line(points, color, weight = 1) {
    c.beginPath();
    points.forEach(([x, y], i) => i ? c.lineTo(x, y) : c.moveTo(x, y));
    shape(null, color, weight);
  }
  function oval(x, y, rx, ry, angle, fill, outline) {
    c.beginPath(); c.ellipse(x, y, rx, ry, angle, 0, Math.PI * 2);
    shape(fill, outline);
  }
  function plant(x, y, size, angle) {
    c.save();
    c.translate(x, y); c.rotate(angle); c.scale(size, size);
    oval(3, 3, 13, 10, .2, "#6e794030");
    oval(0, 0, 10, 10, 0, "#c89262", "#806848");
    oval(0, 0, 7.5, 7.5, 0, "#746143");
    const leaves = ["#94ac69", "#6f8d55", "#adc585", "#7f9b61", "#afc37c", "#789359", "#98b172"];
    leaves.forEach((color, index) => {
      c.save();
      c.rotate(index * .91);
      const length = index % 2 ? 18 : 15;
      c.beginPath(); c.moveTo(0, 1);
      c.quadraticCurveTo(-6, -9, 1, -length);
      c.quadraticCurveTo(7, -7, 0, 1);
      shape(color, "#687b4b", .8);
      line([[0, 0], [1, -length + 3]], "#728552", .6);
      c.restore();
    });
    c.restore();
  }
  function desk(x, y, index) {
    const tone = ["#e1c297", "#e7cba5", "#dec099", "#e5c7a0"][index % 4];
    // The curved chair back faces the teaching wall. Small variations keep the wood grain natural.
    box(x - 11, y + 12, 22, 14, 3.5, "#9eae83", "#808e69");
    box(x - 12, y + 22, 24, 4, 2, "#b7c69a", "#87936f");
    box(x - 22, y + 3, 46, 17, 2, "#716c4530");
    box(x - 23, y, 46, 17, 2.2, tone, "#9e825c", 1.2);
    line([[x - 20, y + 14], [x + 20, y + 14]], "#c1a174");
    line([[x - 17, y + 4], [x - 3 + (index % 4), y + 4.3]], "#c5a77f", .8);
    line([[x + 4, y + 9], [x + 15, y + 9.2]], "#ceb28c", .7);
  }

  // The transparent drawing margin lets the classroom blend into its paper background.
  // Soft pencil construction marks outside the walls keep the plan legible at small sizes.
  line([[52, 13], [748, 13]], "#b0bc9a", .8);
  line([[47, 20], [47, 311]], "#b0bc9a", .8);
  for (const x of [59, 740]) line([[x - 2, 10], [x + 2, 16]], "#9aa681", 1);
  for (const y of [22, 309]) line([[44, y + 2], [50, y - 2]], "#9aa681", 1);
  box(62, 24, 687, 293, 3, "#87956836");
  box(58, 20, 684, 292, 2, "#a4ae8a", "#6f7d5f", 1.4);
  box(65, 27, 670, 278, .5, "#fbf8ef", "#7c866a", 1);
  c.save();
  c.beginPath(); c.rect(66, 28, 668, 276); c.clip();
  // Floorboards and light falling from the east-side windows.
  for (let y = 32, row = 0; y < 310; y += 15, row++) {
    line([[65, y], [735, y]], "#d5c8ac78", .8);
    for (let x = 68 + (row % 3) * 54; x < 735; x += 163) {
      line([[x, y], [x, y + 14]], "#d5c8ac78", .8);
    }
  }
  for (const y of [77, 153, 229]) {
    c.beginPath(); c.moveTo(735, y); c.lineTo(735, y + 42);
    c.lineTo(582, y + 91); c.lineTo(582, y + 49); c.closePath();
    shape("#fff9c16b");
  }
  c.restore();

  // The timber teaching platform and chalkboard fix the room orientation.
  box(69, 30, 662, 64, 0, "#f3ecd9", null);
  line([[71, 95], [728, 95]], "#b6a580", 1.5);
  line([[71, 98], [728, 98]], "#c9b891", .7);
  box(286, 26, 225, 15, 1.5, "#637750", "#586646", 1.2);
  box(281, 42, 235, 3.5, 1, "#c5a678", "#a58a60", .7);
  line([[306, 33], [346, 33]], "#adbd9470");
  line([[310, 36], [337, 36]], "#adbd9470", .65);
  box(149, 44, 105, 36, 3, "#ccab7f", "#99805a", 1.3);
  box(174, 47, 34, 12, 1.5, "#7e886f", "#596244");
  line([[176, 56], [205, 56]], "#c0c6ac", .8);
  box(182, 61, 23, 4, .7, "#a9ad94", "#737c61", .6);
  plant(111, 53, .9, -.25);
  plant(692, 54, .84, .2);
  plant(715, 263, .68, -.4);

  // Pairs of chair and desk symbols are arranged on either side of the central aisle.
  [152, 204, 256].forEach((y, row) => {
    [114, 213, 312, 455, 554, 653].forEach((x, col) => desk(x, y, 2 * row + col));
  });
  box(395, 114, 24, 12, 3, "#d8d5be", "#8e9178");
  oval(415, 120, 2.3, 2.3, 0, "#80896b");
  for (const y of [105, 181, 257]) {
    for (const x of [58, 735]) {
      box(x, y, 7, 31, 0, "#fbf8e1", "#788966");
      line([[x + 3.5, y + 1], [x + 3.5, y + 30]], "#93a17a");
      line([[x, y + 15.5], [x + 7, y + 15.5]], "#8d9975");
    }
  }
  // Hinged entry and swing arc, shown open like an architectural floor plan.
  box(605, 304, 48, 9, 0, "#fbf8ef");
  line([[605, 305], [605, 262]], "#997f59", 2.5);
  c.beginPath(); c.arc(605, 305, 43, -Math.PI / 2, 0);
  c.setLineDash([3, 3]); shape(null, "#a79d81", 1); c.setLineDash([]);
}
function drawChart(error=false) {
  const b=canvasContext($("chart"));if(!b)return;
  const {c,w,h}=b,L=38,R=w-9,T=12,B=h-24;
  const pts=readings.filter(d=>number(d.power)!==null);
  const powerValues=pts.map(d=>Number(d.power));
  const max=pts.length?Math.max(...powerValues):1;
  const min=pts.length?Math.min(...powerValues):0;
  const margin=Math.max(1,(max-min)*.20,max*.006);
  const unit=10**Math.floor(Math.log10(Math.max(1,max-min+2*margin)));
  const baseline=Math.max(0,Math.floor((min-margin)/unit)*unit);
  const ceiling=Math.max(baseline+unit,Math.ceil((max+margin)/unit)*unit);
  c.font = "12px " + getComputedStyle($("chart")).fontFamily;
  for(let i=0;i<3;i++){
    const y=B-i*(B-T)/2;
    c.strokeStyle="#d9dec9";c.setLineDash([3,4]);c.beginPath();c.moveTo(L,y);c.lineTo(R,y);c.stroke();
    if(pts.length){c.fillStyle="#586547";c.textAlign="right";c.fillText(powerText(baseline+i*(ceiling-baseline)/2),L-6,y+3)}
  }
  c.setLineDash([]);
  const empty=$("empty-chart");empty.hidden=pts.length>0;
  empty.textContent=staticPreview ? "启动监测后显示功率曲线" : error ? "历史读取失败，正在重试" : "等待设备上报数据";
  $("sample-count").textContent=pts.length ? pts.length+" 条采样 · W" : "暂无采样";
  $("chart").setAttribute("aria-label",pts.length ? "功率曲线，共 "+pts.length+" 条；最近 "+powerText(pts.at(-1).power)+" 瓦" : empty.textContent);
  if(!pts.length) return;
  const times=pts.map(d=>dateOf(d.received_at || d.time)?.getTime());
  const span=times.at(-1)-times[0];
  const useTime=span>0 && times.every((t,i)=>Number.isFinite(t)&&(!i||t>=times[i-1]));
  const coords=pts.map((d,i)=>[L+(R-L)*(useTime?(times[i]-times[0])/span:pts.length===1 ? .5 : i/(pts.length-1)),B-(B-T)*(Number(d.power)-baseline)/(ceiling-baseline)]);
  c.beginPath();coords.forEach(([x,y],i)=>i?c.lineTo(x,y):c.moveTo(x,y));
  c.strokeStyle="#5a743c";c.lineWidth=2.5;c.lineJoin="round";c.stroke();c.lineWidth=1;
  if (coords.length>1){c.lineTo(coords.at(-1)[0],B);c.lineTo(coords[0][0],B);c.closePath();c.fillStyle="rgba(138,160,91,.16)";c.fill()}
  const [x,y]=coords.at(-1);c.beginPath();c.arc(x,y,3.5,0,2*Math.PI);c.fillStyle="#506c38";c.fill();
  c.fillStyle="#586547";c.textAlign="left";c.fillText(timeText(pts[0].received_at||pts[0].time),L,h-5);
  if(pts.length>1){c.textAlign="right";c.fillText(timeText(pts.at(-1).received_at||pts.at(-1).time),R,h-5)}
}
async function loadHistory(){
  const id=selected,version=++historyVersion;
  if(!known.has(id)){readings=[];drawChart();return}
  try{
    const {readings:rows}=await api("/api/devices/"+encodeURIComponent(id)+"/history");
    if(id!==selected||version!==historyVersion)return;
    readings=rows;drawChart();
  }catch{if(id===selected && version===historyVersion){readings=[];drawChart(true)}}
}
const eventNames={connect:"连接",connected:"已连接",disconnect:"断开",disconnected:"已断开",data:"数据上报",reading:"数据上报",hello:"设备登记",command:"下发指令",ack:"设备回执",error:"错误",timeout:"超时",reject:"报文拒绝"};
async function loadEvents(){
  try{
    const {events}=await api("/api/events");
    const signature=JSON.stringify(events);
    if(signature===eventSignature)return;
    eventSignature=signature;
    const fragment=document.createDocumentFragment();
    for(const e of events){
      const tr=document.createElement("tr");
      const device=known.get(String(e.device_id));
      for(const value of [timeText(e.time,true),device?.name||e.device_id||"—",eventNames[e.kind]||e.kind||"—",e.message]){
        const td=document.createElement("td");td.textContent=value;tr.append(td);
      }
      fragment.append(tr);
    }
    $("event-rows").replaceChildren(fragment);
    $("empty-events").textContent="设备连接后，通信事件将显示在这里。";
    $("empty-events").hidden=events.length>0;
  }catch{eventSignature="";$("empty-events").hidden=false;$("empty-events").textContent="通信记录未能更新，正在重试。"}
}
async function refresh(){
  if(refreshing)return;
  refreshing=true;
  try{
    const {devices}=await api("/api/devices");
    known=new Map(devices.map(d=>[String(d.id),{...d,id:String(d.id)}]));
    if(!explicitlySelected && !known.has(selected) && devices.length)selected=String((devices.find(d=>d.online)||devices[0]).id);
    reachable=true;
    $("connection").dataset.live="true";$("connection").lastElementChild.textContent="服务已连接";
    renderDevices();
    await Promise.all([loadHistory(),pollCount++%2===0?loadEvents():Promise.resolve()]);
  }catch{
    reachable=false;
    $("connection").dataset.live="false";$("connection").lastElementChild.textContent="服务重连中";renderDevices();
  }finally{refreshing=false}
}
new ResizeObserver(()=>{drawRoom();drawChart()}).observe(document.querySelector(".workspace"));
drawRoom();
drawChart();
if (staticPreview) {
  $("connection").lastElementChild.textContent = "静态预览";
  $("empty-events").textContent = "启动监测服务后即可查看通信记录。";
  renderDevices();
} else {
  refresh();
  setInterval(refresh, 1500);
}
