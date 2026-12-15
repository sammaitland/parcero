"use strict";
const el = id => document.getElementById(id);
const controls = document.querySelectorAll("[data-action]");
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const plain = text => { el("message").textContent = text; };
let menu, call, previewed = false, reviewToken = 0;
const footer = el("foot").textContent;

function draw(card) {
  el("title").textContent = card.title;
  el("role").textContent = card.role;
  el("goals").replaceChildren(...card.goals.map(goal => {
    const li = document.createElement("li");
    li.textContent = goal;
    return li;
  }));
  el("mission").hidden = false;
  el("idea").hidden = true;
}
function showScene(){
  const card = menu.scenes[el("scene").value];
  draw(card);
  el("preview").hidden = false;
  el("preview").open = false;
  previewed = false;
  el("vocab").replaceChildren(...card.words.map(word => {
    const item = document.createElement("div");
    item.textContent = word;
    return item;
  }));
}
function supportChanged() {
  const problem = el("support").value === "problem";
  if (problem) el("variation").checked = true;
  el("variation").disabled = problem;
}
el("support").onchange = supportChanged;
el("preview").ontoggle = () => { if (el("preview").open) previewed = true; };
el("scene").onchange = () => {
  el("variation").checked = el("support").value === "problem";
  showScene();
};
async function getMenu(){
  const res = await fetch("/menu");
  if (!res.ok) throw Error("Menu unavailable");
  return res.json();
}
function setup(data) {
  menu = data;
  const p = menu.plan;
  for (const k of ["scene", "spanish", "support"]) {
    const items = k === "scene" ? menu.scenes : menu[k];
    el(k).replaceChildren(...Object.entries(items).map(([key,v]) => new Option(v.title || v, key)));
    el(k).value = p[k];
  }
  el("duration").textContent = menu.minutes ? menu.minutes+" min · "+menu.name : menu.name;
  el("auto").checked = p.auto_idea;
  el("variation").checked = p.variation;
  supportChanged();
  showScene();
  el("connect").disabled = false;
}
function onState(s) {
  if (s.card) draw(s.card);
  if (s.idea) {
    el("ideaTitle").textContent = "Goal "+s.goal+" · press again for another idea";
    el("cue").textContent = s.idea;
    el("idea").hidden = false;
  }
  if (s.phase === "mateo") el("idea").hidden = true;
  const labels = {mateo:menu.name+" is speaking", ready:"Your turn", speaking:"Listening…",
    held:"Take your time", listening:"Listening…", thinking:menu.name+" is thinking…"};
  el("status").textContent = s.held ? menu.name+" will wait" : labels[s.phase];
  el("wave").classList.toggle("active", ["mateo","speaking"].includes(s.phase));
  el("hold").textContent = s.held ? "I’m ready · release turn" : "Give me time";
  el("hold").setAttribute("aria-pressed",String(s.held));
  el("foot").textContent = s.held ? "Keep talking or pause. Your microphone is still on. Release your turn when you’re finished."
      : "Ideas appear in English. Words and examples are spoken in Spanish. You can end at any time.";
  for (const button of controls) {
    const a = button.dataset.action;
    if (a === "hold") button.disabled = !(s.held || ["ready","speaking","listening"].includes(s.phase));
    else if (a === "idea") button.disabled = !["ready","held"].includes(s.phase);
    else button.disabled = s.phase !== "ready" || (a === "repeat" && !s.repeatable);
  }
  plain(s.notice || "");
}
for (const button of controls) button.onclick = () => {
  if (!call || call.channel?.readyState !== "open") return;
  const action = button.id === "hold" && button.getAttribute("aria-pressed") === "true"
    ? "resume" : button.dataset.action;
  call.channel.send(JSON.stringify({type:"help",action}));
};
async function hear(){
  try { await el("audio").play(); el("unmute").hidden = true; }
  catch { if (call) el("unmute").hidden = false; }
}
el("unmute").onclick = hear;

function receive(c, raw){
  if (call !== c) return;
  const m = JSON.parse(raw);
  if (m.type === "connected") {
    c.session = m.session;
    el("status").textContent = "Waiting for "+ menu.name +"…";
  } else if (m.type === "state") {
    if (m.phase === "mateo") clearTimeout(c.timeout);
    onState(m);
  } else if (m.type === "service-error") {
    plain("A speech or conversation service reported a problem. If there’s no sound, end the call and check Terminal.");
  }
}
async function start(event){
  event.preventDefault();
  if (call || !menu) return;
  const plan = {scene:el("scene").value, support:el("support").value, spanish:el("spanish").value,
    variation:el("variation").checked, auto_idea:el("auto").checked, previewed_words:previewed};
  ++reviewToken;
  const c = call = {};
  plain("");
  document.body.classList.add("live");
  el("kicker").textContent = "In conversation";
  el("setup").hidden = el("after").hidden = el("unmute").hidden = true;
  el("preview").open = false;
  el("preview").hidden = true;
  el("vocab").replaceChildren();
  el("call").hidden = false;
  el("status").textContent = "Connecting…";
  el("foot").textContent = "Allow microphone access in Chrome. Listen for the first question.";
  for (const button of controls) button.disabled = true;
  el("hold").textContent = "Give me time";
  el("hold").setAttribute("aria-pressed","false");
  try {
    c.stream = await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true},video:false});
    if (call !== c) { c.stream.getTracks().forEach(t=>t.stop()); return; }
    const pc = c.pc = new RTCPeerConnection({iceServers:[]});
    c.timeout = setTimeout(()=>{ if(call===c) plain("No greeting yet. Check your speakers and Terminal for a connection or key error."); },20000);
    for (const t of c.stream.getTracks()) pc.addTrack(t,c.stream);
    pc.ontrack = e => {
      if (call === c && e.track.kind === "audio") {
        el("audio").srcObject = new MediaStream([e.track]);
        hear();
      }
    };
    const ch = c.channel = pc.createDataChannel("parcero");
    ch.onopen = () => {
      if (call !== c) return;
      c.ping = setInterval(()=>{ if(ch.readyState==="open") ch.send("ping"); },1000);
    };
    ch.onmessage = event => receive(c,event.data);
    const lost = () => { if (call === c) finish("Connection closed. Check Terminal if this was unexpected."); };
    ch.onclose = lost;
    pc.onconnectionstatechange = () => {
      if (["failed","closed"].includes(pc.connectionState)) lost();
    };
    await pc.setLocalDescription(await pc.createOffer());
    for (let i=0; pc.iceGatheringState !== "complete" && i<60 && call===c; i++) await pause(50);
    if (call!==c) return;
    const res = await fetch("/offer", {method:"POST",headers:{"Content-Type":"application/json","X-Parcero":"1"},
                     body:JSON.stringify({sdp:pc.localDescription.sdp,plan})});
    if (!res.ok) throw Error("Could not start the call. Close any other Parcero call, then try again.");
    const answer = await res.json();
    if (call===c) await pc.setRemoteDescription({sdp:answer.sdp,type:answer.type});
  } catch(e) {
    if (call===c) finish(e.name === "NotAllowedError" ? "Allow microphone access in Chrome, then reconnect."
      : e.name==="NotFoundError" ? "No microphone found. Check your input device." : e.message);
  }
}
function finish(message=""){
  const c = call;
  if (!c) return;
  call = null;
  clearInterval(c.ping);
  clearTimeout(c.timeout);
  c.stream?.getTracks().forEach(t=>t.stop());
  c.pc?.close();
  el("audio").srcObject = null;
  el("wave").classList.remove("active");
  document.body.classList.remove("live");
  el("kicker").textContent = "Your next conversation";
  el("call").hidden = true;
  el("setup").hidden = false;
  el("foot").textContent = footer;
  showScene();
  plain(message);
  if (c.session) trackReview(c.session, ++reviewToken);
}
async function trackReview(id,token) {
  const base = "/finished/"+encodeURIComponent(id)+"/";
  el("after").hidden = false;
  el("links").hidden = true;
  el("connect").disabled = true;
  el("result").textContent = "Saving the call…";
  try {
    for(let i=0;i<100;i++){
      await pause(i<4 ? 650 : 1500);
      if(call || token!==reviewToken) return;
      const res=await fetch(base+"status");
      if(!res.ok) break;
      const info=await res.json();
      if(info.status==="closing") continue;
      if(info.status==="saved"){
        el("result").textContent="Saved. Automatic review needs four spoken replies and coaching enabled.";
        return;
      }
      if(info.status==="ready"){
        const data=await getMenu();
        if(call || token!==reviewToken) return;
        setup(data);
        el("result").textContent="Review ready. Your next scene is below.";
        el("links").hidden=false;
        el("practice").hidden=!info.practice;
        el("practice").href=base+"practice.html";
        el("review").href=base+"review.md";
        return;
      }
      if(info.status==="failed") break;
      el("result").textContent="Your coach is reviewing the call. You can close this tab.";
    }
    el("result").textContent="Review not ready. Check data/sessions/"+id+"/coach.log for details.";
  } catch { el("result").textContent="Lost contact with the local server. Check Terminal."; }
  finally { if(token===reviewToken) el("connect").disabled=false; }
}
el("setup").onsubmit=start;
el("end").onclick=()=>finish();
window.addEventListener("pagehide",()=>{ if(call) finish(); });
getMenu().then(setup).catch(()=>plain("Could not load the scenes. Check Terminal and refresh this page."));
