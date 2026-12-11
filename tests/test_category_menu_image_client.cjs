const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../static/js/category-menu-image.js'),'utf8');

function uploader() {
  const element=()=>({value:'',textContent:'',hidden:false,disabled:false,handlers:{},
    attributes:{},setAttribute(name,value){this.attributes[name]=value;},
    addEventListener(name,handler){this.handlers[name]=handler;}});
  const image=element(), target=element(), parent=element(), save=element(), remove=element(), status=element(), filename=element(), label=element();
  parent.value='11'; image.files=[];
  const form=element(), editor=element(), picker=element(), preview=element();
  const pasteArea=element();
  form.contains=()=>false;
  // Real form.action is masked by the two buttons named action.
  form.action={toString:()=> '[object RadioNodeList]'};
  form.getAttribute=name=>name==='action'?'/admin/categories/menu-image':null;
  form.elements={namedItem:name=>({image,category_id:target}[name])};
  form.querySelector=selector=>({'[data-menu-image-save]':save,'[data-menu-image-remove]':remove,
    '[data-menu-image-status]':status,'[data-menu-image-filename]':filename,'[data-menu-image-path]':label,
    '[data-menu-image-paste]':pasteArea}[selector]);
  editor.elements={namedItem:()=>parent}; editor.querySelector=()=>picker;
  preview.dataset={categoryCatalog:JSON.stringify([
    {id:1,parent_id:null,title:'اصلی'},
    {id:11,parent_id:1,title:'تولد',image_file:'old.jpg',image_url:''},
    {id:21,parent_id:1,title:'سفر',image_file:'',image_url:''}])};
  const events=[],readers=[],requests=[];
  preview.dispatchEvent=event=>events.push(event);
  class CustomEvent {constructor(type,options){this.type=type;this.detail=options.detail;}}
  class FileReader {
    constructor(){this.handlers={};readers.push(this);}
    addEventListener(name,handler){this.handlers[name]=handler;}
    readAsDataURL(file){this.file=file;}
  }
  class FormData {
    constructor(){this.fields=new Map([['csrf_token','test-csrf']]);this.filenames=new Map();}
    set(key,value,filename){this.fields.set(key,value);this.filenames.set(key,filename);} delete(key){this.fields.delete(key);} get(key){return this.fields.get(key);}
  }
  const fetch=(url,options)=>new Promise(resolve=>requests.push({url,options,resolve}));
  const document={handlers:{},addEventListener(name,handler){this.handlers[name]=handler;},
    querySelector:selector=>({'[data-menu-image-form]':form,'[data-category-form]':editor,'[data-category-catalog]':preview}[selector])};
  vm.runInNewContext(source,{document,CustomEvent,FileReader,FormData,fetch});
  return {image,target,save,remove,status,filename,label,events,readers,requests,pasteArea,
    choose(file={name:'collage.png',type:'image/png',size:100}){image.files=[file];image.handlers.change();return file;},
    loaded(index=readers.length-1){readers[index].result='data:image/png;base64,preview';readers[index].handlers.load();},
    navigate(id){parent.value=id;picker.handlers['category-preview-navigate']();},
    submit(action='save'){return form.handlers.submit({preventDefault(){},submitter:{value:action}});},
    paste(clipboardData,target={}){
      const event={clipboardData,target,defaultPrevented:false,preventDefault(){this.defaultPrevented=true;}};
      document.handlers.paste(event);return event;
    },
    reply(index,result,ok=true){requests[index].resolve({ok,headers:{get:()=> 'application/json'},json:async()=>result});},
    replyHtml(index,status,url='',redirected=false){requests[index].resolve({ok:status<400,status,url,redirected,headers:{get:()=> 'text/html'}});}};
}

test('collage saves to selected menu without a new category title',async()=>{
  const p=uploader(),file=p.choose(); p.loaded();
  const event=p.events.at(-1);
  assert.equal(event.type,'category-menu-image-preview');
  assert.equal(event.detail.id,'11'); assert.equal(event.detail.activate,true);
  assert.equal(p.save.disabled,false);
  const sending=p.submit();
  assert.equal(p.requests[0].url,'/admin/categories/menu-image');
  assert.equal(p.requests[0].options.body.get('category_id'),'11');
  assert.equal(p.requests[0].options.body.get('image'),file);
  assert.equal(p.requests[0].options.body.get('csrf_token'),'test-csrf');
  assert.equal(p.image.disabled,true);
  p.reply(0,{ok:true,category:{id:11,image_file:'new.jpg',image_url:''}}); await sending;
  assert.equal(p.events.at(-1).type,'category-menu-image-saved');
  assert.equal(p.save.disabled,true); assert.match(p.status.textContent,/ذخیره شد/);
});
test('navigation while reading preserves per-menu file and never opens a different menu',()=>{
  const p=uploader(); p.choose(); p.navigate('21'); p.loaded();
  assert.equal(p.events.at(-1).detail.id,'11');
  assert.equal(p.events.at(-1).detail.activate,false);
  assert.equal(p.save.disabled,true);
  p.navigate('11'); assert.equal(p.filename.textContent,'collage.png'); assert.equal(p.save.disabled,false);
});
test('navigation during save keeps captured target and does not change current menu',async()=>{
  const p=uploader(); p.choose(); p.loaded(); const sending=p.submit(); p.navigate('21');
  p.reply(0,{ok:true,category:{id:11,image_file:'new.jpg',image_url:''}}); await sending;
  assert.equal(p.target.value,'21');
  assert.equal(p.events.at(-1).detail.id,11);
  assert.equal(p.status.textContent,''); assert.equal(p.save.disabled,true);
});
test('invalid and oversized files cannot be submitted',async()=>{
  const p=uploader();
  p.choose({name:'bad.svg',type:'image/svg+xml',size:10});
  assert.equal(p.readers.length,0); assert.equal(p.save.disabled,true);
  p.choose({name:'big.png',type:'image/png',size:6*1024*1024});
  assert.equal(p.readers.length,0); await p.submit(); assert.equal(p.requests.length,0);
});
test('failed save retains draft for retry',async()=>{
  const p=uploader(); p.choose(); p.loaded(); const sending=p.submit();
  p.reply(0,{ok:false,message:'تصویر نامعتبر است'},false); await sending;
  assert.equal(p.save.disabled,false); assert.equal(p.filename.textContent,'collage.png');
  assert.equal(p.status.textContent,'تصویر نامعتبر است');
});
test('remove updates only selected menu and invalidates pending file reads',async()=>{
  const p=uploader(); p.choose(); const sending=p.submit('remove');
  assert.equal(p.requests[0].options.body.get('action'),'remove');
  assert.equal(p.requests[0].options.body.get('image'),undefined);
  p.reply(0,{ok:true,category:{id:11,image_file:'',image_url:''}}); await sending;
  p.loaded(); assert.equal(p.events.at(-1).type,'category-menu-image-saved');
  assert.equal(p.remove.hidden,true); assert.equal(p.save.disabled,true);
});

test('clipboard image attaches and saves directly without choosing a file',async()=>{
  const p=uploader();
  const image={name:'image.png',type:'image/png',size:150};
  const event=p.paste({items:[{kind:'string',type:'text/plain'}, {kind:'file',type:'image/png',getAsFile:()=>image}]});
  assert.equal(event.defaultPrevented,true);
  assert.equal(p.image.files.length,0);
  p.loaded();
  assert.equal(p.save.disabled,false);
  assert.equal(p.filename.textContent,'image.png');
  assert.equal(p.events.at(-1).detail.activate,true);
  const sending=p.submit();
  assert.equal(p.requests[0].options.body.get('image'),image);
  p.reply(0,{ok:true,category:{id:11,image_file:'pasted.jpg',image_url:''}});await sending;
  assert.equal(p.events.at(-1).detail.image_file,'pasted.jpg');
});

test('clipboard files fallback supports nameless images with an upload filename',async()=>{
  const p=uploader(),image={type:'image/png',size:150};
  p.paste({files:[image]});p.loaded();
  assert.equal(p.filename.textContent,'clipboard-image.png');
  const sending=p.submit();
  assert.equal(p.requests[0].options.body.filenames.get('image'),'clipboard-image.png');
  p.reply(0,{ok:true,category:{id:11,image_file:'pasted.jpg',image_url:''}});await sending;
});

test('text pasting is untouched, including text editor fields with mixed clipboard data',()=>{
  const p=uploader();
  assert.equal(p.paste({items:[{kind:'string',type:'text/plain'}]}).defaultPrevented,false);
  const image={name:'image.png',type:'image/png',size:150};
  const event=p.paste({files:[image]}, {closest:()=>({tagName:'TEXTAREA'})});
  assert.equal(event.defaultPrevented,false);
  assert.equal(p.readers.length,0);
});

test('pasted images obey the same size and format validation',()=>{
  const p=uploader();
  for (const file of [{type:'image/png',size:6*1024*1024},{type:'image/gif',size:100}]) {
    assert.equal(p.paste({files:[file]}).defaultPrevented,true);
    assert.equal(p.readers.length,0);
    assert.equal(p.save.disabled,true);
  }
});

test('pasting while saving or without a selected menu cannot attach to the wrong target',async()=>{
  const p=uploader(),image={type:'image/png',size:100};
  p.navigate('');
  assert.equal(p.pasteArea.attributes['aria-disabled'],'true');
  assert.equal(p.paste({files:[image]}).defaultPrevented,false);
  assert.equal(p.readers.length,0);
  p.navigate('11');p.choose();p.loaded();const sending=p.submit();
  assert.equal(p.paste({files:[image]}).defaultPrevented,false);
  assert.equal(p.readers.length,1);
  p.reply(0,{ok:true,category:{id:11,image_file:'saved.jpg',image_url:''}});await sending;
});

test('HTML server errors report save failure without falsely asking for login',async()=>{
  for (const code of [400,404,405,413,500]) {
    const p=uploader();p.choose();p.loaded();const sending=p.submit();
    p.replyHtml(0,code);await sending;
    assert.doesNotMatch(p.status.textContent,/وارد پنل شوید/);
    assert.equal(p.save.disabled,false);
    assert.equal(p.filename.textContent,'collage.png');
    assert.notEqual(p.events.at(-1).type,'category-menu-image-saved');
  }
});

test('actual login redirect reports session expiry and keeps the image draft',async()=>{
  const p=uploader();p.choose();p.loaded();const sending=p.submit();
  p.replyHtml(0,200,'http://127.0.0.1:5050/admin/login',true);await sending;
  assert.match(p.status.textContent,/نشست شما پایان یافته/);
  assert.equal(p.save.disabled,false);
});
