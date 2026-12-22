export // Host supplies an existing in-session tool client and a JSON planner.
async function repin(profile, call, solve, apply = false) {
  const {board, sheet, project, pins} = profile
  const assert = (ok, message) => { if (!ok) throw Error(message) }
  const eq = (a,b) => a && b && a.replaceAll('/','\\').toLowerCase() === b.replaceAll('/','\\').toLowerCase()
  const ref = p => p.Component+'.'+p.Name
  const component = k => k.split('.')[0]
  const bank = Object.keys(pins)
  const unique = a => [...new Set(a)]
  const blank = n => ['', '(no net)', 'No Net'].includes(n) ? '' : n
  const active = async f => {
    const a = await call('app_get_active_document')
    assert(eq(a.file_path,f), 'Wrong active document')
    return a
  }
  const open = async f => {
    await call('app_set_active_document',{file_path:f})
    return active(f)
  }
  assert(typeof apply==='boolean','Explicit boolean apply required')
  assert(Object.values(pins).every(p=>p.length===2 && p.every(Number.isFinite)),'Invalid label coordinates')
  assert(bank.length && bank.every(k=>/^[\w-]+\.[\w-]+$/.test(k)), 'Invalid pin list')
  assert(unique(Object.values(pins).map(p=>p.join(','))).length===bank.length,'Repeated label location')
  await active(board)
  const docs = await call('app_list_documents')
  const sch = docs.filter(d=>eq(d.file_path,sheet))
  assert(sch.length===1 && !sch[0].modified && !sch[0].unsaved,'Open the saved control sheet first')
  const batch = async (name,items) => {
    const out=[]
    for(let i=0;i<items.length;i+=40){
      const part=items.slice(i,i+40)
      const r=await call(name,{items:part})
      assert(!r.failed && r.items?.length===part.length && !r.items.some(t=>t.error),'Incomplete '+name)
      out.push(...r.items)
    }
    return out
  }
  const rows = r => {
    assert(!r.capped && !r.truncated && r.objects?.length===r.count && r.count<20000 &&
      (!r.board_used || eq(r.board_used,board)) && (!r.length_units || r.length_units==='mil'),'Incomplete object read')
    return r.objects
  }
  const query = (object_type,props) => ({object_type,properties:props.split(' '),limit:20000})
  const padRows=rows(await call('obj_query',query('ePadObject','Component Name Net X Y Layer UniqueID')))
  const pads=new Map(padRows.map(p=>[ref(p),p]))
  for(const k of bank) assert(pads.has(k) && padRows.filter(p=>ref(p)===k).length===1 && typeof pads.get(k).Net==='string','Missing or ambiguous '+k)
  const net = k=>blank(pads.get(k).Net)
  const groups = {}
  async function collect(keys){
    await active(board)
    const result=await batch('pcb_connected_copper',keys.map(pad=>({pad,include_objects:true,select:false})))
    result.forEach((g,i)=>{
      const k=keys[i]
      assert(!g.capped && g.objects && g.pads>=1 && g.nets.every(n=>blank(n)===net(k)) &&
        (!g.board_used||eq(g.board_used,board)), 'Check copper at '+k)
      groups[k]=g
    })
  }
  await collect(bank)
  const drivers=[],spare=[],targets={},skipped=[]
  for(const k of bank){
    const n=net(k)
    if(groups[k].pads!==1){skipped.push(k);continue}
    if(!n){
      if(profile.allowSpare && !groups[k].tracks && !groups[k].vias)spare.push(k)
      continue
    }
    const ends=padRows.filter(p=>p.Net===n && ref(p)!==k)
    if(ends.length!==1 || bank.includes(ref(ends[0])) || !profile.receivers.includes(component(ref(ends[0])))){
      skipped.push(k);continue
    }
    assert(!(n in targets),'Duplicate signal '+n)
    drivers.push(k)
    targets[n]=ref(ends[0])
  }
  if(!drivers.length)return {status:'unchanged',checked:bank.length,skipped:skipped.length}
  await collect(Object.values(targets))
  const keys=drivers.concat(spare,Object.values(targets))
  const nets=new Set(Object.keys(targets))
  await active(board)
  const requests=[]
  for(const name of nets){
    assert(/^[a-zA-Z0-9_+./-]+$/.test(name),'Unsupported net name')
    for(const [type,props] of [['eTrackObject','X1 Y1 X2 Y2 Width Layer Net'],['eViaObject','X Y Size Layer Net']]){
      requests.push({...query(type,props),filter:'Net='+name})
    }
  }
  const copper=(await batch('obj_query',requests)).flatMap(rows).filter(a=>nets.has(a.Net))
  const m={board,length_units:'mil',drivers,targets,spare,copper,
    pads:keys.map(k=>pads.get(k)), connected:Object.fromEntries(keys.map(k=>[k,groups[k]]))}
  const plan=await solve(m)
  const changed=plan.expected_compiled_pins.filter(a=>bank.includes(a.pad)&&a.net!==net(a.pad))
  const summary={status:'unchanged',checked:bank.length,eligible:drivers.length,changed:changed.length,
    gain_mm:plan.gain_mm,objects:plan.operations.length}
  const all=unique(bank.concat(Object.values(targets)))
  const expected=Object.fromEntries(all.map(k=>[k,net(k)]))
  async function compile(){
    const r=await call('proj_get_connectivity_many',{designators:unique(all.map(component)),project_path:project,force_recompile:true})
    const map=new Map(r.components.flatMap(c=>c.pins.map(p=>[c.designator+'.'+p.pin_number,p.net])))
    for(const k of all)assert(map.get(k)===expected[k] || (!expected[k] && map.get(k)==='Net'+k.replace('.','_')),'Schematic mismatch '+k)
  }
  await compile()
  if(!changed.length)return summary
  if(plan.review.length)return {...summary,status:'review',reason:plan.review.slice(0,8)}
  const moves=changed.map(a=>[a.pad,net(a.pad),a.net])
  const labels=async()=>rows(await call('obj_query',query('eNetLabel','Location.X Location.Y Text')))
  function checkLabels(list){
    for(const [k] of moves){
      const [x,y]=pins[k]
      const hits=list.filter(t=>+t['Location.X']===x && +t['Location.Y']===y)
      assert(expected[k] ? hits.length===1 && hits[0].Text===expected[k] : !hits.length,'Check label '+k)
    }
  }
  const operations=[]
  for(const [k,old,n] of moves){
    if(!old)continue
    const [x,y]=pins[k]
    const set={Text:n}
    if(!n){
      const dest=moves.find(t=>!t[1])
      assert(dest,'Missing spare')
      set.Text=dest[2]
      set['Location.X']=pins[dest[0]][0]
      set['Location.Y']=pins[dest[0]][1]
    }
    assert(/^[a-zA-Z0-9_+./-]+$/.test(old) && /^[a-zA-Z0-9_+./-]+$/.test(set.Text),'Unsupported label')
    operations.push({object_type:'eNetLabel',filter:'Location.X='+x+'|Location.Y='+y+'|Text='+old,set})
  }
  async function checkPCB(field){
    await active(board)
    const rb=await batch('obj_query',plan.readback.items)
    rb.forEach((r,i)=>{
      const op=plan.operations[i]
      assert(rows(r).length===1 && blank(r.objects[0].Net)===op[field],'PCB mismatch row '+(i+1))
    })
  }
  async function write(items){
    assert(items.length>0 && items.length<=200,'Invalid edit size')
    const r=await call('obj_modify',{items})
    assert(r.total_matched===items.length && !r.operations_skipped && r.results?.length===items.length &&
      r.results.every(a=>a.matched===1 && !a.note),'Partial modification, inspect readback')
  }
  if(!apply)return {...summary,status:'preview',moves}
  await checkPCB('old_net')
  const backup=profile.backup
  assert(backup && !eq(backup,board),'Need fresh backup path')
  const copy=await call('pcb_save_copy_as',{target_path:backup})
  assert(copy.written && !copy.target_existed && eq(copy.source,board),'PCB backup failed')
  let phase='preflight'
  try {
    const doc=await open(sheet)
    assert(!doc.modified && !doc.unsaved,'Control sheet changed')
    checkLabels(await labels())
    await active(sheet)
    phase='sheet edit'
    await write(operations)
    for(const [k,,n] of moves)expected[k]=n
    checkLabels(await labels())
    phase='sheet save'
    await active(sheet)
    const save=await call('app_save_document',{file_path:sheet})
    assert(save.saved && !(await active(sheet)).modified,'Save failed')
    phase='schematic verification'
    await compile()
    await open(board)
    phase='PCB preflight'
    await checkPCB('old_net')
    await active(board)
    phase='PCB edit'
    await write(plan.operations.map(o=>({object_type:o.object_type,filter:o.selector,set:['Net='+o.new_net]})))
    phase='PCB verification'
    await checkPCB('new_net')
    return {...summary,status:'verified',pcbSaved:false}
  } catch(e) {
    throw Error(phase+': '+e.message+'; check both documents before retrying. Backup: '+backup)
  }
}
