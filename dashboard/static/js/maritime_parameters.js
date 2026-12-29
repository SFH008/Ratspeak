// Version 1 stable client-side product registry, mirrored by weather_parameters.py.
(function(root,factory){
    if(typeof module==='object'&&module.exports)module.exports=factory();
    else root.RS.maritimeParameters=factory();
})(typeof window!=='undefined'?window:globalThis,function(){
    'use strict';
    const registry=Object.freeze({
        wind:{label:'Wind (10 m)',unit:'m/s',fields:[['10u','heightAboveGround',10],['10v','heightAboveGround',10]],default:true},
        pressure:{label:'Mean sea-level pressure',unit:'Pa',fields:[['prmsl','meanSea',0]],default:true},
        gust_10m_1h_max:{label:'Wind gust (10 m, preceding 1 h maximum)',unit:'m/s',fields:[['max_i10fg','heightAboveGround',10]],default:false},
        gust_instant:{label:'Wind gust (instantaneous, surface)',unit:'m/s',fields:[['gust','surface',0]],default:false},
        cape_surface:{label:'CAPE (surface-based)',unit:'J/kg',fields:[['cape','surface',0]],default:false},
        cape_mean_layer:{label:'CAPE (mean layer)',unit:'J/kg',fields:[['CAPE_ML','unknown',0]],default:false},
        air_temperature_2m:{label:'Air temperature (2 m)',unit:'K',fields:[['2t','heightAboveGround',2]],default:false},
        wave_height_significant:{label:'Significant combined wave height',unit:'m',fields:[['swh','surface',1]],default:false},
        wave_primary_mean_period:{label:'Primary wave mean period',unit:'s',fields:[['perpw','surface',1]],default:false},
        wave_primary_direction:{label:'Primary wave direction',unit:'° true',fields:[['dirpw','surface',1]],default:false},
        wind_wave_height:{label:'Wind-wave height',unit:'m',fields:[['shww','surface',1]],default:false},
        wind_wave_mean_period:{label:'Wind-wave mean period',unit:'s',fields:[['mpww','surface',1]],default:false},
        wind_wave_direction:{label:'Wind-wave direction',unit:'° true',fields:[['wvdir','surface',1]],default:false},
        swell_1_height:{label:'First swell partition height',unit:'m',fields:[['shts','orderedSequenceData',1]],default:false},
        swell_1_mean_period:{label:'First swell partition mean period',unit:'s',fields:[['mpts','orderedSequenceData',1]],default:false},
        swell_1_direction:{label:'First swell partition direction',unit:'° true',fields:[['swdir','orderedSequenceData',1]],default:false},
        wave_energy_period:{label:'Wave energy period (Tm-10)',unit:'s',fields:[['mwp','meanSea',0]],default:false},
        wave_mean_direction:{label:'Mean wave direction',unit:'° true',fields:[['mwd','meanSea',0]],default:false},
        wind_wave_peak_period:{label:'Wind-wave peak period',unit:'s',fields:[['pp1dw','meanSea',0]],default:false},
        swell_total_height:{label:'Total swell height',unit:'m',fields:[['shts','meanSea',0]],default:false},
        swell_total_mean_period:{label:'Total swell mean period',unit:'s',fields:[['mpts','meanSea',0]],default:false},
        swell_total_peak_period:{label:'Total swell peak period',unit:'s',fields:[['pp1ds','meanSea',0]],default:false},
        swell_total_direction:{label:'Total swell direction',unit:'° true',fields:[['swdir','meanSea',0]],default:false},
        wave_mean_period:{label:'Combined wave mean period',unit:'s',fields:[['mwp','meanSea',0]],default:false},
        wave_peak_period:{label:'Combined wave peak period',unit:'s',fields:[['pp1d','meanSea',0]],default:false}
    });
    const ids=Object.keys(registry);
    const fields=Object.fromEntries(ids.map(p=>[p,registry[p].fields]));
    const label=p=>Object.hasOwn(registry,p)?registry[p].label:p;
    const dwdFields={
        wave_height_significant:[['swh','meanSea',0]],
        wind_wave_height:[['shww','meanSea',0]],
        wind_wave_mean_period:[['mpww','meanSea',0]],
        wind_wave_direction:[['wvdir','meanSea',0]]
    };
    const mfwamModels=['MFWAM-GLOB01','MFWAM-FRANCE'];
    const mfwamIds=['wave_height_significant','wave_mean_direction','wind_wave_height','wind_wave_mean_period',
        'wind_wave_direction','swell_total_height','swell_total_mean_period','swell_total_direction','wave_mean_period','wave_peak_period'];
    const fieldsForModel=model=>{
        const name=String(model).trim().toUpperCase();
        if(mfwamModels.includes(name))return Object.fromEntries(mfwamIds.map(p=>[p,dwdFields[p]||fields[p]]));
        const {wave_mean_period:unused,...withoutMean}=fields;
        return ['GWAM','EWAM'].includes(name)?{...withoutMean,...dwdFields}:withoutMean;
    };
    // Library labels can recognise native fields even without provider info.
    const fieldLabel=(f,model)=>{
        const mapped=fieldsForModel(model);
        const match=ids.find(p=>p!=='wind'&&Object.hasOwn(mapped,p)&&[...mapped[p],...(!model?(dwdFields[p]||[]):[])].some(v=>JSON.stringify(v)===JSON.stringify(f)));
        return match?label(match):null;
    };
    const fieldCount=params=>params.reduce((n,p)=>n+(fields[p]?.length||0),0);
    function mount(doc,container){
        if(!container)return;
        for(const id of ids){
            const item=registry[id],row=doc.createElement('label'),input=doc.createElement('input');
            row.id='mw-parameter-row-'+id;
            input.type='checkbox';input.id='mw-'+id;input.checked=item.default;
            row.append(input,doc.createTextNode(' '+item.label+(item.default?'':' · '+item.unit)));
            const hint=doc.createElement('span');hint.id='mw-parameter-hint-'+id;hint.className='mw-note';
            row.append(hint);container.append(row);
        }
    }
    return Object.freeze({version:1,registry,ids,fields,fieldsForModel,label,fieldLabel,fieldCount,mount});
});
