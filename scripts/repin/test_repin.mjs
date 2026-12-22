import test from 'node:test'
import assert from 'node:assert/strict'
import {execFileSync} from 'node:child_process'
import {repin} from './repin.mjs'

const p = {board:'demo.PcbDoc', sheet:'demo.SchDoc',project:'demo.PrjPcb',
  pins:{'U1.1':[100,100], 'U1.2':[100,200]}, receivers:['U2'], backup:'before.PcbDoc'}
const solve = m=>JSON.parse(execFileSync('python',['-c',
  'import json,sys,altium_repin as a;print(json.dumps(a.bank_plan(json.load(sys.stdin))))'],
  {input:JSON.stringify(m)}))
function client(){
  const m=JSON.parse(execFileSync('python',['-c','import json,test_repin;print(json.dumps(test_repin.example()))']))
  let file=p.board
  const labels=m.pads.slice(0,2).map((a,i)=>({Text:a.Net,'Location.X':100,'Location.Y':100*(i+1)}))
  const rows=objects=>({objects,count:objects.length})
  return async (op,a={})=>{
    if(op==='app_set_active_document')file=a.file_path
    if(op==='app_get_active_document')return {file_path:file}
    if(op==='app_list_documents')return [{file_path:p.sheet}]
    if(op==='app_save_document')return {saved:true}
    if(op==='pcb_save_copy_as')return {written:true,source:file}
    if(op==='proj_get_connectivity_many')return {components:['U1','U2'].map(designator=>({designator,
      pins:m.pads.filter(t=>t.Component===designator).map((t,i)=>({pin_number:t.Name,
        net:designator==='U1'?labels[i].Text:t.Net}))}))}
    if(op==='obj_query' && !a.items)return rows(file===p.board?m.pads:labels)
    if(op==='obj_query')return {items:a.items.map(t=>rows(m.pads.filter(b=>'UniqueID='+b.UniqueID===t.filter)))}
    if(op==='pcb_connected_copper')return {items:a.items.map(t=>m.connected[t.pad])}
    if(op==='obj_modify'){
      for(const t of a.items){
        if(file===p.board)m.pads.find(b=>'UniqueID='+b.UniqueID===t.filter).Net=t.set[0].slice(4)
        else labels.find(b=>t.filter.includes('Location.Y='+b['Location.Y']+'|')).Text=t.set.Text
      }
      return {total_matched:a.items.length,results:a.items.map(()=>({matched:1}))}
    }
    assert.equal(op,'app_set_active_document')
  }
}
test('preview and apply through a simulated host',async()=>{
  const call=client()
  assert.equal((await repin(p,call,solve)).status,'preview')
  assert.equal((await repin(p,call,solve,true)).status,'verified')
})
test('wrong board',async()=>{
  await assert.rejects(repin({...p,board:'other.PcbDoc'},client(),solve,true),/Wrong active/)
})
