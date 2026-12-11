const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../static/js/category-delete.js'),'utf8');
function deletion(editingId='') {
  const element=()=>({value:'',textContent:'',disabled:false,handlers:{},attributes:{},
    addEventListener(name,fn){this.handlers[name]=fn;},setAttribute(name,value){this.attributes[name]=value;}});
  const form=element(),editor=element(),picker=element(),button=element(),target=element(),help=element();
  const parent=element(),id=element();parent.value='11';id.value=editingId;
  const catalog=[{id:1,parent_id:null,title:'اصلی',emoji:''},{id:11,parent_id:1,title:'تولد',emoji:'🎂'},
    {id:111,parent_id:11,title:'سبک نهایی',emoji:'✨'},{id:2,parent_id:null,title:'دسته خالی',emoji:''}];
  form.dataset={deleteUrl:'/admin/categories/0/delete'};
  editor.elements={namedItem:name=>({parent_id:parent,id}[name])};editor.querySelector=()=>picker;
  picker.querySelector=selector=>({'[data-category-delete-button]':button,'[data-category-delete-target]':target,'[data-category-delete-help]':help}[selector]);
  let answer=true;const confirmations=[];
  const document={querySelector:selector=>({'[data-category-delete-form]':form,'[data-category-form]':editor,
    '[data-category-catalog]':{dataset:{categoryCatalog:JSON.stringify(catalog)}}}[selector])};
  vm.runInNewContext(source,{document,window:{confirm:message=>{confirmations.push(message);return answer;}}});
  return {form,button,target,help,confirmations,
    navigate(path){picker.handlers['category-preview-navigate']({detail:{path}});},
    chooseParent(value){parent.value=value;editor.handlers.change({target:{name:'parent_id',value}});},
    submit(confirm=true){answer=confirm;let prevented=false;form.handlers.submit({preventDefault(){prevented=true;}});return prevented;}};
}
test('selected parent with children is protected with explanation',()=>{
  const p=deletion();assert.equal(p.button.disabled,true);assert.match(p.help.textContent,/زیرمجموعه دارد/);
  assert.equal(p.submit(),true);assert.equal(p.confirmations.length,0);
});
test('preview final button targets the leaf, not its parent dropdown',()=>{
  const p=deletion();p.navigate(['1','11','111']);
  assert.equal(p.button.disabled,false);assert.match(p.button.textContent,/سبک نهایی/);
  assert.equal(p.form.attributes.action,'/admin/categories/111/delete');
  assert.equal(p.submit(false),true);assert.equal(p.submit(true),false);
  assert.match(p.confirmations[0],/سبک نهایی/);
});
test('changing dropdown selects the exact category to delete',()=>{
  const p=deletion();p.chooseParent('2');
  assert.equal(p.button.disabled,false);assert.equal(p.form.attributes.action,'/admin/categories/2/delete');
  assert.match(p.target.textContent,/دسته خالی/);
});
test('Back and unsaved preview buttons cannot delete another saved item',()=>{
  const p=deletion();p.navigate(['1','11','111']);p.navigate(['1','11']);
  assert.equal(p.form.attributes.action,'/admin/categories/11/delete');assert.equal(p.button.disabled,true);
  p.navigate([]);assert.equal(p.button.disabled,true);assert.equal(p.form.attributes.action,'/admin/categories/0/delete');
  p.navigate(['1','11','draft']);assert.equal(p.button.disabled,true);assert.equal(p.submit(),true);
});
test('opening an existing item for editing initially targets that item',()=>{
  const p=deletion('111');assert.equal(p.form.attributes.action,'/admin/categories/111/delete');
  assert.equal(p.button.disabled,false);assert.match(p.button.textContent,/سبک نهایی/);
});
