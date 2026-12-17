"use strict";
const $ = (selector, base = document) => base.querySelector(selector);
const main = $("#main"), dialog = $("dialog"), surface = $("#surface");
const labels = {work:"我的工作", decisions:"待决定", tools:"连接工具"};
const paths = {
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
  const selected=page!=="tools"&&projectData();
  $("#breadcrumb").innerHTML=icon(page)+'<span>'+labels[page]+'</span>'+
      (selected?icon("arrow")+'<span class="ellipsis">'+escapeText(selected.name)+'</span>':'');
}
function renderTools() {
  const hosts=model.hosts, connected=hosts.filter(configured);
  const found=hosts.filter(h=>h.detected||configured(h));
  const split=found.length>0&&found.length<hosts.length;
  if(!filter || !split) filter=split?"here":"all";
  const visible=filter==="here"?found:hosts;
  const title=connected.length?"已连接 "+connected.length+" 个工具":"从常用的工具开始";
  const introText=connected.length?"连接设置会保留在这台电脑上。换个工具，也可以接着之前的工作。":"选择一个工具，沿用现有账号。你可以随时撤销连接。";
  let html=intro(title,introText);
  html+='<div class="toolbar">'+(split?segment({here:"本机已发现",all:"全部工具"},filter):
    '<span class="section-caption">'+(found.length?"这台电脑上的工具":"支持的工具")+'</span>')+
    (model.undo?button("撤销上次更改","undo","link","undo"):"")+'</div>';
  html+='<div class="list tools">'+visible.map(h=>{
    const linked=configured(h), canLink=h.connection==="missing"&&h.detected;
    const cmd=(canLink?"connect-":"check-")+hosts.indexOf(h);
    const label=linked?"检查连接":canLink?"连接":"查看说明";
    const description=linked?"已配置":canLink?"":!h.detected?"未找到命令行工具":h.status;
    return '<button class="row host-row" data-do="'+cmd+'"><img class="tool-logo '+h.id+
      '" src="/icons/'+h.id+'.svg" alt=""><span class="rowBody"><strong>'+escapeText(h.name)+'</strong>'+
      (description?'<span class="caption '+(linked?'ok':'')+'">'+escapeText(description)+'</span>':'')+
      '</span><span class="connect-action">'+label+icon(canLink?"plus":"arrow")+'</span></button>';
  }).join("")+'</div>';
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
  return '<button class="row '+(isDecision?"question-row":"task-row")+'" data-do="'+(isDecision?"decide-":"inspect-")+i+'">'+
    '<span class="status-icon '+tone+'">'+icon(symbol)+'</span><span class="rowBody"><strong>'+escapeText(title)+
    '</strong><span class="caption">'+escapeText(desc)+'</span></span><span class="row-stamp">'+escapeText(stamp)+'</span>'+icon("arrow")+'</button>';
}
async function render() {
  const mark=++loadId;
  rail();
  if(page==="tools"){renderTools();return}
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
    if(item.filing==="active") footer=button("稍后提醒","file-defer")+button("已在别处完成","file-elsewhere");
    else footer=button("恢复到当前工作","file-restore");
  }
  const info=item.evidence;
  const fields=context?[["原始要求",context.goal],["最新补充",context.latest],["验收条件",context.acceptance]].filter(f=>f[1]):[];
  openDialog(item.title, '<p>'+escapeText(item.state)+'</p>'+(fields.length?pairs(fields):"")+
    (context?.abbreviated?'<p class="small">此处为节选，完整记录请在原工具中查看。</p>':"")+
    callout("下一步",item.next,"arrow")+
    pairs([["执行记录",item.count+" 次"],["工作成果",info.files+" 个文件"],["自动检查",info.checks+" 项"],["复核",info.reviews+" 次"]])+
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
      const result=await api(action,params);
      dialog.close();
      if(action==="register"){project=result.project;page="work";offset=0;filter=query=""}
      await refresh();
      if(action==="connect"){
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
      await api("record",{project,title:fieldValue("title"),goal:fieldValue("goal"),request:popup.request});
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
function invoke(cmd, element) {
  if(element.disabled)return;
  element.disabled=true;
  doAction(cmd).catch(fail).finally(()=>element.disabled=false);
}
for (const key of ["add","refresh","menu"]) $("#"+key).innerHTML=icon(key==="add"?"plus":key);
document.addEventListener("click",event=>{
  const control=event.target.closest("button");
  if(control)invoke(control.dataset.do||control.id,control);
});
document.addEventListener("keydown",event=>{
  if(event.key==="Escape"&&!dialog.open)toggleMenu(false);
  if(event.key==="Enter"&&event.target.type==="search"){
    query=event.target.value.trim();offset=0;render().catch(fail);
  }
  if((event.key==="k"&& (event.ctrlKey||event.metaKey))&&!dialog.open && $('input[type="search"]')){
    event.preventDefault();$('input[type="search"]').focus();
  }
});
document.addEventListener("search",event=>{
  if(!event.target.value && query){query="";offset=0;render().catch(fail)}
},true);
theme(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light");
refresh().catch(error=>{main.textContent=error.message});
setInterval(()=>api("ping").catch(()=>{}),45000);
