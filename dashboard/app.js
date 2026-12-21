import { $, all, esc, icon, num, pages, ruleNames, short, sourceLabel, tag, titleCase, tones } from './ui.js'
import { indexGraph, mapHTML, mountGraph } from './graph.js?v=2'

const content=$('#content'), modal=$('#modal')
const JOB=/^(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i
const titles={changes:'Changed symbols',issues:'Compatibility issues',tests:'Suggested tests',diagnostics:'Diagnostics',impact:'Impact paths',files:'Test files'}
const meta={changes:['code','mint'],issues:['shield','red'],impact:['graph','blue'],tests:['flask','purple']}
let report,job,sources,graph,lists={},page='overview',activeID='',run=0,timer,dispose
let query='',kind='',offset=0,focus='',accessKey='',noticeTimer,actionAfterUnlock
const historyKey='gitOracle.v2.'
let history=readLocal('jobs',[]), settings=readLocal('defaults',{max_depth:5,max_nodes:20})
const batch=25
const busy=s=>['queued','running','cancelling'].includes(s)
const date=t=>new Date(t*1000).toLocaleString(undefined,{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'})
const seconds=n=>n<1000?Math.round(n)+' ms':(n/1000).toFixed(2)+' s'
function readLocal(name,fallback) {
  try{return JSON.parse(localStorage.getItem(historyKey+name))??fallback}catch{return fallback}
}
function save(name,value) {
  try{localStorage.setItem(historyKey+name,JSON.stringify(value))}catch{notice('Browser storage unavailable. History is temporary.')}
}
function remember(data) {
  history=[data,...history.filter(h=>h.id!==data.id)].slice(0,20)
  save('jobs',history)
}
function notice(text) {
  const el=$('#toast')
  el.textContent=text
  el.hidden=false
  clearTimeout(noticeTimer)
  noticeTimer=setTimeout(()=>el.hidden=true,3500)
}
function route(id,section='overview') {
  return '#'+id+(section==='overview'?'':'/'+section)
}
function go(id,section='overview') {
  const next=route(id,section)
  if(location.hash===next) navigate()
  else location.hash=next
}
function setRail(open){
  const mobile=matchMedia('(max-width: 900px)').matches
  document.body.classList.toggle('show-rail',mobile && open)
  document.body.classList.toggle('hide-rail',!mobile && !open)
  $('#shade').hidden=!mobile||!open
  $('#menu').setAttribute('aria-expanded',String(open))
  $('#rail').inert=!open
}
function nav() {
  const item=(id,label,img,count='')=>'<a href="'+esc(route(activeID||'sample',id))+'" '+(page===id?'aria-current="page"':'')+'>'+icon(img)+label+count+'</a>'
  $('#nav').innerHTML='<h3>Analysis</h3>'+Object.entries(pages).filter(([id])=>id!=='history').map(([id,[label,img]])=>
    item(id,label,img,id==='issues'&&lists.issues?.length?'<span class="bubble">'+num(lists.issues.length)+'</span>':'')).join('')+
    '<div class="rail-rule"></div><h3>Workspace</h3>'+item('history','Run history','history')+
    '<button data-action="open">'+icon('folder')+'Open job</button>'+
    '<a href="#sample" class="sampleLink">'+icon('box')+'Sample report</a>'
  $('#page').textContent=pages[page]?.[0]||titles[page]||'Overview'
  $('.search').disabled=!report
}
function showDialog(title,body,wide=false) {
  modal.className=wide?'wide':''
  modal.innerHTML='<div class="dialog-title"><h2 id="dialogTitle">'+esc(title)+'</h2><button class="icon" data-action="close" aria-label="Close">'+icon('close',20)+'</button></div><div class="dialog-content">'+body+'</div>'
  if(!modal.open)modal.showModal()
  modal.scrollTop=0
  modal.querySelector('[autofocus]')?.focus()
}
function errorLine(text) {
  const e=$('#formError')
  if(e){e.hidden=false;e.textContent=text}
  else notice(text)
}
async function api(path,options={}) {
  const headers={'Accept':'application/json'}
  if(options.body) headers['Content-Type']='application/json'
  if(accessKey) headers['X-GitOracle-Key']=accessKey
  const res=await fetch('/api/v2'+path,{...options,headers,redirect:'error',cache:'no-store'})
  const body=await res.json()
  if(!res.ok) {
    const d=body.detail||{}, fields=d.fields?.map(f=>f.location.slice(1).join(' ')).filter(Boolean)
    const message=d.message||'The API could not complete the request.'
    throw Object.assign(new Error(message+(fields?.length?' ('+fields.join(', ')+')':'')),{code:d.code,status:res.status,retry_after:Number(res.headers.get('Retry-After'))})
  }
  return body
}
const help={
  GITHUB_RATE_LIMIT:'GitHub has paused live requests. Saved reports and the sample are still available.',
  GITHUB_AUTH:'GitHub rejected the server token. Check GITORACLE_V2_GITHUB_TOKEN in the server terminal and restart GitOracle.',
  GITHUB_NETWORK:'GitHub could not be reached. Check the connection or open the sample report.',
  GITHUB_UPSTREAM:'GitHub returned an unexpected response. Try again later or open the sample report.',
  REQUEST_BUDGET:'This comparison needs more GitHub requests than the per-job limit. Try a smaller repository.',
  GITHUB_NOT_ACCESSIBLE:'Check the repository name, branch names or commit SHAs, and the server’s GitHub token.',
  ANALYSIS_LIMIT:'Try a smaller change or lower the node limit in Advanced settings.',
  PR_FORK_UNSUPPORTED:'Select a pull request with both branches in the same public repository.',
  REPORT_EXPIRED:'The server no longer has the report. Start a new analysis to rebuild it.',
  JOB_NOT_FOUND:'Check the job ID and make sure the server is using the original database.',
  SUBMISSION_RATE_LIMIT:'Wait a minute before starting another analysis.',
  QUEUE_FULL:'Wait for an active job to finish, then try again.'
}
function retryTime(delay,at=Date.now()/1000) {
  if(!delay) return ''
  const when=at+delay
  if(when<=Date.now()/1000) return 'The suggested wait has elapsed. You can try again.'
  const time=new Date(when*1000).toLocaleTimeString()
  return 'Try again after '+time+' local time.'
}
function explain(e,at) {
  const info=help[e.code]||e.message||'Check the local API connection.'
  if(e.code==='GITHUB_QUOTA_LOW') return info+' Try a smaller repository or configure GITORACLE_V2_GITHUB_TOKEN on the server if running anonymously.'
  if(e.code==='GITHUB_RATE_LIMIT') return info+' '+retryTime(e.retry_after,at)
  return info
}
async function showGitHubStatus(form) {
  const hint=form.querySelector('#githubStatus')
  try {
    const state=await api('/github/status')
    if(!form.isConnected)return
    if(state.retry_after) {
      hint.textContent='GitHub requests paused. '+retryTime(state.retry_after)
      hint.classList.add('paused')
    }else{
      hint.textContent=state.token_configured?'GitHub token configured on server.':
        'No GitHub token configured. Larger repositories can exceed the anonymous request limit.'
    }
  }catch(e){
    hint.textContent=e.status===401?'This server requires a GitOracle access key.':'Unable to check server settings.'
  }
}
function input(name,label,value='',attrs='') {
  return '<label>'+label+'<input name="'+name+'" value="'+esc(value)+'" '+attrs+'></label>'
}
function footer(label,iconName='check') {
  return '<p id="formError" class="warn" hidden role="alert"></p><div class="actions"><button type="button" class="secondary" data-action="close">Cancel</button><button type="submit" class="primary">'+icon(iconName,16)+label+'</button></div>'
}
function limits(vals) {
  return '<div class="pair">'+input('max_depth','Path depth',vals.max_depth,'required type="number" min="0" max="8"')+
    input('max_nodes','Nodes per change',vals.max_nodes,'required type="number" min="1" max="200"')+'</div>'
}
function newJob(previous) {
  const req=previous||settings
  showDialog('New analysis','<form id="newJob">'+input('repository','Public GitHub repository',req.repository||'','placeholder="owner/repository or GitHub URL" required autofocus maxlength="240"')+
   '<button type="button" class="textBtn example" id="example">Use GitOracle as an example '+icon('arrow',14)+'</button>'+
   '<div class="switch"><button type="button" data-mode="refs">'+icon('branch',16)+'Compare refs</button><button type="button" data-mode="pr">'+icon('pr',16)+'Pull request</button></div>'+
   '<div id="refs" class="pair">'+input('base','Base',req.base||'main','required placeholder="Branch, tag or SHA" maxlength="200"')+
   input('head','Head',req.head||'','required placeholder="Branch, tag or SHA" maxlength="200"')+'</div>'+
   '<div id="pr">'+input('pull_request','Pull request number',req.pull_request||'','type="number" required min="1" max="2147483647" placeholder="42"')+
   '<p>Both branches must belong to this repository.</p></div>'+
   '<details><summary>Advanced settings</summary>'+limits(req)+'<p>Depth 0–8, nodes 1–200. For large comparisons, start with 20 nodes.</p></details>'+
   '<div class="connection"><span id="githubStatus" aria-live="polite">Checking server settings…</span>'+
   '<button type="button" data-action="sample" class="textBtn">Open offline sample '+icon('arrow',14)+'</button></div>'+footer('Run analysis','play')+'</form>')
  const form=$('#newJob')
  showGitHubStatus(form)
  function choose(mode) {
    all('[data-mode]').forEach(b=>{
      const on=b.dataset.mode===mode, group=$('#'+b.dataset.mode)
      b.setAttribute('aria-pressed',String(on))
      group.hidden=!on
      group.querySelectorAll('input').forEach(i=>i.disabled=!on)
    })
  }
  all('[data-mode]').forEach(b=>b.onclick=()=>choose(b.dataset.mode))
  $('#example').onclick=()=>{
    choose('refs')
    form.elements.repository.value='kandwalkartik/gitoracle'
    form.elements.base.value='main'
    form.elements.head.value='v2-development'
  }
  choose(req.pull_request?'pr':'refs')
  form.onsubmit=e=>{
    e.preventDefault()
    const params=Object.fromEntries(new FormData(form))
    for (const k in params) params[k]=['max_depth','max_nodes','pull_request'].includes(k)? Number(params[k]):params[k].trim()
    submit(params,form)
  }
}
async function submit(params,form) {
  const send=form.querySelector('[type=submit]')
  if(send.disabled)return
  send.disabled=true
  form.querySelector('#formError').hidden=true
  try{
    const data=await api('/jobs',{method:'POST',body:JSON.stringify(params)})
    remember(data)
    if(modal.open&&form.isConnected){modal.close();go(data.id)}
    else notice('Job submitted. Open it from Run history.')
  }catch(e){
    if(e.status===401 && form.isConnected && modal.open) unlock(()=>newJob(params))
    else if(form.isConnected && modal.open) errorLine(explain(e))
    else notice(explain(e))
  }finally{send.disabled=false}
}
function unlock(after) {
  actionAfterUnlock=after
  showDialog('Connect to GitOracle','<form id="connect"><p>This server requires its shared GitOracle API key. Enter the value configured as GITORACLE_V2_API_KEY. Keep your GitHub token on the server.</p>'+
   input('key','GitOracle API key','','required type="password" autocomplete="off" autofocus')+footer('Connect')+'</form>')
  $('#connect').onsubmit=e=>{
    e.preventDefault()
    accessKey=e.target.elements.key.value
    e.target.reset()
    modal.close()
    actionAfterUnlock()
  }
}
function configure() {
  showDialog('Settings','<form id="configure"><h4>Defaults for new analyses</h4>'+limits(settings)+
    '<p>Depth 0–8, nodes 1–200. These settings are saved in this browser.</p>'+
    '<div class="manage"><button type="button" class="secondary" data-action="access">'+(accessKey?'Replace':'Set')+' API key</button>'+
    '<button type="button" class="secondary" data-action="clear">Clear local history</button></div>'+footer('Save settings')+'</form>')
  $('#configure').onsubmit=e=>{
    e.preventDefault()
    settings={max_depth:+e.target.elements.max_depth.value,max_nodes:+e.target.elements.max_nodes.value}
    save('defaults',settings)
    modal.close();notice('Settings saved')
  }
}
function openJob() {
  showDialog('Open existing job','<form id="openJob">'+input('id','Job ID','','autofocus required placeholder="Paste the ID from Swagger" maxlength="36"')+
    '<p>Open a job from this server without starting a new comparison.</p>'+footer('Open job','arrow')+'</form>')
  $('#openJob').onsubmit=e=>{
    e.preventDefault()
    const id=e.target.elements.id.value.trim()
    if(!JOB.test(id))return errorLine('Enter the 32-character or hyphenated job ID.')
    modal.close();go(id.replaceAll('-','').toLowerCase())
  }
}
function statePanel(title,description,actions='',progress=false) {
  content.innerHTML='<section class="panel state">'+(progress?'<div class="spinner"></div>':icon('pulse',32))+'<h1>'+esc(title)+'</h1><p>'+esc(description)+'</p><div class="actions">'+actions+'</div></section>'
}
function retryActions() {
  return '<button class="secondary" data-action="open">Open job</button><button class="secondary" data-action="sample">Open offline sample</button>'+
    '<button class="primary" data-action="again">'+(job?'Review and retry':'New analysis')+'</button>'
}
function indexReport() {
  graph=indexGraph(report)
  lists={changes:report.changes,issues:[],impact:[],diagnostics:[],tests:report.test_impact.test_cases,files:report.test_impact.import_only_files}
  for(const f of report.findings) {
    if (f.status==='VERIFIED_STATIC') lists.issues.push(f)
    else if (f.status==='POTENTIAL_IMPACT') lists.impact.push(f)
    else lists.diagnostics.push(f)
  }
}
async function load(id,token) {
  try {
    if(id==='sample') {
      const res=await fetch('/dashboard/sample.json')
      if(!res.ok) throw new Error('Sample unavailable. Check the dashboard installation.')
      const sample=await res.json()
      if(token!==run)return
      report=sample.report;sources=sample.sources
    }else{
      const state=await api('/jobs/'+id)
      if(token!==run)return
      const previous=job?.status
      remember(state);job=state
      if(busy(job.status)) {
        const title={running:'Analyzing repository',queued:'Waiting for the worker',cancelling:'Cancelling analysis'}[job.status]
        if(previous!==job.status || !content.querySelector('[data-action=cancel]')) statePanel(title,job.request.repository+' · '+refNames(job.request),
          '<button class="secondary" data-action="copy">Copy job ID</button><button class="secondary" data-action="cancel" '+(job.status==='cancelling'?'disabled':'')+'>Cancel job</button>',true)
        timer=setTimeout(()=>load(id,token),1500)
        return
      }
      if(job.status!=='succeeded') {
        const title=job.status==='cancelled'?'Analysis cancelled':
          job.error?.code==='GITHUB_RATE_LIMIT'?'GitHub rate limit reached':
          job.error?.code==='GITHUB_QUOTA_LOW'?'Not enough GitHub requests available':'Analysis failed'
        statePanel(title,explain(job.error||{},job.updated_at),retryActions())
        return
      }
      const result=await api('/jobs/'+id+'/report')
      if(token!==run)return
      report=result
    }
    indexReport()
    render()
  }catch(e) {
    if(token!==run)return
    statePanel('Unable to open report',explain(e),'<button class="secondary" data-action="retry">Check again</button>'+retryActions())
    if(e.status===401) unlock(navigate)
  }
}
function navigate() {
  if(modal.open)modal.close()
  const [raw,section]=location.hash.slice(1).split('/')
  const id=JOB.test(raw)?raw.replaceAll('-','').toLowerCase():raw||'sample'
  page=Object.hasOwn(pages,section)||Object.hasOwn(titles,section)?section:'overview'
  clearTimeout(timer);run++;dispose?.();dispose=null
  if(matchMedia('(max-width: 900px)').matches)setRail(false)
  query='';kind='';focus='';offset=0
  if(activeID!==id){report=job=sources=graph=null;lists={}}
  activeID=id
  nav()
  window.scrollTo({top:0,behavior:'instant'})
  if(id!=='sample'&&!JOB.test(id)){
    statePanel('Invalid job ID','Open a valid job from this GitOracle server.',retryActions())
    return
  }
  if(page==='history')return historyPage()
  if(report)return render()
  statePanel('Opening report','Loading analysis data…','',true)
  load(id,run)
}

function refNames(req) {
  return req.pull_request?'PR #'+req.pull_request:req.base+' → '+req.head
}
function historyPage() {
  content.innerHTML='<div class="hero"><div><h1>Run history</h1><p>Jobs opened in this browser</p></div><button class="secondary" data-action="open">'+icon('folder',16)+'Open job</button></div>'+
   '<div class="panel">'+(history.length?history.map(h=>'<a class="row" href="'+esc(route(h.id))+'"><span class="grow"><strong>'+esc(h.request.repository)+'</strong><code>'+esc(refNames(h.request))+'</code></span>'+
   tag(h.status,h.status==='succeeded'?'mint':h.status==='failed'?'red':'neutral')+'<span class="row-meta">'+esc(date(h.updated_at))+'</span>'+icon('right')+'</a>').join(''):
    '<div class="empty"><b>No recent runs</b><p>Start a comparison or open an existing job ID.</p></div>')+'</div>'
}
function hero() {
  const sample=activeID==='sample', request=job?.request
  const [owner,name]=sample?['demo','payments-service']:report.repository.full_name.split('/')
  const base=sample?'main':request.base||report.base.commit_sha.slice(0,8)
  const head=sample?'feature/billing':request.head||report.head.commit_sha.slice(0,8)
  const branch=(label,rev)=>'<span class="branch" title="'+esc(report[rev].commit_sha||rev)+'">'+icon('branch',14)+esc(label)+'</span>'
  return '<div class="hero"><div class="repo"><div class="repo-title"><h1><span class="owner">'+esc(owner)+' <span class="slash">/</span> </span>'+esc(name)+'</h1>'+
   (sample?tag('Sample report'):tag('Completed','mint'))+'</div><div class="refs">'+(request?.pull_request?'PR #'+request.pull_request+' · ':'')+
   branch(base,'base')+icon('arrow',14)+branch(head,'head')+(sample?'':'<span class="when">·&nbsp; '+esc(date(job.updated_at))+'</span>')+'</div></div>'+
   '<div class="tools">'+(sample?'':'<button class="secondary icon" data-action="again" title="Run again" aria-label="Run again">'+icon('refresh',16)+'</button>')+
   '<button class="secondary" data-action="export">'+icon('export',16)+'Export JSON</button></div></div>'
}

function metrics() {
  return '<div class="metrics">'+Object.entries(meta).map(([key,[img,tone]])=>
    '<button data-page="'+key+'" class="panel metric '+tone+'"><span class="metricLabel">'+titles[key]+'</span>'+
    '<b>'+num(lists[key].length)+'</b><span class="metricIcon">'+icon(img,22)+'</span></button>').join('')+'</div>'
}
function breakdown() {
  const total=lists.changes.length
  let start=0
  const data=['MODIFIED','ADDED','REMOVED'].map(k=>{
    const count=lists.changes.filter(x=>x.kind===k).length
    const portion=total?count*100/total:0
    const item={k,count,portion,start}
    start+=portion
    return item
  })
  const arcs=data.filter(a=>a.count>0).map(a=>{
    const gap=a.portion>=100?0:Math.min(a.portion*.15,1.1)
    return '<circle cx="80" cy="80" r="67" fill="none" class="'+tones[a.k]+'" stroke-width="15" pathLength="100" stroke-dasharray="'+(a.portion-gap)+' '+(100-a.portion+gap)+'" stroke-dashoffset="'+(-a.start-gap/2)+'" transform="rotate(-90 80 80)"/>'
  }).join('')
  return '<section class="panel breakdown"><div class="panel-title"><h2>Change breakdown</h2><button class="icon" aria-label="View all changes" data-page="changes">'+icon('arrowUp',18)+'</button></div>'+
    '<div class="chart"><div class="ring"><svg viewBox="0 0 160 160" aria-hidden="true"><circle cx="80" cy="80" r="67" fill="none" stroke="var(--line)" stroke-width="14"/>'+arcs+'</svg><div><b>'+num(total)+'</b><span>Symbols</span></div></div>'+
    '<div class="slices">'+data.map(a=>'<button data-slice="'+a.k+'"><i class="dot '+tones[a.k]+'"></i>'+titleCase(a.k)+'<strong>'+num(a.count)+'</strong><span>'+Math.round(a.portion)+'%</span></button>').join('')+'</div></div></section>'
}
function panelHeader(title,key,total) {
  return '<div class="panel-title"><h2>'+title+(total===undefined?'':' <span class="total">'+num(total)+'</span>')+'</h2><button class="textBtn" data-page="'+key+'">View all '+icon('arrow',15)+'</button></div>'
}
function itemLabel(key,v) {
  if(key==='changes')return v.symbol
  if(key==='tests')return v.test_id
  if(key==='files')return v.path
  if(key==='issues')return ruleNames[v.rule]||v.rule
  return v.subject
}
function detailsText(key,v) {
  if(key==='changes')return sourceLabel((v.after||v.before).location)
  if(key==='tests'||key==='files')return [...new Set(v.reasons.map(r=>r.changed_symbol))].join(', ')
  if(key==='issues')return v.subject
  if(key==='impact')return 'Reaches '+v.path.at(-1).target
  return v.message
}
function row(key,v,i) {
  const loc=v.location||v.head_evidence?.at(-1)||v.base_evidence?.at(-1)
  const label=itemLabel(key,v),desc=detailsText(key,v)
  const prefix=key==='issues'?'<span class="severity">'+icon('alert',14)+titleCase(v.severity)+'</span>':
    key==='changes'?tag(titleCase(v.kind),tones[v.kind]):'<span class="rowIcon">'+icon(({tests:'flask',impact:'graph',files:'file',diagnostics:'pulse'})[key]||'code')+'</span>'
  const extra=key==='changes'?titleCase((v.after||v.before).kind):loc?sourceLabel(loc):''
  return '<button class="row '+key+'" data-detail="'+key+':'+i+'">'+prefix+'<span class="grow"><strong>'+esc(label)+'</strong><span class="sub">'+esc(desc)+'</span></span>'+
   (extra?'<span class="row-meta">'+esc(extra)+'</span>':'')+icon('right',16)+'</button>'
}
function sampleGuide() {
  if(activeID!=='sample')return ''
  const i=lists.issues.findIndex(f=>f.rule==='PY_SIGNATURE_INCOMPATIBLE')
  if(i<0)return ''
  return '<div class="sampleGuide"><span>Offline sample · No GitHub or LLM requests</span>'+
    '<button class="textBtn" data-detail="issues:'+i+'">Why was checkout flagged? '+icon('arrow',15)+'</button></div>'
}
function summaryPanel() {
  const key=lists.issues.length?'issues':lists.changes.length?'changes':'diagnostics'
  const title=key==='issues'?'Compatibility issues':titles[key]
  return '<section class="panel overviewList">'+panelHeader(title,key,lists[key].length)+
   (lists[key].length?lists[key].slice(0,4).map((v,i)=>row(key,v,i)).join(''):'<div class="empty">No changes or unresolved references.</div>')+'</section>'
}
function audit() {
  const m=job?.metrics
  return '<div class="audit"><span>'+icon('layers',15)+num(report.head.modules)+' head modules</span><button data-page="diagnostics">'+icon('pulse',15)+num(lists.diagnostics.length)+' unresolved</button>'+
    (m?'<span>'+icon('clock',15)+esc(seconds(m.elapsed_ms))+'</span><span>'+num(m.github_requests)+' GitHub requests</span><span>Report cache '+(m.report_cache_hit?'hit':'miss')+'</span>':'')+
    '<span>'+num(m?.llm_calls??report.analysis_limits.llm_calls)+' LLM calls</span></div>'
}
function coverageNote() {
  const bounded=lists.diagnostics.some(d=>d.rule==='PY_TRAVERSAL_LIMIT')
  if(!bounded && !report.test_impact.truncated)return ''
  const label=bounded?'Some dependency paths may be missing.':'Some test candidates may be missing.'
  return '<div class="coverage">'+icon('alert',16)+'<span>Traversal limit reached. '+label+'</span><button class="textBtn" data-page="diagnostics">Diagnostics '+icon('arrow',15)+'</button></div>'
}
function overview() {
  content.innerHTML=hero()+sampleGuide()+metrics()+coverageNote()+'<div class="visuals">'+mapHTML(false,graph,'')+breakdown()+'</div>'+summaryPanel()+audit()
  dispose=mountGraph(graph,'',false,nodeDetails)
}
function nodeDetails(n) {
  if(n.col===0)return detail('changes',lists.changes.findIndex(c=>c.symbol===n.id))
  const [key,i]=n.detail.split(':')
  detail(key,+i)
}
function fullGraph(testPreview=false) {
  const toggle=focus && graph.testPaths.some(p=>p.root===focus)
    ? '<button class="textBtn" id="switchPaths">'+(testPreview?'Show other dependents':'Focus on test paths')+' '+icon('arrow',15)+'</button>'
    : ''
  content.innerHTML=hero()+coverageNote()+mapHTML(true,graph,focus)+
    '<p class="note">Impact flows from a changed symbol to its dependents. The map previews selected paths and may combine intermediate steps. Select a node for evidence. '+toggle+'</p>'+
    '<section class="panel"><div class="panel-title"><h2>Dependency paths</h2><span id="graphCount"></span></div><div id="rows"></div><div id="pager"></div></section>'
  dispose=mountGraph(graph,focus,true,nodeDetails,testPreview)
  if(toggle)$('#switchPaths').onclick=()=>{dispose?.();fullGraph(!testPreview)}
  $('#focus').onchange=e=>{focus=e.target.value;offset=0;render()}
  const selected=focus? new Set(graph.byRoot.get(focus).map(x=>+x.detail.split(':')[1])):null
  const items=selected?[...selected]:report.findings.map((_,i)=>i).filter(i=>report.findings[i].status==='POTENTIAL_IMPACT')
  $('#graphCount').textContent=num(items.length)+' paths'
  paginate(items,i=>row('impact',report.findings[i],i).replace('data-detail="impact:', 'data-detail="findings:'))
}
function paginate(items,renderRow) {
  function drawPage(){
    if(offset>=items.length)offset=0
    $('#rows').innerHTML=items.slice(offset,offset+batch).map(renderRow).join('')||'<div class="empty">No matching entries.</div>'
    $('#pager').innerHTML=items.length<=batch?'':'<span>'+num(offset+1)+'–'+num(Math.min(items.length,offset+batch))+' of '+num(items.length)+'</span><button class="secondary" data-move="-1" '+(!offset?'disabled':'')+'>Previous</button><button class="secondary" data-move="1" '+(offset+batch>=items.length?'disabled':'')+'>Next</button>'
    all('[data-move]').forEach(b=>b.onclick=()=>{offset+=batch*Number(b.dataset.move);drawPage();$('#rows').parentElement.scrollIntoView({block:'start'})})
  }
  drawPage()
}
function listPage() {
  const header=text=>'<h2>'+text+' <span class="total">'+num(lists[page].length)+'</span></h2>'
  const filter=page==='changes'?'<select aria-label="Filter changes" id="kind"><option value="">All changes</option>'+['ADDED','MODIFIED','REMOVED'].map(k=>'<option value="'+k+'" '+(kind===k?'selected':'')+'>'+titleCase(k)+'</option>').join('')+'</select>':''
  const notes={issues:'These calls or imports are incompatible under the supported static rules. Open a finding to see both revisions.',
    tests:'Suggested reruns are based on code dependencies. No repository tests were executed.'+(report.test_impact.truncated?' Traversal reached its limit, so this list may be incomplete.':''),
    files:'These test files directly import changed symbols. Check the import paths before choosing cases.',
    diagnostics:'Unresolved references include external packages and dynamic Python code. These entries cover both revisions.',
    impact:'A dependency path indicates potential impact. Open a row to trace the source locations.'}
  const link=page==='tests'&&lists.files.length?'<button class="textBtn" data-page="files">Direct imports ('+lists.files.length+') '+icon('arrow',15)+'</button>':''
  const flags=page==='diagnostics'?'<details class="limits"><summary>Analysis limits and resolution coverage</summary>'+
    '<p>Depth '+num(report.analysis_limits.max_depth)+' · '+num(report.analysis_limits.max_nodes_per_change)+' nodes per change</p>'+
    ['base','head'].map(rev=>'<p>'+titleCase(rev)+' · '+report.resolution[rev].resolved_callable_sites+' of '+report.resolution[rev].indexed_call_sites+' indexed calls resolved</p>').join('')+
    report.limitations.map(s=>'<p>'+esc(s)+'</p>').join('')+'</details>':''
  content.innerHTML=hero()+'<section class="panel listPage"><div class="panel-title">'+header(titles[page])+link+'</div>'+
    (notes[page]?'<p class="note">'+esc(notes[page])+'</p>':'')+flags+
    '<div class="filters"><label class="query">'+icon('search',16)+'<input id="filter" placeholder="Filter '+titles[page].toLowerCase()+'…" aria-label="Filter entries"></label>'+filter+'</div>'+
    '<div id="rows"></div><div id="pager"></div></section>'+audit()
  const values=lists[page]
  const indexed=values.map(v=>[itemLabel(page,v),detailsText(page,v),v.rule,v.location?.path,v.head_evidence?.at(-1)?.path,v.base_evidence?.at(-1)?.path].join(' ').toLowerCase())
  const update=()=>{
    offset=0
    const matches=[]
    indexed.forEach((t,i)=>{if((!kind||values[i].kind===kind)&&t.includes(query))matches.push(i)})
    if(!values.length){
      $('#rows').innerHTML='<div class="empty">'+(page==='issues'?'No verified incompatibilities found. Check diagnostics for gaps in coverage.':page==='tests'?'No matching test cases were resolved.':'No entries for this comparison.')+'</div>'
    }else paginate(matches,i=>row(page,values[i],i))
  }
  $('#filter').oninput=e=>{query=e.target.value.trim().toLowerCase();update()}
  if($('#kind'))$('#kind').onchange=e=>{kind=e.target.value;update()}
  update()
}
function render(testPreview=false) {
  dispose?.();dispose=null;nav()
  if(page==='overview')overview()
  else if(page==='graph')fullGraph(testPreview)
  else if(page==='history')historyPage()
  else listPage()
}
function evidence(loc,rev) {
  if(!loc)return ''
  const sha=report[rev].commit_sha, label=sourceLabel(loc)+(loc.end_line>loc.line?'–'+loc.end_line:'')
  const text='<span class="rev">'+esc(rev)+'</span><code>'+esc(label)+'</code>'
  if(sources) {
    const lines=sources[rev][loc.path]?.split('\n').slice(loc.line-1,loc.end_line).join('\n')
    return '<details class="codeView"><summary>'+text+'</summary><pre>'+esc(lines)+'</pre></details>'
  }
  const url='https://github.com/'+report.repository.full_name+'/blob/'+sha+'/'+loc.path.split('/').map(encodeURIComponent).join('/')+'#L'+loc.line+(loc.end_line>loc.line?'-L'+loc.end_line:'')
  return '<a class="evidence" href="'+esc(url)+'" target="_blank" rel="noopener noreferrer">'+text+icon('jump',15)+'</a>'
}
function trace(path,rev) {
  return path.map(e=>'<div class="step"><code>'+esc(e.source)+'</code> <span>'+esc(e.kind)+'</span> <code>'+esc(e.target)+'</code>'+evidence(e.location,rev)+'</div>').join('')
}
function detail(key,i) {
  const v=(key==='findings'?report.findings:lists[key])[i]
  if(!v)return
  let html='',title=''
  const walkthrough=activeID==='sample' && v.rule==='PY_SIGNATURE_INCOMPATIBLE'
  if(key==='changes') {
    title=titleCase(v.kind)+' '+(v.after||v.before).kind.toLowerCase()
    const paths=graph.byRoot.get(v.symbol)||[]
    html='<h4 class="mono">'+esc(v.symbol)+'</h4><p>'+(v.signature_changed?'The parameter signature changed. ': '')+num(paths.length)+' dependency paths found.</p>'+
      [['base',v.before],['head',v.after]].map(([rev,s])=>{
        if(!s)return ''
        const parameters=s.signature.parameters.map(p=>{
          const prefix=p.kind==='VAR_POSITIONAL'?'*':p.kind==='VAR_KEYWORD'?'**':''
          return prefix+p.name+(p.has_default?'=…':'')+(p.kind==='KEYWORD_ONLY'?' (keyword-only)':p.kind==='POSITIONAL_ONLY'?' (positional-only)':'')
        }).join(', ')
        return '<h4>'+titleCase(rev)+'</h4><pre>'+esc(s.name+(s.kind==='CLASS'?'':'('+parameters+')'))+'</pre>'+evidence(s.location,rev)
      }).join('')+'<div class="actions"><button class="primary" data-focus="'+esc(v.symbol)+'">'+icon('graph')+'Trace impact</button></div>'
  }else if(key==='tests'||key==='files'){
    title=key==='tests'?'Suggested test':'Test file'
    html='<h4 class="mono">'+esc(v.test_id||v.path)+'</h4>'+evidence(v.location,'head')+
      v.reasons.map(r=>'<h4>'+esc(r.changed_symbol)+'</h4><p>'+esc(r.kind.replaceAll('_',' '))+' · '+esc(r.revision)+'</p>'+trace(r.path,r.revision)).join('')
  }else{
    title=ruleNames[v.rule]||v.rule
    html='<div class="inline">'+tag(v.status.replaceAll('_',' '),v.status==='VERIFIED_STATIC'?'red':'blue')+tag(v.severity)+'</div>'+
      '<h4 class="mono">'+esc(v.subject)+'</h4><p>'+esc(v.message)+'</p>'
    if(v.status==='VERIFIED_STATIC' && !walkthrough)html+='<p>'+(v.rule==='PY_SIGNATURE_INCOMPATIBLE'?'Compare the caller with the updated parameters, then update the arguments or restore a compatible default.':'Check for a replacement definition and update remaining imports and calls.')+'</p>'
    if(v.path.length) html+='<h4>Dependency path</h4>'+trace(v.path,v.head_evidence.length?'head':'base')
    else html+=(v.base_evidence.length||v.head_evidence.length?'<h4>Source evidence</h4>':'')+['base','head'].flatMap(rev=>v[rev+'_evidence'].map(loc=>evidence(loc,rev))).join('')
  }
  if(walkthrough){
    const changed=lists.changes.find(c=>c.symbol.endsWith(':Gateway.charge'))
    if(changed)html+='<div class="actions"><button class="primary" data-preview="tests" data-focus="'+esc(changed.symbol)+'">'+icon('graph',16)+'Trace impact</button></div>'
  }
  showDialog(title,html,true)
  if(walkthrough){
    modal.classList.add('walkthrough')
    all('#modal .codeView').forEach(el=>el.open=true)
  }
}
function search() {
  if(!report)return
  showDialog('Search report','<label class="query">'+icon('search')+'<input autofocus id="globalSearch" placeholder="Symbol, file, test or finding" aria-label="Search terms"></label><div id="results"></div>',true)
  const entries=['issues','changes','tests','files','impact','diagnostics'].flatMap(key=>lists[key].map((v,i)=>{
    const label=itemLabel(key,v),desc=detailsText(key,v)
    const text=[label,desc,v.message,v.location?.path,...(v.base_evidence||[]).map(x=>x.path),...(v.head_evidence||[]).map(x=>x.path)].join(' ').toLowerCase()
    return {key,label,desc,text,i}
  }))
  const update=()=>{
    const q=$('#globalSearch').value.trim().toLowerCase()
    const hits=entries.filter(e=>e.text.includes(q)).slice(0,40)
    $('#results').innerHTML=hits.map(e=>'<button class="row" data-detail="'+e.key+':'+e.i+'"><span class="grow"><strong>'+esc(e.label)+'</strong><span class="sub">'+esc(e.desc)+'</span></span>'+tag(titles[e.key])+'</button>').join('')||'<p>No matches</p>'
  }
  $('#globalSearch').oninput=update
  $('#globalSearch').onkeydown=e=>{if(e.key==='Enter')$('#results button')?.click()}
  update()
}
function exportReport() {
  const a=document.createElement('a')
  a.href=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}))
  a.download='gitoracle-'+activeID+'.json'
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),1000)
}
async function cancel(){
  const id=activeID
  try{
    const result=await api('/jobs/'+id,{method:'DELETE'})
    if(id===activeID){remember(result);navigate()}
  }catch(e){notice(explain(e))}
}
const actions={
  menu:()=>setRail($('#menu').getAttribute('aria-expanded')!=='true'),
  sample:()=>{if(modal.open)modal.close();go('sample')},
  new:()=>newJob(),again:()=>newJob(job?.request),open:openJob,export:exportReport,settings:configure,
  cancel,retry:navigate,search,close:()=>modal.close(),access:()=>unlock(navigate),
  clear:()=>{history=[];save('jobs',history);if(page==='history')historyPage();notice('Local history cleared')},
  copy:async()=>{try{await navigator.clipboard.writeText(activeID);notice('Job ID copied')}catch{notice(activeID)}}
}
document.addEventListener('click',e=>{
  const target=e.target.closest('button,a')
  if(!target)return
  if(target.matches('.skip')){e.preventDefault();content.focus();return}
  const d=target.dataset
  if(d.action)actions[d.action]?.()
  if(d.page)go(activeID,d.page)
  if(d.detail)detail(...d.detail.split(':'))
  if(d.slice||d.focus){
    if(modal.open)modal.close()
    const key=d.slice?'changes':'graph'
    if(page!==key){
      window.history.pushState(null,'',route(activeID,key))
      page=key;window.scrollTo(0,0)
    }
    offset=0;query='';focus=d.focus||'';kind=d.slice||''
    render(d.preview==='tests')
  }
  if(target.closest('#rail')&&matchMedia('(max-width: 900px)').matches)setRail(false)
})
document.addEventListener('keydown',e=>{
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'&&!modal.open&&report){e.preventDefault();search()}
  if(e.key==='Escape'&&!modal.open&&document.body.classList.contains('show-rail'))setRail(false)
})
modal.addEventListener('click',e=>{
  const rect=modal.getBoundingClientRect()
  if(e.target===modal&&(e.clientX<rect.left||e.clientX>rect.right||e.clientY<rect.top||e.clientY>rect.bottom))modal.close()
})
all('[data-icon]').forEach(i=>i.innerHTML=icon(i.dataset.icon))
$('#shade').onclick=()=>setRail(false)
const mobile=matchMedia('(max-width: 900px)')
mobile.addEventListener('change',()=>setRail(!mobile.matches))
setRail(!mobile.matches)
async function health(){
  try{
    const res=await fetch('/health',{cache:'no-store'})
    if(!res.ok||(await res.json()).status!=='ok')throw new Error()
    $('#apiState').textContent='API connected';$('#api').className='online'
  }catch{$('#apiState').textContent='API unavailable';$('#api').className='offline'}
}
window.addEventListener('hashchange',navigate)
health();setInterval(()=>{if(!document.hidden)health()},60000)
navigate()
