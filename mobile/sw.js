'use strict';
// Only the public app shell is available offline. API responses and media bypass this cache.
const cacheName='muse-mobile-shell-2';
const shell=['/mobile/','/mobile/app.css','/mobile/app.js','/mobile/mark.svg','/mobile/motion.svg',
  '/mobile/manifest.webmanifest','/mobile/icon-180.png','/mobile/icon-192.png','/mobile/icon-512.png'];
self.addEventListener('install',event=>event.waitUntil((async()=>{
  try {const c=await caches.open(cacheName);await c.addAll(shell);}catch{}
  await self.skipWaiting();
})()));
self.addEventListener('activate',event=>event.waitUntil((async()=>{
  for(const key of await caches.keys())if(key.startsWith('muse-mobile-shell-')&&key!==cacheName)await caches.delete(key);
  await self.clients.claim();
})()));
self.addEventListener('fetch',event=>{
  const req=event.request,u=new URL(req.url);
  if(req.method!=='GET'||u.origin!==self.location.origin||u.search||!shell.includes(u.pathname))return;
  event.respondWith((async()=>{
    try {return await fetch(req);}
    catch {return (await caches.match(req,{cacheName}))||Response.error();}
  })());
});
self.addEventListener('push',event=>{
  let msg={};
  try {msg=event.data.json()||{};}catch{}
  event.waitUntil(self.registration.showNotification(String(msg.title||'MUSE VIDEO').slice(0,80),{
    body:String(msg.body||'工作台有需要處理的項目。').slice(0,200),icon:'/mobile/icon-192.png'
  }));
});
self.addEventListener('notificationclick',event=>{
  event.notification.close();
  event.waitUntil((async()=>{
    const list=await self.clients.matchAll({type:'window',includeUncontrolled:true});
    for(const tab of list)if(new URL(tab.url).pathname.startsWith('/mobile/'))return tab.focus();
    return self.clients.openWindow('/mobile/');
  })());
});
