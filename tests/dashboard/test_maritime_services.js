const {test}=require('node:test');
const assert=require('node:assert/strict');
const service=require('../../dashboard/static/js/maritime_services.js');
const a='a'.repeat(32),b='b'.repeat(32),c='c'.repeat(32);
test('manual lookup reads the native peer snapshot only; names are hints not verified services',async()=>{
    const calls=[];
    const api=service.createClient({identityHash:a,newRequestId:()=>c,invoke:async(cmd)=>{
        calls.push(cmd);
        return [{hash:b,display_name:'MARITIME/1 Atlantic',last_seen:123,identity_hash:'d'.repeat(32),services:['lxmf.delivery']},
                {hash:c,display_name:'Ordinary peer',last_seen:124,services:['lxmf.delivery']}];
    }});
    assert.deepEqual(calls,[]);
    const rows=await api.find();
    assert.equal(rows.length,1);
    assert.equal(rows[0].name,'Atlantic');
    assert.equal(rows[0].discovery,'advertised-candidate');
    assert.equal(rows[0].lastSeen,123);
    assert.equal(rows[0].destination,b);
    assert.equal(rows[0].hops,null);
    assert.deepEqual(calls,['api_get_peers_snapshot']);
});
test('explicit capability request is normal LXMF; no automatic selection or polling',async()=>{
    const calls=[];
    const api=service.createClient({identityHash:a,newRequestId:()=>c,invoke:async(...args)=>{
        calls.push(args);return {msg_id:'native'};
    }});
    const result=await api.requestCapabilities(b);
    assert.equal(result.requestId,c);
    assert.equal(calls.length,1);
    assert.equal(calls[0][0],'send_lxmf_message');
    assert.deepEqual(JSON.parse(calls[0][1].args.content),{
        type:'maritime.service.capabilities.request',version:1,request_id:c});
});
test('saved destinations survive missing announcements without pretending they are reachable',()=>{
    assert.equal(service.candidates([],[{destination:b,name:'Saved'}])[0].lastSeen,null);
});

test('native peer snapshot uses LXMF hash and last_seen, not identity hash or first_seen',()=>{
    const rows=service.candidates([
        {hash:b,identity_hash:'d'.repeat(32),display_name:'MARITIME/1 Atlantic Weather Service',
            first_seen:100,last_seen:200,services:['lxmf.delivery']},
        {hash:c,display_name:'OMCN Weather Development',first_seen:50,last_seen:150,services:['lxmf.delivery']}
    ]);
    assert.deepEqual(rows.map(r=>[r.destination,r.name,r.lastSeen,r.hops]),[
        [b,'Atlantic Weather Service',200,null],[c,'OMCN Weather Development',150,null]
    ]);
});
