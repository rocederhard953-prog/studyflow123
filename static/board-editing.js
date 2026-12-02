/* Geometry and object editing; legacy marker strokes remain readable. */
const BoardGeometry=(()=>{
 const box=points=>{let x=Infinity,y=Infinity,r=-Infinity,b=-Infinity;for(const p of points){x=Math.min(x,p[0]);y=Math.min(y,p[1]);r=Math.max(r,p[0]);b=Math.max(b,p[1]);}return {x,y,w:Math.max(1,r-x),h:Math.max(1,b-y)};};
 const inside=(p,b,pad=0)=>p[0]>=b.x-pad&&p[1]>=b.y-pad&&p[0]<=b.x+b.w+pad&&p[1]<=b.y+b.h+pad;
 const contains=(a,b)=>a.x<=b.x&&a.y<=b.y&&a.x+a.w>=b.x+b.w&&a.y+a.h>=b.y+b.h;
 const intersects=(a,b)=>a.x<=b.x+b.w&&a.x+a.w>=b.x&&a.y<=b.y+b.h&&a.y+a.h>=b.y;
 const distance=(p,a,b)=>{const dx=b[0]-a[0],dy=b[1]-a[1],l=dx*dx+dy*dy,t=l?Math.max(0,Math.min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/l)):0;return Math.hypot(p[0]-a[0]-t*dx,p[1]-a[1]-t*dy);};
 const cross=(a,b,c)=>(b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0]);
 function segmentDistance(a,b,c,d){const ab1=cross(a,b,c),ab2=cross(a,b,d),cd1=cross(c,d,a),cd2=cross(c,d,b);if(ab1*ab2<0&&cd1*cd2<0)return 0;return Math.min(distance(a,c,d),distance(b,c,d),distance(c,a,b),distance(d,a,b));}
 function sweep(stroke,a,b,radius,paths){const bounds=box(stroke.points),pad=radius+stroke.width/2,area={x:Math.min(a[0],b[0])-pad,y:Math.min(a[1],b[1])-pad,w:Math.abs(a[0]-b[0])+pad*2,h:Math.abs(a[1]-b[1])+pad*2};if(!intersects(bounds,area)||stroke.tool==='eraser')return false;for(const line of paths||[stroke.tool==='line'?[stroke.points[0],stroke.points.at(-1)]:stroke.points]){if(line.length===1&&distance(line[0],a,b)<=pad)return true;for(let i=1;i<line.length;i++)if(segmentDistance(a,b,line[i-1],line[i])<=pad)return true;}return false;}
 return {box,inside,contains,intersects,distance,segmentDistance,sweep};
})();
if(typeof module==='object'&&module.exports)module.exports=BoardGeometry;

function wbClearSelection(){wb.selection={strokes:[],images:[]};wb.selected=null;wb.marquee=null;}
function wbSelectionBounds(selection=wb.selection,document=wb){const points=[];for(const i of selection?.strokes||[])if(document.strokes[i])points.push(...document.strokes[i].points);for(const i of selection?.images||[]){const image=document.images[i];if(image)points.push([image.x,image.y],[image.x+image.w,image.y+image.h]);}if(!points.length)return null;const b=BoardGeometry.box(points);b.x=Math.min(b.x,WB_WORLD.width-.001);b.y=Math.min(b.y,WB_WORLD.height-.001);b.w=Math.max(.001,Math.min(b.w,WB_WORLD.width-b.x));b.h=Math.max(.001,Math.min(b.h,WB_WORLD.height-b.y));return b;}
function wbSelectionHit(p){for(let i=wb.strokes.length-1;i>=0;i--)if(wbHitStroke(wb.strokes[i],p,7/(wb.view?.zoom||1)))return {kind:'strokes',i};for(let i=wb.images.length-1;i>=0;i--){if(BoardGeometry.inside(p,wb.images[i]))return {kind:'images',i};}return null;}
function wbSyncSelectedPhoto(){wb.selected=wb.selection.images.length===1&&!wb.selection.strokes.length?wb.selection.images[0]:null;}
function wbSelectionBegin(p,event){
 wb.selection=wb.selection||{strokes:[],images:[]};const bounds=wbSelectionBounds(),handle=wbHandleSize();
 if(bounds){for(const [sx,sy] of [[1,1],[-1,1],[1,-1],[-1,-1]]){const x=sx>0?bounds.x+bounds.w:bounds.x,y=sy>0?bounds.y+bounds.h:bounds.y;if(Math.abs(p[0]-x)<=handle&&Math.abs(p[1]-y)<=handle){wb.gesture={mode:'resize-selection',point:p,bounds,anchor:[sx>0?bounds.x:bounds.x+bounds.w,sy>0?bounds.y:bounds.y+bounds.h],sign:[sx,sy],selection:JSON.parse(JSON.stringify(wb.selection)),snapshot:wbSnapshot()};return;}}}
 const hit=wbSelectionHit(p),already=hit&&wb.selection[hit.kind].includes(hit.i);
 if(hit&&event.shiftKey){const list=wb.selection[hit.kind];if(already)list.splice(list.indexOf(hit.i),1);else list.push(hit.i);wbSyncSelectedPhoto();wb.gesture={mode:'selection-click',snapshot:wbSnapshot()};return;}
 if(hit&&!already){wbClearSelection();wb.selection[hit.kind].push(hit.i);wbSyncSelectedPhoto();}
 if(hit||bounds&&BoardGeometry.inside(p,bounds)){wb.gesture={mode:'move-selection',point:p,bounds:wbSelectionBounds(),selection:JSON.parse(JSON.stringify(wb.selection)),snapshot:wbSnapshot()};return;}
 if(!event.shiftKey)wbClearSelection();wb.gesture={mode:'marquee',point:p,add:event.shiftKey,selection:JSON.parse(JSON.stringify(wb.selection)),snapshot:wbSnapshot()};wb.marquee={x:p[0],y:p[1],w:0,h:0};
}
function wbSelectionMove(p){const g=wb.gesture;if(!g)return;if(g.mode!=='marquee'&&typeof studioCheckSelection==='function'&&!studioCheckSelection()){if(!g.warned){g.warned=true;toast('Ученик может перемещать только свои записи');}return;}
 if(g.mode==='marquee'){wb.marquee={x:Math.min(g.point[0],p[0]),y:Math.min(g.point[1],p[1]),w:Math.abs(p[0]-g.point[0]),h:Math.abs(p[1]-g.point[1])};wb.selection=JSON.parse(JSON.stringify(g.selection));wb.strokes.forEach((stroke,i)=>{if(stroke.tool!=='eraser'&&BoardGeometry.contains(wb.marquee,BoardGeometry.box(stroke.points))&&!wb.selection.strokes.includes(i))wb.selection.strokes.push(i);});wb.images.forEach((image,i)=>{if(BoardGeometry.contains(wb.marquee,image)&&!wb.selection.images.includes(i))wb.selection.images.push(i);});wbSyncSelectedPhoto();return;}
 if(g.mode!=='move-selection'&&g.mode!=='resize-selection')return;
 const b=g.bounds;if(!b)return;let dx=0,dy=0,scale=1;
 if(g.mode==='move-selection'){dx=Math.max(-b.x,Math.min(WB_WORLD.width-b.x-b.w,p[0]-g.point[0]));dy=Math.max(-b.y,Math.min(WB_WORLD.height-b.y-b.h,p[1]-g.point[1]));}
 else{const minimum=Math.max(.05,...g.selection.images.map(i=>Math.max(40/g.snapshot.images[i].w,40/g.snapshot.images[i].h))),[ax,ay]=g.anchor,[sx,sy]=g.sign;scale=Math.max(minimum,Math.min((sx>0?WB_WORLD.width-ax:ax)/b.w,(sy>0?WB_WORLD.height-ay:ay)/b.h,Math.max((p[0]-ax)*sx/b.w,(p[1]-ay)*sy/b.h)));}
 const origin=g.mode==='resize-selection'?g.anchor:[b.x,b.y],transform=point=>[Math.round((origin[0]+(point[0]-origin[0])*scale+dx)*100)/100,Math.round((origin[1]+(point[1]-origin[1])*scale+dy)*100)/100];
 for(const i of g.selection.strokes){const stroke=g.snapshot.strokes[i];wb.strokes[i]={...stroke,width:Math.max(1,Math.min(40,stroke.width*scale)),points:stroke.points.map(transform)};}
 for(const i of g.selection.images){const image=g.snapshot.images[i],[x,y]=transform([image.x,image.y]);wb.images[i]={...image,x,y,w:image.w*scale,h:image.h*scale};}
}
function wbDrawSelection(ctx){if(wb.tool!=='select')return;const zoom=wb.view?.zoom||1,bounds=wb.marquee||wbSelectionBounds();if(!bounds)return;ctx.save();ctx.strokeStyle='#656877';ctx.fillStyle='rgba(20,24,35,.045)';ctx.lineWidth=1.5/zoom;ctx.setLineDash([5/zoom,4/zoom]);ctx.strokeRect(bounds.x,bounds.y,bounds.w,bounds.h);ctx.fillRect(bounds.x,bounds.y,bounds.w,bounds.h);if(!wb.marquee){ctx.setLineDash([]);for(const [x,y] of [[bounds.x,bounds.y],[bounds.x+bounds.w,bounds.y],[bounds.x,bounds.y+bounds.h],[bounds.x+bounds.w,bounds.y+bounds.h]]){ctx.fillStyle='#fff';ctx.fillRect(x-4/zoom,y-4/zoom,8/zoom,8/zoom);ctx.strokeRect(x-4/zoom,y-4/zoom,8/zoom,8/zoom);}}ctx.restore();}
function wbEraseSweep(a,b,radius){let changed=false;for(let i=wb.strokes.length-1;i>=0;i--){const stroke=wb.strokes[i];if(typeof studioCanEdit==='function'&&!studioCanEdit(stroke))continue;const paths=typeof wbIsShape==='function'&&wbIsShape(stroke.tool)?wbShapePaths(stroke):null;if(BoardGeometry.sweep(stroke,a,b,radius,paths)){wb.strokes.splice(i,1);changed=true;}}if(changed)wbRequestDraw();return changed;}
function wbCopySelection(){const s=wb.selection,b=wbSelectionBounds();if(!b)return false;wb.clipboard={bounds:b,strokes:s.strokes.map(i=>JSON.parse(JSON.stringify(wb.strokes[i]))),images:s.images.map(i=>({...wb.images[i]})),offset:0};return true;}
function wbPasteSelection(){if(typeof studioCanWrite==='function'&&!studioCanWrite())return false;const clip=wb.clipboard;if(!clip||wb.gesture||wb.uploading)return false;const points=wb.strokes.reduce((sum,s)=>sum+s.points.length,0)+clip.strokes.reduce((sum,s)=>sum+s.points.length,0);if(wb.images.length+clip.images.length>40||wb.strokes.length+clip.strokes.length>30000||points>800000){toast('На доске недостаточно места для копии');return false;}wbRemember();clip.offset+=24;const b=clip.bounds,dx=Math.min(clip.offset,WB_WORLD.width-b.x-b.w),dy=Math.min(clip.offset,WB_WORLD.height-b.y-b.h);wbClearSelection();for(const stroke of clip.strokes){wb.selection.strokes.push(wb.strokes.length);wb.strokes.push({...stroke,points:stroke.points.map(p=>[p[0]+dx,p[1]+dy])});}for(const image of clip.images){wb.selection.images.push(wb.images.length);wb.images.push({...image,x:image.x+dx,y:image.y+dy});}wb.tool='select';wbSyncSelectedPhoto();wbChanged();return true;}
function wbDeleteSelection(){if(typeof studioCheckSelection==='function'&&!studioCheckSelection()){toast('Ученик может удалять только свои записи');return false;}if(!wbSelectionBounds())return false;wbRemember();const selected=wb.selection;wb.strokes=wb.strokes.filter((_,i)=>!selected.strokes.includes(i));wb.images=wb.images.filter((_,i)=>!selected.images.includes(i));wbClearSelection();wbChanged();return true;}
function wbNudgeSelection(dx,dy){if(!wbSelectionBounds()||wb.gesture)return;const snapshot=wbSnapshot();wb.gesture={mode:'move-selection',point:[0,0],bounds:wbSelectionBounds(),selection:JSON.parse(JSON.stringify(wb.selection)),snapshot};wbSelectionMove([dx,dy]);wb.gesture=null;wbRemember(snapshot);wbChanged();}
function wbEditorKeyboard(event){if(wb.gesture)return false;const mod=event.ctrlKey||event.metaKey;
 if(mod&&event.code==='KeyA'){event.preventDefault();wb.selection={strokes:wb.strokes.map((_,i)=>i),images:wb.images.map((_,i)=>i)};wb.tool='select';wbSyncSelectedPhoto();wbDraw();return true;}
 if(mod&&event.code==='KeyC'&&wbSelectionBounds()){wbCopySelection();return true;}
 if(mod&&event.code==='KeyD'&&wbSelectionBounds()){event.preventDefault();wbCopySelection();wbPasteSelection();return true;}
 if(event.key==='Escape'){wbClearSelection();wbDraw();return true;}
 if((event.key==='Delete'||event.key==='Backspace')&&!event.shiftKey&&wbSelectionBounds()){event.preventDefault();wbDeleteSelection();return true;}
 const delta={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[event.key];if(delta&&wbSelectionBounds()){event.preventDefault();wbNudgeSelection(delta[0]*(event.shiftKey?10:1),delta[1]*(event.shiftKey?10:1));return true;}return false;
}
