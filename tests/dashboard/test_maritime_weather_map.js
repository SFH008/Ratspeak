const {test}=require('node:test');
const assert=require('node:assert/strict');
const map=require('../../dashboard/static/js/maritime_weather_map.js');
test('known area, screen axes and reverse selection preserve longitude and latitude',()=>{
    const v=map.viewport(0,0,360);
    assert.deepEqual(map.point(v,0,0),{lon:-180,lat:90});
    assert.deepEqual(map.point(v,1,1),{lon:180,lat:-90});
    const a={x:175/360,y:43.5/180},b={x:175.5/360,y:44/180};
    const expected={west:-5,east:-4.5,south:46,north:46.5};
    assert.deepEqual(map.selection(v,a,b),expected);
    assert.deepEqual(map.selection(v,b,a),expected);
});
test('fit, zoom and pan preserve global bounds and can select a small forecast',()=>{
    const box={west:-5,east:-4.5,south:46,north:46.5};
    const v=map.fit(box);
    assert.ok(v.west<=box.west&&v.east>=box.east&&v.south<=box.south&&v.north>=box.north);
    assert.ok(map.valid(map.zoom(v,.5)));
    const edge=map.pan(v,500,500);
    assert.equal(edge.east,180);assert.equal(edge.north,90);
    assert.deepEqual(map.zoom(map.viewport(),2),map.viewport());
});
test('invalid, crossed and zero-size areas are not accepted',()=>{
    assert.equal(map.valid({west:179,east:-179,south:1,north:2}),false);
    assert.equal(map.valid({west:0,east:1,south:-91,north:1}),false);
    assert.equal(map.valid({west:0,east:NaN,south:0,north:1}),false);
    assert.equal(map.selection(map.viewport(),{x:.5,y:.5},{x:.5,y:.5}),null);
});
test('bundled land geometry contains bounded rings',()=>{
    global.RS={};
    try {
        require('../../dashboard/static/js/maritime_map_land.js');
        const data=global.RS.maritimeMapLand;
        assert.ok(data.length>1000);
        for(const polygon of data){
            for(const ring of polygon.slice(4)){
                assert.ok(ring.length>=8&&ring.length%2===0);
                assert.equal(ring[0],ring.at(-2));assert.equal(ring[1],ring.at(-1));
                for(let i=0;i<ring.length;i+=2){
                    assert.ok(Math.abs(ring[i])<=180000&&Math.abs(ring[i+1])<=90000);
                }
            }
        }
    }finally{delete global.RS;}
});
test('map drag creates a local draft; only apply updates form fields, never while locked',()=>{
    const entries=new Map();
    function node(id){
        const handlers={};
        const e={id,value:'',dataset:{},disabled:false,readOnly:false,open:true,clientWidth:800,clientHeight:400,width:800,height:400,
            addEventListener:(type,fn)=>{handlers[type]=fn;},dispatchEvent:event=>handlers[event.type]?.(event),
            fire:(type,detail={})=>handlers[type]?.({preventDefault(){},...detail}),
            setAttribute(){},setPointerCapture(){},getBoundingClientRect:()=>({left:0,top:0,width:800,height:400})};
        entries.set(id,e);return e;
    }
    const ids=['mw-map-picker','mw-map-canvas','mw-map-apply','mw-map-status','mw-map-select','mw-map-pan',
        'mw-map-in','mw-map-out','mw-map-world','mw-map-fit','mw-west','mw-east','mw-south','mw-north'];
    ids.forEach(node);
    const get=id=>entries.get(id),canvas=get('mw-map-canvas');
    canvas.getContext=()=>new Proxy({measureText:()=>({width:20})},{get:(obj,key)=>obj[key]||(()=>{}),set:(obj,key,v)=>{obj[key]=v;return true;}});
    let observed;
    const before=global.MutationObserver;
    global.MutationObserver=class {constructor(fn){observed=fn;}observe(){}};
    try{
        get('mw-west').value='-5';get('mw-east').value='-4.5';
        get('mw-south').value='46';get('mw-north').value='46.5';
        map.mount({getElementById:get},[[-1000,-1000,1000,1000,[-1000,-1000,1000,-1000,1000,1000,-1000,-1000]]]);
        get('mw-map-picker').fire('toggle');
        canvas.fire('pointerdown',{button:0,pointerId:1,clientX:200,clientY:100});
        canvas.fire('pointermove',{pointerId:1,clientX:600,clientY:300});
        canvas.fire('pointerup',{pointerId:1,clientX:600,clientY:300});
        assert.equal(get('mw-west').value,'-5');
        get('mw-map-apply').fire('click');
        assert.equal(get('mw-west').value,'-5.0875');
        assert.equal(get('mw-east').value,'-4.4125');
        get('mw-west').disabled=true;observed();
        assert.equal(get('mw-map-apply').disabled,true);
        const west=get('mw-west').value;
        canvas.fire('pointerdown',{button:0,pointerId:2,clientX:100,clientY:100});
        canvas.fire('pointerup',{pointerId:2,clientX:700,clientY:300});
        get('mw-map-apply').fire('click');
        assert.equal(get('mw-west').value,west);
    }finally{global.MutationObserver=before;}
});
