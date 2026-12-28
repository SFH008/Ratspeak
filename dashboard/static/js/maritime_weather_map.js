// Local, bearer-independent forecast-area picker. Never sends a request.
(function(root,factory){
    if(typeof module==='object'&&module.exports) module.exports=factory();
    else {
        const api=factory();
        root.RS.maritimeWeatherMap=api;
        api.mount(root.document,root.RS.maritimeMapLand);
    }
})(typeof window!=='undefined'?window:globalThis,function(){
    'use strict';
    const clamp=(n,lo,hi)=>Math.min(hi,Math.max(lo,n));
    const round=n=>Math.round(n*10000)/10000;
    const valid=b=>!!b&&[b.west,b.south,b.east,b.north].every(Number.isFinite)&&
        b.west>=-180&&b.east<=180&&b.south>=-90&&b.north<=90&&b.west<b.east&&b.south<b.north;
    // 2:1, geographic longitude/latitude reference map; no world wrapping.
    function viewport(lon=0,lat=0,span=360){
        span=clamp(span,0.02,360);
        const dx=span/2,dy=span/4;
        lon=clamp(lon,-180+dx,180-dx);
        lat=clamp(lat,-90+dy,90-dy);
        return {west:lon-dx,east:lon+dx,south:lat-dy,north:lat+dy};
    }
    function center(v){
        return {lon:(v.west+v.east)/2,lat:(v.south+v.north)/2,span:v.east-v.west};
    }
    function zoom(v,factor){
        const c=center(v);return viewport(c.lon,c.lat,c.span*factor);
    }
    function pan(v,dx,dy){
        const c=center(v);return viewport(c.lon+dx,c.lat+dy,c.span);
    }
    function fit(b){
        if(!valid(b))return viewport();
        const c=center(b);
        return viewport(c.lon,c.lat,Math.max(b.east-b.west,2*(b.north-b.south))*1.35);
    }
    function point(v,x,y){
        return {lon:v.west+clamp(x,0,1)*(v.east-v.west),
            lat:v.north-clamp(y,0,1)*(v.north-v.south)};
    }
    function selection(v,a,b){
        const p=point(v,a.x,a.y),q=point(v,b.x,b.y);
        const box={west:round(Math.min(p.lon,q.lon)),east:round(Math.max(p.lon,q.lon)),
            south:round(Math.min(p.lat,q.lat)),north:round(Math.max(p.lat,q.lat))};
        return valid(box)?box:null;
    }
    function mount(doc,land){
        const $=id=>doc.getElementById(id);
        const details=$('mw-map-picker'),canvas=$('mw-map-canvas');
        if(!details||!canvas)return;
        const fields=Object.fromEntries(['west','east','south','north'].map(k=>[k,$('mw-'+k)]));
        const apply=$('mw-map-apply'),out=$('mw-map-status'),ctx=canvas.getContext('2d');
        if(!ctx||!Array.isArray(land)||!land.length){
            out.textContent='Reference map unavailable. Enter coordinates manually.';
            for(const b of details.querySelectorAll('button'))b.disabled=true;
            return;
        }
        let v=viewport(),draft=null,mode='select',drag=null,applying=false;
        const read=()=>{
            const b=Object.fromEntries(Object.entries(fields).map(([k,f])=>[k,f.value.trim()===''?NaN:Number(f.value)]));
            return valid(b)?b:null;
        };
        const locked=()=>Object.values(fields).some(f=>f.disabled||f.readOnly);
        const label=(n,axis)=>Math.abs(n).toFixed(Math.abs(n)%1===0?0:4).replace(/(\.\d*?)0+$/,'$1').replace(/\.$/,'')+
            '°'+(n===0?'':axis==='lon'?(n<0?'W':'E'):(n<0?'S':'N'));
        const describe=b=>label(b.west,'lon')+' – '+label(b.east,'lon')+' · '+label(b.south,'lat')+' – '+label(b.north,'lat');
        function update(){
            apply.disabled=!draft||locked()||!!drag;
            out.textContent=locked()?'Forecast request in progress or awaiting retry. Coordinates are locked.':
                draft?'Selected: '+describe(draft)+'. Review and apply.':
                mode==='pan'?'Drag to move the map. Switch to Select area to draw a box.':
                'Drag across the map to select a forecast area.';
        }
        function render(){
            if(!details.open)return;
            const w=canvas.width,h=canvas.height;
            const x=lon=>(lon-v.west)*w/(v.east-v.west),y=lat=>(v.north-lat)*h/(v.north-v.south);
            ctx.fillStyle='#d5e7ee';ctx.fillRect(0,0,w,h);
            ctx.fillStyle='#eee9da';ctx.strokeStyle='#768d8e';ctx.lineWidth=0.8;
            for(const p of land){
                if(p[2]<v.west*1000||p[0]>v.east*1000||p[3]<v.south*1000||p[1]>v.north*1000)continue;
                ctx.beginPath();
                for(let k=4;k<p.length;k++){
                    const r=p[k];ctx.moveTo(x(r[0]/1000),y(r[1]/1000));
                    for(let i=2;i<r.length;i+=2)ctx.lineTo(x(r[i]/1000),y(r[i+1]/1000));
                    ctx.closePath();
                }
                ctx.fill('evenodd');ctx.stroke();
            }
            const target=(v.east-v.west)/6,base=10**Math.floor(Math.log10(target));
            const step=([1,2,5,10].find(n=>n*base>=target)||10)*base;
            ctx.font='20px sans-serif';ctx.textBaseline='top';ctx.lineWidth=1;
            ctx.strokeStyle='rgba(57,92,111,.34)';ctx.fillStyle='#3f5d6e';
            for(let lon=Math.ceil(v.west/step)*step;lon<=v.east+step/10000;lon+=step){
                const a=x(lon);ctx.beginPath();ctx.moveTo(a,0);ctx.lineTo(a,h);ctx.stroke();
                const t=label(round(lon),'lon');ctx.fillText(t,clamp(a+4,3,w-ctx.measureText(t).width-3),4);
            }
            for(let lat=Math.ceil(v.south/step)*step;lat<=v.north+step/10000;lat+=step){
                const a=y(lat);ctx.beginPath();ctx.moveTo(0,a);ctx.lineTo(w,a);ctx.stroke();
                ctx.fillText(label(round(lat),'lat'),4,clamp(a+3,28,h-23));
            }
            const b=drag&&mode==='select'?selection(v,drag.start,drag.end):draft;
            if(b){
                const left=x(b.west),top=y(b.north),width=x(b.east)-left,height=y(b.south)-top;
                ctx.fillStyle='rgba(22,108,151,.23)';ctx.fillRect(left,top,width,height);
                ctx.strokeStyle='#075a8b';ctx.lineWidth=3;ctx.strokeRect(left,top,width,height);
            }
            update();
        }
        function draw(){render();update();}
        const at=e=>{const r=canvas.getBoundingClientRect();return {x:clamp((e.clientX-r.left)/r.width,0,1),y:clamp((e.clientY-r.top)/r.height,0,1)};};
        function setMode(next){
            if(drag)return;
            mode=next;canvas.dataset.mode=mode;
            $('mw-map-select').setAttribute('aria-pressed',String(mode==='select'));
            $('mw-map-pan').setAttribute('aria-pressed',String(mode==='pan'));update();
        }
        canvas.addEventListener('pointerdown',e=>{
            if(drag||e.button!==0||(mode==='select'&&locked()))return;
            e.preventDefault();const p=at(e);
            drag={id:e.pointerId,start:p,end:p,original:v};
            canvas.setPointerCapture(e.pointerId);draw();
        });
        canvas.addEventListener('pointermove',e=>{
            if(!drag||e.pointerId!==drag.id)return;
            drag.end=at(e);
            if(mode==='pan'){
                const span=drag.original.east-drag.original.west;
                v=pan(drag.original,(drag.start.x-drag.end.x)*span,(drag.end.y-drag.start.y)*span/2);
            }
            draw();
        });
        canvas.addEventListener('pointerup',e=>{
            if(!drag||e.pointerId!==drag.id)return;
            drag.end=at(e);
            if(mode==='select'&&!locked()){
                // Ignore a click or an accidental tiny drag; retain the earlier draft.
                if(Math.abs(drag.start.x-drag.end.x)*canvas.clientWidth>=3&&Math.abs(drag.start.y-drag.end.y)*canvas.clientHeight>=3)
                    draft=selection(v,drag.start,drag.end);
            }
            if(mode==='pan'){
                const span=drag.original.east-drag.original.west;
                v=pan(drag.original,(drag.start.x-drag.end.x)*span,(drag.end.y-drag.start.y)*span/2);
            }
            drag=null;draw();
        });
        function cancel(e){if(drag&&e.pointerId===drag.id){if(mode==='pan')v=drag.original;drag=null;draw();}}
        canvas.addEventListener('pointercancel',cancel);
        canvas.addEventListener('lostpointercapture',cancel);
        function on(id,fn){$(id).addEventListener('click',()=>{if(!drag){fn();draw();}});}
        on('mw-map-select',()=>setMode('select'));on('mw-map-pan',()=>setMode('pan'));
        on('mw-map-in',()=>{v=zoom(v,.5);});on('mw-map-out',()=>{v=zoom(v,2);});
        on('mw-map-world',()=>{v=viewport();});
        on('mw-map-fit',()=>{draft=read();if(draft)v=fit(draft);});
        apply.addEventListener('click',()=>{
            if(!draft||locked()||drag)return;
            applying=true;
            try{
                for(const [k,f] of Object.entries(fields))f.value=String(draft[k]);
                for(const f of Object.values(fields))f.dispatchEvent(new Event('input',{bubbles:true}));
            }finally{applying=false;}
            update();out.textContent='Coordinates applied. Review the forecast request before submitting.';
        });
        for(const f of Object.values(fields))f.addEventListener('input',()=>{
            if(!applying){draft=read();draw();}
        });
        const observer=new MutationObserver(update);
        for(const f of Object.values(fields))observer.observe(f,{attributes:true,attributeFilter:['disabled','readonly']});
        details.addEventListener('toggle',()=>{
            if(details.open){draft=read();if(draft)v=fit(draft);draw();}
            else if(drag){if(mode==='pan')v=drag.original;drag=null;update();}
        });
        canvas.addEventListener('keydown',e=>{
            if(drag)return;
            const c=center(v);
            switch(e.key){
                case 'ArrowLeft':v=pan(v,-c.span/4,0);break;
                case 'ArrowRight':v=pan(v,c.span/4,0);break;
                case 'ArrowUp':v=pan(v,0,c.span/8);break;
                case 'ArrowDown':v=pan(v,0,-c.span/8);break;
                case '+':case '=':v=zoom(v,.5);break;
                case '-':v=zoom(v,2);break;
                default:return;
            }
            e.preventDefault();draw();
        });
        setMode('select');
    }
    return Object.freeze({valid,viewport,point,selection,fit,zoom,pan,mount});
});
