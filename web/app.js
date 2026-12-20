"use strict";
const $ = (selector, base = document) => base.querySelector(selector);
const main = $("#main"), dialog = $("dialog"), surface = $("#surface");
const labels = {work:"我的工作", decisions:"待决定", tools:"连接工具", models:"模型与权限"};
const paths = {
  models:"M3 6h9m4 0h5M3 18h3m4 0h11M3 12h4m4 0h10 M16 6a2 2 0 1 1-4 0 2 2 0 0 1 4 0M10 18a2 2 0 1 1-4 0 2 2 0 0 1 4 0M11 12a2 2 0 1 1-4 0 2 2 0 0 1 4 0",
  circle:"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0",
  dashed:"M9.2 3.45a9 9 0 0 1 5.6 0M17 4.5a9 9 0 0 1 3.5 4.3M21 11.5a9 9 0 0 1-1.6 5.6M17.55 19.1a9 9 0 0 1-5.5 1.9M9.5 20.65a9 9 0 0 1-4.9-3.45M3.35 14.5a9 9 0 0 1 .1-5.6M4.6 6.85a9 9 0 0 1 2.25-2.25",
  half:"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 6v12a6 6 0 0 0 0-12",
  question:"M20 12a8 8 0 1 1-16 0 8 8 0 0 1 16 0M9.6 9.6a2.4 2.4 0 1 1 3.2 2.2l-.8.8V13M12 16v.1",
  alert:"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7.5v5M12 16v.1",
  work:"M4 7h16M4 12h8M4 17h7m4-2 2 2 4-5",
  decisions:"M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-8l-5 3v-3H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2 M8 10l3 3 5-5",
  tools:"M10 13a4.5 4.5 0 0 0 6.7.5l3-3a4.5 4.5 0 0 0-6.4-6.4L11.5 6 M14 11a4.5 4.5 0 0 0-6.7-.5l-3 3a4.5 4.5 0 0 0 6.4 6.4l1.8-1.8",
  folder:"M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z M3 11h18",
  plus:"M5 12h14 M12 5v14", close:"M6 6l12 12 M6 18L18 6", menu:"M4 6h16M4 12h16M4 18h16",
  refresh:"M20 4v6h-6 M4 20v-6h6 M4 9a8.5 8.5 0 0 1 15-2l1 3 M20 15a8.5 8.5 0 0 1-15 2l-1-3",
  moon:"M21 13a9 9 0 0 1-10-10 9 9 0 1 0 10 10Z",
  sun:"M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0 M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4M19 19l-1.4-1.4M5 19l1.4-1.4M19 5l-1.4 1.4",
  lock:"M6 10h12a1 1 0 0 1 1 1v9H5v-9a1 1 0 0 1 1-1 M8 10V7a4 4 0 0 1 8 0v3 M12 14v2",
  arrow:"m9 6 6 6-6 6", check:"M5 12l4 4L19 6", code:"m5 6 6 6-6 6M13 18h6",
  list:"M5 6h14M5 12h14M5 18h9", undo:"M4 10h10a5 5 0 0 1 0 10h-4 M9 5l-5 5 5 5",
  clock:"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l3 2",
};
const icon = name => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+paths[name]+'"/></svg>';
const escapeText = value => String(value ?? "").replace(/[&<>"']/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const button = (text, cmd, klass="secondary", symbol="") =>
  '<button type="button" class="'+klass+'" data-do="'+cmd+'">'+(symbol ? icon(symbol):"")+escapeText(text)+'</button>';
const pairs = rows => '<dl>'+rows.map(([k,v])=>'<dt>'+escapeText(k)+'</dt><dd>'+escapeText(v)+'</dd>').join("")+'</dl>';
const details = html => '<details><summary>技术详情</summary>'+html+'</details>';
const callout = (heading, text, symbol="lock") => '<div class="callout">'+icon(symbol)+'<div><strong>'+escapeText(heading)+'</strong><p>'+escapeText(text)+'</p></div></div>';
const intro = (heading, text, btn="") => '<div class="intro"><div><h1>'+escapeText(heading)+'</h1><p>'+escapeText(text)+'</p></div>'+btn+'</div>';
const empty = (symbol,title,text,btn="") => '<div class="empty"><span class="avatar">'+icon(symbol)+'</span><div><h2>'+escapeText(title)+'</h2><p>'+escapeText(text)+'</p>'+btn+'</div></div>';
const group = buttons => '<div class="actions end">'+buttons+'</div>';
const field = (id,label,placeholder="",area=false,limit=600) => {
  const el = area ? 'textarea' : 'input';
  return '<label for="'+id+'">'+escapeText(label)+'</label><'+el+' id="'+id+'" maxlength="'+limit+'" placeholder="'+escapeText(placeholder)+'" autocomplete="off">'+(area?'</textarea>':'');
};
const segment = (values,current) => '<div class="segment">'+Object.entries(values).map(([k,v])=>
  '<button type="button" data-do="filter-'+k+'" aria-pressed="'+(current===k)+'">'+escapeText(v)+'</button>').join("")+'</div>';
const token = location.hash.slice(1) || sessionStorage.getItem("window-key");
history.replaceState(null,"","/");
if (token) sessionStorage.setItem("window-key",token);
let model, project=null, page=null, filter="", query="", offset=0, rows=[], loadId=0, popup={}, timer;
const projectData = () => model.projects.find(p=>p.id===project);
const online = () => model.service==="on";
const configured = h=>h.connection==="configured";

async function api(action, payload={}) {
  let res;
  try {
    res = await fetch("/action",{method:"POST",headers:{"Content-Type":"application/json","X-Sodus-Window":token||""},
      body:JSON.stringify({...payload,action})});
  } catch {throw Error("本机窗口已断开。请重新打开 Sodus。")}
  if (res.status===403) throw Error("窗口已过期，请从应用入口重新打开。");
  const data = await res.json();
  if (!res.ok) throw Error(data.error||"无法完成操作，请刷新后重试。");
  return data;
}
function toast(text) {
  const el = $("#toast");
  clearTimeout(timer);
  el.hidden=false;
  el.textContent=text;
  timer=setTimeout(()=>el.hidden=true,2400);
}
function openDialog(title, html, state={}) {
  popup=state;
  surface.innerHTML='<div class="actions"><h2 id="dialogTitle">'+escapeText(title)+'</h2><button type="button" class="icon" data-do="close" aria-label="关闭">'+icon("close")+'</button></div>'+
    html+'<p role="alert" class="error" hidden></p>';
  if(!dialog.open) dialog.showModal();
  dialog.scrollTop=0;
  const target=$("input,textarea",surface)||$('button[data-do="close"]',surface);
  target.focus({preventScroll:true});
}
function fail(error) {
  if(dialog.open) {
    const alert=$('[role="alert"]',surface);
    alert.hidden=false;
    alert.textContent=error.message;
    alert.scrollIntoView({block:"nearest"});
  } else toast(error.message);
}
function toggleMenu(open) {
  $("#rail").classList.toggle("open",open);
  $("#menu").setAttribute("aria-expanded",String(open));
  $("#scrim").hidden=!open;
}
function theme(mode) {
  document.documentElement.dataset.mode=mode;
  $("#theme").innerHTML=icon(mode==="light"?"moon":"sun");
}
function rail() {
  $("#navigation").innerHTML=Object.entries(labels).map(([key,title])=>
    '<button data-do="page-'+key+'"'+(page===key?' aria-current="page"':'')+'>'+icon(key)+title+'</button>').join("");
  $("#projects").innerHTML=model.projects.length?model.projects.map((item,n)=>
    '<button data-do="project-'+n+'" aria-pressed="'+(item.id===project)+'">'+icon("folder")+
    '<span class="ellipsis" title="'+escapeText(item.label||item.name)+'">'+escapeText(item.label||item.name)+'</span></button>').join(""):
    '<div class="placeholder">还没有添加项目</div>'+button("添加项目","add","link","plus");
  const serviceNames = {on:"本机服务运行中",off:"服务未启动",old:"服务待更新",other:"服务目录不匹配"};
  $("#service").innerHTML='<div class="serviceInfo"><span class="dot '+(online()?"ok":"warn")+'"></span>'+serviceNames[model.service]+
    (model.service==="off"?button("启动","start","link"):"")+'</div><small>Sodus '+escapeText(model.version)+'</small>';
  const selected=(page==="work"||page==="decisions")&&projectData();
  $("#breadcrumb").innerHTML=icon(page)+'<span>'+labels[page]+'</span>'+
      (selected?icon("arrow")+'<span class="ellipsis">'+escapeText(selected.name)+'</span>':'');
}
function renderTools() {
  const hosts=model.hosts, connected=hosts.filter(configured);
  const found=hosts.filter(h=>h.detected||configured(h));
  const split=found.length>0&&found.length<hosts.length;
  if(!filter || !split) filter=split?"here":"all";
  const visible=filter==="here"?found:hosts;
  const title=connected.length?"已配置 "+connected.length+" 个工具":"从常用的工具开始";
  const introText=connected.length?"在新会话中问「上次的工作做到哪了？」来确认连接。":"连接你在用的工具，换个会话也能找回任务、补充要求和验收记录。";
  let html=intro(title,introText);
  html+='<div class="toolbar">'+(split?segment({here:"本机已发现",all:"全部工具"},filter):
    '<span class="section-caption">'+(found.length?"这台电脑上的工具":"支持的工具")+'</span>')+
    (model.undo?button("撤销上次更改","undo","link","undo"):"")+'</div>';
  html+='<div class="list tools">'+visible.map(h=>{
    const linked=configured(h), canLink=h.connection==="missing"&&h.detected;
    const cmd=(canLink?"connect-":"check-")+hosts.indexOf(h);
    const label=linked?"检查连接":canLink?"连接":"查看说明";
    const description=linked?"已配置":canLink?"":!h.detected?"未找到命令行工具":h.status;
    return '<button class="row host-row" data-row-id="'+escapeText(h.id)+'" data-do="'+cmd+'"><img class="tool-logo '+h.id+
      '" src="/icons/'+h.id+'.svg" alt=""><span class="rowBody"><strong>'+escapeText(h.name)+'</strong>'+
      (description?'<span class="caption '+(linked?'ok':'')+'">'+escapeText(description)+'</span>':'')+
      '</span><span class="connect-action">'+label+icon(canLink?"plus":"arrow")+'</span></button>';
  }).join("")+'</div>';
  if(connected.length&&!model.projects.length){
    html+='<section class="section next-action"><div><h3>记录第一件工作</h3><p>选一个项目文件夹，保存一条要继续的任务。</p></div>'+
      button("添加项目","add","primary","plus")+'</section>';
  }
  const role=model.roles;
  if (role.executor.route||role.planner.route||role.plan_review.route) {
    const same = role.executor.known && role.executor.route===role.planner.route && role.planner.route===role.plan_review.route;
    html+='<section class="section"><h3>任务分工</h3>';
    if(same) html+='<p>规划、执行和复核默认都用'+escapeText(role.executor.label)+'。</p>';
    else html+=pairs([["制订计划",role.planner.label],["执行任务",role.executor.label],["复核结果",role.plan_review.label]]);
    html+=details(pairs(Object.entries(role).map(([name,r])=>[name,(r.route||"未指定")+" · "+r.source])))+'</section>';
  } else {
    html+='<p class="footnote">'+icon("lock")+'<span>'+(connected.length?
      "在工具里新开会话，就可以试着记录或找回任务。":"连接时不调用模型，也不会授权后台执行。")+'</span></p>';
  }
  main.innerHTML=html;
}
function modelSource(name,row) {
  const id = model.hosts.find(h=>h.id===name)?.name || name.replace(/^provider:/,"");
  const origin = ({configuration:"本机配置",host_cache:"工具缓存",endpoint:"服务商目录",catalog:"仅查看目录"})[row.kind];
  const status = row.error ? (row.updated?"读取失败，保留上次记录":"暂时无法读取") :
    row.stale ? "超过 7 天未更新" : row.updated ? new Date(row.updated*1000).toLocaleString("zh-CN",{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"}) : "";
  const list = Object.entries(row.models).map(([key,meta])=>{
    const change = row.added?.includes(key)?"新增":row.changed?.includes(key)?"有变化":"";
    const stats = [change,meta.context?meta.context.toLocaleString()+" 上下文":"",meta.efforts?.join(" / ")].filter(Boolean);
    return '<li><span>'+escapeText(key)+'</span><small>'+escapeText(stats.join(" · "))+'</small></li>';
  });
  for(const key of row.missing||[]) list.push('<li><span>'+escapeText(key)+'</span><small>本次未列出</small></li>');
  const image=model.hosts.some(h=>h.id===name)?'<img class="tool-logo '+name+'" alt="" src="/icons/'+name+'.svg">':icon("tools");
  return '<details class="model-source"><summary>'+image+'<span class="rowBody"><strong>'+escapeText(id)+
    '</strong><span class="caption">'+escapeText(origin+" · "+status)+'</span></span><span class="row-stamp">'+
    Object.keys(row.models).length+' 个模型</span>'+icon("arrow")+'</summary>'+
    (row.error?'<p class="small">检查该工具的连接和账号权限。'+escapeText(row.error)+'</p>':"")+
    '<ul>'+list.join("")+'</ul></details>';
}
async function renderModels(mark,update=false) {
  const data = await api("models",{refresh:update});
  if(mark!==loadId||page!=="models")return;
  const billing=({subscription:"订阅账号",api:"按量 API",relay:"中转服务",local:"本地模型",credits:"点数"})[data.billing]||"计费来源未确认";
  const role=model.roles.executor;
  const canGrant=model.automation===1&&!role.route&&model.hosts.some(h=>h.id==="codex"&&h.detected&&configured(h));
  const title = role.route?role.label+" · "+billing:"尚未选择执行工具";
  const access = model.automation!==null&&model.automation<2?"当前仅连接工具，未授权派工。":
    !role.route?"可以先记录和找回任务。需要委派时，再选择执行工具和计费方式。":
    data.automatic&&data.usage==="on_request"?"本次任务可自动选择订阅。没有授权无人值守执行，剩余额度以服务商为准。":
    data.background?"此通道允许后台使用，实际派工仍受项目和费用设置限制。":"此通道未获后台授权。请在派工前核对使用范围。";
  let html=intro("模型与权限","查看默认执行方式和各工具发现的模型。")+
    callout(title,access,"lock")+
    (canGrant?'<div class="next-action access"><div><h3>使用 Codex 订阅</h3><p class="small">可选。只给指定项目开放执行权限。</p></div>'+
      (model.projects.length?button("选择项目","chooseScope"):button("添加项目","add"))+'</div>':"")+
    (model.automation===2&&model.undo?group(button("查看撤销选项","undo","link","undo")):"")+
    '<div class="toolbar"><h3>模型来源</h3>'+button("检查更新","scan","link","refresh")+'</div>';
  const sources=Object.entries(data.sources);
  html+=sources.length?sources.map(([name,row])=>modelSource(name,row)).join(""):
    empty("models","还没有目录","先连接工具，或配置模型来源后检查更新。",button("连接工具","page-tools","secondary"));
  html+='<p class="footnote">'+icon("clock")+'<span>检查时读取本机配置和已允许的服务商目录。列出型号不代表账号已获使用权限，也不会切换当前模型。</span></p>';
  main.innerHTML=html;
  if(update)toast(sources.some(([,r])=>r.error)?"部分来源未更新":"已检查模型目录");
}
function homePage() {
  const choose=model.projects.length>0;
  main.innerHTML=choose?intro("项目","选择一个项目，继续上次的工作。",button("添加项目","add","primary","plus"))+
    '<div class="list">'+model.projects.map((p,i)=>'<button class="row project-row" data-do="project-'+i+'">'+icon("folder")+
      '<span class="rowBody"><strong>'+escapeText(p.name)+'</strong><span class="caption">'+escapeText(p.label||p.root_count+' 个工作目录')+
      '</span></span>'+icon("arrow")+'</button>').join("")+'</div>':
    empty(page==="decisions"?"decisions":"folder",page==="decisions"?"还没有待决定的事项":"从一个项目开始",
      page==="decisions"?"添加项目后，就能在这里处理交接文件中的问题。":"选择你正在使用的文件夹，找回工作记录。原来的文件会留在原处。",
      button("添加项目","add","primary","plus"));
}
function answerText(item) {
  if (item.record) {
    let value=item.record.replace(/\s*\|\s*decided\s*$/, "").replace(/（decided）$/, "");
    if(value.startsWith(item.title+"：")) value=value.slice(item.title.length+1);
    return value.replace(/\s*\|\s*/, " · 依据　");
  }
  if(item.status==="deferred") return item.status_raw.replace(/^deferred/, "已延期");
  return item.why;
}
function rowMarkup(row,i) {
  const isDecision=page==="decisions";
  let title,desc,symbol,tone="",stamp;
  if(isDecision) {
    title=row.title;desc=answerText(row);
    symbol=({decided:"check",deferred:"clock"})[row.status]||"question";
    tone=row.status==="decided"?"ok":"";
    stamp=row.status==="open"?"答复":row.status==="deferred"?"继续处理":"";
  } else {
    title=row.title;
    tone=({verified:"ok",failed:"error",stale:"warn",running:"working",needs_review:"warn"})[row.delivery]||"";
    symbol=({verified:"check",running:"half",queued:"clock",stale:"refresh",failed:"alert",unverified:"dashed",needs_review:"half"})[row.delivery]||"circle";
    desc=row.state+" · "+row.next;
    if(row.delivery==="open"&&row.filing==="active")desc="待开始";
    if(row.delivery==="unverified"&&row.state==="尚未通过自动验收"&&row.filing==="active")desc="待验收 · "+row.next;
    stamp=row.stamp?new Date(row.stamp*1000).toLocaleDateString("zh-CN",{month:"short",day:"numeric"}):"";
  }
  return '<button class="row '+(isDecision?"question-row":"task-row")+'" data-row-id="'+escapeText(row.id)+'" data-do="'+(isDecision?"decide-":"inspect-")+i+'">'+
    '<span class="status-icon '+tone+'">'+icon(symbol)+'</span><span class="rowBody"><strong>'+escapeText(title)+
    '</strong><span class="caption">'+escapeText(desc)+'</span></span><span class="row-stamp">'+escapeText(stamp)+'</span>'+icon("arrow")+'</button>';
}
async function render() {
  const mark=++loadId;
  rail();
  if(page==="tools"){renderTools();return}
  if(page==="models"){return renderModels(mark)}
  if(!projectData()){homePage();return}
  const decisions=page==="decisions";
  if(!filter) filter=decisions?"open":"active";
  const tabs=decisions?{open:"待决定",deferred:"已延期",decided:"已回答"}:{active:"当前",deferred:"已延期",archived:"已归档"};
  const heading=decisions?"需要你决定":projectData().name;
  const sub=decisions?"项目里的问题和答复，会同步到交接文件。":"";
  main.innerHTML=intro(heading,sub,decisions?"":button("记录任务","record","primary","plus"))+
    '<div class="toolbar">'+segment(tabs,filter)+(decisions?"":'<input type="search" placeholder="搜索任务标题" aria-label="搜索任务标题">')+'</div>'+
    '<div id="items" class="loading">正在读取…</div>';
  if(!decisions) $('input[type="search"]').value=query;
  try {
    const response=decisions?await api("decisions",{project,status:filter}):await api("work",{project,query,view:filter,offset});
    if(mark!==loadId)return;
    rows=response.items;
    const box=$("#items");
    box.className="";
    const none=decisions?(filter==="open"?"没有待决定的事项":"没有这类项目记录"):(query?"没有匹配的标题":filter==="active"?"还没有进行中的任务":"没有这类任务");
    const tip=decisions?"新问题会出现在这里。":query?"可以缩短关键词，或检查选中的项目。":"在这里或已连接的工具中记录任务，随时回来继续。";
    box.innerHTML=(rows.length?'<div class="list">'+rows.map(rowMarkup).join("")+'</div>':empty(decisions?"check":"work",none,tip))+
      ((!decisions&&(offset||response.more))?group((offset?button("上一页","prev"):"")+(response.more?button("下一页","next"):"")):"");
  } catch (error) {
    if(mark===loadId) $("#items").textContent=error.message;
  }
}
async function refresh() {
  const value=await api("summary");
  model=value;
  if(!projectData()) project=null;
  if(!page) {
    page=(model.projects.length&&model.hosts.some(configured))?"work":"tools";
    if(page==="work" && model.projects.length===1)project=model.projects[0].id;
  }
  await render();
}
function confirmBox(title, explanation, lines, label, request) {
  openDialog(title,'<p>'+escapeText(explanation)+'</p>'+pairs(lines)+
    group(button("取消","close")+button(label,"confirm","primary")),request);
}
function hostByIndex(i) {return model.hosts[Number(i)]}
function fieldValue(id) {
  const input=$("#"+id,surface);
  if(!input.value.trim()) {
    input.focus();
    throw Error("请填写"+$("label[for="+id+"]",surface).textContent+"。");
  }
  return input.value.trim();
}
async function openTask(item) {
  const selected = project;
  const context=item.inspect_only ? null : await api("detail",{project,task:item.id,revision:item.revision,run:item.run});
  if(selected!==project||page!=="work")return;
  let footer="";
  if(!item.inspect_only) {
    if(item.filing==="active") footer=button("稍后提醒","file-defer")+button("已在别处完成","file-elsewhere")+
      (online()?button("补充要求","revise",context?.can_launch?"secondary":"primary"):"");
    else footer=button("恢复到当前工作","file-restore");
  }
  const info=item.evidence;
  const fields=context?[["原始要求",context.goal],["最新补充",context.latest],["验收条件",context.acceptance]].filter(f=>f[1]):[];
  openDialog(item.title, '<p>'+escapeText(item.state)+'</p>'+(fields.length?pairs(fields):"")+
    (context?.abbreviated?'<p class="small">此处为节选，完整记录请在原工具中查看。</p>':"")+
    (context?.can_launch&&online()&&!context.abbreviated ?
      '<div class="next-action access"><h3>在此项目使用 Codex</h3>'+button("预览执行","launchPreview","primary","arrow")+'</div>':
      callout("下一步",item.count?item.next:"在已连接工具中打开这个项目，告诉它要继续的任务标题。","arrow"))+
    (item.count?pairs([["执行记录",item.count+" 次"],["工作成果",info.files+" 个文件"],["自动检查",info.checks+" 项"],["复核",info.reviews+" 次"]]):"")+
    details(pairs([["任务编号",item.id],["执行编号",item.run||"尚未执行"],["修订",item.revision]]))+
    (footer?group(footer):""),{item});
}
function fileTask(choice) {
  const item=popup.item;
  const later=choice==="defer";
  const title=later?"明天此时提醒我":choice==="restore"?"恢复到当前工作":"已在别处完成";
  openDialog(title,'<p>'+escapeText(item.title)+'</p>'+field("reason","原因","供下次接手时参考")+
    (later?field("step","下一步","回来后要做什么"):"")+
    group(button("取消","close")+button("预览更改","filePreview","primary")),{item,choice,title});
}
function openDecision(item) {
  if(item.status==="decided") {
    openDialog(item.title,callout("已回答",answerText(item),"check")+group(button("关闭","close")));
    return;
  }
  const later=item.status==="deferred";
  openDialog(item.title,pairs([["背景",item.why],["选项",item.options],["建议",item.recommend]])+
    field("answer","你的决定","也可以写明何时再看",true,800)+field("basis","依据（可选）","",false,800)+
    group(button("取消","close")+(later?"":button("延期","postpone"))+button("记录答复","answer","primary")),{item});
}
function recordTask() {
  if(!online()){
    openDialog("需要本机服务","<p>启动后可记录任务，不会自动执行任务。</p>"+
      group(button("取消","close")+button("启动服务","start","primary")));
    return;
  }
  openDialog("记录任务",field("title","简短标题","例如 核对导出文件",false,120)+
    field("goal","要完成的事","写下要求，供另一个会话接手",true,2000)+
    field("acceptance","怎样算完成（可选）","例如，导出的文件名与原始文件一致",true,1000)+
    "<p class='small'>只保存到当前项目，不调用模型。</p>"+
    group(button("取消","close")+button("保存","saveTask","primary")),{request:crypto.randomUUID()});
}
async function doAction(cmd) {
  const [key,arg]=cmd.split("-");
  if(key==="page"||key==="project") {
    $("#toast").hidden=true;
    $("#workspace").scrollTop=0;
    toggleMenu(false);
    if(key==="project"){
      project=model.projects[Number(arg)].id;
      if(page!=="decisions")page="work";
    } else page=arg;
    offset=0;query=filter="";
    await render();
    main.focus({preventScroll:true});
    return;
  }
  if(key==="filter") {$("#toast").hidden=true;filter=arg;offset=0;return render()}
  if(key==="prev"||key==="next") {offset=Math.max(0,offset+(key==="prev"?-24:24));await render();$("#workspace").scrollTop=0;return}
  switch(key) {
    case "chooseScope":
      openDialog("选择一个项目","<p>先核对文件夹和账号。此步骤不会启动任务。</p>"+
        '<div class="list">'+model.projects.map((p,i)=>'<button type="button" class="row" data-do="grant-'+i+'">'+
         icon("folder")+'<span class="rowBody"><strong>'+escapeText(p.name)+'</strong>'+
         (p.label?'<span class="caption">'+escapeText(p.label)+'</span>':"")+'</span>'+icon("arrow")+'</button>').join("")+'</div>');
      break;
    case "grant": {
      const selected=model.projects[Number(arg)];
      const preview=await api("grant",{project:selected.id});
      openDialog("允许项目使用 Codex？",
        pairs([["项目",selected.name],["执行目录",preview.workspace],["使用账号","本机 Codex 的 ChatGPT 登录"]])+
        "<p>已连接的工具将能在此目录和子目录中发起、排队和续接任务。Codex 可以修改文件，执行会消耗订阅额度。请只选择可信目录。</p>"+
        '<label class="consent"><input id="included" type="checkbox"><span>我已确认账号和可用额度，允许在这个项目后台执行。</span></label>'+
        '<p class="small">不会转到其他收费通道。可在「连接工具」撤销这次设置。</p>'+
        group(button("取消","close")+button("确认授权","confirm","primary")),
        {action:"grant",params:{project:selected.id,apply:preview.token}});
      break;
    }
    case "launchPreview": {
      const {item}=popup;
      const params={project,task:item.id,revision:item.revision};
      const preview=await api("launch",params);
      const steps=[["任务",preview.title],["执行目录",preview.folder],["原始要求",preview.goal],
        ...preview.corrections.map((text,i)=>["更正 "+(i+1),text])];
      if(preview.acceptance)steps.push(["验收条件",preview.acceptance]);
      confirmBox("交给 Codex 执行？","会使用本机的 ChatGPT 订阅额度。Codex 可以读写项目文件并运行检查，关闭窗口后任务仍会继续。",
        steps,
        "开始执行",{action:"launch",params:{...params,apply:preview.token}});
      break;
    }
    case "scan": return renderModels(++loadId,true);
    case "revise": {
      const item=popup.item;
      openDialog("补充要求","<p>"+escapeText(item.title)+"</p>"+
        field("correction","补充或更正","新要求会保存在原记录之后",true,2000)+
        field("acceptance","更新验收条件（可选）","留空保留原有条件",true,1000)+
        group(button("取消","close")+button("保存更正","saveChange","primary")),{item,request:crypto.randomUUID()});
      break;
    }
    case "saveChange": {
      const {item,request}=popup;
      await api("revise",{project,task:item.id,revision:item.revision,run:item.run,request,
        correction:fieldValue("correction"),acceptance:$("#acceptance").value.trim()});
      dialog.close();await render();toast("已保存，接手时将使用最新要求");break;
    }
    case "add":
      toggleMenu(false);
      openDialog("添加项目","<p>填入当前电脑上的文件夹路径。Sodus 会找到它所属的项目。</p>"+
        field("folder","项目文件夹","粘贴文件夹的完整路径",false,2048)+
        group(button("取消","close")+button("核对位置","folderPreview","primary")));
      break;
    case "folderPreview": {
      const preview=await api("register",{folder:fieldValue("folder")});
      confirmBox("确认项目目录","连接的工具将能查询该项目和它的交接记录。文件不会被移动。",
        [["所在位置",preview.folder]],"添加项目",{action:"register",params:{folder:preview.folder,apply:preview.token}});
      break;
    }
    case "start": {
      const info=await api("start");
      if(info.service!=="on")throw Error("启动未完成，请检查是否已有其他版本在运行。");
      if(dialog.open)dialog.close();
      await refresh();
      toast("本机服务已启动");
      break;
    }
    case "connect": {
      const h=hostByIndex(arg);
      const p=await api("connect",{host:h.id});
      const explanation=p.limits_changed?"允许查询和记录工作。没有授权后台执行，也不会改变原来的模型。":"原来的权限和模型设置会保留。连接前请核对这些权限。";
      confirmBox("连接 "+h.name,explanation,[["连接位置",p.path],["备份","保存在这台电脑上，可撤销"]],"确认连接",
        {action:"connect",params:{host:h.id,apply:p.token}});
      break;
    }
    case "undo": {
      const p=await api("undo");
      confirmBox("撤销上次更改","恢复设置，任务记录仍保留在这台电脑上。",[["工具",model.hosts.find(h=>h.id===p.host)?.name],
        ["涉及文件",p.changes.join("、")||"已还原"]],"确认撤销",{action:"undo",params:{apply:p.token}});
      break;
    }
    case "check": {
      const h=hostByIndex(arg);
      if(!h.detected&&!configured(h)){
        openDialog(h.name,"<p>没有检测到命令行工具。安装后重新打开 Sodus，或在工具自己的设置中检查连接。</p>"+group(button("关闭","close")));
        return;
      }
      const test=await api("check",{host:h.id});
      openDialog(h.name,callout(test.reason,test.bridge?
        "这项检查没有调用模型。请在工具的新会话里问“上次记录的工作做到哪里了？”来验证实际接入。":
        "请检查原有设置。停用或远程连接不会被替换。",test.bridge?"check":"tools")+
        pairs([["命令行工具",h.detected?"已找到":"未检测到"],["登录状态","未检查"]])+
        group(button("关闭","close")));
      break;
    }
    case "confirm": {
      const {action,params}=popup;
      if(action==="grant"){
        if(!$("#included",surface).checked)throw Error("请先确认订阅额度与后台执行范围。");
        params.confirmed=true;
      }
      const result=await api(action,params);
      dialog.close();
      if(action==="register"){project=result.project;page="work";offset=0;filter=query=""}
      await refresh();
      if(action==="grant"){
        toast("已授权，可在项目中预览未开始的任务");
      } else if(action==="launch"){
        toast("已交给 Codex，刷新可查看进度");
      } else if(action==="connect"){
        const h=model.hosts.find(item=>item.id===params.host);
        const test=await api("check",{host:h.id});
        openDialog(h.name+" 已配置",callout(test.reason,test.bridge?
          "请用新会话验证实际接入。已有的会话可能仍使用旧设置。":"请检查这个工具中的连接设置。","tools")+
          (!online()?"<p>查询进度需要本机服务。启动服务不调用模型。</p>":"")+
          group(button("关闭","close")+ (model.service==="off"?button("启动服务","start","primary"):"")));
      } else toast(action==="register"?"项目已添加":action==="undo"?"已撤销上次更改":action==="answer"?"已更新项目决定":"已更新工作记录");
      break;
    }
    case "record": recordTask();break;
    case "saveTask":
      await api("record",{project,title:fieldValue("title"),goal:fieldValue("goal"),acceptance:$("#acceptance").value.trim(),request:popup.request});
      dialog.close();filter="active";query="";offset=0;await render();toast("已保存，尚未执行");break;
    case "inspect": await openTask(rows[Number(arg)]);break;
    case "file": fileTask(arg);break;
    case "filePreview": {
      const {item,title,choice}=popup;
      const args={project,task:item.id,choice,reason:fieldValue("reason")};
      if(choice==="defer"){
        args.due=Math.floor(Date.now()/1000)+86400;
        args.next=fieldValue("step");
      }
      const preview=await api("file",args);
      const message="只调整任务在列表中的显示。不会修改执行结果、费用和验收记录。";
      let lines=[["任务",item.title],["原因",args.reason]];
      if(args.next)lines.push(["下次处理",args.next]);
      if(preview.projects>1)lines.push(["影响范围","这项工作涉及多个项目，更改对整项任务生效"]);
      confirmBox(title,message,lines,"确认更改",{action:"file",params:{...args,apply:preview.token}});
      break;
    }
    case "decide": openDecision(rows[Number(arg)]);break;
    case "answer":
    case "postpone": {
      const item=popup.item;
      const answer=fieldValue("answer"), reason=$("#basis").value;
      const status=key==="answer"?"decided":"deferred";
      confirmBox(status==="decided"?"保存这条决定？":"延期处理？","将更新当前项目的交接文件。",[
        ["项目",projectData().name],["问题",item.title],["答复",answer],["依据",reason||"未填写"]
      ],"确认保存",{action:"answer",params:{project,decision:item.id,revision:item.revision,status,answer,reason}});
      break;
    }
    case "close": dialog.close();break;
    case "theme": $("#toast").hidden=true;theme(document.documentElement.dataset.mode==="dark"?"light":"dark");break;
    case "refresh": await refresh();toast("已刷新");break;
    case "menu": toggleMenu(true);break;
    case "scrim": toggleMenu(false);break;
  }
}
const rowSelector='#projects > button[data-do^="project-"], #main .list > button.row';
let dialogOrigin=null;
function visibleRows(list) {
  return [...list.children].filter(row=>row.matches(rowSelector)&&!row.disabled&&!row.closest("[inert]")&&
    row.getClientRects().length&&getComputedStyle(row).visibility==="visible");
}
function focusRow(row) {
  row.focus({preventScroll:true});
  row.scrollIntoView({block:"nearest"});
}
function rowOrigin(element) {
  if(!element.hasAttribute("data-row-id"))return null;
  return {element,page,project,filter,query,offset,index:visibleRows(element.parentElement).indexOf(element)};
}
function restoreRow(origin) {
  if(!origin||dialog.open||origin.page!==page||origin.project!==project||
    origin.filter!==filter||origin.query!==query||origin.offset!==offset)return;
  const list=$(".list",main);
  const buttons=list?visibleRows(list):[];
  const id=origin.element.dataset.rowId;
  const row=buttons.includes(origin.element)?origin.element:
    buttons.find(b=>id&&b.dataset.rowId===id)||buttons[Math.min(origin.index,buttons.length-1)];
  if(row) {
    if(row!==document.activeElement)focusRow(row);
  } else if(!$(".loading",main)) ($('.segment [aria-pressed="true"]',main)||main).focus();
}
dialog.addEventListener("close",()=>{
  if(dialog.open)return;
  restoreRow(dialogOrigin);
  dialogOrigin=null;
});
function invoke(cmd, element) {
  if(element.disabled)return;
  // Disabling the trigger drops focus before showModal can remember it.
  const origin=dialog.open?dialogOrigin:rowOrigin(element);
  element.disabled=true;
  doAction(cmd).catch(fail).finally(()=>{
    element.disabled=false;
    if(dialog.open&&origin)dialogOrigin=origin;
    // A save can replace the whole list after the native close event.
    else if(document.activeElement===document.body)restoreRow(origin);
  });
}
for (const key of ["add","refresh","menu"]) $("#"+key).innerHTML=icon(key==="add"?"plus":key);
document.addEventListener("click",event=>{
  const control=event.target.closest("button");
  if(control)invoke(control.dataset.do||control.id,control);
});
document.addEventListener("keydown",event=>{
  if(event.defaultPrevented||dialog.open||event.isComposing||event.keyCode===229||event.altKey||event.shiftKey)return;
  const {key,target}=event;
  if(target.isContentEditable||target.matches?.("textarea,select,input:not([type=search])"))return;
  if(event.ctrlKey||event.metaKey) {
    if(key.toLowerCase()==="k"&&event.ctrlKey!==event.metaKey) {
      const search=$('input[type="search"]',main);
      if(search){event.preventDefault();search.focus()}
    }
    return;
  }
  if(target.type==="search") {
    if(key==="Enter"){query=target.value.trim();offset=0;render().catch(fail)}
    return;
  }
  if(key==="Escape")toggleMenu(false);
  if(!["ArrowUp","ArrowDown","Home","End"].includes(key)||!target.matches?.(rowSelector))return;
  const buttons=visibleRows(target.parentElement), index=buttons.indexOf(target);
  if(index<0)return;
  event.preventDefault();
  const last=buttons.length-1;
  const next=key==="Home"?0:key==="End"?last:index+(key==="ArrowDown"?1:-1);
  focusRow(buttons[Math.max(0,Math.min(next,last))]);
});
document.addEventListener("search",event=>{
  if(!event.target.value && query){query="";offset=0;render().catch(fail)}
},true);
theme(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light");
refresh().catch(error=>{main.textContent=error.message});
setInterval(()=>api("ping").catch(()=>{}),45000);
