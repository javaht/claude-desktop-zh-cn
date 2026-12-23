// 自动生成，请勿手改：由 scripts/build_dynamic_layer.py 根据 resources/frontend-runtime-zh.json 的 dynamicMessages 生成。

;(function(){
if(typeof document==="undefined"||!document.documentElement)return;
var g=globalThis;
if(g.__claudeZhDynamicLayer)return;
g.__claudeZhDynamicLayer=1;
var L="上下文視窗";
var M={"Auto mode's built-in safety check ends by February 16, 2027. After that, the server's check will judge each action that needs a check. To avoid that check for most actions, use Manual or Accept edits mode. If that check isn't available here, actions that need a check ask you first or don't run. This guide says how to find out why. If an administrator manages Claude for you, share it with them:": "自動模式的內置安全檢查將於2027年2月16日結束。此後，伺服器端檢查將判斷每個需要檢查的操作。若要對大多數操作避開這項檢查，請使用手動或接受編輯模式。如果此處無法進行這項檢查，需要檢查的操作會先詢問你，否則不會執行。本指南說明了如何查明原因。如果由管理員為你管理 Claude，請將本指南分享給他們："};
var R={},K;
for(K in M)if(Object.prototype.hasOwnProperty.call(M,K))R[M[K]]=K;
var EN=/(\d+(?:\.\d+)?\s*[KMG])\s+context window/i;
var ZH=/(\d+(?:\.\d+)?\s*[KMG])\s+(?:上下文窗口|上下文視窗)/;
var ML={};
var initialZh=null;
function isClaudeId(id){
  return /^claude-/i.test(id)||/^(?:honly-)?[a-z]+-v\d+/i.test(id);
}
function collectModelLabels(state){
  var b=state&&state.bootstrapBundle,cfg=b&&b.modelSelectorConfig;
  if(!Array.isArray(cfg))return false;
  var base={},i,j,models,m,id,name;
  for(i=0;i<cfg.length;i++){
    models=cfg[i]&&cfg[i].models;
    if(!Array.isArray(models))continue;
    for(j=0;j<models.length;j++){
      m=models[j];
      if(!m||typeof m.id!=="string"||typeof m.name!=="string")continue;
      id=m.id.replace(/\[1m\]$/i,"");
      name=m.name.trim();
      if(!id||!name||name===id||isClaudeId(id))continue;
      if(!has(base,id))base[id]=name;
    }
  }
  var next={},k,nk;
  for(k in base)if(has(base,k)){
    next[k]=base[k];
    nk=k+"[1m]";
    next[nk]=/1M$/.test(base[k])?base[k]:base[k]+" 1M";
  }
  ML=next;
  return true;
}
var mlBound=false;
function initModelLabels(){
  if(mlBound)return;
  try{
    var api=g["claude.settings"]&&g["claude.settings"].Custom3pSetup;
    var store=api&&api.bootstrapStateStore;
    if(!store)return;
    mlBound=true;
    var onUpdate=function(state){if(collectModelLabels(state)&&typeof rescan==="function")rescan()};
    if(store.onStateChange)try{store.onStateChange(onUpdate)}catch(e){}
    var hadSync=false;
    if(store.getStateSync)try{hadSync=collectModelLabels(store.getStateSync())}catch(e){}
    if(store.getState&&store.getState().then)store.getState().then(function(s){
      if(collectModelLabels(s)&&!hadSync&&typeof rescan==="function")rescan();
    },function(){});
  }catch(e){}
}
function isZh(){
  try{var s=localStorage.getItem("spa:locale");if(s)return /^zh/i.test(s)}catch(e){}
  var l=document.documentElement.lang;
  if(l)return /^zh/i.test(l);
  return initialZh===true;
}
function norm(t){return t.replace(/[\u2018\u2019]/g,"'").replace(/\u00a0/g," ")}
function has(o,k){return Object.prototype.hasOwnProperty.call(o,k)}
function skip(el){
  if(!el)return false;
  if(el.isContentEditable)return true;
  if(!el.closest)return false;
  return !!el.closest('textarea,input,script,style,noscript,pre,code,[data-testid*="message"],[data-testid*="conversation"]');
}
function one(n){
  if(!n||n.nodeType!==3||!n.nodeValue)return;
  var s=n.nodeValue,t=s.trim();
  if(!t)return;
  var r;
  if(has(ML,t)){r=ML[t];}
  else if(isZh()){
    if(t.toLowerCase().indexOf("context window")>=0&&EN.test(t)){r=t.replace(EN,"$1 "+L);}
    else{var k=norm(t);if(has(M,k))r=M[k];}
  }else{
    if((t.indexOf("上下文窗口")>=0||t.indexOf("上下文視窗")>=0)&&ZH.test(t)){r=t.replace(ZH,"$1 context window");}
    else if(has(R,t)){r=R[t];}
  }
  if(r===undefined||r===t)return;
  var i=s.indexOf(t);
  if(i>=0)n.nodeValue=s.slice(0,i)+r+s.slice(i+t.length);
}
function walk(root){
  if(!root)return;
  if(root.nodeType===3){if(!skip(root.parentElement))one(root);return}
  if(root.nodeType!==1||skip(root))return;
  var w=document.createTreeWalker(root,NodeFilter.SHOW_TEXT,null,false),n;
  while((n=w.nextNode())){if(!skip(n.parentElement))one(n)}
}
function rescan(){walk(document.body||document.documentElement)}
new MutationObserver(function(ms){
  for(var i=0;i<ms.length;i++){
    var m=ms[i];
    if(m.type==="characterData"){if(!skip(m.target.parentElement))one(m.target)}
    else{for(var j=0;j<m.addedNodes.length;j++){var n=m.addedNodes[j];if(n.nodeType===1||n.nodeType===3)walk(n)}}
  }
}).observe(document.documentElement,{subtree:true,childList:true,characterData:true});
new MutationObserver(rescan).observe(document.documentElement,{attributes:true,attributeFilter:["lang"]});
window.addEventListener("storage",function(e){if(!e.key||e.key==="spa:locale")rescan()});
var api=g["claude.hybrid"]&&g["claude.hybrid"].DesktopIntl;
function boot(){initModelLabels();rescan()}
if(api&&api.getInitialLocale){
  try{api.getInitialLocale().then(function(r){
    var l=r&&(r.locale||r.language);
    if(l)initialZh=/^zh/i.test(String(l));
    boot();
  },boot)}catch(e){boot()}
}else boot();
})();
