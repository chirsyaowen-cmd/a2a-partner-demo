'use strict';
const el=id=>document.getElementById(id);
const desktopHover=matchMedia('(min-width:761px) and (any-hover:hover)');
const dock=el('nav-dock');
let hideNavTimer;
let notificationNavOpen=false;
let announcedRoomNotice='';
function setRoomUnread(view,count,latest=''){
 const badge=el(view+'-unread');
 badge.hidden=!count;
 badge.textContent=count;
 badge.setAttribute('aria-label',count+' 条未读');
 return count ? view+':'+latest : '';
}
function announceRoomNotice(key){
 if(document.hidden)return;
 if(key && key!==announcedRoomNotice){
  setNav(true);
  notificationNavOpen=true;
 }
 announcedRoomNotice=key;
}
function setNav(open, returnFocus=false){
 clearTimeout(hideNavTimer);
 if(!open)notificationNavOpen=false;
 if(returnFocus && el('sidebar').contains(document.activeElement)){
  const trigger=el('nav-handle').getClientRects().length ? el('nav-handle') : el('list-button');
  trigger.focus({preventScroll:true});
 }
 el('app').classList.toggle('nav-open',open);
 el('sidebar').inert=!open;
 for(const id of ['nav-handle','list-button'])el(id).setAttribute('aria-expanded',String(open));
}
dock.addEventListener('pointerenter',e=>{
 if(desktopHover.matches && e.pointerType==='mouse')setNav(true);
});
dock.addEventListener('pointerleave',e=>{
 if(!notificationNavOpen && desktopHover.matches && e.pointerType==='mouse' && !el('sidebar').matches(':focus-within')){
  hideNavTimer=setTimeout(()=>setNav(false),180);
 }
});
dock.addEventListener('focusout',e=>{
 if(e.relatedTarget && !dock.contains(e.relatedTarget))setNav(false);
});
function openFromButton(event){
 setNav(true);
 if(event.currentTarget===el('nav-handle') && desktopHover.matches && event.detail>0)return;
 el('sidebar').querySelector('[aria-current="true"]')?.focus({preventScroll:true});
}
el('nav-handle').onclick=openFromButton;
el('list-button').onclick=openFromButton;
el('shade').onclick=()=>setNav(false,true);
document.addEventListener('pointerdown',e=>{
 if(!dock.contains(e.target) && !el('list-button').contains(e.target) && el('app').classList.contains('nav-open'))setNav(false,true);
});
document.addEventListener('keydown',e=>{
 if(e.key==='Escape' && el('app').classList.contains('nav-open'))setNav(false,true);
});
desktopHover.addEventListener('change',()=>{if(!notificationNavOpen)setNav(false,true);});
