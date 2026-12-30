const {test}=require('node:test');
const assert=require('node:assert/strict');
const {webcrypto,createHash}=require('node:crypto');
const charts=require('../../dashboard/static/js/maritime_charts.js');
const owner='a'.repeat(32),provider='b'.repeat(32),rid='c'.repeat(32);
const product='dwd-europe-analysis';
const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAIAAAADCAIAAAA2iEnWAAAAFElEQVR4nGPkEpFjYGBgYmBgQFAABLQAQr8+USQAAAAASUVORK5CYII=','base64');
const webp=Buffer.from('UklGRh4AAABXRUJQVlA4TBEAAAAvAYAAAAdQiirUo/+BiOh/AAA=','base64');
const digest=b=>createHash('sha256').update(b).digest('hex');
function fixture(format='lossless_webp'){
    const [ext,mime]=charts.FORMATS[format],data=ext==='png'?png:webp;
    const c={product,representation:format,maxBytes:1048576};
    const m={type:'maritime.chart.response',version:1,request_id:rid,product,representation:format,
        media_type:mime,filename:product+'.'+ext,width:2,height:3,size:data.length,sha256:digest(data),
        source_sha256:digest(png),source_size:png.length,source_id:'DWD:charts',
        source_url:'https://opendata.dwd.de/weather/charts/analysis/example.png',retrieved_at:'2026-12-29T20:21:44Z',
        publisher_modified_at:'2026-12-29T14:42:32Z',filename_time:'2026-12-29T12:00:00Z',valid_at:null,
        processing:ext==='png'?'none':'lossless_pixel_verified'};
    const out={direction:'outbound',source:owner,destination:provider,
        content:JSON.stringify({type:'maritime.chart.request',version:1,request_id:rid,chart:c})};
    const inbound={direction:'inbound',source:provider,destination:owner,
        content:JSON.stringify(m),attachments:[{filename:m.filename,stored_name:'native-file'}]};
    return {c,m,data,out,inbound};
}
test('correlates exact chart and validates PNG/WebP bytes',async()=>{
    for(const format of Object.keys(charts.FORMATS)){
        const {out,inbound,m,data}=fixture(format);
        const r=charts.records([out,inbound],owner,provider)[0];
        assert.equal(r.replies.length,1);
        assert.equal((await charts.verifyBlob(new Blob([data]),m,webcrypto)).type,m.media_type);
    }
});
test('rejects unsolicited and wrong provider responses',()=>{
    const {out,inbound}=fixture();
    assert.equal(charts.records([inbound],owner,provider).length,0);
    assert.equal(charts.records([out,{...inbound,source:'d'.repeat(32)}],owner,provider)[0].replies.length,0);
});
test('rejects invalid manifest and attachment mismatch',()=>{
    const {out,inbound,m}=fixture();
    for(const invalid of [{...m,size:1048577},{...m,source_url:'https://evil.example/weather/charts/x.png'},
        {...m,width:99999999},{...m,media_type:'text/html'},{...m,representation:'original_png'}]){
        const r=charts.records([out,{...inbound,content:JSON.stringify(invalid)}],owner,provider)[0];
        assert.equal(r.rejected,1);assert.equal(r.replies.length,0);
    }
    assert.equal(charts.records([out,{...inbound,attachments:[]}],owner,provider)[0].rejected,1);
    assert.equal(charts.records([out,{...inbound,attachments:[{filename:'wrong.webp',stored_name:'native-file'}]}],owner,provider)[0].rejected,1);
});
test('detects conflicted requests and distinct responses',()=>{
    const {out,inbound,c}=fixture();
    const conflict={...out,content:JSON.stringify({type:'maritime.chart.request',version:1,request_id:rid,chart:{...c,maxBytes:1000}})};
    assert.equal(charts.records([out,conflict,inbound],owner,provider).length,0);
    assert.equal(charts.records([out,inbound,inbound],owner,provider)[0].replies.length,1);
    assert.equal(charts.records([out,inbound,{...inbound,attachments:[{...inbound.attachments[0],stored_name:'different'}]}],owner,provider)[0].replies.length,2);
});
test('rejects corrupt bytes, mismatched PNG header and bad WebP framing',async()=>{
    const {m,data}=fixture();
    const bad=Buffer.from(data);bad[0]^=1;
    await assert.rejects(charts.verifyBlob(new Blob([bad]),m,webcrypto),/checksum/);
    await assert.rejects(charts.verifyBlob(new Blob([bad]),{...m,sha256:digest(bad)},webcrypto),/header/);
    const p=fixture('original_png');
    await assert.rejects(charts.verifyBlob(new Blob([p.data]),{...p.m,width:4},webcrypto),/header/);
});
test('reads latest correlated capabilities, including no chart support',()=>{
    const request={direction:'outbound',source:owner,destination:provider,content:JSON.stringify({type:'maritime.service.capabilities.request',version:1,request_id:rid})};
    const service={type:'weather',product:'chart.image',inventory:'on_demand',sourceId:'DWD:charts',
        maxBytes:1048576,representations:['lossless_webp'],charts:[{id:product,name:'DWD'}]};
    const response={direction:'inbound',source:provider,destination:owner,content:JSON.stringify({type:'maritime.service.capabilities.response',version:1,request_id:rid,observed_at:'2026-12-29T20:00:00Z',services:[service]})};
    const now=Date.parse('2026-12-29T20:01:00Z');
    assert.equal(charts.capability([request,response],owner,provider,now).service.maxBytes,1048576);
    assert.equal(charts.capability([response],owner,provider,now),null);
    const no={...response,content:JSON.stringify({...JSON.parse(response.content),services:[]})};
    assert.equal(charts.capability([request,no],owner,provider,now).service,null);
    assert.equal(charts.capability([request,no,response],owner,provider,now),null);
});
