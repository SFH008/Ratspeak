const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const root=path.join(__dirname,'../..');
const html=fs.readFileSync(path.join(root,'dashboard/index.html'),'utf8');
const nav=fs.readFileSync(path.join(root,'dashboard/static/js/nav.js'),'utf8');
const routes=['weather','weather-wfax','weather-imagery'];
const names=['Weather - GRIB','Weather - WFax/Synoptic','Weather - Imagery'];

function view(id) {
    const start=html.indexOf('<div class="view" id="view-'+id+'">');
    assert(start>=0,id);
    const end=html.indexOf('<div class="view" id=',start+1);
    return html.slice(start,end<0?undefined:end);
}

test('standalone weather views own their original controls, without duplicate IDs',()=>{
    for(const id of ['ml-panel','mp-title','mw-form','mw-results']) assert(view('weather').includes('id="'+id+'"'));
    for(const id of ['mcl-panel','mcl-dialog','mc-form','mc-provider','mc-results','mc-save']) {
        assert(view('weather-wfax').includes('id="'+id+'"'));
        assert(!view('weather').includes('id="'+id+'"'));
    }
    for(const id of ['mi-panel','mi-form','mi-history','mi-viewer','mi-library']) assert(view('weather-imagery').includes('id="'+id+'"'));
    for(const id of [...html.matchAll(/\bid="((?:mw|ml|mp|mf|mc|mcl|mi)-[^"]+)"/g)].map(m=>m[1])) {
        assert.equal(html.split('id="'+id+'"').length,2,id);
    }
});

test('both desktop sidebar and mobile menu have a contiguous group bracketed by native dividers',()=>{
    for(const [surface,sep,tag] of [
        [html.slice(html.indexOf('id="sidebar"'),html.indexOf('id="bottom-bar"')),'ui-sidebar-sep','a'],
        [html.slice(html.indexOf('id="bottom-sheet"'),html.indexOf('class="main-content"')),'ui-menu-sep','button']
    ]) {
        const lines=surface.split('\n').filter(l=>l.trim());
        const i=lines.findIndex(l=>l.includes('class="')&&l.includes('mw-weather-nav'));
        assert(i>0);
        assert(lines[i-1].includes(sep));
        routes.forEach((route,n)=>{
            assert(lines[i+n].trim().startsWith('<'+tag+' '));
            assert(lines[i+n].includes('data-view="'+route+'"'));
            assert(lines[i+n].includes('aria-label="'+names[n]+'"'));
            if(tag==='a')assert(lines[i+n].includes('href="#'+route+'"'));
        });
        assert(lines[i+3].includes(sep));
        assert.equal(lines.filter(l=>l.includes('mw-weather-nav')).length,3);
    }
});

test('native router recognizes the weather routes, preserves #weather and maps mobile Menu selection',()=>{
    const ctx=vm.createContext({
        document:{getElementById:id=>html.includes('id="'+id+'"')?{}:null},
        localStorage:{getItem:()=>null},window:{location:{hash:'#weather'}}
    });
    const blocks=['VIEWS','TAB_VIEWS','MORE_VIEWS'].map(key=>{
        const m=nav.match(new RegExp('var '+key+' = \\[[^\\n]+\\];'));
        assert(m,key);return m[0];
    });
    const aliases=nav.slice(nav.indexOf('var VIEW_ALIASES ='),nav.indexOf('function _viewForNavigationSurface'));
    const slot=nav.slice(nav.indexOf('function _mobileTabSlot('),nav.indexOf('// The tabs a swipe'));
    vm.runInContext(blocks.join('\n')+'\n'+aliases+'\n'+slot,ctx);
    for(const route of routes){
        for(const arr of ['VIEWS','TAB_VIEWS','MORE_VIEWS'])assert(ctx[arr].includes(route));
        assert.equal(ctx._normalizeViewId('#'+route),route);
        assert.equal(ctx._mobileTabSlot(route),'menu');
    }
    assert.equal(ctx._normalizeViewId('#unknown'),null);
});
