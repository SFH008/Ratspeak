const {test}=require('node:test');
const assert=require('node:assert/strict');
const {webcrypto,createHash}=require('node:crypto');
const p=require('../../dashboard/static/js/maritime_imagery.js');
const real=require('../../dashboard/static/js/maritime_real_imagery.js');
const ui=require('../../dashboard/static/js/maritime_imagery_ui.js');
const owner='a'.repeat(32),provider='b'.repeat(32),rid='c'.repeat(32),identity='d'.repeat(32);
const timestamp='2026-12-30T10:30:40Z',now=Date.parse(timestamp);
const svc={type:'weather',product:'satellite.live.image',inventory:'on_demand',sourceId:'EUMETSAT:EUMETView',
    synthetic:false,products:Object.keys(real.PRODUCTS),profiles:Object.entries(real.PROFILES).map(([id,[width,height,maxBytes]])=>({id,width,height,maxBytes})),
    representations:['lossless_webp'],bounds:[-30,30,35,65],crs:'EPSG:4326',timeSelection:'latest_advertised',
    maxObservationAgeSeconds:7200,licence:'CC-BY-4.0'};
const syn={type:'weather',product:'satellite.test.image',inventory:'synthetic_only',sourceId:'OMCN:synthetic',
    synthetic:true,products:[p.PRODUCT],profiles:Object.entries(p.PROFILES).map(([id,[width,height,maxBytes]])=>({id,width,height,maxBytes})),
    representations:['lossless_webp'],bounds:[-30,30,35,65],crs:'EPSG:4326'};
const c={product:'mtg-geocolour',profile:'compact',maxBytes:98304};
const query={direction:'outbound',source:owner,destination:provider,content:JSON.stringify({type:'maritime.service.capabilities.request',version:1,request_id:rid})};
const reply=(services=[svc,syn],request=rid,time=timestamp)=>({direction:'inbound',source:provider,destination:owner,
    content:JSON.stringify({type:'maritime.service.capabilities.response',version:1,request_id:request,observed_at:time,services})});
const cap=()=>ui.latestCapabilities([query,reply()],owner,provider,now);
const bytes=Buffer.alloc(26);
bytes.write('RIFF',0);bytes.writeUInt32LE(18,4);bytes.write('WEBPVP8L',8);
bytes.writeUInt32LE(5,16);bytes[20]=0x2f;bytes.writeUInt32LE(324|(174<<14)|(1<<28),21);
const time='2026-12-30T10:10:00Z',layer='mtg_fd:rgb_geocolour';
const m={type:real.RESPONSE,version:1,request_id:rid,product:c.product,name:real.PRODUCTS[c.product][1],
    source_id:'EUMETSAT:EUMETView',synthetic:false,profile:'compact',layer,source_url:real.sourceUrl(layer,325,175,time),
    source_sha256:'1'.repeat(64),source_size:12345,capabilities_sha256:'2'.repeat(64),requested_observation_at:time,
    selected_observation_at:time,time_evidence:'wms_selected_time_not_independently_verified',
    wms_warning:'99 Nearest value used: time=2026-12-30T10:10:00.000Z ISO8601 ('+layer+')',nearest_value:'1',
    advertised_cadence_minutes:10,retrieved_at:timestamp,crs:'EPSG:4326',bounds:[-30,30,35,65],
    width:325,height:175,representation:'lossless_webp',media_type:'image/webp',size:bytes.length,
    sha256:createHash('sha256').update(bytes).digest('hex'),filename:c.product+'.webp',
    attribution:real.attribution(c.product,2026),licence:'CC-BY-4.0',licence_url:'https://creativecommons.org/licenses/by/4.0/',
    changes:'Regional WMS rendering; lossless PNG-to-WebP conversion.',processing:'wms_render_lossless_rgba_verified'};
const record={schema:1,filename:c.product+'-'+provider+'-'+owner+'-'+rid+'.webp',provider,owner,max_bytes:c.maxBytes,manifest:m};
const entry={record,file_status:'listed'};
const out=(req)=>({direction:'outbound',source:owner,destination:provider,content:JSON.stringify(req)});
const inb=(manifest=m)=>({direction:'inbound',source:provider,destination:owner,content:JSON.stringify(manifest),
    attachments:[{filename:m.filename,stored_name:'fixture'}]});
test('real and synthetic capability families remain independent, only reported products',()=>{
    const offers=ui.offered(cap());
    assert.equal(Object.keys(offers).length,5);
    assert.equal(offers['mtg-infrared'].standard,393216);
    assert.equal(offers[p.PRODUCT].standard,327680);
    assert.equal(ui.latestCapabilities([reply()],owner,provider,now),null);
    const only=ui.latestCapabilities([query,reply([{...svc,products:['msg-water-vapour']}])],owner,provider,now);
    assert.deepEqual(Object.keys(ui.offered(only)),['msg-water-vapour']);
    for(const bad of [{synthetic:true},{products:['unknown']},{products:['mtg-infrared','mtg-infrared']},
        {licence:'none'},{maxObservationAgeSeconds:7201},{timeSelection:'arbitrary'},
        {profiles:[{...svc.profiles[0],maxBytes:98305}]},{profiles:[svc.profiles[0],svc.profiles[0]]}]){
        const result=ui.latestCapabilities([query,reply([{...svc,...bad},syn])],owner,provider,now);
        assert.equal(result.live,null);assert(result.profiles);
    }
});
test('conflicting live capability or latest disappearance cannot fall back',()=>{
    assert.deepEqual(ui.offered(ui.latestCapabilities([query,reply(),reply([syn])],owner,provider,now)),{});
    assert.equal(ui.latestCapabilities([query,reply([svc,svc,syn])],owner,provider,now).live,null);
    const later='f'.repeat(32),q2={...query,content:JSON.stringify({type:'maritime.service.capabilities.request',version:1,request_id:later})};
    const result=ui.latestCapabilities([query,reply(),q2,reply([syn],later,'2026-12-30T10:30:41Z')],owner,provider,now+1000);
    assert.deepEqual(Object.keys(ui.offered(result)),[p.PRODUCT]);
});
test('real request selects exact product, profile and budget without substitution',()=>{
    const args=ui.requestArgs(identity,provider,rid,c,cap());
    assert.equal(args.identity_hash,identity);
    assert.equal(args.title,'Maritime live imagery request');
    assert.deepEqual(JSON.parse(args.content),real.request(rid,c));
    assert.deepEqual(JSON.parse(ui.requestArgs(identity,provider,rid,{...c,product:p.PRODUCT},cap()).content).type,p.REQUEST);
    assert.throws(()=>ui.requestArgs(identity,provider,rid,c,{profiles:cap().profiles}));
    assert.throws(()=>ui.requestArgs(identity,provider,rid,{...c,maxBytes:98305},cap()));
    assert.throws(()=>ui.requestArgs(identity,provider,rid,{...c,product:p.PRODUCT,profile:'standard',maxBytes:384*1024},cap()));
});
test('manual history uses both families and rejects same request id across families',()=>{
    const rows=[out(real.request(rid,c)),inb()];
    assert.equal(ui.records(rows,owner,provider).length,1);
    assert(ui.eligible(ui.records(rows,owner,provider)[0]));
    assert(!ui.eligible(ui.records([rows[0],{...rows[1],source:identity}],owner,provider)[0]));
    const shared=out(p.request(rid,{...c,product:p.PRODUCT}));
    const combined=ui.records([...rows,shared],owner,provider);
    assert.equal(combined.length,2);
    assert(combined.every(r=>!ui.eligible(r)));
    assert.equal(ui.records([inb()],owner,provider).length,0);
});
test('publisher time never implies independent scan verification and historic age is shown',()=>{
    assert.match(ui.ageInfo(m,now),/Nominal age 20 min/);
    assert.match(ui.ageInfo(m,now),/not independently verified/);
    assert.match(ui.ageInfo(m,now+7200000),/HISTORICAL \/ STALE/);
    assert.match(ui.ageInfo(m,now-7200000),/FUTURE TIME/);
    assert.match(ui.ageInfo({synthetic:true,generated_at:timestamp},now),/NOT WEATHER/);
});
test('native inventory response must preserve real provenance and verify exact original bytes offline',async()=>{
    assert(ui.validRecord(record));
    for(const bad of [{filename:'../x.webp'},{filename:'synthetic-europe-'+provider+'-'+owner+'-'+rid+'.webp'},
        {manifest:{...m,attribution:'missing NASA'}},{manifest:{...m,synthetic:true}},
        {manifest:{...m,source_url:'https://example.com'}},{max_bytes:1}])assert(!ui.validRecord({...record,...bad}));
    const data=ui.inventory({directory:'/example',entries:[entry,entry],invalid_metadata:0,unregistered_files:0});
    assert.equal(data.entries.length,1);assert.equal(data.invalid_metadata,1);
    const invoke=async(command,args)=>{
        assert.equal(command,'read_maritime_imagery');
        assert.deepEqual(args,{filename:record.filename,sha256:m.sha256});
        return bytes;
    };
    assert.equal((await ui.readVerified(invoke,entry,webcrypto)).size,bytes.length);
    const bad=Buffer.from(bytes);bad[20]=0;
    await assert.rejects(ui.readVerified(async()=>bad,entry,webcrypto),/checksum/);
});
test('mounted controls request real product, enforce trust, save and reopen offline (mock DOM)',async()=>{
    // Deliberately minimal DOM and image-load mock. This tests UI wiring, not
    // real WebKit layout or actual decoding of the header-only fixture.
    const element=(tag='div')=>{
        let val='',src='';
        const handlers={};
        const e={tag,handlers,children:[],dataset:{},style:{},hidden:false,disabled:false,checked:false,
            clientWidth:800,naturalWidth:325,naturalHeight:175,textContent:'',scrollLeft:0,scrollTop:0,
            append(...items){this.children.push(...items);if(tag==='select'&&val===''&&items[0]?.tag==='option')val=items[0].value;},
            replaceChildren(...items){this.children=[];if(tag==='select')val='';this.append(...items);},
            addEventListener(name,fn){handlers[name]=fn;},removeAttribute(name){if(name==='src')src='';},
            scrollIntoView(){},querySelectorAll(){return [];}
        };
        Object.defineProperty(e,'value',{get:()=>val,set:v=>{val=String(v);}});
        Object.defineProperty(e,'src',{get:()=>src,set:v=>{src=v;queueMicrotask(()=>e.onload?.());}});
        return e;
    };
    const html=require('node:fs').readFileSync(require('node:path').join(__dirname,'../../dashboard/index.html'),'utf8');
    const ids=new Map();
    for(const match of html.matchAll(/<([a-z]+)[^>]*\bid="(mi-[^"]+)"/g))ids.set(match[2],element(match[1]));
    ids.set('mw-provider',element('input'));
    const $=id=>ids.get('mi-'+id);
    $('filter').value='all';$('product-filter').value='all';
    const doc={getElementById:id=>ids.get(id),createElement:tag=>element(tag)};
    const calls=[];
    let offline=false,submitted=null,saved=false;
    const rows=[query,reply(),out(real.request(rid,c)),inb()];
    const inv={directory:'/example',entries:[entry],invalid_metadata:0,unregistered_files:0};
    const RS={invoke:async(cmd,args)=>{
        calls.push(cmd);
        if(cmd==='api_identity'){assert(!offline);return {hash:identity,lxmf_destination:owner};}
        if(cmd==='api_conversation'){assert(!offline);return rows;}
        if(cmd==='send_lxmf_message'){assert(!offline);submitted=JSON.parse(args.args.content);return {msg_id:'ok'};}
        if(cmd==='save_maritime_imagery'){
            assert(!offline);assert.deepEqual(args.manifest,m);assert.equal(args.provider,provider);
            assert.equal(args.owner,owner);assert.equal(args.maxBytes,c.maxBytes);saved=true;return '/example/'+record.filename;
        }
        if(cmd==='list_maritime_imagery')return inv;
        if(cmd==='read_maritime_imagery'){assert.equal(args.filename,record.filename);return bytes;}
        throw Error(cmd);
    },fileMetadata:async()=>({size:bytes.length}),fileDownload:async()=>({blob:new Blob([bytes])})};
    global.isTauriDesktop=()=>true;
    try{
        ui.mount(doc,RS,webcrypto);
        assert.equal(calls.length,0);
        assert($('request').disabled);
        $('provider').value=provider;$('provider').handlers.input();
        await $('read').handlers.click();
        assert.equal($('product').children.length,6);
        assert($('request').disabled);
        $('product').value=c.product;$('product').handlers.change();
        $('profile').value='compact';$('profile').handlers.change();
        assert.equal($('budget').value,'98304');assert(!$('request').disabled);
        $('form').handlers.submit({preventDefault(){}});
        await new Promise(resolve=>setImmediate(resolve));
        assert.deepEqual(submitted.imagery,c);assert.equal(submitted.type,real.REQUEST);
        const card=$('history').children[0];
        await card.children.find(e=>e.tag==='button').handlers.click();
        assert(!$('viewer').hidden);assert.match($('caption').textContent,/not independently verified/);
        assert.match($('attribution').textContent,/NASA Black Marble/);
        assert($('save').disabled);$('trust').checked=true;$('trust').handlers.change();
        assert(!$('save').disabled);await $('save').handlers.click();assert(saved);
        assert.match($('save-status').textContent,/provenance together/);
        offline=true;const count=calls.length;
        await $('refresh').handlers.click();
        const localCard=$('library-list').children[0];
        await localCard.children.find(e=>e.tag==='button').handlers.click();
        assert.deepEqual(calls.slice(count),['list_maritime_imagery','read_maritime_imagery']);
        assert(!$('viewer').hidden);assert.match($('attribution').textContent,/CC-BY-4.0/);
        assert($('save-row').hidden);
        $('close').handlers.click();
    }finally{delete global.isTauriDesktop;}
});
