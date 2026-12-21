import { $, all, esc, icon, short, num } from './ui.js'

// Draw from a change to its dependents, opposite to the call direction.
// Keep references to the evidence even when the middle steps are collapsed.
export function indexGraph(report) {
  const byRoot = new Map(report.changes.map(c=>[c.symbol,[]]))
  for (const [i,f] of report.findings.entries()) {
    if (f.status !== 'POTENTIAL_IMPACT' || !f.path.length) continue
    const root = f.path.at(-1).target
    if (byRoot.has(root)) byRoot.get(root).push({id:f.subject, path:f.path, detail:'findings:'+i})
  }
  const tests = new Map(report.test_impact.test_cases.map((t,i)=>[t.test_id,'tests:'+i]))
  const testPaths = []
  for (const t of report.test_impact.test_cases) {
    for (const r of t.reasons) {
      if (r.path.length) testPaths.push({root:r.changed_symbol,id:t.test_id,path:r.path,detail:tests.get(t.test_id)})
    }
  }
  const roots = [...byRoot.keys()].sort((a,b)=>byRoot.get(b).length-byRoot.get(a).length)
  return {byRoot, roots, tests, testPaths}
}

export function project(graph, filter, expanded, testPreview=false) {
  const {byRoot, roots, tests, testPaths} = graph
  const max = expanded ? 8 : 4
  const columns = [[],[],[]], links = [], nodeMap = new Map()
  function add(col,id,detail,description) {
    const key=col+'|'+id
    if (nodeMap.has(key)) return nodeMap.get(key)
    if (columns[col].length >= max) return null
    const node={id,col,detail,description,index:nodeMap.size,paths:[]}
    columns[col].push(node)
    nodeMap.set(key,node)
    return node
  }
  function connect(a,b,path) {
    if (!a || !b) return
    if (!links.some(l=>l.from===a && l.to===b)) links.push({from:a,to:b})
    for (const node of [a,b]) if (!node.paths.includes(path)) node.paths.push(path)
  }
  function addPath(root,item,isTest) {
    const path=item.path, first=path.at(-1).source
    const a=add(0,root,'', 'Changed symbol')
    if (!a) return
    const col = path.length===1 && isTest ? 2 : 1
    const firstItem=byRoot.get(root).find(p=>p.id===first)
    const b=add(col,first,tests.get(first)||firstItem?.detail||item.detail, col===2?'Test':'Dependent')
    connect(a,b,item)
    if (path.length>1 && b) {
      const c=add(2,item.id,item.detail,isTest?'Test':'Downstream dependent')
      connect(b,c,item)
    }
  }
  const relevant = testPaths.filter(p=>!filter || filter===p.root)
  // Prefer a spread of roots and retain adjacent nodes in the same family.
  const groups=new Map()
  for (const item of relevant) {
    if (!groups.has(item.root)) groups.set(item.root,[])
    groups.get(item.root).push(item)
  }
  // Start with paths through a caller when available. Prefer a mix of roots
  // over repeating one changed helper across a long list of test cases.
  const family=[...groups.values()]
  const distance=p=>Math.abs(2-p.path.length)
  for(const items of family) items.sort((a,b)=>distance(a)-distance(b))
  family.sort((a,b)=>distance(a[0])-distance(b[0])||a.length-b.length)
  for (const items of family.slice(0,max)) {
    for (const p of items.slice(0,Math.max(1,Math.floor(max/Math.min(max,family.length))))) addPath(p.root,p,true)
  }
  for (const items of family.slice(0,max)) {
    for (const p of items) {
      if (columns[2].length>=max) break
      addPath(p.root,p,true)
    }
  }
  if (!relevant.length || (filter && expanded && !testPreview)) {
    const focus=filter ? [filter] : roots.filter(r=>byRoot.get(r).length).slice(0,max)
    for (const root of focus) {
      const items=byRoot.get(root)||[]
      const ordered=[...items].sort((a,b)=>Math.abs(2-a.path.length)-Math.abs(2-b.path.length))
      const chosen=ordered.slice(0,Math.max(1,Math.floor(max/focus.length)))
      for (const p of chosen) addPath(root,p,tests.has(p.id))
      if (!chosen.length) add(0,root,'','Changed symbol')
    }
  }
  return {columns,links,nodes:[...nodeMap.values()]}
}

export function mapHTML(expanded,graph,filter) {
  const options=expanded ? '<select id="focus" aria-label="Focus on changed symbol"><option value="">All changes</option>'+
    graph.roots.map(r=>'<option '+(r===filter?'selected ':'')+'value="'+esc(r)+'">'+esc(r)+' ('+num(graph.byRoot.get(r).length)+')</option>').join('')+'</select>' : ''
  return '<section class="panel graphPanel'+(expanded?' expanded':'')+'"><div class="panel-title"><h2>Impact map</h2>'+options+
    (expanded ? '' : '<button class="icon" data-page="graph" title="Explore dependency graph" aria-label="Explore dependency graph">'+icon('expand',17)+'</button>')+
    '</div><div class="plot"><div class="plane"><div id="drawing"></div></div><div class="zoom">'+
    [['minus','Zoom out'],['plus','Zoom in'],['fit','Fit graph']].map(([n,label])=>'<button class="icon" title="'+label+'" aria-label="'+label+'" data-zoom="'+n+'">'+icon(n,15)+'</button>').join('')+
    '</div></div><div class="legend" id="mapLegend"></div></section>'
}

export function mountGraph(graph,filter,expanded,onNode,testPreview=false) {
  const stage=$('#drawing'), plane=$('.plane')
  const {columns,links,nodes}=project(graph,filter,expanded,testPreview)
  if (!links.length) {
    stage.innerHTML='<div class="empty">'+icon('graph',30)+'<b>No paths to display</b><p>There are no resolved dependents in this selection.</p></div>'
    $('.zoom').hidden=true
    return
  }
  const tones=['mint','blue','purple'],icons=['code','box','flask']
  const lastIsTest=columns[2].every(n=>n.description==='Test')
  if (!lastIsTest) icons[2]='layers'
  $('#mapLegend').innerHTML=['Changed','Dependent',lastIsTest?'Test':'Downstream'].map((l,i)=>columns[i].length?'<span class="key"><i class="dot '+tones[i]+'"></i>'+l+'</span>':'').join('')
  let scale=1, width=0,height=0
  const rows=Math.max(...columns.map(c=>c.length))
  const numCols = columns.filter(c=>c.length).length
  function draw() {
    if (!plane.clientWidth) return
    const compact=plane.clientWidth<numCols*188
    stage.classList.toggle('compact',compact)
    width=plane.clientWidth
    height=Math.max(plane.clientHeight,rows*53+43)
    const nodeW=compact ? Math.floor((width-20-(numCols-1)*Math.max(15,width*.055))/numCols)
      : Math.min(196,Math.max(139,Math.floor(width/(numCols*1.42))))
    const dx=(width-nodeW-2*(compact?10:Math.max(25,width*.046)))/(numCols-1)
    let x=(width-(dx*(numCols-1)+nodeW))/2
    const direct=links.filter(l=>l.from.col===0 && l.to.col===2)
    // In a mixed graph leave room beneath the callers for direct test edges.
    const mixed=numCols===3 && direct.length>0
    for(const [i,col] of columns.entries()) {
      if(!col.length) continue
      const slots=mixed && i===1 ? rows : col.length
      const dy = Math.min((height-51)/slots,expanded?103:85)
      col.forEach((n,j)=>{
        n.x=x
        n.y=(height-17)/2+dy*(j-(slots-1)/2)
      })
      x+=dx
    }
    const lines=links.map((edge,i)=>{
      const {from:a,to:b}=edge
      const sx=a.x+nodeW, tx=b.x, mid=(sx+tx)/2
      let d=`M ${sx} ${a.y} C ${mid} ${a.y} ${mid} ${b.y} ${tx} ${b.y}`
      if(mixed && direct.includes(edge)) {
        const gap=(dx-nodeW)/2
        const top=columns[1].at(-1).y+26
        const bottom=height-12
        const y=Math.max(top,Math.min(bottom,(a.y+b.y)/2))
        d=`M ${sx} ${a.y} C ${sx+gap} ${a.y} ${sx+gap} ${y} ${sx+gap*2} ${y} H ${tx-gap*2} C ${tx-gap} ${y} ${tx-gap} ${b.y} ${tx} ${b.y}`
      }
      return '<g data-edge="'+i+'"><path d="'+d+'" stroke="url(#grad'+a.col+b.col+')" stroke-width="1.7" fill="none"/><circle cx="'+sx+'" cy="'+a.y+'" r="3.3" class="port '+tones[a.col]+'"/><circle cx="'+tx+'" cy="'+b.y+'" r="3.3" class="port '+tones[b.col]+'"/></g>'
    }).join('')
    const gradients=['01','02','12'].map(k=>'<linearGradient id="grad'+k+'" gradientUnits="userSpaceOnUse" x1="'+(columns[+k[0]][0]?.x+nodeW||0)+'" x2="'+(columns[+k[1]][0]?.x||0)+'"><stop class="'+tones[+k[0]]+'"/><stop offset="1" class="'+tones[+k[1]]+'"/></linearGradient>').join('')
    const nodesHTML=nodes.map(n=>{
      const label=short(n.id)
      const text= n.col===0 && n.id.split(':').pop().includes('.') ? n.id.split(':').pop() : label
      return '<button data-node="'+n.index+'" class="node '+tones[n.col]+'" title="'+esc(n.id)+'" style="width:'+nodeW+'px;left:'+n.x+'px;top:'+n.y+'px">'+icon(icons[n.col],16)+'<span>'+esc(text).replace(/([._])/g,'$1<wbr>')+'</span></button>'
    }).join('')
    stage.style.width=width*scale+'px'
    stage.style.height=height*scale+'px'
    stage.innerHTML='<div class="mapLayer" style="width:'+width+'px;height:'+height+'px;transform:scale('+scale+')">'+nodesHTML+
      '<svg class="wires" width="'+width+'" height="'+height+'" aria-hidden="true"><defs>'+gradients+'</defs>'+lines+'</svg></div>'
    all('[data-node]').forEach(el=>{
      const node=nodes[+el.dataset.node]
      el.onclick=()=>onNode(node)
      el.onmouseenter=el.onfocus=()=>highlight(node)
      el.onmouseleave=el.onblur=()=>highlight(null)
    })
  }
  function highlight(node) {
    const selected=new Set(node?[node]:nodes)
    const trace=(current,dir)=>{
      for (const edge of links) {
        if(edge[dir]!==current) continue
        const other=dir==='from'?edge.to:edge.from
        if(!selected.has(other)) {selected.add(other);trace(other,dir)}
      }
    }
    if(node){trace(node,'from');trace(node,'to')}
    all('[data-node]').forEach(el=>el.classList.toggle('muted',!selected.has(nodes[+el.dataset.node])))
    all('[data-edge]').forEach(el=>{
      const link=links[+el.dataset.edge]
      el.classList.toggle('muted',!(selected.has(link.from)&&selected.has(link.to)))
    })
  }
  const observer=new ResizeObserver(draw)
  observer.observe(plane)
  all('[data-zoom]').forEach(el=>el.onclick=()=>{
    const fit=el.dataset.zoom==='fit'
    scale=fit?Math.min(plane.clientWidth/width,plane.clientHeight/height,1):Math.max(.5,Math.min(2,scale+(el.dataset.zoom==='plus'?.2:-.2)))
    draw()
    plane.scrollLeft=(width*scale-plane.clientWidth)/2
    plane.scrollTop=(height*scale-plane.clientHeight)/2
  })
  let start
  plane.onpointerdown=e=>{
    if(e.target.closest('button') || e.pointerType==='touch') return
    start=[e.clientX+plane.scrollLeft,e.clientY+plane.scrollTop]
    plane.setPointerCapture(e.pointerId)
  }
  plane.onpointermove=e=>{if(start){plane.scrollLeft=start[0]-e.clientX;plane.scrollTop=start[1]-e.clientY}}
  plane.onlostpointercapture=()=>{start=null}
  draw()
  return ()=>observer.disconnect()
}
