const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../static/js/category-parent.js'), 'utf8');

function picker() {
  const element = () => ({value:'',textContent:'',disabled:false,children:[],handlers:{},events:[],dataset:{},
    addEventListener(name, handler) {this.handlers[name]=handler;},
    replaceChildren(...items) {this.children=items;}, append(item) {this.children.push(item);},
    removeAttribute(name) {delete this[name];},
    dispatchEvent(event) {this.events.push(event);}});
  const roots = [
    {id:1,title:'پرطرفدارها',path_label:'پرطرفدارها',children:[
      {id:11,title:'تولد',emoji:'🎂',enabled:1,path_label:'پرطرفدارها / تولد'},
      {id:12,title:'عکس کودک',emoji:'🧸',enabled:1,path_label:'پرطرفدارها / عکس کودک'}]},
    {id:2,title:'سفر',path_label:'سفر',children:[
      {id:21,title:'طبیعت',emoji:'🌳',enabled:1,path_label:'سفر / طبیعت'}]},
    {id:3,title:'هنری',path_label:'هنری',children:[]},
  ];
  const root=element(), child=element(), hidden=element(), summary=element(), level=element(), help=element();
  root.value='1'; child.value='11'; hidden.value='11';
  const panel=Object.assign(element(),{dataset:{parentGroups:JSON.stringify(roots)},querySelector:selector=>({
    '[data-parent-root]':root, '[data-parent-child]':child, '[name="parent_id"]':hidden,
    '[data-parent-selection]':summary, '[data-parent-level]':level, '[data-parent-child-help]':help,
  }[selector])});
  class Event {constructor(type,options) {this.type=type; Object.assign(this,options);}}
  const document = {
    querySelector: selector => selector === '[data-parent-picker]' ? panel : null,
    createElement: element,
  };
  const context = vm.createContext({Event,CustomEvent:Event,document});
  vm.runInContext(source,context);
  return {root,child,hidden,summary,level,help,panel,context,element,
    chooseRoot(value) {root.value=value; root.handlers.change();},
    chooseChild(value) {child.value=value; child.handlers.change();},
    navigate(path) {panel.handlers['category-preview-navigate']({detail:{path}});}};
}

test('editing restores both ancestors; lower dropdown has only direct children',()=>{
  const p=picker();
  assert.deepEqual(p.child.children.map(option=>option.value),['','11','12']);
  assert.equal(p.child.value,'11');
  assert.equal(p.hidden.value,'11');
  assert.equal(p.summary.textContent,'پرطرفدارها / تولد');
  assert.match(p.level.textContent,/۳/);
  assert.equal(p.hidden.events.length,0);
});
test('changing root resets old child and replaces options with the new branch',()=>{
  const p=picker(); p.chooseRoot('2');
  assert.deepEqual(p.child.children.map(option=>option.value),['','21']);
  assert.equal(p.child.value,'');
  assert.equal(p.hidden.value,'2');
  assert.equal(p.summary.textContent,'سفر');
  assert.match(p.level.textContent,/۲/);
  assert.equal(p.child.disabled,false);
  p.chooseRoot('1');
  assert.equal(p.child.value,'');
  assert.equal(p.hidden.value,'1');
});
test('selecting a child submits deepest parent and notifies the live preview',()=>{
  const p=picker(); p.chooseChild('12');
  assert.equal(p.hidden.value,'12');
  assert.equal(p.summary.textContent,'پرطرفدارها / عکس کودک');
  assert.equal(p.hidden.events.length,1);
  assert.equal(p.hidden.events[0].type,'change');
  assert.equal(p.hidden.events[0].bubbles,true);
});
test('clearing root clears and disables descendants, allowing a new root category',()=>{
  const p=picker(); p.chooseRoot('');
  assert.deepEqual(p.child.children.map(option=>option.value),['']);
  assert.equal(p.child.value,'');
  assert.equal(p.child.disabled,true);
  assert.equal(p.hidden.value,'');
  assert.equal(p.summary.textContent,'منوی اصلی');
  assert.match(p.level.textContent,/۱/);
});
test('root without subcategories disables lower dropdown and remains the parent',()=>{
  const p=picker(); p.chooseRoot('3');
  assert.equal(p.child.disabled,true);
  assert.deepEqual(p.child.children.map(option=>option.value),['']);
  assert.equal(p.hidden.value,'3');
  assert.match(p.help.textContent,/زیردسته قابل انتخاب ندارد/);
});

test('preview navigation selects matching root and subcategory across branches',()=>{
  const p=picker(); p.navigate(['1']);
  assert.equal(p.root.value,'1');
  assert.equal(p.child.value,'');
  assert.equal(p.hidden.value,'1');
  p.navigate(['2','21']);
  assert.equal(p.root.value,'2');
  assert.equal(p.child.value,'21');
  assert.equal(p.hidden.value,'21');
  assert.equal(p.summary.textContent,'سفر / طبیعت');
  assert.deepEqual(p.child.children.map(option=>option.value),['','21']);
  assert.equal(p.hidden.events.length,0);
});

test('preview final styles and forbidden destinations use nearest allowed ancestor',()=>{
  const p=picker(); p.navigate(['1','11','111']);
  assert.equal(p.hidden.value,'11');
  p.navigate(['1','999']);
  assert.equal(p.hidden.value,'1');
  p.navigate(['2','21','draft']);
  assert.equal(p.hidden.value,'21');
});

test('preview Back to home or welcome clears both dropdowns without navigation echo',()=>{
  const p=picker(); p.navigate([]);
  assert.equal(p.root.value,'');
  assert.equal(p.child.value,'');
  assert.equal(p.child.disabled,true);
  assert.equal(p.hidden.value,'');
  assert.equal(p.hidden.events.length,0);
});

function previewPage(editing = '') {
  const p=picker();
  const node=p.element;
  const form=node(), preview=node(), grid=node(), message=node(), photo=node(), response=node(), upload=node();
  const fields=Object.fromEntries(['id','title','emoji','response_text','sort_order','image_url','image','enabled','full_width'].map(name=>[name,node()]));
  fields.id.value=editing;
  const prompt=fields.generation_prompt=node(), promptBlock=node(), mainSlot=node(), styleSlot=node();
  const movePrompt=(slot, block) => {
    if (block.parentNode) block.parentNode.replaceChildren();
    slot.replaceChildren(block);
    block.parentNode=slot;
  };
  mainSlot.append=block=>movePrompt(mainSlot,block);
  styleSlot.append=block=>movePrompt(styleSlot,block);
  mainSlot.append(promptBlock);
  Object.assign(fields.title,{value:'عنوان ذخیره‌نشده'});
  Object.assign(fields.response_text,{value:'توضیح ذخیره‌نشده'});
  Object.assign(fields.image,{files:[{name:'unsaved.png'}]});
  fields.enabled.checked=true;
  fields.parent_id=p.hidden;
  form.elements={namedItem:name=>fields[name]};
  form.querySelector=selector=>({'[data-parent-picker]':p.panel,'[data-upload-preview]':upload,
    '[data-category-prompt-slot]':mainSlot,'[data-generation-prompt]':promptBlock}[selector]);
  p.panel.dispatchEvent=event=>p.panel.handlers[event.type](event);
  const catalog=[
    {id:1,parent_id:null,title:'پرطرفدارها'},
    {id:11,parent_id:1,title:'تولد'},
    {id:111,parent_id:11,title:'سبک نهایی',response_text:'توضیحات سبک نهایی'},
    {id:2,parent_id:null,title:'سفر'},
    {id:21,parent_id:2,title:'طبیعت'},
  ].map(item=>Object.assign({emoji:'',enabled:true,full_width:false,sort_order:1},item));
  preview.dataset={categoryCatalog:JSON.stringify(catalog),currentParent:'',rootIntro:'منوی اصلی',welcome:'خوش آمدید',imageTemplate:'/images/__file__'};
  const styleForm=node(), styleTitle=node(), styleSave=node(), styleStatus=node();
  styleForm.dataset={prompts:JSON.stringify({111:'نور نرم\nحفظ چهره'}),saveTemplate:'/admin/categories/0/prompt'};
  styleForm.querySelector=selector=>({'[data-style-prompt-title]':styleTitle,
    '[data-style-prompt-slot]':styleSlot,'[data-style-prompt-save]':styleSave,
    '[data-style-prompt-status]':styleStatus}[selector]);
  p.context.FormData=class extends Map {
    constructor(form) {
      super();
      assert.equal(form,styleForm);
      this.set('generation_prompt',prompt.value);
    }
  };
  const nodes={'[data-category-grid]':grid,'[data-category-response]':response,'[data-category-photo]':photo,
    '[data-category-intro]':message,'[data-category-count]':node(),'[data-category-preview-status]':node(),
    '[data-style-prompt-form]':styleForm};
  preview.querySelector=selector=>nodes[selector];
  p.context.document.querySelector=selector=>({'[data-category-form]':form,'[data-category-catalog]':preview}[selector]||null);
  p.context.document.createDocumentFragment=node;
  const app=fs.readFileSync(path.join(__dirname,'../static/js/app.js'),'utf8');
  vm.runInContext(app.slice(app.indexOf('const categoryForm ='),app.indexOf('const composeForm =')),p.context);
  return Object.assign(p,{form,fields,message,photo,preview,grid,prompt,promptBlock,mainSlot,styleSlot,styleForm,styleTitle,styleStatus,
    click(id) {
      const button={dataset:{categoryId:id},hasAttribute:()=>false};
      grid.handlers.click({target:{closest:()=>button}});
    },
    back() {
      const button=grid.children[0].children.at(-1).children[0];
      button.hasAttribute=name=>name==='data-preview-back';
      grid.handlers.click({target:{closest:()=>button}});
    }});
}

test('real preview clicks sync dropdowns while keeping final style and unsaved fields',()=>{
  const p=previewPage();
  const image=p.fields.image.files[0];
  p.prompt.value='پرامپت ذخیره‌نشده';
  p.click('1');
  assert.equal(p.root.value,'1'); assert.equal(p.child.value,'');
  p.click('11');
  assert.equal(p.child.value,'11');
  assert.equal(p.styleForm.hidden,true);
  assert.equal(p.promptBlock.hidden,false);
  assert.equal(p.mainSlot.children[0],p.promptBlock);
  p.click('111');
  assert.equal(p.hidden.value,'11');
  assert.match(p.message.textContent,/توضیحات سبک نهایی/);
  assert.equal(p.fields.title.value,'عنوان ذخیره‌نشده');
  assert.equal(p.fields.response_text.value,'توضیح ذخیره‌نشده');
  assert.equal(p.fields.image.files[0],image);
  assert.equal(p.styleForm.hidden,false);
  assert.equal(p.styleTitle.textContent,'پرامپت سبک نهایی');
  assert.equal(p.prompt.value,'نور نرم\nحفظ چهره');
  assert.equal(p.styleSlot.children[0],p.promptBlock);
  assert.equal(p.mainSlot.children.length,0);
  const otherFields=new Map();
  p.form.handlers.formdata({formData:otherFields});
  assert.equal(otherFields.get('generation_prompt'),'پرامپت ذخیره‌نشده');
  p.back();
  assert.equal(p.styleForm.hidden,true);
  assert.equal(p.prompt.value,'پرامپت ذخیره‌نشده');
  p.click('2');
  assert.equal(p.root.value,'2'); assert.equal(p.child.value,'');
  assert.equal(p.promptBlock.hidden,false);
  p.click('21');
  assert.equal(p.styleForm.hidden,false);
  assert.equal(p.styleTitle.textContent,'پرامپت طبیعت');
});

test('style prompt saves through the shared field and reloads its new value',async()=>{
  const p=previewPage();
  p.click('111');
  p.prompt.value='پرامپت تازه';
  p.context.fetch=async (url, options)=>{
    assert.equal(url,'/admin/categories/111/prompt');
    assert.equal(options.body.get('generation_prompt'),'پرامپت تازه');
    assert.equal(options.body.get('previous'),'نور نرم\nحفظ چهره');
    return {ok:true,json:async()=>({ok:true,prompt:'پرامپت تازه'})};
  };
  await p.styleForm.handlers.submit({preventDefault() {}});
  assert.equal(p.styleStatus.textContent,'پرامپت ذخیره شد.');
  p.back(); p.click('111');
  assert.equal(p.prompt.value,'پرامپت تازه');
});

test('previewing the style already open for editing keeps only the main form field',()=>{
  const p=previewPage('111');
  p.prompt.value='پرامپت در حال ویرایش';
  p.click('111');
  assert.equal(p.styleForm.hidden,true);
  assert.equal(p.mainSlot.children[0],p.promptBlock);
  assert.equal(p.prompt.value,'پرامپت در حال ویرایش');
});

test('real preview Back traverses parents then welcome while synchronizing dropdowns',()=>{
  const p=previewPage(); p.click('1'); p.click('11'); p.click('111');
  p.back(); assert.equal(p.hidden.value,'11');
  p.back(); assert.equal(p.hidden.value,'1'); assert.equal(p.child.value,'');
  p.back(); assert.equal(p.hidden.value,''); assert.equal(p.root.value,'');
  assert.equal(p.message.textContent,'منوی اصلی');
  p.back(); assert.equal(p.hidden.value,'');
  assert.equal(p.message.textContent,'خوش آمدید');
});

test('menu collage preview opens its existing menu above final choices without changing new item fields',()=>{
  const p=previewPage(); p.click('1'); p.click('11'); p.click('111');
  p.preview.handlers['category-menu-image-preview']({detail:{id:11,src:'data:image/jpeg;base64,preview',activate:true}});
  assert.equal(p.photo.src,'data:image/jpeg;base64,preview');
  assert.equal(p.photo.hidden,false);
  assert.match(p.message.textContent,/تولد/);
  const buttons=p.grid.children[0].children.flatMap(row=>row.children);
  assert.ok(buttons.some(button=>button.dataset.categoryId==='111'));
  assert.equal(p.fields.title.value,'عنوان ذخیره‌نشده');
  assert.equal(p.fields.response_text.value,'توضیح ذخیره‌نشده');
  p.preview.handlers['category-menu-image-saved']({detail:{id:11,image_file:'saved.jpg',image_url:''}});
  assert.equal(p.photo.src,'/images/saved.jpg');
  p.preview.handlers['category-menu-image-saved']({detail:{id:11,image_file:'',image_url:''}});
  assert.equal(p.photo.hidden,true);
});
