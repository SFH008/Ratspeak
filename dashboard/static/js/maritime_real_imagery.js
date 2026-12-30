// Portable WS3-16F live imagery protocol; no DOM, Core, Tauri or acquisition dependency.
(function(root,factory){
    if(typeof module==='object'&&module.exports)module.exports=factory(require('./maritime_imagery.js'));
    else root.RS.maritimeRealImagery=factory(root.RS.maritimeImagery);
})(typeof window!=='undefined'?window:globalThis,function(common){
    'use strict';
    const REQUEST='maritime.satellite.live.request',RESPONSE='maritime.satellite.live.response',ERROR='maritime.satellite.live.error';
    const SOURCE='EUMETSAT:EUMETView',LICENSE='CC-BY-4.0';
    const LICENSE_URL='https://creativecommons.org/licenses/by/4.0/';
    const CHANGES='Regional WMS rendering; lossless PNG-to-WebP conversion.';
    const PRODUCTS=Object.freeze({
        'mtg-infrared':Object.freeze(['mtg_fd:ir105_hrfi','MTG infrared 10.5 um',10]),
        'mtg-geocolour':Object.freeze(['mtg_fd:rgb_geocolour','MTG GeoColour RGB',10]),
        'msg-airmass':Object.freeze(['msg_fes:rgb_airmass','MSG Air Mass RGB',15]),
        'msg-water-vapour':Object.freeze(['msg_fes:wv062','MSG water vapour 6.2 um',15])
    });
    const PROFILES=Object.freeze({compact:Object.freeze([325,175,96*1024]),
        standard:Object.freeze([650,350,384*1024]),detailed:Object.freeze([1300,700,1024*1024])});
    const BOUNDS=Object.freeze([-30,30,35,65]);
    const EVIDENCE_ADVERTISED='advertised_wms_time_not_independently_verified';
    const EVIDENCE_SELECTED='wms_selected_time_not_independently_verified';
    const hash=x=>typeof x==='string'&&/^[a-f0-9]{32}$/.test(x);
    const sha=x=>typeof x==='string'&&/^[a-f0-9]{64}$/.test(x);
    const stamp=x=>typeof x==='string'&&/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(x)&&
        Number.isFinite(Date.parse(x))&&new Date(x).toISOString()===x.replace('Z','.000Z');
    const exact=(obj,keys)=>obj&&typeof obj==='object'&&!Array.isArray(obj)&&
        Object.keys(obj).length===keys.length&&keys.every(k=>Object.hasOwn(obj,k));
    const equal=(a,b)=>Array.isArray(a)&&a.length===b.length&&a.every((v,i)=>v===b[i]);
    function normalize(c){
        if(!exact(c,['product','profile','maxBytes'])||typeof c.product!=='string'||!Object.hasOwn(PRODUCTS,c.product)||
            typeof c.profile!=='string'||!Object.hasOwn(PROFILES,c.profile)||!Number.isSafeInteger(c.maxBytes)||
            c.maxBytes<1||c.maxBytes>PROFILES[c.profile][2])throw new Error('Invalid real imagery request.');
        return {product:c.product,profile:c.profile,maxBytes:c.maxBytes};
    }
    function request(rid,c){
        if(!hash(rid))throw new Error('Invalid request ID.');
        return {type:REQUEST,version:1,request_id:rid,imagery:normalize(c)};
    }
    function sourceUrl(layer,w,h,time){
        return 'https://view.eumetsat.int/geoserver/wms?'+new URLSearchParams({
            SERVICE:'WMS',VERSION:'1.3.0',REQUEST:'GetMap',LAYERS:layer,STYLES:'',CRS:'EPSG:4326',
            BBOX:'30,-30,65,35',WIDTH:String(w),HEIGHT:String(h),FORMAT:'image/png',
            TIME:time,TRANSPARENT:'FALSE',EXCEPTIONS:'XML'}).toString();
    }
    function attribution(product,year){
        return 'EUMETSAT Meteosat product '+year+(product==='mtg-geocolour'?'; NASA Black Marble static background':'');
    }
    function validManifest(m,c,rid){
        try{c=normalize(c);}catch(_){return false;}
        const [w,h]=PROFILES[c.profile], [layer,name,cadence]=PRODUCTS[c.product];
        if(!exact(m,['type','version','request_id','product','name','source_id','synthetic','profile','layer',
            'source_url','source_sha256','source_size','capabilities_sha256','requested_observation_at',
            'selected_observation_at','time_evidence','wms_warning','nearest_value','advertised_cadence_minutes',
            'retrieved_at','crs','bounds','width','height','representation','media_type','size','sha256','filename',
            'attribution','licence','licence_url','changes','processing'])||
            m.type!==RESPONSE||m.version!==1||m.request_id!==rid||!hash(rid)||m.product!==c.product||
            m.name!==name||m.source_id!==SOURCE||m.synthetic!==false||m.profile!==c.profile||m.layer!==layer||
            !stamp(m.requested_observation_at)||!stamp(m.retrieved_at)||m.advertised_cadence_minutes!==cadence||
            m.source_url!==sourceUrl(layer,w,h,m.requested_observation_at)||!sha(m.source_sha256)||
            !sha(m.capabilities_sha256)||!Number.isSafeInteger(m.source_size)||m.source_size<1||m.source_size>8*1024*1024||
            ![null,'0','1','true','false'].includes(m.nearest_value)||m.crs!=='EPSG:4326'||!equal(m.bounds,BOUNDS)||
            m.width!==w||m.height!==h||m.representation!=='lossless_webp'||m.media_type!=='image/webp'||
            !Number.isSafeInteger(m.size)||m.size<1||m.size>c.maxBytes||!sha(m.sha256)||m.filename!==c.product+'.webp'||
            m.attribution!==attribution(c.product,m.retrieved_at.slice(0,4))||m.licence!==LICENSE||
            m.licence_url!==LICENSE_URL||m.changes!==CHANGES||m.processing!=='wms_render_lossless_rgba_verified')return false;
        // Check source freshness AT RETRIEVAL; historical received files remain valid
        // for inspection, not necessarily suitable as current weather observations.
        const age=Date.parse(m.retrieved_at)-Date.parse(m.requested_observation_at);
        if(age>7200000||age< -300000)return false;
        if(m.wms_warning===null)return m.selected_observation_at===null&&m.time_evidence===EVIDENCE_ADVERTISED;
        if(typeof m.wms_warning!=='string'||m.wms_warning.length>256||m.time_evidence!==EVIDENCE_SELECTED||
            m.selected_observation_at!==m.requested_observation_at)return false;
        const match=/^99 Nearest value used: time=(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.0{1,6})?Z) ISO8601 \(([^()]+)\)$/.exec(m.wms_warning);
        return !!match&&match[2]===layer&&match[1].replace(/\.0+Z$/,'Z')===m.requested_observation_at;
    }
    return Object.freeze({REQUEST,RESPONSE,ERROR,PRODUCTS,PROFILES,normalize,request,validManifest,sourceUrl,attribution,
        ...common.createProtocol({REQUEST,RESPONSE,ERROR,normalize,validManifest,allowAlpha:true})});
});
